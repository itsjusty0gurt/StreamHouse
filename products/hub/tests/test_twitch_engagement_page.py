from copy import deepcopy
from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import URLError

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QThread, QThreadPool
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
from shiboken6 import delete, isValid

from products.hub.modules.bundled.twitch.engagement_page import TwitchEngagementPage, _CreateDialog
from products.hub.twitch.auth import TwitchAuthState, TwitchToken
from products.hub.twitch.engagement import EngagementError
from products.hub.twitch.live import TwitchHelixClient
from products.hub.twitch.models import TwitchEvent, TwitchEventTransport
from products.hub.twitch.service import TwitchService


NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
SCOPES = ["channel:manage:polls", "channel:manage:predictions", "channel:read:hype_train"]


def token_for(user="100", scopes=SCOPES):
    return TwitchToken("mock-token", "mock-refresh", 0, list(scopes), user, "broadcaster")


def poll(status="ACTIVE", **overrides):
    return dict(
        {
            "id": "poll-id", "title": "Choose a map", "status": status, "broadcaster_id": "100",
            "started_at": NOW.isoformat(), "duration": 60,
            "choices": [
                {"id": "1", "title": "Village", "votes": 2, "channel_points_votes": 1},
                {"id": "2", "title": "Castle", "votes": 6, "channel_points_votes": 2},
            ],
        },
        **overrides,
    )


def prediction(status="ACTIVE", **overrides):
    return dict(
        {
            "id": "prediction-id", "title": "Win this round?", "status": status, "broadcaster_id": "100",
            "created_at": NOW.isoformat(), "prediction_window": 90,
            "outcomes": [
                {"id": "yes", "title": "Yes", "channel_points": 1000, "users": 4},
                {"id": "no", "title": "No", "channel_points": 500, "users": 2},
            ],
        },
        **overrides,
    )


def event(kind, raw, *, owner="100", transport=TwitchEventTransport.WEBSOCKET):
    raw = deepcopy(raw)
    raw["broadcaster_user_id"] = owner
    raw.setdefault("started_at", NOW.isoformat())
    return TwitchEvent(f"channel.{kind}", "2" if kind.startswith("hype_train") else "1",
                       NOW, "message-id", owner, "broadcaster", "Broadcaster", transport, {"event": raw})


class DeferredPool:
    def __init__(self):
        self.pending = []

    def start(self, job):
        self.pending.append(job)

    def complete(self):
        while self.pending:
            self.pending.pop(0).run()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.MetaCall)


@pytest.fixture
def page():
    app = QApplication.instance() or QApplication([])
    pool = DeferredPool()
    auth = SimpleNamespace(state=TwitchAuthState.SIGNED_IN, token=token_for())
    helix = Mock(spec=TwitchHelixClient)
    helix.engagement_request.return_value = {"data": []}
    helix.get_hype_train_status.return_value = {"data": [{"current": None}]}
    service = TwitchService(auth, helix=helix)
    widget = TwitchEngagementPage(service, auth, thread_pool=pool, now=lambda: NOW)
    try:
        yield widget, pool, auth, helix
    finally:
        widget.shutdown()
        pool.complete()
        delete(widget)
        app.processEvents()


def test_signed_out_and_read_only_states_do_not_write(page):
    widget, pool, auth, helix = page
    auth.state, auth.token = TwitchAuthState.SIGNED_OUT, None
    widget.show()
    assert widget.tabs.count() == 3
    assert not pool.pending
    assert not widget.refresh_button.isEnabled()
    assert "Sign in" in widget.sections["poll"].status.text()

    auth.state, auth.token = TwitchAuthState.SIGNED_IN, token_for(scopes=["channel:read:polls"])
    helix.engagement_request.return_value = {"data": [poll()]}
    widget.session_changed()
    pool.complete()
    section = widget.sections["poll"]
    assert section.status.text() == "Active"
    assert "Read-only" in section.notice.text()
    assert not any(button.isEnabled() for button in section.buttons.values())
    assert "Unavailable" in widget.sections["prediction"].status.text()
    helix.get_hype_train_status.assert_not_called()


def test_poll_and_prediction_reads_display_authoritative_results_and_countdown(page):
    widget, pool, _, helix = page
    helix.engagement_request.side_effect = lambda family, *_a, **_k: {
        "data": [poll("COMPLETED") if family == "poll" else prediction()]
    }
    widget.show()
    pool.complete()
    polls, predictions = widget.sections["poll"], widget.sections["prediction"]
    assert polls.status.text() == "Completed"
    assert "Castle: 6 votes (75%)" in polls.results.text()
    assert "Winner: Castle" in polls.results.text()
    assert not polls.buttons["end"].isEnabled() and polls.buttons["archive"].isEnabled()
    assert "Locks in: 1:30" in predictions.clock.text()
    assert "Total Channel Points: 1,500" in predictions.results.text()
    assert "Yes: 1,000 Channel Points · 4 participants" in predictions.results.text()
    assert not predictions.buttons["resolve"].isEnabled()
    assert not widget.sections["hype_train"].buttons


def test_eventsub_progress_and_terminal_state_win_over_older_reads(page):
    widget, pool, _, helix = page
    helix.engagement_request.side_effect = lambda family, *_a, **_k: {
        "data": [poll() if family == "poll" else prediction()]
    }
    widget.show()
    terminal = poll("completed")
    terminal["choices"][0]["votes"] = 15
    widget.observe_event(event("poll.end", terminal))
    widget.observe_event(event("poll.progress", poll()))
    widget.observe_event(event("poll.begin", poll(id="older", started_at=(NOW - timedelta(minutes=1)).isoformat())))
    widget.observe_event(event("poll.begin", poll(id="foreign"), owner="777"))
    widget.observe_event(event("poll.begin", poll(id="simulated"), transport=TwitchEventTransport.SIMULATOR))
    pool.complete()
    polls = widget.sections["poll"]
    assert polls.status.text() == "Completed"
    assert "Winner: Village" in polls.results.text()
    assert not polls.buttons["end"].isEnabled()
    widget.observe_event(event("prediction.lock", prediction(status="")))
    assert widget.sections["prediction"].status.text() == "Locked"
    widget.observe_event(event("prediction.end", prediction("resolved", winning_outcome_id="no")))
    assert "Winner: No" in widget.sections["prediction"].results.text()


def test_hype_train_authoritative_read_progress_and_end(page):
    widget, pool, _, helix = page
    train = {
        "id": "train", "broadcaster_user_id": "100", "level": 2, "progress": 20, "goal": 100, "total": 200,
        "started_at": NOW.isoformat(), "expires_at": (NOW + timedelta(seconds=35)).isoformat(),
        "top_contributions": [{"user_name": "Viewer", "total": 50}],
    }
    helix.get_hype_train_status.return_value = {"data": [{"current": train}]}
    widget.show()
    pool.complete()
    section = widget.sections["hype_train"]
    assert section.progress.value() == 20
    assert "Viewer: 50 contributed" in section.results.text()
    assert "0:35" in section.clock.text()
    widget.observe_event(event("hype_train.progress", {**train, "level": 3, "progress": 5, "total": 505}))
    widget.observe_event(event("hype_train.progress", train))
    assert "Level 3" in section.results.text()
    widget.observe_event(event("hype_train.end", {**train, "level": 3, "total": 505}))
    helix.get_hype_train_status.return_value = {"data": [{"current": None}]}
    widget.refresh()
    pool.complete()
    assert section.status.text() == "Ended"
    assert not section.clock.text()


def test_resolve_requires_a_choice_confirmation_and_only_one_patch(page, monkeypatch):
    widget, pool, _, helix = page
    source = prediction("LOCKED")
    helix.engagement_request.side_effect = lambda family, method, *_a, **_k: {
        "data": [] if family == "poll" else [
            prediction("RESOLVED", winning_outcome_id="yes") if method == "PATCH" else source
        ]
    }
    widget.show()
    pool.complete()
    section = widget.sections["prediction"]
    assert not section.buttons["resolve"].isEnabled()
    widget._clicked("prediction", "resolve")
    section.winner.setCurrentIndex(section.winner.findData("yes"))
    assert section.buttons["resolve"].isEnabled()
    monkeypatch.setattr(QMessageBox, "exec", lambda _: QMessageBox.StandardButton.No)
    widget._clicked("prediction", "resolve")
    assert not pool.pending
    monkeypatch.setattr(QMessageBox, "exec", lambda _: QMessageBox.StandardButton.Yes)
    section.buttons["resolve"].click()
    widget._clicked("prediction", "resolve")
    widget._clicked("prediction", "cancel")
    assert len(pool.pending) == 1
    pool.complete()
    writes = [call for call in helix.engagement_request.call_args_list if call.args[1] == "PATCH"]
    assert len(writes) == 1
    assert writes[0].kwargs["fields"] == {"id": "prediction-id", "status": "RESOLVED", "winning_outcome_id": "yes"}
    assert section.status.text() == "Resolved"
    assert "Winner: Yes" in section.results.text()


@pytest.mark.parametrize(
    ("family", "action", "status", "expected"),
    [("poll", "end", "ACTIVE", "TERMINATED"), ("poll", "archive", "COMPLETED", "ARCHIVED"),
     ("prediction", "lock", "ACTIVE", "LOCKED"), ("prediction", "cancel", "LOCKED", "CANCELED")],
)
def test_management_uses_specific_id_and_validated_service(page, monkeypatch, family, action, status, expected):
    widget, pool, _, helix = page
    build = poll if family == "poll" else prediction
    helix.engagement_request.side_effect = lambda name, method, *_a, **_k: {
        "data": [build(expected if method == "PATCH" else status)] if name == family else []
    }
    widget.show()
    pool.complete()
    monkeypatch.setattr(QMessageBox, "exec", lambda _: QMessageBox.StandardButton.Yes)
    widget._clicked(family, action)
    pool.complete()
    assert helix.engagement_request.call_args.kwargs["fields"] == {"id": build()["id"], "status": expected}
    assert widget.sections[family].status.text() == expected.title()


@pytest.mark.parametrize("family", ["poll", "prediction"])
def test_create_reuses_service_and_unknown_write_is_not_retried(page, monkeypatch, family):
    widget, pool, _, helix = page
    def enter(dialog):
        dialog.title.setText("Will it work?")
        dialog.options.setPlainText("Yes\nNo")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(_CreateDialog, "exec", enter)
    widget.show()
    pool.complete()
    def timeout(name, method, *_a, **_k):
        if method == "POST":
            raise URLError("simulated lost response")
        return {"data": []}

    helix.engagement_request.side_effect = timeout
    widget._clicked(family, "create")
    pool.complete()
    section = widget.sections[family]
    assert "outcome is unknown" in section.notice.text()
    assert not section.buttons["create"].isEnabled()
    widget._clicked(family, "create")
    assert not pool.pending
    posts = [call for call in helix.engagement_request.call_args_list if call.args[1] == "POST"]
    assert len(posts) == 1
    assert posts[0].kwargs["fields"]["choices" if family == "poll" else "outcomes"] == [
        {"title": "Yes"}, {"title": "No"},
    ]
    widget.refresh()
    pool.complete()
    assert section.buttons["create"].isEnabled()


def test_account_change_rejects_queued_write_and_old_read(page, monkeypatch):
    widget, pool, auth, helix = page
    widget.show()
    pool.complete()
    def enter(dialog):
        dialog.title.setText("Original account only")
        dialog.options.setPlainText("Yes\nNo")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(_CreateDialog, "exec", enter)
    widget._clicked("poll", "create")
    widget.connection_changed(True)
    auth.token = token_for("200")
    widget.session_changed()
    helix.engagement_request.side_effect = lambda family, method, owner, *_a, **_k: {
        "data": [poll("ARCHIVED", broadcaster_id=owner, title="Second broadcaster")] if family == "poll" else []
    }
    pool.complete()
    assert all(call.args[1] == "GET" for call in helix.engagement_request.call_args_list)
    assert widget.sections["poll"].title.text() == "Second broadcaster"
    assert widget.sections["poll"].buttons["create"].isEnabled()


def test_shared_service_rejects_overlapping_writes(page):
    widget, _, _, helix = page
    service = widget._service.engagement
    values = {"title": "Choose", "choices": ["One", "Two"]}
    def activate(family, method, *_a, **_k):
        with pytest.raises(EngagementError, match="already in progress"):
            service.execute(family, "create", values)
        return {"data": [poll()]}

    helix.engagement_request.side_effect = activate
    assert service.execute("poll", "create", values)["status"] == "ACTIVE"
    helix.engagement_request.assert_called_once()


@pytest.mark.parametrize("family", ["poll", "prediction"])
def test_successful_create_uses_the_verified_response(page, monkeypatch, family):
    widget, pool, _, helix = page
    widget.show()
    pool.complete()

    def enter(dialog):
        dialog.title.setText("New engagement")
        dialog.options.setPlainText("One\nTwo")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(_CreateDialog, "exec", enter)
    build = poll if family == "poll" else prediction
    helix.engagement_request.return_value = {"data": [build(title="New engagement")]}
    section = widget.sections[family]
    section.buttons["create"].click()
    assert not section.buttons["create"].isEnabled()
    pool.complete()
    assert section.status.text() == "Active"
    assert section.title.text() == "New engagement"
    assert not section.buttons["create"].isEnabled()
    assert helix.engagement_request.call_args.args[1] == "POST"


def test_expired_countdown_reconciles_once_without_inventing_a_transition(page):
    widget, pool, _, helix = page
    helix.engagement_request.side_effect = lambda family, *_a, **_k: {
        "data": [poll()] if family == "poll" else [],
    }
    widget.show()
    pool.complete()
    widget._now = lambda: NOW + timedelta(minutes=2)
    widget._tick()
    assert "awaiting Twitch confirmation" in widget.sections["poll"].clock.text()
    assert len(pool.pending) == 1
    pool.complete()
    assert widget.sections["poll"].status.text() == "Active"
    widget._tick()
    assert not pool.pending


def test_real_worker_does_not_touch_page_after_destruction(page):
    widget, _, auth, helix = page
    begun, release = Event(), Event()
    pool = QThreadPool()
    threads = []
    def slow_read(*_a, **_k):
        threads.append(QThread.currentThread())
        begun.set()
        assert release.wait(3)
        return {"data": [poll()]}

    auth.token = token_for(scopes=["channel:read:polls"])
    helix.engagement_request.side_effect = slow_read
    qt_page = TwitchEngagementPage(widget._service, auth, thread_pool=pool)
    gui_thread = qt_page.thread()
    try:
        qt_page.show()
        assert begun.wait(3)
        assert threads == [threads[0]] and threads[0] != gui_thread
        qt_page.shutdown()
        delete(qt_page)
        assert not isValid(qt_page)
    finally:
        release.set()
        assert pool.waitForDone(4000)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.MetaCall)
        if isValid(qt_page):
            delete(qt_page)
