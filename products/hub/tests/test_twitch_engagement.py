import json
from dataclasses import replace
from http.client import IncompleteRead
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication
from shiboken6 import delete

from products.hub.automation.cancellation import AutomationCancellation
from products.hub.automation.models import TaskDefinition, TriggerEvent
from products.hub.automation.tasks import TaskRegistry
from products.hub.automation.variable_outputs import task_output_definitions
from products.hub.automation.variable_registry import VariableRegistry
from products.hub.config.twitch import TWITCH_SCOPES
from products.hub.twitch.auth import TwitchToken
from products.hub.twitch.engagement import ENGAGEMENT_TASKS, EngagementError, engagement_outputs
from products.hub.twitch.live import TwitchHelixClient
from products.hub.twitch.service import TwitchService
from products.hub.twitch.tasks import TWITCH_TASK_LABELS, register_twitch_tasks
from products.hub.ui.automation_page import TaskEditorDialog


def record(family, status="ACTIVE", **extra):
    poll = family == "poll"
    return {
        "id": "event-1",
        "broadcaster_id": "123",
        "title": "Game night",
        "status": status,
        "started_at" if poll else "created_at": "2026-11-29T12:00:00Z",
        "duration" if poll else "prediction_window": 60,
        "choices" if poll else "outcomes": [
            {"id": "yes", "title": "Yes", "votes" if poll else "users": 3},
            {"id": "no", "title": "No", "votes" if poll else "users": 1},
        ],
        **extra,
    }


def payload(*records, cursor=None):
    return {"data": list(records), "pagination": {"cursor": cursor} if cursor else {}}


@pytest.fixture
def broadcaster():
    token = TwitchToken("fake-access", "fake-refresh", 1, list(TWITCH_SCOPES), "123")
    helix = Mock(spec=TwitchHelixClient)
    return TwitchService(auth=SimpleNamespace(token=token), helix=helix)


def create_values(family):
    return (
        {"title": "Game night", "choices": ["Yes", "No"], "duration": 15}
        if family == "poll" else
        {"title": "Game night", "outcomes": ["Yes", "No"], "prediction_window": 1}
    )


@pytest.mark.parametrize("family", ["poll", "prediction"])
def test_create_uses_authoritative_response_and_broadcaster(broadcaster, family):
    broadcaster.helix.engagement_request.return_value = payload(record(family))
    values = create_values(family)
    if family == "poll":
        values.update(channel_points_voting_enabled=True, channel_points_per_vote=25)
    data = broadcaster.engagement.execute(family, "create", values)
    args, kwargs = broadcaster.helix.engagement_request.call_args
    assert args == (family, "POST", "123", broadcaster.auth.token)
    assert kwargs["fields"]["choices" if family == "poll" else "outcomes"] == [
        {"title": "Yes"}, {"title": "No"}
    ]
    assert data["id"] == "event-1"
    if family == "poll":
        assert kwargs["fields"]["channel_points_per_vote"] == 25


@pytest.mark.parametrize(
    "family,field,value",
    [
        ("poll", "title", "x" * 61), ("prediction", "title", "x" * 46),
        ("poll", "choices", ["a"]), ("poll", "choices", ["a"] * 6),
        ("prediction", "outcomes", ["b"] * 11), ("prediction", "outcomes", ["too\nlong", "x"]),
        ("poll", "choices", ["a", "x" * 26]), ("poll", "duration", 14),
        ("poll", "duration", 1801), ("poll", "duration", "3.5"),
        ("prediction", "prediction_window", 0), ("prediction", "prediction_window", 1801),
        ("poll", "channel_points_per_vote", 0), ("poll", "channel_points_per_vote", 1_000_001),
    ],
)
def test_invalid_input_never_reaches_helix(broadcaster, family, field, value):
    values = create_values(family)
    values["channel_points_voting_enabled"] = field == "channel_points_per_vote"
    values[field] = value
    with pytest.raises(EngagementError):
        broadcaster.engagement.execute(family, "create", values)
    broadcaster.helix.engagement_request.assert_not_called()


def test_disabled_poll_points_are_not_sent(broadcaster):
    broadcaster.helix.engagement_request.return_value = payload(record("poll"))
    broadcaster.engagement.execute("poll", "create", {
        **create_values("poll"), "channel_points_per_vote": "unused"
    })
    fields = broadcaster.helix.engagement_request.call_args.kwargs["fields"]
    assert fields["channel_points_voting_enabled"] is False
    assert "channel_points_per_vote" not in fields


@pytest.mark.parametrize(
    "family,action,initial,expected,extra",
    [
        ("poll", "end", "ACTIVE", "TERMINATED", {}),
        ("poll", "end", "COMPLETED", "ARCHIVED", {"end_status": "ARCHIVED"}),
        ("prediction", "lock", "ACTIVE", "LOCKED", {}),
        ("prediction", "resolve", "ACTIVE", "RESOLVED", {"winner": "YeS"}),
        ("prediction", "resolve", "LOCKED", "RESOLVED", {"winner": "yes"}),
        ("prediction", "cancel", "LOCKED", "CANCELED", {}),
    ],
)
def test_transitions_target_the_verified_record(broadcaster, family, action, initial, expected, extra):
    acknowledged = {"winning_outcome_id": "yes"} if expected == "RESOLVED" else {}
    api = broadcaster.helix.engagement_request
    api.side_effect = [payload(record(family, initial)), payload(record(family, expected, **acknowledged))]
    result = broadcaster.engagement.execute(family, action, {"mode": "id", "identifier": "event-1", **extra})
    assert api.call_args_list[0].kwargs["query"] == {"id": "event-1"}
    assert api.call_args.args[:3] == (family, "PATCH", "123")
    assert api.call_args.kwargs["fields"] == {"id": "event-1", "status": expected, **acknowledged}
    assert result["status"] == expected


@pytest.mark.parametrize("family,terminal", [("poll", "COMPLETED"), ("prediction", "CANCELED")])
def test_current_never_falls_back_to_latest(broadcaster, family, terminal):
    api = broadcaster.helix.engagement_request
    api.return_value = payload(record(family, terminal))
    with pytest.raises(EngagementError) as caught:
        broadcaster.engagement.execute(family, "get", {"mode": "current"})
    assert caught.value.status == "not_found"
    data = broadcaster.engagement.execute(family, "get", {"mode": "latest"})
    assert api.call_args.kwargs["query"] == {"first": 1}
    assert data["status"] == terminal


def test_current_can_read_a_second_page_without_using_historical_result(broadcaster):
    api = broadcaster.helix.engagement_request
    api.side_effect = [payload(record("prediction", "CANCELED"), cursor="more"), payload(record("prediction", "LOCKED", id="current"))]
    data = broadcaster.engagement.execute("prediction", "get", {"mode": "current"})
    assert api.call_args.kwargs["query"] == {"first": 25, "after": "more"}
    assert data["id"] == "current"


@pytest.mark.parametrize("family,action", [("poll", "end"), ("prediction", "lock")])
def test_wrong_explicit_target_does_not_write_broadcaster_item(broadcaster, family, action):
    api = broadcaster.helix.engagement_request
    api.return_value = payload(record(family))
    with pytest.raises(EngagementError) as caught:
        broadcaster.engagement.execute(family, action, {"mode": "id", "identifier": "different"})
    assert caught.value.status == "not_found"
    api.assert_called_once()


@pytest.mark.parametrize("winner", ["Yes", "missing", ""])
def test_ambiguous_or_unknown_winner_does_not_write(broadcaster, winner):
    api = broadcaster.helix.engagement_request
    api.return_value = payload(record("prediction", outcomes=[{"id": "first", "title": "Yes"}, {"id": "second", "title": "YES"}]))
    with pytest.raises(EngagementError, match="unambiguous"):
        broadcaster.engagement.execute("prediction", "resolve", {"winner": winner})
    api.assert_called_once()


@pytest.mark.parametrize(
    "family,action,status,options",
    [("poll", "end", "COMPLETED", {}), ("prediction", "lock", "LOCKED", {}), ("prediction", "cancel", "CANCELED", {})],
)
def test_ineligible_transition_is_rejected_before_write(broadcaster, family, action, status, options):
    api = broadcaster.helix.engagement_request
    api.return_value = payload(record(family, status))
    with pytest.raises(EngagementError, match="Cannot apply"):
        broadcaster.engagement.execute(family, action, {"mode": "id", "identifier": "event-1", **options})
    api.assert_called_once()


def test_token_change_or_cancellation_during_lookup_cannot_issue_patch(broadcaster):
    api = broadcaster.helix.engagement_request
    token = broadcaster.auth.token
    cancellation = AutomationCancellation()

    def switch_account(*args, **kwargs):
        broadcaster.auth.token = replace(token, user_id="456")
        return payload(record("prediction"))

    api.side_effect = switch_account
    with pytest.raises(EngagementError, match="session changed"):
        broadcaster.engagement.execute("prediction", "lock", {})
    api.assert_called_once()
    broadcaster.auth.token = token
    api.reset_mock()

    def cancel(*args, **kwargs):
        cancellation.cancel()
        return payload(record("prediction"))

    api.side_effect = cancel
    with pytest.raises(EngagementError, match="Cancelled"):
        broadcaster.engagement.execute("prediction", "lock", {}, cancellation=cancellation)
    api.assert_called_once()


@pytest.mark.parametrize(
    "problem,state",
    [
        (TimeoutError(), "unknown"), (URLError("disconnect"), "unknown"),
        (IncompleteRead(b'{"data":'), "unknown"),
        (HTTPError("https://api.twitch.tv", 503, "", {}, None), "unknown"),
        (HTTPError("https://api.twitch.tv", 429, "", {}, None), "rejected"),
        (HTTPError("https://api.twitch.tv", 401, "", {}, None), "rejected"),
        (ValueError("malformed JSON"), "invalid_response"),
    ],
)
def test_single_write_and_actionable_error(broadcaster, problem, state):
    api = broadcaster.helix.engagement_request
    api.side_effect = problem
    with pytest.raises(EngagementError) as caught:
        broadcaster.engagement.execute("poll", "create", create_values("poll"))
    assert caught.value.status == state
    if state != "rejected":
        assert "Check Twitch before retrying" in str(caught.value)
    api.assert_called_once()


@pytest.mark.parametrize("invalid", [
    payload(), payload(record("poll", broadcaster_id="other")),
    payload(record("poll", "COMPLETED")), payload(record("poll", choices=[])),
])
def test_acknowledged_unusable_result_does_not_publish_success(broadcaster, invalid):
    api = broadcaster.helix.engagement_request
    api.return_value = invalid
    with pytest.raises(EngagementError, match="acknowledged") as caught:
        broadcaster.engagement.execute("poll", "create", create_values("poll"))
    assert caught.value.status == "invalid_response"
    api.assert_called_once()


@pytest.mark.parametrize("family", ["poll", "prediction"])
def test_read_scope_does_not_unlock_writes_and_manage_scope_allows_reads(broadcaster, family):
    api = broadcaster.helix.engagement_request
    api.return_value = payload(record(family))
    broadcaster.auth.token.scopes = [f"channel:read:{family}s"]
    assert broadcaster.engagement.execute(family, "get", {})["id"] == "event-1"
    with pytest.raises(EngagementError, match="Reauthorize"):
        broadcaster.engagement.execute(family, "create", create_values(family))
    broadcaster.auth.token.scopes = [f"channel:manage:{family}s"]
    assert broadcaster.engagement.execute(family, "get", {})["id"] == "event-1"
    assert [call.args[1] for call in api.call_args_list] == ["GET", "GET"]


def test_bot_is_never_substituted_and_connected_conflict_is_blocked(broadcaster):
    broadcaster.bot_auth = broadcaster.auth
    broadcaster.auth = None
    with pytest.raises(EngagementError, match="broadcaster"):
        broadcaster.engagement.execute("poll", "get", {})
    broadcaster.auth = broadcaster.bot_auth
    broadcaster.broadcaster_user_id = "different"
    with pytest.raises(EngagementError, match="broadcaster"):
        broadcaster.engagement.execute("poll", "get", {})
    broadcaster.helix.engagement_request.assert_not_called()


@pytest.mark.parametrize(
    "family,status,tally,winner,tied",
    [("poll", "ACTIVE", 3, "", ""), ("poll", "COMPLETED", 3, "yes", "false"),
     ("poll", "COMPLETED", 1, "", "true"), ("poll", "COMPLETED", None, "", ""),
     ("prediction", "CANCELED", 0, "", None), ("prediction", "RESOLVED", 0, "yes", None)],
)
def test_winners_and_optional_fields(family, status, tally, winner, tied):
    data = record(family, status, winning_outcome_id="yes")
    if family == "poll":
        data["choices"][0]["votes"] = tally
    result = engagement_outputs(family, data)
    assert result["winner_id"] == winner
    assert result["ended_at"] == ""
    if family == "poll":
        assert result["tied"] == tied
        assert result["choice_ids"] == "yes\nno"
        assert result["scheduled_end_at"] == "2026-11-29T12:01:00+00:00"


def test_transport_uses_correct_endpoint_body_and_no_automatic_retry(broadcaster):
    token = broadcaster.auth.token
    helix = TwitchHelixClient()
    with patch("products.hub.twitch.live.urlopen", side_effect=URLError("offline")) as open_url:
        with pytest.raises(URLError):
            helix.engagement_request("prediction", "PATCH", "123", token, fields={"id": "id-1", "status": "LOCKED"})
        open_url.assert_called_once()
        request = open_url.call_args.args[0]
        assert request.full_url == "https://api.twitch.tv/helix/predictions"
        assert request.get_method() == "PATCH"
        assert json.loads(request.data) == {"broadcaster_id": "123", "id": "id-1", "status": "LOCKED"}
        assert request.get_header("Authorization") == "Bearer fake-access"
    with patch.object(helix, "_read_json", return_value=payload()) as read:
        helix.engagement_request("poll", "GET", "123", token, query={"id": "p-1"})
        request = read.call_args.args[0]
        assert urlsplit(request.full_url).path == "/helix/polls"
        assert parse_qs(urlsplit(request.full_url).query) == {"broadcaster_id": ["123"], "id": ["p-1"]}


def test_task_registration_outputs_and_worker_thread_without_synthetic_event(broadcaster):
    app = QApplication.instance() or QApplication([])
    api = broadcaster.helix.engagement_request

    def respond(*args, **kwargs):
        assert QThread.currentThread() != app.thread()
        return payload(record("poll"))

    api.side_effect = respond
    registry = TaskRegistry()
    register_twitch_tasks(registry, broadcaster)
    assert len(TWITCH_TASK_LABELS) == 24
    assert set(ENGAGEMENT_TASKS).issubset(registry.registered_types())
    task = TaskDefinition("id", "twitch.create_poll", "Create Poll", {"title": "{custom.title}", "choices": "{custom.choice}\nNo"})
    context = {"custom.title": "Game night", "custom.choice": "Yes"}
    trigger = TriggerEvent("trigger", "core", "custom_event", context)
    with patch("products.hub.twitch.service.Events.emit") as emit:
        result = registry.execute(task, trigger)
    assert result.succeeded, result.detail
    emit.assert_not_called()
    assert context["automation.poll_id"] == "event-1"
    assert context["automation.poll_lookup_status"] == "found"
    assert context["automation.poll_choice_titles"] == "Yes\nNo"
    assert "automation.poll_id" in {item.name for item in task_output_definitions(task)}
    other_context = {}
    api.side_effect = None
    api.return_value = payload()
    lookup = TaskDefinition("id2", "twitch.get_poll_information", "Get poll")
    assert not registry.execute(lookup, TriggerEvent("later", "core", "custom_event", other_context)).succeeded
    assert other_context == {"automation.poll_lookup_status": "not_found"}
    assert context["automation.poll_id"] == "event-1"
    assert not registry.execute(lookup, trigger).succeeded
    assert "automation.poll_id" not in context


@pytest.mark.parametrize("task_type", ENGAGEMENT_TASKS)
def test_editor_round_trip_keeps_task_id_order_and_variable_inputs(task_type):
    app = QApplication.instance() or QApplication([])
    _, family, action = ENGAGEMENT_TASKS[task_type]
    config = (
        {"title": "{custom.title}", "choices" if family == "poll" else "outcomes": "Second\nFirst"}
        if action == "create" else
        {"mode": "id", "identifier": "{automation." + family + "_id}"}
    )
    if action == "resolve":
        config["winner"] = "{custom.winner}"
    task = TaskDefinition("id", task_type, "Configured", config)
    dialog = TaskEditorDialog(task_type, task=task, variable_registry=VariableRegistry())
    try:
        saved = dialog.values()
        duplicate = TaskDefinition.from_dict({**saved, "task_id": "copy"})
        assert duplicate.task_type == task_type
        assert duplicate.config == saved["config"]
        assert all(duplicate.config[key] == value for key, value in config.items())
        variable_field = "title" if action == "create" else "identifier"
        assert variable_field in dialog.variable_picker_buttons
    finally:
        delete(dialog)


def test_resolve_task_can_use_the_previous_output_then_replaces_it(broadcaster):
    api = broadcaster.helix.engagement_request
    api.side_effect = [payload(record("prediction", "LOCKED")), payload(record("prediction", "RESOLVED", winning_outcome_id="yes"))]
    registry = TaskRegistry()
    register_twitch_tasks(registry, broadcaster)
    task = TaskDefinition("id", "twitch.resolve_prediction", "Resolve", {
        "mode": "id", "identifier": "{automation.prediction_id}", "winner": "{custom.winner}",
    })
    context = {"automation.prediction_id": "event-1", "automation.prediction_winner_id": "old", "custom.winner": "YES"}
    trigger = TriggerEvent("trigger", "core", "custom_event", context)
    assert registry.execute(task, trigger).succeeded
    assert api.call_args.kwargs["fields"]["winning_outcome_id"] == "yes"
    assert context["automation.prediction_winner_id"] == "yes"
