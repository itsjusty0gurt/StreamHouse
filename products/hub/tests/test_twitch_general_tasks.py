from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication
from shiboken6 import delete

from products.hub.automation.models import TaskDefinition, TriggerEvent
from products.hub.automation.tasks import TaskRegistry
from products.hub.automation.variable_outputs import task_output_definitions
from products.hub.automation.variable_registry import VariableRegistry
from products.hub.config.twitch import TWITCH_SCOPES
from products.hub.twitch.auth import TwitchToken
from products.hub.twitch.general_actions import TwitchActionError
from products.hub.twitch.general_catalog import GENERAL_INPUTS, GENERAL_SCHEMAS, GENERAL_TASKS
from products.hub.twitch.live import TwitchHelixClient
from products.hub.twitch.models import TwitchEvent, TwitchEventTransport
from products.hub.twitch.service import TwitchService
from products.hub.twitch.tasks import register_twitch_tasks
from products.hub.ui.automation_page import TaskEditorDialog


@pytest.fixture
def twitch():
    helix = Mock(spec=TwitchHelixClient)
    token = TwitchToken("mock-access", "mock-refresh", 0, list(TWITCH_SCOPES), "100", "main")
    service = TwitchService(SimpleNamespace(token=token), helix=helix)
    service.broadcaster_user_id = "100"
    helix.get_user.return_value = {"id": "200", "login": "viewer", "display_name": "Viewer"}
    helix.get_user_by_id.return_value = helix.get_user.return_value
    return service, helix, token


def run(twitch, key, **config):
    return twitch[0].general_actions.execute(f"twitch.{key}", config)


def test_announcement_and_clear_chat_use_the_main_moderator_identity(twitch):
    _, helix, token = twitch
    assert "accepted" in run(twitch, "send_announcement", message="Hello", color="purple")[0]
    helix.send_chat_announcement.assert_called_once_with("100", "100", "Hello", token, color="purple")
    helix.send_chat_message.assert_not_called()
    run(twitch, "clear_chat")
    helix.delete_chat_message.assert_called_once_with("100", "100", "", token)


@pytest.mark.parametrize("config", [{"message": ""}, {"message": "a" * 501}, {"message": "abc", "color": "red"}])
def test_announcement_validation(twitch, config):
    with pytest.raises(TwitchActionError):
        run(twitch, "send_announcement", **config)
    twitch[1].send_chat_announcement.assert_not_called()


@pytest.mark.parametrize("values,expected", [
    ({"slow_mode": "on", "slow_mode_wait_time": "3"}, {"slow_mode": True, "slow_mode_wait_time": 3}),
    ({"slow_mode": "off", "slow_mode_wait_time": "bad", "emote_mode": "off"}, {"slow_mode": False, "emote_mode": False}),
    ({"follower_mode": "on", "follower_mode_duration": "129600", "unique_chat_mode": "on"},
     {"follower_mode": True, "follower_mode_duration": 129600, "unique_chat_mode": True}),
])
def test_chat_settings_only_sends_selected_options(twitch, values, expected):
    run(twitch, "update_chat_settings", **values)
    twitch[1].update_chat_settings.assert_called_once_with("100", "100", expected, twitch[2])


@pytest.mark.parametrize("values", [{}, {"follower_mode": "on", "follower_mode_duration": "129601"}, {"slow_mode": "on", "slow_mode_wait_time": "121"}])
def test_chat_settings_rejects_bad_combinations(twitch, values):
    with pytest.raises(TwitchActionError):
        run(twitch, "update_chat_settings", **values)
    twitch[1].update_chat_settings.assert_not_called()


@pytest.mark.parametrize("key,values,patch_fields", [
    ("update_stream_tags", {"tags": "Indie\nCafe\u0301"}, {"tags": ["Indie", "Café"]}),
    ("update_stream_tags", {"tags": ""}, {"tags": []}),
    ("update_stream_language", {"language": "FR"}, {"broadcaster_language": "fr"}),
    ("update_content_classification", {"label": "SexualThemes", "state": "off"},
     {"content_classification_labels": [{"id": "SexualThemes", "is_enabled": False}]}),
])
def test_stream_updates_change_only_the_requested_field(twitch, key, values, patch_fields):
    run(twitch, key, **values)
    twitch[1].update_channel_information.assert_called_once_with("100", patch_fields, twitch[2])


@pytest.mark.parametrize("key,values", [
    ("update_stream_tags", {"tags": "No Spaces"}),
    ("update_stream_tags", {"tags": "x" * 26}),
    ("update_stream_tags", {"tags": "\n".join(f"T{i}" for i in range(11))}),
    ("update_stream_language", {"language": "zz"}),
    ("update_content_classification", {"label": "MatureGame"}),
])
def test_stream_validation_prevents_bad_writes(twitch, key, values):
    with pytest.raises(TwitchActionError):
        run(twitch, key, **values)
    twitch[1].update_channel_information.assert_not_called()


@pytest.mark.parametrize("role", ["moderator", "vip"])
@pytest.mark.parametrize("action", ["add", "remove"])
def test_moderation_changes_only_the_exact_resolved_role(twitch, role, action):
    run(twitch, f"manage_{role}", target="@viewer" if action == "add" else "200", action=action)
    twitch[1].update_channel_role.assert_called_once_with("100", "200", role, action == "add", twitch[2])


def test_stale_session_or_wrong_target_cannot_write(twitch):
    service, helix, token = twitch
    helix.get_user.return_value = {"id": "200", "login": "other"}
    with pytest.raises(TwitchActionError, match="exact"):
        run(twitch, "manage_moderator", target="viewer")

    def rotate(*args):
        service.auth.token = TwitchToken("other", "mock", 0, token.scopes, "999")
        return {"id": "200", "login": "viewer"}

    helix.get_user.side_effect = rotate
    with pytest.raises(TwitchActionError, match="session changed"):
        run(twitch, "manage_moderator", target="viewer")
    helix.update_channel_role.assert_not_called()


@pytest.mark.parametrize("state", ["on", "off"])
def test_shield_uses_twitch_and_does_not_synthesize_eventsub(twitch, state):
    helix, token = twitch[1:]
    helix.set_shield_mode.return_value = {"data": [{"is_active": state == "on"}]}
    with patch("products.hub.twitch.service.Events.emit") as emit:
        run(twitch, "set_shield_mode", state=state)
    helix.set_shield_mode.assert_called_once_with("100", "100", state == "on", token)
    emit.assert_not_called()


@pytest.mark.parametrize("key,field", [("set_reward_enabled", "is_enabled"), ("set_reward_paused", "is_paused")])
@pytest.mark.parametrize("state", ["on", "off"])
def test_reward_updates_only_one_app_owned_field(twitch, key, field, state):
    _, helix, token = twitch
    helix.get_custom_rewards.return_value = [{"id": "reward"}]
    helix.update_custom_reward.return_value = {"id": "reward", field: state == "on"}
    run(twitch, key, reward_id="reward", state=state)
    helix.get_custom_rewards.assert_called_once_with("100", token, only_manageable=True)
    helix.update_custom_reward.assert_called_once_with("100", "reward", {field: state == "on"}, token)


def test_foreign_reward_is_rejected_before_write(twitch):
    twitch[1].get_custom_rewards.return_value = [{"id": "ours"}]
    with pytest.raises(TwitchActionError, match="another Twitch application"):
        run(twitch, "set_reward_enabled", reward_id="theirs")
    twitch[1].update_custom_reward.assert_not_called()


def test_raid_guard_is_shared_with_ui_and_cancel_tracks_pending(twitch):
    service, helix, token = twitch
    helix.start_raid.return_value = datetime.now(timezone.utc)
    with patch("products.hub.twitch.service.Events.emit") as emit:
        with pytest.raises(TwitchActionError, match="no eligible"):
            run(twitch, "cancel_raid")
        assert "initiation" in run(twitch, "start_raid", target="viewer")[0]
        assert service.start_raid("300") is None
        with pytest.raises(TwitchActionError, match="already pending"):
            run(twitch, "start_raid", target="viewer")
        run(twitch, "cancel_raid")
        with pytest.raises(TwitchActionError, match="no eligible"):
            run(twitch, "cancel_raid")
    helix.start_raid.assert_called_once_with("100", "200", token)
    helix.cancel_raid.assert_called_once_with("100", token)
    emitted = [call.args[0] for call in emit.call_args_list]
    assert emitted.count("twitch_automation_raid_started") == 1
    assert emitted.count("twitch_raid_cancelled") == 1
    assert "twitch_event.channel.raid" not in emitted


def test_ambiguous_raid_is_not_retried_and_blocks_ui(twitch):
    twitch[1].start_raid.side_effect = TimeoutError()
    with pytest.raises(TwitchActionError, match="outcome is unknown"):
        run(twitch, "start_raid", target="viewer")
    assert twitch[0].start_raid("200") is None
    twitch[1].start_raid.assert_called_once()


def test_only_matching_authoritative_raid_completion_releases_guard(twitch):
    service, helix, _ = twitch
    now = datetime.now(timezone.utc)
    helix.start_raid.return_value = now
    with patch("products.hub.twitch.service.Events.emit"):
        run(twitch, "start_raid", target="viewer")
        def notify(target):
            service._dispatch_bus_event(TwitchEvent(
                "channel.raid", "1", now, "message", "100", "main", "Main",
                TwitchEventTransport.WEBSOCKET,
                {"event": {"from_broadcaster_user_id": "100", "to_broadcaster_user_id": target}},
            ))
        notify("999")
        assert service.start_raid("999") is None
        notify("200")
        with pytest.raises(TwitchActionError, match="no eligible"):
            run(twitch, "cancel_raid")
    helix.cancel_raid.assert_not_called()


def test_create_clip_defaults_to_main_channel_and_reports_initiated_only(twitch):
    helix, token = twitch[1:]
    helix.get_stream_information.return_value = {"user_id": "100", "type": "live"}
    helix.create_clip.return_value = {"data": [{"id": "ClipId", "edit_url": "https://clips.twitch.tv/ClipId/edit"}]}
    _, values = run(twitch, "create_clip", title="My title", duration="12.5")
    helix.create_clip.assert_called_once_with("100", token, title="My title", duration=12.5)
    assert values == {
        "created_clip_id": "ClipId", "created_clip_edit_url": "https://clips.twitch.tv/ClipId/edit",
        "created_clip_url": "", "clip_creation_status": "initiated",
    }


def test_create_clip_uses_public_url_only_after_authoritative_lookup(twitch):
    helix = twitch[1]
    helix.get_stream_information.return_value = {"user_id": "200", "type": "live"}
    helix.create_clip.return_value = {"data": [{"id": "ClipId", "edit_url": "https://example.com/ClipId/edit"}]}
    helix.get_clip_by_id.return_value = {"data": [{
        "id": "ClipId", "broadcaster_id": "200", "url": "https://clips.twitch.tv/ClipId",
    }]}
    _, outputs = run(twitch, "create_clip", target="viewer")
    assert outputs["clip_creation_status"] == "available"
    assert outputs["created_clip_url"] == "https://clips.twitch.tv/ClipId"
    assert outputs["created_clip_edit_url"] == ""
    helix.create_clip.assert_called_once()
    helix.get_clip_by_id.assert_called_once_with("ClipId", twitch[2])


@pytest.mark.parametrize("duration", ["4.9", "60.1", "12.34", "nan"])
def test_bad_clip_duration_does_not_post(twitch, duration):
    with pytest.raises(TwitchActionError, match="Clip length"):
        run(twitch, "create_clip", duration=duration)
    twitch[1].create_clip.assert_not_called()


def test_offline_clip_is_rejected_and_acknowledged_malformed_response_is_not_retried(twitch):
    helix = twitch[1]
    helix.get_stream_information.return_value = None
    with pytest.raises(TwitchActionError, match="not live"):
        run(twitch, "create_clip")
    helix.create_clip.assert_not_called()
    helix.get_stream_information.return_value = {"user_id": "100", "type": "live"}
    helix.create_clip.return_value = {"data": []}
    with pytest.raises(TwitchActionError, match="acknowledged"):
        run(twitch, "create_clip")
    helix.create_clip.assert_called_once()


def test_hype_train_authoritative_active_and_inactive_outputs(twitch):
    helix = twitch[1]
    helix.get_hype_train_status.return_value = {"data": [{"current": None, "all_time_high": {"level": 9}}]}
    assert run(twitch, "get_hype_train_status")[1] == {"hype_train_active": "false", "hype_train_lookup_status": "inactive"}
    helix.get_hype_train_status.return_value = {"data": [{"current": {
        "broadcaster_user_id": "100", "id": "train", "level": 2, "goal": 200, "progress": 5, "total": 150,
        "started_at": "2026-11-30T18:00:00Z", "expires_at": "2026-11-30T18:05:00Z",
        "top_contributions": [{"user_name": "Viewer", "total": 85}],
    }}]}
    outputs = run(twitch, "get_hype_train_status")[1]
    assert outputs["hype_train_active"] == "true"
    assert outputs["hype_train_total"] == "150"
    assert outputs["hype_train_top_contributors"] == "Viewer (85)"


@pytest.mark.parametrize("task_type", GENERAL_TASKS)
def test_each_task_registers_and_round_trips_in_editor(twitch, task_type):
    service = twitch[0]
    registry = TaskRegistry()
    register_twitch_tasks(registry, service)
    assert len(registry.registered_types()) == 39
    assert task_type in registry.registered_types()
    app = QApplication.instance() or QApplication([])
    config = {field["key"]: "{custom.entry}" for field in GENERAL_SCHEMAS[task_type] if field.get("required")}
    task = TaskDefinition("task-1", task_type, "Example", config)
    editor = TaskEditorDialog(task_type, task=task, variable_registry=VariableRegistry())
    try:
        saved = editor.values()
        clone = TaskDefinition.from_dict({**saved, "task_id": "copy"})
        assert clone.task_type == task_type and clone.config == saved["config"]
        assert all(key in editor.variable_picker_buttons for key in GENERAL_INPUTS[task_type])
    finally:
        delete(editor)


def test_worker_and_scoped_outputs_replace_stale_results_only(twitch):
    app = QApplication.instance() or QApplication([])
    service, helix, _ = twitch
    registry = TaskRegistry()
    register_twitch_tasks(registry, service)
    task = TaskDefinition("test", "twitch.get_hype_train_status", "Train")
    context = {"automation.hype_train_id": "old", "automation.poll_id": "keep"}
    event = TriggerEvent("event", "core", "custom_event", context)
    def respond(*args):
        assert QThread.currentThread() != app.thread()
        return {"data": [{"current": None}]}
    helix.get_hype_train_status.side_effect = respond
    assert registry.execute(task, event).succeeded
    assert context == {"automation.poll_id": "keep", "automation.hype_train_active": "false", "automation.hype_train_lookup_status": "inactive"}
    assert "automation.hype_train_id" in {d.name for d in task_output_definitions(task)}
    helix.get_hype_train_status.side_effect = URLError("mocked")
    assert not registry.execute(task, event).succeeded
    assert context == {"automation.poll_id": "keep", "automation.hype_train_lookup_status": "error"}


def test_unauthorized_or_ambiguous_helix_write_does_not_retry(twitch):
    service, helix, token = twitch
    token.scopes.remove("clips:edit")
    with pytest.raises(PermissionError, match="clips:edit"):
        run(twitch, "create_clip")
    helix.create_clip.assert_not_called()
    client = TwitchHelixClient()
    with patch("products.hub.twitch.live.urlopen", side_effect=URLError("mocked")) as urlopen:
        with pytest.raises(URLError):
            client.create_clip("100", token, title="Test", duration=18.5)
        urlopen.assert_called_once()
        request = urlopen.call_args.args[0]
        assert request.method == "POST"
        assert parse_qs(urlsplit(request.full_url).query) == {"broadcaster_id": ["100"], "title": ["Test"], "duration": ["18.5"]}


@pytest.mark.parametrize("code,status", [(409, "http_409"), (429, "http_429"), (503, "unknown")])
def test_role_api_failure_distinguishes_rejection_from_unknown(twitch, code, status):
    helix = twitch[1]
    helix.update_channel_role.side_effect = HTTPError("https://api.twitch.tv", code, "mocked", {}, None)
    with pytest.raises(TwitchActionError) as failure:
        run(twitch, "manage_vip", target="viewer")
    assert failure.value.status == status
    helix.update_channel_role.assert_called_once()


@pytest.mark.parametrize("endpoint", [
    lambda client, token: client.start_raid("100", "200", token),
    lambda client, token: client.update_chat_settings("100", "100", {"slow_mode": False}, token),
    lambda client, token: client.update_custom_reward("100", "reward", {"is_paused": True}, token),
    lambda client, token: client.set_shield_mode("100", "100", True, token),
])
def test_shared_json_writes_use_one_network_attempt(twitch, endpoint):
    with patch("products.hub.twitch.live.urlopen", side_effect=URLError("mocked")) as open_url:
        with pytest.raises(URLError):
            endpoint(TwitchHelixClient(), twitch[2])
        open_url.assert_called_once()
