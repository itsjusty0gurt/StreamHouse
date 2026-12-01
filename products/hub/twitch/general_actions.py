"""General Twitch operations shared by Automation and existing Hub controls."""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit

from products.hub.twitch.general_catalog import CHAT_SETTINGS, CLASSIFICATIONS, COLORS, GENERAL_TASKS, LANGUAGES


class TwitchActionError(ValueError):
    def __init__(self, message, status="error"):
        super().__init__(message)
        self.status = status


def twitch_request(operation, *, write):
    """Describe only known outcomes, without disclosing credentials or raw bodies."""
    try:
        return operation()
    except HTTPError as error:
        code = error.code
        hints = {
            400: "Check the selected options and Twitch's channel or role restrictions.",
            401: "Reconnect the Main / Broadcaster Account and check its permissions.",
            403: "Check the channel's permissions, eligibility, and any role or ownership restrictions.",
            404: "The selected resource was not available.",
            409: "The requested change conflicts with the current Twitch state; it may already be in effect.",
            422: "Twitch cannot apply that change in the current channel or role state.",
            429: "Twitch rate limited the request. Wait before trying again.",
        }
        if 400 <= code < 500 and code != 408:
            raise TwitchActionError(f"Twitch rejected the request (HTTP {code}). {hints.get(code, '')}".strip(), f"http_{code}") from None
    except (OSError, HTTPException):
        pass
    except (ValueError, OverflowError):
        if write:
            raise TwitchActionError("Twitch acknowledged the request but returned unusable data. Check Twitch before trying again.", "unverified") from None
        raise TwitchActionError("Twitch returned unusable data.", "invalid_response") from None
    if write:
        raise TwitchActionError("The Twitch write outcome is unknown. Check Twitch before trying again.", "unknown") from None
    raise TwitchActionError("Could not read the current Twitch state.") from None


def _state(value):
    if value not in ("on", "off"):
        raise TwitchActionError("Choose Enable or Disable.")
    return value == "on"


def stream_tags(text):
    tags = [unicodedata.normalize("NFC", tag.strip()) for tag in text.splitlines() if tag.strip()]
    if len(tags) > 10 or any(
        len(tag) > 25 or not all(char.isalnum() or unicodedata.category(char).startswith("M") for char in tag)
        for tag in tags
    ) or len(set(tag.casefold() for tag in tags)) != len(tags):
        raise TwitchActionError("Enter up to 10 distinct tags of 1–25 characters using letters, numbers and accents, one per line.")
    return tags


def stream_language(value):
    language = value.casefold()
    if language not in LANGUAGES:
        raise TwitchActionError("Enter a supported Twitch language code or 'other'.")
    return language


def stream_classification(label, enabled):
    if label == "MatureGame":
        raise TwitchActionError("Twitch assigns Mature-Rated Games automatically from the stream category.")
    if label not in dict(CLASSIFICATIONS).values():
        raise TwitchActionError("Choose a supported content classification.")
    return {"id": label, "is_enabled": enabled}


def _whole(value, low, high, label):
    text = str(value)
    if not re.fullmatch(r"[0-9]{1,6}", text) or not low <= int(text) <= high:
        raise TwitchActionError(f"{label} must be a whole number from {low} to {high}.")
    return int(text)


def _record(payload):
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        raise ValueError("Twitch did not return the expected record.")
    return data[0]


def _clip_url(value, identifier, *, edit=False):
    if not isinstance(value, str):
        return ""
    try:
        parts = urlsplit(value)
    except ValueError:
        return ""
    if parts.scheme != "https" or parts.fragment or parts.query:
        return ""
    if not edit and parts.netloc.casefold() == "www.twitch.tv":
        return value if re.fullmatch(rf"/[A-Za-z0-9_]+/clip/{re.escape(identifier)}/?", parts.path) else ""
    if parts.netloc.casefold() != "clips.twitch.tv":
        return ""
    paths = (f"/{identifier}/edit", f"/{identifier}/edit/") if edit else (f"/{identifier}", f"/{identifier}/")
    return value if parts.path in paths else ""


class TwitchGeneralActions:
    def __init__(self, service):
        self.service = service

    def _session(self, scope):
        token = self.service.require_scope(scope, broadcaster_only=True)
        if not token.access_token:
            raise PermissionError("Connect the Main / Broadcaster Account before using this action.")
        return token.user_id, token

    def _check_session(self, broadcaster, token, *, after_write=False, allow_disconnected=False):
        service = self.service
        if allow_disconnected:
            matches = token.user_id == broadcaster and service.engagement_token() is token
        else:
            matches = service.broadcaster_user_id == broadcaster and service.auth is not None and service.auth.token is token
        if not matches:
            if after_write:
                raise TwitchActionError("The Twitch session changed after the request. Check the original channel before trying again.", "unverified")
            raise TwitchActionError("The Twitch broadcaster session changed; no further request was sent.")

    def _write(self, broadcaster, token, operation, cancellation=None, *, allow_disconnected=False):
        if cancellation is not None and cancellation.cancelled:
            raise TwitchActionError("The routine was cancelled before sending the Twitch action.")
        self._check_session(broadcaster, token, allow_disconnected=allow_disconnected)
        result = twitch_request(operation, write=True)
        self._check_session(broadcaster, token, after_write=True, allow_disconnected=allow_disconnected)
        return result

    def write_stream_information(self, broadcaster, token, fields, cancellation=None, *, allow_disconnected=False):
        return self._write(
            broadcaster, token, lambda: self.service.helix.update_channel_information(broadcaster, fields, token),
            cancellation, allow_disconnected=allow_disconnected,
        )

    def resolve_target(self, reference, token):
        clean = reference.strip().removeprefix("@")
        if not re.fullmatch(r"[A-Za-z0-9_]{1,25}", clean):
            raise TwitchActionError("Enter a valid Twitch login or user ID.")
        numeric = clean.isdigit()
        user = twitch_request(
            lambda: self.service.helix.get_user_by_id(clean, token) if numeric
            else self.service.helix.get_user(clean, token), write=False,
        )
        if (
            not isinstance(user, dict) or not str(user.get("id", "")).isascii()
            or not str(user.get("id", "")).isdigit()
            or (numeric and user["id"] != clean)
            or (not numeric and str(user.get("login", "")).casefold() != clean.casefold())
        ):
            raise TwitchActionError("Twitch did not return the exact selected user.", "not_found")
        return user

    def announcement(self, broadcaster, token, message, color="primary", cancellation=None):
        options = {} if color == "primary" else {"color": color}
        self._write(broadcaster, token, lambda: self.service.helix.send_chat_announcement(
            broadcaster, token.user_id, message, token, **options,
        ), cancellation)

    def chat_settings(self, broadcaster, token, settings, cancellation=None):
        self._write(broadcaster, token, lambda: self.service.helix.update_chat_settings(
            broadcaster, token.user_id, settings, token,
        ), cancellation)

    def clear_chat(self, broadcaster, token, cancellation=None):
        self._write(broadcaster, token, lambda: self.service.helix.delete_chat_message(
            broadcaster, token.user_id, "", token,
        ), cancellation)

    def role(self, broadcaster, token, target, role, add, cancellation=None):
        try:
            self._write(broadcaster, token, lambda: self.service.helix.update_channel_role(
                broadcaster, target, role, add, token,
            ), cancellation)
        except TwitchActionError as error:
            if error.status == "http_422":
                hint = (
                    f"The target may already be a {role}, have a conflicting role, or exceed Twitch's slot limits."
                    if add else f"The target does not have the {role} role to remove."
                )
                raise TwitchActionError(f"Twitch rejected the role change (HTTP 422). {hint}", error.status) from None
            raise

    def reward_state(self, broadcaster, token, reward_id, field, desired, cancellation=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", reward_id):
            raise TwitchActionError("Enter a stable Twitch reward ID.")
        manageable = twitch_request(lambda: self.service.helix.get_custom_rewards(
            broadcaster, token, only_manageable=True,
        ), write=False)
        if not any(item.get("id") == reward_id for item in manageable if isinstance(item, dict)):
            raise TwitchActionError("Reward is missing or was created by another Twitch application; Hub cannot edit it.")

        def update():
            result = self.service._update_reward_record(broadcaster, token, reward_id, {field: desired})
            if not isinstance(result, dict) or result.get("id") != reward_id or result.get(field) is not desired:
                raise ValueError("Twitch did not confirm the reward update.")
            return result

        return self._write(broadcaster, token, update, cancellation)

    def execute(self, task_type, config, *, cancellation=None):
        name, _group, scope, _help = GENERAL_TASKS[task_type]
        broadcaster, token = self._session(scope)
        helix = self.service.helix

        def write(operation):
            return self._write(broadcaster, token, operation, cancellation)

        if task_type == "twitch.send_announcement":
            message, color = config.get("message", ""), config.get("color", "primary")
            if not 1 <= len(message) <= 500 or color not in COLORS:
                raise TwitchActionError("Enter an announcement of 1–500 characters and a supported color.")
            self.announcement(broadcaster, token, message, color, cancellation)
            return "Twitch accepted the announcement.", {}
        if task_type == "twitch.update_chat_settings":
            settings = {}
            for key, _ in CHAT_SETTINGS:
                selection = config.get(key, "keep")
                if selection != "keep":
                    settings[key] = _state(selection)
            if not settings:
                raise TwitchActionError("Select at least one setting to change.")
            if settings.get("follower_mode"):
                settings["follower_mode_duration"] = _whole(config.get("follower_mode_duration", "0"), 0, 129600, "Follow time")
            if settings.get("slow_mode"):
                settings["slow_mode_wait_time"] = _whole(config.get("slow_mode_wait_time", "30"), 3, 120, "Slow mode wait")
            self.chat_settings(broadcaster, token, settings, cancellation)
        elif task_type == "twitch.clear_chat":
            self.clear_chat(broadcaster, token, cancellation)
        elif task_type in {"twitch.update_stream_tags", "twitch.update_stream_language", "twitch.update_content_classification"}:
            if task_type == "twitch.update_stream_tags":
                fields = {"tags": stream_tags(config.get("tags", ""))}
            elif task_type == "twitch.update_stream_language":
                fields = {"broadcaster_language": stream_language(config.get("language", ""))}
            else:
                label = config.get("label", "")
                fields = {"content_classification_labels": [stream_classification(label, _state(config.get("state", "on")))]}
            self.write_stream_information(broadcaster, token, fields, cancellation)
        elif task_type in {"twitch.manage_moderator", "twitch.manage_vip"}:
            action = config.get("action", "add")
            if action not in ("add", "remove"):
                raise TwitchActionError("Choose Add or Remove.")
            role = "moderator" if task_type.endswith("moderator") else "vip"
            target = self.resolve_target(config.get("target", ""), token)["id"]
            if target == broadcaster:
                raise TwitchActionError("The broadcaster's own role cannot be changed.")
            self.role(broadcaster, token, target, role, action == "add", cancellation)
        elif task_type == "twitch.set_shield_mode":
            desired = _state(config.get("state", "on"))

            def update_shield():
                if _record(helix.set_shield_mode(broadcaster, token.user_id, desired, token)).get("is_active") is not desired:
                    raise ValueError("Twitch did not confirm the requested Shield Mode state.")

            write(update_shield)
        elif task_type in {"twitch.set_reward_enabled", "twitch.set_reward_paused"}:
            field = "is_enabled" if task_type.endswith("enabled") else "is_paused"
            self.reward_state(broadcaster, token, config.get("reward_id", ""), field, _state(config.get("state", "on")), cancellation)
        elif task_type == "twitch.start_raid":
            target = self.resolve_target(config.get("target", ""), token)
            self.service.request_raid(target["id"], broadcaster, token, cancellation=cancellation, automation_target=target)
            return "Twitch accepted raid initiation; completion has not been confirmed.", {}
        elif task_type == "twitch.cancel_raid":
            self.service.request_raid_cancel(broadcaster, token, cancellation=cancellation, automation=True)
        elif task_type == "twitch.create_clip":
            return self._create_clip(broadcaster, token, config, write)
        elif task_type == "twitch.get_hype_train_status":
            return self._hype_train(broadcaster, token)
        return f"{name}: Twitch accepted the request.", {}

    def _create_clip(self, broadcaster, token, config, write):
        raw = config.get("duration", "")
        duration = None
        if raw:
            try:
                if not re.fullmatch(r"\d{1,2}(?:\.\d)?", raw) or not Decimal(5) <= Decimal(raw) <= Decimal(60):
                    raise InvalidOperation
                duration = float(raw)
            except InvalidOperation:
                raise TwitchActionError("Clip length must be 5–60 seconds, with at most one decimal.") from None
        reference = config.get("target", "")
        channel = self.resolve_target(reference, token)["id"] if reference else broadcaster
        helix = self.service.helix
        self._check_session(broadcaster, token)
        stream = twitch_request(lambda: helix.get_stream_information(channel, token), write=False)
        if stream is None:
            raise TwitchActionError("The selected Twitch channel is not live.")
        if not isinstance(stream, dict) or stream.get("user_id") != channel or stream.get("type") != "live":
            raise TwitchActionError("Twitch did not confirm that the selected channel is live.")

        def create():
            record = _record(helix.create_clip(channel, token, title=config.get("title", ""), duration=duration))
            clip_id = record.get("id")
            if not isinstance(clip_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", clip_id):
                raise ValueError("Twitch did not return a clip identifier.")
            return record

        record = write(create)
        clip_id = record["id"]
        public_url = ""
        confirmed = False
        try:
            clip = twitch_request(lambda: helix.get_clip_by_id(clip_id, token), write=False)
            found = clip.get("data") if isinstance(clip, dict) else None
            if isinstance(found, list) and len(found) == 1 and isinstance(found[0], dict):
                available = found[0]
                confirmed = available.get("id") == clip_id and available.get("broadcaster_id") == channel
                if confirmed:
                    public_url = _clip_url(available.get("url"), clip_id)
        except TwitchActionError:
            # The write was already accepted; this read cannot turn it into a rejection.
            pass
        self._check_session(broadcaster, token, after_write=True)
        return (
            "Twitch confirmed clip availability." if confirmed else
            "Twitch accepted clip creation; availability is not confirmed."
        ), {
            "created_clip_id": clip_id,
            "created_clip_edit_url": _clip_url(record.get("edit_url"), clip_id, edit=True),
            "created_clip_url": public_url,
            "clip_creation_status": "available" if confirmed else "initiated",
        }

    def hype_train_snapshot(self, broadcaster, token):
        """Read the current train for a captured broadcaster session."""
        def load_current():
            record = _record(self.service.helix.get_hype_train_status(broadcaster, token))
            current = record["current"] if "current" in record else ...
            if current is not None and (
                not isinstance(current, dict) or not current.get("id") or current.get("broadcaster_user_id") != broadcaster
            ):
                raise ValueError("Twitch did not return a valid current Hype Train.")
            return current

        if self.service.engagement_token() is not token or token.user_id != broadcaster:
            raise TwitchActionError("The Twitch broadcaster session changed.")
        current = twitch_request(load_current, write=False)
        if self.service.engagement_token() is not token:
            raise TwitchActionError("The Twitch broadcaster session changed.")
        return current

    def _hype_train(self, broadcaster, token):
        current = self.hype_train_snapshot(broadcaster, token)
        if current is None:
            return "No Hype Train is active.", {"hype_train_active": "false", "hype_train_lookup_status": "inactive"}
        values = {"hype_train_active": "true", "hype_train_lookup_status": "active"}
        for key in ("id", "started_at", "expires_at"):
            if isinstance(current.get(key), str):
                values[f"hype_train_{key}"] = current[key]
        for key in ("level", "progress", "goal", "total"):
            amount = current.get(key)
            if type(amount) is int and amount >= 0:
                values[f"hype_train_{key}"] = str(amount)
        contributions = current.get("top_contributions")
        if isinstance(contributions, list):
            entries = []
            for row in contributions:
                if isinstance(row, dict) and isinstance(row.get("user_name"), str) and type(row.get("total")) is int:
                    entries.append(f"{row['user_name']} ({row['total']})")
            values["hype_train_top_contributors"] = "\n".join(entries)
        return "Twitch reports an active Hype Train.", values
