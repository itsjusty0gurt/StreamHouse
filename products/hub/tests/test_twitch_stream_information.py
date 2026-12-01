import json
from datetime import datetime, timezone
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from urllib.error import HTTPError, URLError

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QThread, QThreadPool
from PySide6.QtWidgets import QApplication
from shiboken6 import delete

from products.hub.modules.bundled.twitch.stream_information_panel import TwitchStreamInformationPanel
from products.hub.twitch.auth import TwitchAuthState, TwitchToken
from products.hub.twitch.general_actions import TwitchActionError
from products.hub.twitch.live import TwitchHelixClient
from products.hub.twitch.models import TwitchEvent, TwitchEventTransport
from products.hub.twitch.service import TwitchService
from products.hub.twitch.stream_information import (
    Category, MANAGE_SCOPE, StreamEdit, normalize_stream_edit,
)


def token_for(owner="100", scopes=(MANAGE_SCOPE,)):
    return TwitchToken("mock-access", "mock-refresh", 0, list(scopes), owner, f"channel{owner}")


def channel(owner="100", **changes):
    return {
        "broadcaster_id": owner, "title": "Published", "game_id": "10", "game_name": "Original",
        "tags": ["OriginalTag"], "broadcaster_language": "en",
        "content_classification_labels": ["MatureGame", "SexualThemes"],
        "delay": 30, "is_branded_content": True, **changes,
    }


def event(owner="100", *, transport=TwitchEventTransport.WEBSOCKET):
    return TwitchEvent(
        "channel.update", "2", datetime.now(timezone.utc), "event", owner, "channel", "Channel",
        transport, {"event": {"broadcaster_user_id": owner, "title": "An event, not a full read"}},
    )


@pytest.fixture
def twitch():
    auth = SimpleNamespace(state=TwitchAuthState.SIGNED_IN, token=token_for())
    helix = Mock(spec=TwitchHelixClient)
    helix.get_channel_information.return_value = channel()
    return TwitchService(auth, helix=helix), auth, helix


class DeferredPool:
    def __init__(self):
        self.jobs = []

    def start(self, job):
        self.jobs.append(job)

    def complete(self, index=0):
        self.jobs.pop(index).run()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.MetaCall)

    def drain(self):
        while self.jobs:
            self.complete()


@pytest.fixture
def panel(twitch):
    app = QApplication.instance() or QApplication([])
    pool = DeferredPool()
    widget = TwitchStreamInformationPanel(twitch[0], thread_pool=pool)
    try:
        yield widget, pool
    finally:
        widget.shutdown()
        pool.drain()
        delete(widget)
        app.processEvents()


def title_edit(widget, title):
    widget.title_edit.setText(title)
    widget.title_edit.textEdited.emit(title)


@pytest.mark.parametrize(("key", "value"), [
    ("title", ""), ("title", "a" * 141), ("title", "line\nbreak"),
    ("tags", "One\none"), ("tags", "contains spaces"), ("tags", "a" * 26),
    ("tags", "\n".join(f"Tag{i}" for i in range(11))),
    ("broadcaster_language", "invalid"), ("label:MatureGame", False),
    ("game_id", Category("not-a-game-id", "Wrong")),
])
def test_rejects_invalid_field_values(key, value):
    with pytest.raises(TwitchActionError):
        normalize_stream_edit(key, value)


def test_only_intended_fields_and_explicit_label_deltas_are_sent(twitch):
    service, auth, helix = twitch
    after = channel(title="New", game_id="", game_name="", tags=[], broadcaster_language="fr",
                    content_classification_labels=["MatureGame", "SexualThemes", "Gambling"])
    helix.get_channel_information.side_effect = [channel(), after]
    result = service.stream_information.apply(auth.token, {
        "title": StreamEdit("Published", " New "),
        "game_id": StreamEdit(Category("10", "Original"), Category("", "")),
        "tags": StreamEdit(("OriginalTag",), ""),
        "broadcaster_language": StreamEdit("en", "FR"),
        "label:Gambling": StreamEdit(False, True),
        "label:SexualThemes": StreamEdit(True, True),
    })
    helix.update_channel_information.assert_called_once_with("100", {
        "title": "New", "game_id": "0", "tags": [], "broadcaster_language": "fr",
        "content_classification_labels": [{"id": "Gambling", "is_enabled": True}],
    }, auth.token)
    assert result.published.labels == {"MatureGame", "SexualThemes", "Gambling"}
    assert all(result.published.value(key) == desired for key, desired in result.expected.items())


def test_helix_channel_patch_serializes_only_supplied_fields(monkeypatch):
    open_request = MagicMock()
    monkeypatch.setattr("products.hub.twitch.live.urlopen", open_request)
    TwitchHelixClient().update_channel_information("100", {
        "game_id": "0", "tags": [], "content_classification_labels": [{"id": "Gambling", "is_enabled": False}],
    }, token_for())
    request = open_request.call_args.args[0]
    assert request.get_method() == "PATCH"
    assert request.full_url.endswith("/helix/channels?broadcaster_id=100")
    assert json.loads(request.data) == {
        "game_id": "0", "tags": [], "content_classification_labels": [{"id": "Gambling", "is_enabled": False}],
    }
    open_request.assert_called_once()


def test_unrelated_remote_changes_are_preserved_and_conflicting_edits_send_nothing(twitch):
    service, auth, helix = twitch
    helix.get_channel_information.return_value = channel(title="Changed in Dashboard", tags=["ExternalTag"])
    outcome = service.stream_information.apply(auth.token, {"title": StreamEdit("Published", "My draft")})
    assert outcome.conflicts == ("title",)
    assert outcome.published.title == "Changed in Dashboard"
    helix.update_channel_information.assert_not_called()
    outcome = service.stream_information.apply(auth.token, {"label:Gambling": StreamEdit(False, True)})
    helix.update_channel_information.assert_called_once_with(
        "100", {"content_classification_labels": [{"id": "Gambling", "is_enabled": True}]}, auth.token,
    )
    assert outcome.published.tags == ("ExternalTag",)


def test_switch_while_preflight_read_is_pending_never_sends_a_write_to_either_account(twitch):
    service, auth, helix = twitch
    old = auth.token
    def replace(*_args):
        auth.token = token_for("200")
        return channel()
    helix.get_channel_information.side_effect = replace
    with pytest.raises(TwitchActionError, match="session changed"):
        service.stream_information.apply(old, {"title": StreamEdit("Published", "Draft")})
    helix.update_channel_information.assert_not_called()


def test_disconnected_loading_and_read_only_without_broadcast_permission(panel, twitch):
    widget, pool = panel
    _, auth, helix = twitch
    auth.state, auth.token = TwitchAuthState.SIGNED_OUT, None
    widget.show()
    assert "Disconnected" in widget.status.text()
    assert not widget.editor.isEnabled()
    assert not pool.jobs
    auth.state, auth.token = TwitchAuthState.SIGNED_IN, token_for(scopes=())
    widget.session_changed()
    assert "Loading" in widget.status.text()
    pool.drain()
    assert "Read-only" in widget.status.text()
    assert "Title: Published" in widget.published_summary.text()
    assert not widget.editor.isEnabled()
    widget.apply()
    helix.update_channel_information.assert_not_called()


def test_refresh_and_channel_update_do_not_overwrite_unsaved_edits(panel, twitch):
    widget, pool = panel
    _, _, helix = twitch
    widget.show()
    pool.drain()
    widget.refresh()
    title_edit(widget, "Local Draft")
    helix.get_channel_information.return_value = channel(title="Newer Twitch")
    pool.complete()
    assert widget.title_edit.text() == "Local Draft"
    assert "Title: Newer Twitch" in widget.published_summary.text()
    widget.observe_event(event("200"))
    widget.observe_event(event(transport=TwitchEventTransport.SIMULATOR))
    assert not pool.jobs
    widget.refresh()
    widget.observe_event(event())
    widget.observe_event(event())
    assert len(pool.jobs) == 1
    pool.complete()
    assert len(pool.jobs) == 1
    assert not widget.apply_button.isEnabled()
    helix.get_channel_information.return_value = channel(title="Newest Twitch", tags=["NoTagsInEvent"])
    pool.drain()
    assert "Title: Newest Twitch" in widget.published_summary.text()
    assert "Tags: NoTagsInEvent" in widget.published_summary.text()
    assert widget.title_edit.text() == "Local Draft"
    widget.apply_button.click()
    pool.drain()
    assert "Not applied: Twitch changed Title" in widget.feedback.text()
    assert widget.title_edit.text() == "Local Draft"
    helix.update_channel_information.assert_not_called()
    widget.discard_button.click()
    assert widget.title_edit.text() == "Newest Twitch"


def test_search_rejects_stale_results_and_selection_uses_stable_id(panel, twitch):
    widget, pool = panel
    _, _, helix = twitch
    widget.show()
    pool.drain()
    widget.query.setText("first")
    widget.search_button.click()
    widget.query.setText("second")
    widget.search_button.click()
    helix.search_categories.side_effect = lambda query, _token: [
        {"id": "20" if query == "second" else "30", "name": query},
    ]
    pool.complete(1)
    pool.complete()
    assert widget.search_results.findText("first") == -1
    widget.search_results.setCurrentIndex(widget.search_results.findText("second"))
    widget.use_category.click()
    assert widget.category.text() == "second"
    assert "Unsaved draft: Category" in widget.draft_summary.text()
    assert "Category: Original" in widget.published_summary.text()
    helix.update_channel_information.assert_not_called()


def test_only_readback_verified_fields_are_cleared_even_after_ambiguous_failure(panel, twitch):
    widget, pool = panel
    _, _, helix = twitch
    widget.show()
    pool.drain()
    title_edit(widget, "Edited")
    widget.tags_edit.setPlainText("NewTag")
    helix.get_channel_information.side_effect = [channel(), channel(title="Edited")]
    helix.update_channel_information.side_effect = URLError("mocked lost response")
    widget.apply_button.click()
    widget.apply()
    assert not widget.editor.isEnabled()
    pool.drain()
    assert "outcome is unknown" in widget.feedback.text()
    assert "Verified on Twitch: Title" in widget.feedback.text()
    assert "Not verified: Tags" in widget.feedback.text()
    assert widget.draft_summary.text() == "Unsaved draft: Tags"
    assert widget.tags_edit.toPlainText() == "NewTag"
    helix.update_channel_information.assert_called_once()


def test_rejected_write_or_unavailable_readback_never_reports_success(panel, twitch):
    widget, pool = panel
    _, _, helix = twitch
    widget.show()
    pool.drain()
    title_edit(widget, "Draft")
    helix.update_channel_information.side_effect = HTTPError("mock", 400, "hidden", {}, None)
    helix.get_channel_information.side_effect = [channel(), None]
    widget.apply()
    pool.drain()
    assert "HTTP 400" in widget.feedback.text()
    assert "Could not verify published changes" in widget.feedback.text()
    assert "Verified on Twitch:" not in widget.feedback.text()
    assert "Last verified on Twitch" in widget.published_summary.text()
    assert not widget.apply_button.isEnabled()
    assert widget.title_edit.text() == "Draft"


def test_eventsub_during_apply_checks_current_state_without_another_patch(panel, twitch):
    widget, pool = panel
    _, _, helix = twitch
    widget.show()
    pool.drain()
    title_edit(widget, "Draft")
    widget.apply()
    widget.observe_event(event())
    helix.get_channel_information.side_effect = [channel(), channel(title="Draft"), channel(title="External")]
    pool.complete()
    assert widget.draft_summary.text() == "Unsaved draft: Title"
    assert widget.title_edit.text() == "Draft"
    assert "Verified on Twitch:" not in widget.feedback.text()
    pool.drain()
    assert "Title: External" in widget.published_summary.text()
    assert "Not verified: Title" in widget.feedback.text()
    assert widget.title_edit.text() == "Draft"
    helix.update_channel_information.assert_called_once()


def test_account_replacement_keeps_drafts_separate_and_rejects_a_queued_write(panel, twitch):
    widget, pool = panel
    _, auth, helix = twitch
    widget.show()
    pool.drain()
    title_edit(widget, "A draft")
    widget.apply()
    auth.token = token_for("200")
    widget.session_changed()
    helix.get_channel_information.side_effect = lambda owner, _token: channel(owner, title=f"Account {owner}")
    pool.complete(1)
    pool.complete()
    assert widget.title_edit.text() == "Account 200"
    assert widget.draft_summary.text() == "No unsaved changes."
    helix.update_channel_information.assert_not_called()
    auth.token = token_for()
    widget.session_changed()
    pool.drain()
    assert widget.title_edit.text() == "A draft"
    assert "Title: Account 100" in widget.published_summary.text()


def test_completed_read_from_old_account_is_never_displayed_after_switch(panel, twitch):
    widget, pool = panel
    _, auth, helix = twitch
    widget.show()
    pool.jobs.pop(0).run()  # Worker completed, but its Qt result is still queued.
    auth.token = token_for("200")
    widget.session_changed()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.MetaCall)
    assert "Published" not in widget.published_summary.text()
    assert not widget.editor.isEnabled()
    helix.get_channel_information.return_value = channel("200", title="Other Channel")
    pool.drain()
    assert widget.title_edit.text() == "Other Channel"
    helix.update_channel_information.assert_not_called()


def test_real_read_worker_finishes_without_touching_destroyed_panel(twitch):
    app = QApplication.instance() or QApplication([])
    service, _, helix = twitch
    entered, release = Event(), Event()
    pool = QThreadPool()
    threads = []
    def slow_read(*_args):
        threads.append(QThread.currentThread())
        entered.set()
        assert release.wait(3)
        return channel()

    helix.get_channel_information.side_effect = slow_read
    widget = TwitchStreamInformationPanel(service, thread_pool=pool)
    try:
        widget.show()
        assert entered.wait(3)
        assert threads and threads[0] != widget.thread()
    finally:
        widget.shutdown()
        delete(widget)
        release.set()
        assert pool.waitForDone(4000)
        app.processEvents()
