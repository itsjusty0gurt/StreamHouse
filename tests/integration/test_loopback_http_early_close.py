from __future__ import annotations

import json
import logging
import socket
import threading
from collections.abc import Callable
from dataclasses import dataclass
from email.message import Message
from http.client import HTTPConnection, HTTPResponse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer
from types import SimpleNamespace
from urllib.parse import urlsplit
from unittest.mock import Mock, patch

import pytest

from products.ai.streamhouse_ai.server import create_server
from products.hub.twitch.eventsub import LocalEventSubListener, WebhookResponse
from shared.streamhouse_runtime.logger import Logger
from shared.streamhouse_runtime.loopback_http import LoopbackRequestHandler
from shared.streamhouse_shared.protocol import PROTOCOL_HEADER, PROTOCOL_VERSION


@dataclass
class Listener:
    address: tuple[str, int]
    rejection_path: str
    rejection_headers: dict[str, str]
    rejection_status: int
    stop: Callable[[], None]

    def assert_error(self, response: HTTPResponse) -> None:
        assert response.status == self.rejection_status
        assert response.will_close
        payload = response.read()
        if self.rejection_status == 409:
            assert response.headers.get_content_type() == "application/json"
            assert "Unsupported Streamhouse protocol" in json.loads(payload)["error"]
        else:
            assert response.headers.get_content_type() == "text/html"
            assert b"Not Found" in payload


@pytest.fixture(params=("eventsub", "ai"))
def listener(request, monkeypatch):
    logger = logging.Logger("LoopbackHTTPTest")
    logger.addHandler(logging.NullHandler())
    monkeypatch.setattr(Logger, "_logger", logger)
    if request.param == "eventsub":
        processor = Mock()
        processor.process.return_value = WebhookResponse(204)
        server = LocalEventSubListener(processor)
        address = urlsplit(server.start())
        try:
            yield Listener((address.hostname, address.port), "/unknown", {}, 404, server.stop)
        finally:
            server.stop()
    else:
        service = Mock(spec=["ping", "status", "decisions", "memories"])
        service.ping.return_value = {"available": True}
        server = create_server(port=0, service=service)
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()

        def stop():
            if worker.is_alive():
                server.shutdown()
                server.server_close()
                worker.join(timeout=2)
                assert not worker.is_alive()

        try:
            yield Listener(server.server_address, "/v1/ping", {PROTOCOL_HEADER: "999"}, 409, stop)
        finally:
            stop()


def _send_rejected_headers(connection, listener, length):
    connection.putrequest("POST", listener.rejection_path)
    for header, value in listener.rejection_headers.items():
        connection.putheader(header, value)
    connection.putheader("Content-Length", str(length))
    connection.endheaders()


@pytest.fixture
def worker_lifetime(monkeypatch):
    accepted = threading.Event()
    finished = threading.Event()
    original_process = ThreadingHTTPServer.process_request_thread

    def process(server, request, address):
        accepted.set()
        try:
            original_process(server, request, address)
        finally:
            finished.set()

    monkeypatch.setattr(ThreadingHTTPServer, "process_request_thread", process)
    return accepted, finished


def test_early_error_survives_a_late_post_body(listener, worker_lifetime, monkeypatch):
    ready_for_body = threading.Event()
    socket_closed = threading.Event()
    _, worker_finished = worker_lifetime
    drain_started = threading.Event()
    response_started = threading.Event()
    original_setup = BaseHTTPRequestHandler.setup
    original_end_headers = BaseHTTPRequestHandler.end_headers
    original_shutdown = TCPServer.shutdown_request

    def setup(handler):
        original_setup(handler)
        read1 = handler.rfile.read1

        def observed_read1(size):
            drain_started.set()
            ready_for_body.set()
            return read1(size)

        handler.rfile.read1 = observed_read1

    def end_headers(handler):
        original_end_headers(handler)
        response_started.set()

    def shutdown(server, accepted):
        original_shutdown(server, accepted)
        socket_closed.set()
        ready_for_body.set()  # Original implementation had no drain step.

    monkeypatch.setattr(BaseHTTPRequestHandler, "setup", setup)
    monkeypatch.setattr(BaseHTTPRequestHandler, "end_headers", end_headers)
    monkeypatch.setattr(TCPServer, "shutdown_request", shutdown)

    connection = HTTPConnection(*listener.address, timeout=3)
    try:
        _send_rejected_headers(connection, listener, 2)
        assert ready_for_body.wait(3), "server neither began a drain nor closed the socket"
        assert response_started.is_set(), "the early response must precede the body"
        connection.send(b"{}")
        with connection.getresponse() as response:
            listener.assert_error(response)
        assert drain_started.is_set(), "server closed rather than draining the late body"
        assert socket_closed.wait(3)
        assert worker_finished.wait(3)
    finally:
        connection.close()


@pytest.mark.parametrize(
    "length", [0, LoopbackRequestHandler.EARLY_POST_DRAIN_LIMIT + 1, "invalid"]
)
def test_early_rejection_does_not_wait_for_empty_oversized_or_invalid_body(
    listener, worker_lifetime, monkeypatch, length
):
    _, worker_finished = worker_lifetime
    monkeypatch.setattr(LoopbackRequestHandler, "EARLY_POST_DRAIN_TIMEOUT", 10)
    connection = HTTPConnection(*listener.address, timeout=3)
    try:
        _send_rejected_headers(connection, listener, length)
        assert worker_finished.wait(3), "worker waited for a body it should not drain"
        with connection.getresponse() as response:
            listener.assert_error(response)
    finally:
        connection.close()


@pytest.mark.parametrize("peer_finished", [True, False], ids=["peer-eof", "timeout"])
def test_incomplete_rejected_body_releases_worker(listener, worker_lifetime, peer_finished):
    _, worker_finished = worker_lifetime
    connection = HTTPConnection(*listener.address, timeout=3)
    try:
        with patch.object(Logger, "debug") as debug:
            _send_rejected_headers(connection, listener, 2)
            connection.send(b"{")
            if peer_finished:
                connection.sock.shutdown(socket.SHUT_WR)
            assert worker_finished.wait(3), "worker did not release an incomplete request"
        diagnostic = "peer ended" if peer_finished else "TimeoutError"
        assert diagnostic in debug.call_args.args[0]
        with connection.getresponse() as response:
            listener.assert_error(response)
    finally:
        connection.close()


def test_new_connection_can_succeed_after_early_rejection(listener, worker_lifetime):
    _, worker_finished = worker_lifetime
    connection = HTTPConnection(*listener.address, timeout=3)
    try:
        _send_rejected_headers(connection, listener, 2)
        connection.send(b"{}")
        with connection.getresponse() as response:
            listener.assert_error(response)
        assert worker_finished.wait(3)
    finally:
        connection.close()

    worker_finished.clear()
    connection = HTTPConnection(*listener.address, timeout=3)
    try:
        if listener.rejection_status == 404:
            connection.request("POST", "/eventsub", b"{}")
            expected = 204
        else:
            connection.request("POST", "/v1/ping", b"{}", {PROTOCOL_HEADER: str(PROTOCOL_VERSION)})
            expected = 200
        with connection.getresponse() as response:
            assert response.status == expected
            if expected == 200:
                assert json.loads(response.read()) == {"available": True}
        assert worker_finished.wait(3)
    finally:
        connection.close()


def test_listener_shutdown_while_client_is_idle(listener, worker_lifetime, monkeypatch):
    accepted, worker_finished = worker_lifetime
    monkeypatch.setattr(LoopbackRequestHandler, "timeout", 1.0)
    with socket.create_connection(listener.address, timeout=3) as connection:
        assert accepted.wait(3)
        listener.stop()
        assert connection.recv(1) == b""
        assert worker_finished.wait(3)


def test_early_body_drain_has_one_deadline_even_if_bytes_keep_arriving():
    handler = SimpleNamespace(
        EARLY_POST_DRAIN_TIMEOUT=1.0,
        headers=Message(),
        connection=Mock(),
        rfile=Mock(),
        wfile=Mock(),
    )
    handler.headers["Content-Length"] = "4"
    handler.connection.gettimeout.return_value = 5.0
    handler.rfile.read1.return_value = b"x"
    with (
        patch("shared.streamhouse_runtime.loopback_http.monotonic", side_effect=[0, 0, 0.5, 1]),
        patch.object(Logger, "debug") as debug,
    ):
        LoopbackRequestHandler.finish_early_post(handler)

    assert [entry.args for entry in handler.rfile.read1.call_args_list] == [(4,), (3,)]
    assert [entry.args for entry in handler.connection.settimeout.call_args_list] == [
        (1.0,), (0.5,), (5.0,)
    ]
    assert "TimeoutError" in debug.call_args.args[0]
    assert handler.close_connection
