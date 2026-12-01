"""Broadcaster-only Helix operations shared by Twitch engagement callers."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from http.client import IncompleteRead
from threading import Lock
from urllib.error import HTTPError

POLL_STATES = frozenset({"ACTIVE", "COMPLETED", "TERMINATED", "ARCHIVED", "MODERATED", "INVALID"})
PREDICTION_STATES = frozenset({"ACTIVE", "LOCKED", "RESOLVED", "CANCELED"})
COMMON_OUTPUTS = ("lookup_status", "id", "title", "status", "started_at", "ended_at", "summary", "winner_id", "winner_title")
POLL_OUTPUTS = (*COMMON_OUTPUTS, "choice_titles", "choice_ids", "vote_totals", "channel_points_vote_totals", "scheduled_end_at", "tied")
PREDICTION_OUTPUTS = (*COMMON_OUTPUTS, "outcome_titles", "outcome_ids", "user_totals", "channel_points_totals", "locked_at", "scheduled_lock_at")

ENGAGEMENT_TASKS = {
    "twitch.create_poll": ("Create Poll", "poll", "create"),
    "twitch.end_poll": ("End Poll", "poll", "end"),
    "twitch.get_poll_information": ("Get Poll Information", "poll", "get"),
    "twitch.create_prediction": ("Create Prediction", "prediction", "create"),
    "twitch.lock_prediction": ("Lock Prediction", "prediction", "lock"),
    "twitch.resolve_prediction": ("Resolve Prediction", "prediction", "resolve"),
    "twitch.cancel_prediction": ("Cancel Prediction", "prediction", "cancel"),
    "twitch.get_prediction_information": ("Get Prediction Information", "prediction", "get"),
}
ENGAGEMENT_LABELS = {key: f"Twitch — {label}" for key, (label, _, _) in ENGAGEMENT_TASKS.items()}
ENGAGEMENT_INPUTS = {
    "twitch.create_poll": ("title", "choices", "duration", "channel_points_per_vote"),
    "twitch.create_prediction": ("title", "outcomes", "prediction_window"),
    **{
        key: ("identifier", "winner") if action == "resolve" else ("identifier",)
        for key, (_, _, action) in ENGAGEMENT_TASKS.items() if action != "create"
    },
}
ENGAGEMENT_OUTPUTS = {
    key: tuple(f"{family}_{field}" for field in (POLL_OUTPUTS if family == "poll" else PREDICTION_OUTPUTS))
    for key, (_, family, _) in ENGAGEMENT_TASKS.items()
}


class EngagementError(ValueError):
    def __init__(self, message: str, status: str = "error") -> None:
        super().__init__(message)
        self.status = status


def _number(value, minimum, maximum, label):
    raw = str(value).strip()
    if not re.fullmatch(r"[0-9]{1,7}", raw) or not minimum <= int(raw) <= maximum:
        raise EngagementError(f"{label} must be a whole number from {minimum} to {maximum}.")
    return int(raw)


def _title(value, maximum, label):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum or len(value.strip().splitlines()) != 1:
        raise EngagementError(f"{label} must be one line of 1 to {maximum} characters.")
    return value.strip()


def _options(values, maximum, label):
    if not 2 <= len(values) <= maximum:
        raise EngagementError(f"Enter 2 to {maximum} {label.lower()}s, one per line.")
    return [{"title": _title(value, 25, label)} for value in values]


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _count(value):
    return str(value) if type(value) is int and 0 <= value < 10**30 else ""


def _timestamp(value):
    raw = _text(value)
    try:
        timestamp = datetime.fromisoformat(raw)
        return raw if timestamp.tzinfo is not None else ""
    except ValueError:
        return ""


def _deadline(start, seconds):
    if not start or type(seconds) is not int or not 1 <= seconds <= 1800:
        return ""
    try:
        return (datetime.fromisoformat(start) + timedelta(seconds=seconds)).isoformat()
    except (OverflowError, ValueError):
        return ""


def engagement_outputs(family, record):
    """Flatten ordered collections for the existing string-oriented Variable Picker."""
    poll = family == "poll"
    items = record["choices" if poll else "outcomes"]
    started = _timestamp(record.get("started_at" if poll else "created_at"))
    prefix = "choice" if poll else "outcome"
    totals = [_count(item.get("votes" if poll else "users")) for item in items]
    points = [_count(item.get("channel_points_votes" if poll else "channel_points")) for item in items]
    result = {
        "lookup_status": "found",
        "id": record["id"],
        "title": record["title"],
        "status": record["status"],
        "started_at": started,
        "ended_at": _timestamp(record.get("ended_at")),
        f"{prefix}_titles": "\n".join(item["title"] for item in items),
        f"{prefix}_ids": "\n".join(item["id"] for item in items),
        "vote_totals" if poll else "user_totals": "\n".join(totals) if any(totals) else "",
        "channel_points_vote_totals" if poll else "channel_points_totals": "\n".join(points) if any(points) else "",
        "summary": "\n".join(
            f"{item['title']}: {total or 'unavailable'} {'votes' if poll else 'users'}"
            for item, total in zip(items, totals)
        ),
        "winner_id": "",
        "winner_title": "",
    }
    winner = None
    if poll:
        result["scheduled_end_at"] = _deadline(started, record.get("duration"))
        result["tied"] = ""
        if record["status"] in {"COMPLETED", "TERMINATED", "ARCHIVED"} and all(totals):
            highest = max(map(int, totals))
            if highest:
                leaders = [item for item, total in zip(items, totals) if int(total) == highest]
                result["tied"] = "true" if len(leaders) > 1 else "false"
                if len(leaders) == 1:
                    winner = leaders[0]
    else:
        result["locked_at"] = _timestamp(record.get("locked_at"))
        result["scheduled_lock_at"] = _deadline(started, record.get("prediction_window"))
        if record["status"] == "RESOLVED":
            winner = next((item for item in items if item["id"] == record.get("winning_outcome_id")), None)
    if winner:
        result.update(winner_id=winner["id"], winner_title=winner["title"])
    return result


class TwitchEngagementService:
    def __init__(self, helix_provider, broadcaster_token) -> None:
        self._helix_provider = helix_provider
        self._broadcaster_token = broadcaster_token
        self._write_lock = Lock()
        self._pending_writes = set()

    @staticmethod
    def _response_error(family, writing):
        if writing:
            return EngagementError(
                f"Twitch acknowledged the {family} request but returned unusable data. Check Twitch before retrying.",
                "invalid_response",
            )
        return EngagementError(f"Twitch returned unusable {family} data.", "invalid_response")

    def _request(self, family, method, token, *, query=None, fields=None):
        writing = method != "GET"
        if self._broadcaster_token() is not token:
            raise EngagementError("The Twitch broadcaster session changed. Run this task again with the intended account.")
        try:
            payload = self._helix_provider().engagement_request(
                family, method, token.user_id, token, query=query, fields=fields
            )
        except HTTPError as error:
            code = error.code
            if 400 <= code < 500 and code != 408:
                advice = {
                    401: "Check the broadcaster sign-in and permissions.",
                    403: "Check the broadcaster's Twitch eligibility and permissions.",
                    429: "Twitch rate limited the request; wait before trying again.",
                }.get(code, "Check the current state in Twitch.")
                raise EngagementError(f"Twitch rejected the {family} request (HTTP {code}). {advice}", "rejected") from None
            raise self._transport_error(family, writing) from None
        except (OSError, IncompleteRead):
            raise self._transport_error(family, writing) from None
        except ValueError:
            raise self._response_error(family, writing) from None
        if self._broadcaster_token() is not token:
            if writing:
                raise EngagementError(
                    f"The Twitch broadcaster session changed after the {family} write. Check the original channel before retrying.",
                    "unknown",
                )
            raise EngagementError("The Twitch broadcaster session changed during the lookup.")
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise self._response_error(family, writing)
        return payload

    @staticmethod
    def _transport_error(family, writing):
        if writing:
            return EngagementError(
                f"The Twitch {family} write outcome is unknown. Check Twitch before retrying.",
                "unknown",
            )
        return EngagementError(f"Could not retrieve {family} information from Twitch.")

    def _record(self, family, raw, token, *, writing=False):
        poll = family == "poll"
        key = "choices" if poll else "outcomes"
        if (
            not isinstance(raw, dict)
            or not _text(raw.get("id"))
            or not _text(raw.get("title"))
            or raw.get("broadcaster_id") != token.user_id
            or not isinstance(raw.get("status"), str)
            or raw["status"] not in (POLL_STATES if poll else PREDICTION_STATES)
            or not isinstance(raw.get(key), list)
            or not 2 <= len(raw[key]) <= (5 if poll else 10)
        ):
            raise self._response_error(family, writing)
        items = raw[key]
        if any(not isinstance(item, dict) or not _text(item.get("id")) or not _text(item.get("title")) for item in items):
            raise self._response_error(family, writing)
        if len({item["id"] for item in items}) != len(items):
            raise self._response_error(family, writing)
        if not poll and raw["status"] == "RESOLVED" and all(
            raw.get("winning_outcome_id") != item["id"] for item in items
        ):
            raise self._response_error(family, writing)
        return raw

    def _lookup(self, family, token, mode, identifier):
        if mode not in {"id", "current", "latest"}:
            raise EngagementError("Choose a valid Twitch lookup mode.")
        if mode == "id" and not identifier:
            raise EngagementError(f"Enter a specific {family} ID.")
        query = {"id": identifier} if mode == "id" else {"first": 1 if mode == "latest" else 20 if family == "poll" else 25}
        active = {"ACTIVE"} if family == "poll" else {"ACTIVE", "LOCKED"}
        cursors = set()
        for _ in range(5):
            payload = self._request(family, "GET", token, query=query)
            for raw in payload["data"]:
                record = self._record(family, raw, token)
                if mode == "latest" or (mode == "id" and record["id"] == identifier) or (mode == "current" and record["status"] in active):
                    return record
            page = payload.get("pagination", {})
            if not isinstance(page, dict) or not isinstance(page.get("cursor", ""), str):
                raise self._response_error(family, False)
            cursor = page.get("cursor", "") if mode == "current" else ""
            if not cursor:
                raise EngagementError(f"No matching Twitch {family} was found.", "not_found")
            if cursor in cursors:
                break
            cursors.add(cursor)
            query["after"] = cursor
        raise EngagementError(f"Twitch {family} lookup was incomplete. Select a specific ID.")

    def _write(self, family, token, method, fields, expected, cancellation):
        if cancellation is not None and cancellation.cancelled:
            raise EngagementError(cancellation.reason, "cancelled")
        records = self._request(family, method, token, fields=fields)["data"]
        if len(records) != 1:
            raise self._response_error(family, True)
        record = self._record(family, records[0], token, writing=True)
        if (
            record["status"] != expected
            or ("id" in fields and fields["id"] != record["id"])
            or ("winning_outcome_id" in fields and fields["winning_outcome_id"] != record.get("winning_outcome_id"))
        ):
            raise self._response_error(family, True)
        return record

    def execute(self, family, action, values, *, cancellation=None, expected_token=None):
        if cancellation is not None and cancellation.cancelled:
            raise EngagementError(cancellation.reason, "cancelled")
        token = self._broadcaster_token()
        if expected_token is not None and expected_token is not token:
            raise EngagementError("The Twitch broadcaster session changed. No request was sent.", "unavailable")
        if token is None or not token.user_id or not token.access_token:
            raise EngagementError("Sign in with the Twitch broadcaster account.", "unavailable")
        manage = f"channel:manage:{family}s"
        read = f"channel:read:{family}s"
        scopes = set(token.scopes)
        if manage not in scopes and not (action == "get" and read in scopes):
            permission = f"{read} or {manage}" if action == "get" else manage
            raise EngagementError(f"Reauthorize the Twitch broadcaster account for {permission}.", "missing_scope")
        if action == "get":
            return self._lookup(family, token, values.get("mode", "current"), values.get("identifier", ""))
        key = (token.user_id, family)
        with self._write_lock:
            if key in self._pending_writes:
                raise EngagementError(f"A Twitch {family} write is already in progress.", "busy")
            self._pending_writes.add(key)
        try:
            return self._manage(family, action, values, token, cancellation)
        finally:
            with self._write_lock:
                self._pending_writes.remove(key)

    def _manage(self, family, action, values, token, cancellation):
        if action == "create":
            if family == "poll":
                enabled = values.get("channel_points_voting_enabled") is True
                fields = {
                    "title": _title(values.get("title"), 60, "Poll title"),
                    "choices": _options(values.get("choices", ()), 5, "Choice"),
                    "duration": _number(values.get("duration", 60), 15, 1800, "Duration"),
                    "channel_points_voting_enabled": enabled,
                }
                if enabled:
                    fields["channel_points_per_vote"] = _number(values.get("channel_points_per_vote"), 1, 1_000_000, "Points per vote")
            else:
                fields = {
                    "title": _title(values.get("title"), 45, "Prediction title"),
                    "outcomes": _options(values.get("outcomes", ()), 10, "Outcome"),
                    "prediction_window": _number(values.get("prediction_window", 60), 1, 1800, "Prediction window"),
                }
            return self._write(family, token, "POST", fields, "ACTIVE", cancellation)
        mode = values.get("mode", "current")
        if mode not in {"current", "id"}:
            raise EngagementError("A write requires the current item or a specific ID.")
        record = self._lookup(family, token, mode, values.get("identifier", ""))
        if family == "poll":
            status = values.get("end_status", "TERMINATED")
            allowed = {"TERMINATED": {"ACTIVE"}, "ARCHIVED": {"ACTIVE", "COMPLETED", "TERMINATED"}}
        else:
            status = {"lock": "LOCKED", "resolve": "RESOLVED", "cancel": "CANCELED"}[action]
            allowed = {"LOCKED": {"ACTIVE"}, "RESOLVED": {"ACTIVE", "LOCKED"}, "CANCELED": {"ACTIVE", "LOCKED"}}
        if record["status"] not in allowed.get(status, set()):
            raise EngagementError(f"Cannot apply {status} to a Twitch {family} in state {record['status']}.")
        fields = {"id": record["id"], "status": status}
        if action == "resolve":
            target = values.get("winner", "")
            outcomes = record["outcomes"]
            matches = [item for item in outcomes if item["id"] == target]
            if not matches:
                matches = [item for item in outcomes if item["title"].casefold() == target.casefold()]
            if len(matches) != 1:
                raise EngagementError("Select one winning outcome using its ID or an unambiguous title.")
            fields["winning_outcome_id"] = matches[0]["id"]
        return self._write(family, token, "PATCH", fields, status, cancellation)
