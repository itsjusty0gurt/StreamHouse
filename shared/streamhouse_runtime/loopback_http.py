from __future__ import annotations

from http.server import BaseHTTPRequestHandler
from time import monotonic

from shared.streamhouse_runtime.logger import Logger


class LoopbackRequestHandler(BaseHTTPRequestHandler):
    """Bound idle socket I/O for the product-local HTTP listeners."""

    timeout = 5.0
    EARLY_POST_DRAIN_TIMEOUT = 1.0
    EARLY_POST_DRAIN_LIMIT = 1_048_576

    def finish_early_post(self, *, max_body_size: int = EARLY_POST_DRAIN_LIMIT) -> None:
        """Flush an early reply, then discard a bounded, fixed-length POST body."""
        self.close_connection = True
        self.wfile.flush()

        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or "Transfer-Encoding" in self.headers:
            return
        length = lengths[0].strip()
        if not length.isascii() or not length.isdecimal():
            return
        try:
            remaining = int(length)
        except ValueError:  # Python can reject an excessively long integer.
            return
        if not 0 < remaining <= max_body_size:
            return

        # Use the HTTP reader: it may already hold body bytes. read1 performs
        # at most one underlying read, so trickling bytes cannot reset the budget.
        deadline = monotonic() + self.EARLY_POST_DRAIN_TIMEOUT
        previous_timeout = self.connection.gettimeout()
        try:
            while remaining:
                budget = deadline - monotonic()
                if budget <= 0:
                    raise TimeoutError
                self.connection.settimeout(budget)
                chunk = self.rfile.read1(min(remaining, 8192))
                if not chunk:
                    Logger.debug("Early HTTP reply: peer ended an incomplete body.", source="HTTP")
                    return
                remaining -= len(chunk)
        except (TimeoutError, ConnectionError) as error:
            Logger.debug(f"Early HTTP reply: body drain ended ({type(error).__name__}).", source="HTTP")
        finally:
            self.connection.settimeout(previous_timeout)
        # socketserver owns the final write-side shutdown and socket close.
