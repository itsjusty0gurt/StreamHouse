import json
from datetime import datetime, timezone
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from urllib.error import HTTPError, URLError

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QRect, QThread, QThreadPool, Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QFrame, QScrollArea, QToolButton
from shiboken6 import delete

from products.hub.modules.bundled.twitch.stream_information_panel import TwitchStreamInformationPanel
from products.hub.modules.bundled.twitch.stream_information_widgets import category_art_url, dropdown_geometry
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
    helix.get_category.return_value = None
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
    widget.resize(410, 660)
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


def query_edit(widget, text, *, fire=False):
    widget.query.setFocus()
    widget.query.setText(text)
    widget.query.textEdited.emit(text)
    if fire:
        widget.autocomplete._timer.stop()
        widget.autocomplete._search()


def add_tag(widget, tag):
    widget.tag_entry.setText(tag)
    widget.tag_button.click()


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
    assert "Title: Published" in widget.published_card.title.text()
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
    assert "Title: Newer Twitch" in widget.published_card.title.text()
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
    assert "Title: Newest Twitch" in widget.published_card.title.text()
    assert "Tags: 1" in widget.published_card.details.text()
    assert "NoTagsInEvent" in widget.published_card.details.toolTip()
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
    query_edit(widget, "first", fire=True)
    query_edit(widget, "second", fire=True)
    helix.search_categories.side_effect = lambda query, _token: [
        {"id": "20" if query == "second" else "30", "name": query},
    ]
    assert len(pool.jobs) == 1
    pool.complete()
    popup = widget.autocomplete.popup
    assert not popup.findItems("first", Qt.MatchFlag.MatchExactly)
    pool.complete()
    assert not popup.findItems("first", Qt.MatchFlag.MatchExactly)
    assert popup.item(0).data(Qt.ItemDataRole.UserRole).identifier == "20"
    assert widget.category.text() == "Original"
    QTest.mouseClick(popup.viewport(), Qt.MouseButton.LeftButton, pos=popup.visualItemRect(popup.item(0)).center())
    assert widget.category.text() == "second"
    assert widget.category_caption.text() == "Selected draft category"
    assert "Unsaved draft: Category" in widget.draft_summary.text()
    assert "Category: Original" in widget.published_card.category.text()
    helix.update_channel_information.assert_not_called()


@pytest.mark.parametrize(("anchor", "height", "above"), [
    (QRect(-400, 100, 190, 28), 420, False),
    (QRect(-40, 715, 240, 28), 420, True),
    (QRect(-750, 460, 500, 28), 900, True),
])
def test_dropdown_selects_useful_side_and_stays_inside_work_area(anchor, height, above):
    bounds = QRect(-700, 40, 700, 720)
    rect = dropdown_geometry(anchor, bounds, height)
    assert bounds.contains(rect)
    assert (rect.bottom() < anchor.top()) if above else (rect.top() > anchor.bottom())
    assert rect.height() <= height


def test_debounced_popup_does_not_reflow_and_enter_is_a_noop(panel, twitch):
    widget, pool = panel
    _, _, helix = twitch
    helix.search_categories.return_value = [{"id": str(i), "name": f"Game {i}"} for i in range(20, 33)]
    widget.show()
    pool.drain()
    QApplication.processEvents()
    title_edit(widget, "Local title")
    assert widget.apply_button.isEnabled()
    spy = QSignalSpy(widget.autocomplete.search_requested)
    returns = QSignalSpy(widget.query.returnPressed)
    original_geometry = widget.tag_entry.geometry()
    query_edit(widget, "G")
    query_edit(widget, "Ga")
    assert not pool.jobs
    assert spy.count() == 0
    QTest.keyClick(widget.query, Qt.Key.Key_Return)
    assert not pool.jobs and returns.count() == 0
    assert spy.wait(1500)
    assert spy.count() == 1 and spy.at(0)[1] == "Ga"
    pool.drain()
    popup = widget.autocomplete.popup
    assert popup.isWindow() and popup.isVisible()
    assert popup.count() == 10
    assert not popup.item(0).icon().isNull()
    assert widget.tag_entry.geometry() == original_geometry
    assert widget.query.screen().availableGeometry().contains(popup.geometry())
    popup.setCurrentRow(0)
    QTest.keyClick(widget.query, Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)
    assert returns.count() == 0 and popup.isVisible()
    assert widget.category.text() == "Original"
    assert widget.apply_button.isEnabled()
    assert widget.draft_summary.text() == "Unsaved draft: Title"
    QTest.keyClick(widget.query, Qt.Key.Key_Escape)
    assert not popup.isVisible()
    helix.update_channel_information.assert_not_called()


def test_outside_click_dismisses_loading_and_late_reply_cannot_reopen(panel, twitch):
    widget, pool = panel
    _, _, helix = twitch
    widget.show()
    pool.drain()
    helix.search_categories.return_value = [{"id": "20", "name": "Late result"}]
    query_edit(widget, "Late", fire=True)
    assert widget.autocomplete.popup.isVisible()
    QTest.mouseClick(widget.title_edit, Qt.MouseButton.LeftButton)
    assert not widget.autocomplete.popup.isVisible()
    pool.drain()
    assert not widget.autocomplete.popup.isVisible()
    assert widget.category.text() == "Original"


def test_title_counter_retains_over_limit_input_and_blocks_apply(panel, twitch):
    widget, pool = panel
    _, _, helix = twitch
    widget.show()
    pool.drain()
    widget.title_edit.clear()
    QTest.keyClicks(widget.title_edit, "T" * 141)
    assert widget.title_edit.text() == "T" * 141
    assert widget.title_counter.text().startswith("141 / 140")
    assert "enter 1–140" in widget.title_counter.text()
    assert not widget.apply_button.isEnabled()
    widget.refresh()
    pool.drain()
    assert widget.title_edit.text() == "T" * 141
    assert "Title: Published" in widget.published_card.title.text()
    QTest.keyClick(widget.title_edit, Qt.Key.Key_Backspace)
    assert widget.title_counter.text() == "140 / 140"
    assert widget.apply_button.isEnabled()
    helix.update_channel_information.assert_not_called()


def test_tag_cards_add_remove_limit_and_keep_published_values_separate(panel, twitch):
    widget, pool = panel
    _, _, helix = twitch
    widget.show()
    pool.drain()
    remove = widget.tag_cards.findChild(QToolButton)
    assert remove.accessibleName() == "Remove tag OriginalTag"
    remove.click()
    assert widget.tag_count.text() == "0 / 10 tags"
    assert "Tags: 1" in widget.published_card.details.text()
    add_tag(widget, "NewTag")
    add_tag(widget, "newtag")
    assert "distinct tags" in widget.tag_feedback.text()
    add_tag(widget, "not valid")
    assert "distinct tags" in widget.tag_feedback.text()
    add_tag(widget, "a" * 26)
    assert "distinct tags" in widget.tag_feedback.text()
    for i in range(9):
        add_tag(widget, f"Tag{i}")
    assert widget.tag_count.text() == "10 / 10 tags"
    add_tag(widget, "Extra")
    assert not widget.tag_button.isEnabled()
    assert "Extra" not in widget.tag_cards.tags
    widget.refresh()
    pool.drain()
    assert len(widget.tag_cards.tags) == 10
    assert widget.draft_summary.text() == "Unsaved draft: Tags"
    widget.discard_button.click()
    assert widget.tag_cards.tags == ("OriginalTag",)
    helix.update_channel_information.assert_not_called()


def test_published_artwork_uses_category_id_and_separates_missing_and_stale_art(panel, twitch, monkeypatch):
    widget, pool = panel
    _, auth, helix = twitch
    url = "https://static-cdn.jtvnw.net/ttv-boxart/game-{width}x{height}.jpg"
    rendered = "https://static-cdn.jtvnw.net/ttv-boxart/game-80x112.jpg"
    assert category_art_url(url) == rendered
    assert not category_art_url("https://static-cdn.jtvnw.net.example.org/ttv-boxart/cover.jpg")
    assert not category_art_url("http://static-cdn.jtvnw.net/ttv-boxart/cover.jpg")
    get_image = Mock()
    monkeypatch.setattr(widget._artwork, "request", get_image)
    helix.get_category.return_value = {"id": "10", "box_art_url": url}
    widget.show()
    pool.drain()
    helix.get_category.assert_called_once_with("10", auth.token)
    get_image.assert_called_once_with(rendered)
    assert not widget.published_card.cover.pixmap().isNull()
    cover = QPixmap(40, 56)
    cover.fill(QColor("green"))
    widget._artwork._cache[rendered] = cover
    widget._artwork.ready.emit(rendered)
    assert widget.published_card.cover.pixmap().toImage().pixelColor(12, 12) == QColor("green")
    helix.get_channel_information.return_value = channel(game_id="20", game_name="New category")
    helix.get_category.return_value = None
    widget.refresh()
    pool.drain()
    widget._artwork.ready.emit(rendered)
    assert widget.published_card.category.text() == "Category: New category"
    assert widget.published_card.cover.pixmap().toImage().pixelColor(12, 12) != QColor("green")


def test_tag_cards_wrap_at_narrow_width_without_clipping_remove_buttons(panel):
    widget, pool = panel
    widget.resize(255, 640)
    widget.show()
    pool.drain()
    for tag in ("W" * 25, "ShortTag", "Third"):
        add_tag(widget, tag)
    QApplication.processEvents()
    tag_cards = widget.tag_cards
    assert widget.findChild(QScrollArea).horizontalScrollBar().maximum() == 0
    cards = [card for card in tag_cards.findChildren(QFrame, "streamTagCard") if not card.isHidden()]
    assert len(cards) == 4
    assert len({card.y() for card in cards}) > 1
    for card in cards:
        assert tag_cards.rect().contains(card.geometry())
        assert card.rect().contains(card.findChild(QToolButton).geometry())


def test_editor_has_compact_sections_and_only_meaningful_status_messages(panel):
    widget, pool = panel
    widget.resize(255, 580)
    widget.show()
    pool.drain()
    assert "Live updates disconnected" in widget.status.text()
    widget.connection_changed(True)
    pool.drain()
    assert widget.status.isHidden()
    assert widget.draft_summary.isHidden()
    sections = [
        frame for frame in widget.editor.findChildren(QFrame)
        if frame.property("streamEditSection")
    ]
    assert [frame.layout().itemAt(0).widget().text() for frame in sections] == [
        "Title", "Category", "Tags", "Language", "Content Classification",
    ]
    for label in (widget.category, widget.published_card.category, widget.title_counter):
        assert label.palette().windowText().color().lightness() > 128
    assert widget.category_caption.text() == "Published category"
    title_edit(widget, "Local edit")
    assert widget.draft_summary.isVisible()
    assert widget.draft_summary.text() == "Unsaved draft: Title"
    assert widget.title_counter.text() == "10 / 140"
    widget.discard_button.click()
    assert widget.draft_summary.isHidden()


def test_selected_category_card_uses_current_draft_art_only(panel, twitch, monkeypatch):
    widget, pool = panel
    _, _, helix = twitch
    monkeypatch.setattr(widget._artwork, "request", Mock())
    widget.show()
    pool.drain()

    def choose(identifier, name):
        url = f"https://static-cdn.jtvnw.net/ttv-boxart/{identifier}-{{width}}x{{height}}.jpg"
        helix.search_categories.return_value = [{"id": identifier, "name": name, "box_art_url": url}]
        query_edit(widget, name, fire=True)
        pool.drain()
        popup = widget.autocomplete.popup
        QTest.mouseClick(popup.viewport(), Qt.MouseButton.LeftButton,
                         pos=popup.visualItemRect(popup.item(0)).center())
        return category_art_url(url)

    previous_url = choose("20", "First Game")
    current_url = choose("30", "Second Game")
    assert widget.category.text() == "Second Game"
    assert widget.category_caption.text() == "Selected draft category"
    fallback = widget.category_cover.pixmap().toImage().pixelColor(12, 12)
    cover = QPixmap(40, 56)
    cover.fill(QColor("green"))
    widget._artwork._cache[previous_url] = cover
    widget._artwork.ready.emit(previous_url)
    assert widget.category_cover.pixmap().toImage().pixelColor(12, 12) == fallback
    widget._artwork._cache[current_url] = cover
    widget._artwork.ready.emit(current_url)
    assert widget.category_cover.pixmap().toImage().pixelColor(12, 12) == QColor("green")
    assert "Original" in widget.published_card.category.text()
    widget.clear_category.click()
    assert widget.category.text() == "No category"
    assert widget.category_cover.pixmap().toImage().pixelColor(12, 12) == fallback
    helix.update_channel_information.assert_not_called()


def test_lookup_art_only_accepts_the_requested_category(twitch, monkeypatch):
    service, auth, _ = twitch
    client = TwitchHelixClient()
    request = Mock(return_value={"data": [
        {"id": "other", "name": "Different category"},
        {"id": "10", "box_art_url": "artwork", "name": "Expected"},
    ]})
    monkeypatch.setattr(client, "_read_json", request)
    service.helix = client
    assert service.stream_information.category_art(auth.token, "10") == "artwork"
    sent = request.call_args.args[0]
    assert sent.get_method() == "GET"
    assert sent.full_url.endswith("/helix/games?id=10")


def test_only_readback_verified_fields_are_cleared_even_after_ambiguous_failure(panel, twitch):
    widget, pool = panel
    _, _, helix = twitch
    widget.show()
    pool.drain()
    title_edit(widget, "Edited")
    add_tag(widget, "NewTag")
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
    assert widget.tag_cards.tags == ("OriginalTag", "NewTag")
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
    assert "Last verified on Twitch" in widget.published_card.heading.text()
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
    assert "Title: External" in widget.published_card.title.text()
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
    assert widget.draft_summary.isHidden()
    helix.update_channel_information.assert_not_called()
    auth.token = token_for()
    widget.session_changed()
    pool.drain()
    assert widget.title_edit.text() == "A draft"
    assert "Title: Account 100" in widget.published_card.title.text()


def test_completed_read_from_old_account_is_never_displayed_after_switch(panel, twitch):
    widget, pool = panel
    _, auth, helix = twitch
    widget.show()
    pool.jobs.pop(0).run()  # Worker completed, but its Qt result is still queued.
    auth.token = token_for("200")
    widget.session_changed()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.MetaCall)
    assert "Published" not in widget.published_card.title.text()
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
