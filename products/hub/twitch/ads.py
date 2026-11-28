from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from threading import Lock
from typing import Callable, Literal, Mapping, Protocol


AD_WARNING_SECONDS = {
    300: "ads.warning.5_minutes",
    180: "ads.warning.3_minutes",
    120: "ads.warning.2_minutes",
    60: "ads.warning.1_minute",
}
COMMERCIAL_COOLDOWN_UNKNOWN = (
    "Commercial cooldown is unknown. Check Twitch Creator Dashboard; "
    "the ad schedule does not report the remaining cooldown."
)


class AdWriteRejected(ValueError):
    """The POST was not accepted or failed a local preflight before sending."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class AdWriteFailure:
    action: Literal["commercial", "snooze"]
    unknown: bool

    @property
    def message(self) -> str:
        if self.unknown:
            name = "Snooze" if self.action == "snooze" else "Run Ads"
            return f"{name} outcome unknown. Check Twitch for the current ad schedule."
        return "Waiting for a fresh ad schedule from Twitch."


class TwitchAdsClient(Protocol):
    def run_commercial(self, length: int, *, expected_broadcaster_id: str) -> dict: ...
    def snooze_next_ad(self, *, expected_broadcaster_id: str) -> dict: ...


@dataclass(frozen=True, slots=True)
class AdsDomainEvent:
    event_type: str
    context: dict[str, str]


@dataclass(slots=True)
class AdWriteSafety:
    """Per-broadcaster, process-lifetime state. Never holds tokens or schedules."""

    write_failure: AdWriteFailure | None = None
    commercial_uncertain_stream: str | None = None
    manual_retry_until: datetime | None = None


@dataclass(slots=True)
class AdsState:
    broadcaster_id: str = ""
    _safety: AdWriteSafety = field(default_factory=AdWriteSafety)
    channel_live: bool = False
    stream_session: str = ""
    schedule_available: bool = False
    schedule_error: str = ""
    next_at: datetime | None = None
    next_duration: int = 0
    last_at: datetime | None = None
    preroll_free_until: datetime | None = None
    snooze_count: int = 0
    snooze_refresh_at: datetime | None = None
    in_progress: bool = False
    started_at: datetime | None = None
    ends_at: datetime | None = None
    duration: int = 0
    is_automatic: bool | None = None
    requester_id: str = ""
    requester_name: str = ""

    @property
    def write_failure(self) -> AdWriteFailure | None:
        return self._safety.write_failure

    @property
    def manual_retry_until(self) -> datetime | None:
        return self._safety.manual_retry_until

    @property
    def commercial_cooldown_unknown(self) -> bool:
        return self._safety.commercial_uncertain_stream is not None

    def values(self, now: datetime | None = None) -> dict[str, object]:
        current = _aware(now or datetime.now(timezone.utc))
        return {
            "next_at": _iso(self.next_at),
            "next_in": _remaining(self.next_at, current),
            "next_duration": self.next_duration or None,
            "last_at": _iso(self.last_at),
            "snooze_count": self.snooze_count if self.schedule_available else None,
            "snooze_refresh_at": _iso(self.snooze_refresh_at),
            "snooze_refresh_in": _remaining(self.snooze_refresh_at, current),
            "preroll_free_time": _remaining(self.preroll_free_until, current),
            "in_progress": self.in_progress,
            "remaining": (
                _remaining(self.ends_at, current) if self.in_progress else 0
            ),
            "duration": self.duration if self.in_progress else None,
            "started_at": _iso(self.started_at) if self.in_progress else None,
            "is_automatic": self.is_automatic if self.in_progress else None,
            "manual_retry_after": _remaining(self.manual_retry_until, current),
        }


class AdsService:
    """Own cached Twitch ad state and Hub-derived timing events."""

    def __init__(self, twitch: TwitchAdsClient) -> None:
        self.twitch = twitch
        self.state = AdsState()
        self._broadcaster_safety: dict[str, AdWriteSafety] = {}
        self._action_lock = Lock()
        self._state_lock = Lock()
        self.schedule_revision = 0
        self._schedule_key = ""
        self._fired_warnings: set[int] = set()
        self._previous_next_remaining: int | None = None

    def set_channel_live(self, live: bool, *, session: str = "") -> None:
        with self._state_lock:
            new_session = bool(session and session != self.state.stream_session)
            if (not live and self.state.channel_live) or (
                live and new_session and self.state.stream_session
            ):
                self.schedule_revision += 1
                self._finish_active_ad()
                self._apply_schedule(None, now=None, error="")
                self._schedule_key = ""
                self._fired_warnings.clear()
                self._previous_next_remaining = None
                self.state.last_at = None
            if live and session:
                self.state.stream_session = session
            self.state.channel_live = bool(live)

    def select_broadcaster(self, broadcaster_id: str) -> bool:
        """Switch presentation, retaining only each owner's write restrictions."""
        with self._state_lock:
            if not broadcaster_id or broadcaster_id == self.state.broadcaster_id:
                return False
            safety = self._broadcaster_safety.setdefault(broadcaster_id, AdWriteSafety())
            self.state = AdsState(broadcaster_id=broadcaster_id, _safety=safety)
            self.schedule_revision += 1
            self._schedule_key = ""
            self._fired_warnings.clear()
            self._previous_next_remaining = None
            return True

    def apply_schedule(
        self,
        value: object,
        *,
        now: datetime | None = None,
        error: str = "",
        expected_revision: int | None = None,
    ) -> bool:
        with self._state_lock:
            if self.write_pending or (
                expected_revision is not None and expected_revision != self.schedule_revision
            ):
                return False
            valid = not error and _valid_snooze_schedule(value)
            safety = self.state._safety
            if safety.write_failure:
                if (
                    expected_revision is None
                    or not self.state.channel_live
                    or not valid
                ):
                    return False
                safety.write_failure = None
            if (
                expected_revision is not None
                and self.state.channel_live
                and safety.commercial_uncertain_stream
                and self.state.stream_session
                and self.state.stream_session != safety.commercial_uncertain_stream
                and valid
                and isinstance(value, Mapping)
                and _zero_timestamp(value.get("last_ad_at"))
                and self.state.last_at is None
                and not self.state.in_progress
            ):
                # A read in the original stream cannot rule out a commercial
                # still being processed. Require a confirmed different stream
                # with no recorded ad. Never infer a cooldown from a timestamp.
                safety.commercial_uncertain_stream = None
            self._apply_schedule(value if valid else None, now=now, error=error)
            return True

    def _apply_schedule(
        self, value: object, *, now: datetime | None, error: str
    ) -> None:
        current = _aware(now or datetime.now(timezone.utc))
        self.state.schedule_available = isinstance(value, Mapping)
        self.state.schedule_error = str(error).strip()
        schedule = value if isinstance(value, Mapping) else {}
        if not self.state.schedule_available:
            self.state.next_duration = 0
            self.state.snooze_count = 0
            self.state.snooze_refresh_at = None
            self.state.preroll_free_until = None
        next_at = _timestamp(schedule.get("next_ad_at"))
        next_key = _iso(next_at)
        if self.state.schedule_available and next_key != self._schedule_key:
            self._schedule_key = next_key
            self._fired_warnings.clear()
            self._previous_next_remaining = (
                max(int((next_at - current).total_seconds()), 0) + 1
                if next_at is not None
                else None
            )
        self.state.next_at = next_at
        if "duration" in schedule:
            self.state.next_duration = _nonnegative_int(schedule.get("duration"))
        if "last_ad_at" in schedule:
            last = _timestamp(schedule.get("last_ad_at"))
            if last is not None or not self.state.commercial_cooldown_unknown:
                self.state.last_at = last
        if "snooze_refresh_at" in schedule:
            self.state.snooze_refresh_at = _timestamp(
                schedule.get("snooze_refresh_at")
            )
        if "snooze_count" in schedule:
            self.state.snooze_count = _nonnegative_int(schedule.get("snooze_count"))
        if "preroll_free_time" in schedule:
            preroll_seconds = _nonnegative_int(schedule.get("preroll_free_time"))
            self.state.preroll_free_until = (
                current + timedelta(seconds=preroll_seconds)
                if preroll_seconds
                else None
            )

    @contextmanager
    def _ad_action(self):
        # Dashboard and Automation share this service. Never wait for an
        # already-running write or hold the state lock across a Helix request.
        if not self._action_lock.acquire(blocking=False):
            raise ValueError("Another Twitch ad action is already in progress.")
        try:
            yield
        finally:
            self._action_lock.release()

    @property
    def write_pending(self) -> bool:
        return self._action_lock.locked()

    def _check_write(self, state: AdsState, expected_state: AdsState | None) -> None:
        if expected_state is not None and state is not expected_state:
            raise AdWriteRejected("Twitch broadcaster changed before the ad request.")
        if state.write_failure:
            raise ValueError(state.write_failure.message)
        if not state.channel_live:
            raise ValueError("Twitch has not confirmed that your channel is live.")
        if state.in_progress:
            raise ValueError("A Twitch ad break is already in progress.")

    def _invalidate_write_schedule(self, origin: AdsState, now: datetime | None) -> None:
        # Even if the user switched away and back during the write, the
        # original broadcaster's current view needs a newly requested read.
        if self.state._safety is origin._safety:
            self.schedule_revision += 1
            self._apply_schedule(None, now=now, error="")

    def _perform_write(
        self,
        state: AdsState,
        action: Literal["commercial", "snooze"],
        call: Callable[[], dict],
        valid_response: Callable[[object], bool],
        *,
        now: datetime | None,
        stream_session: str = "",
    ) -> dict:
        try:
            result = call()
            if not valid_response(result):
                raise ValueError("Twitch returned an incomplete ad write result.")
            return result
        except (OSError, HTTPException, ValueError) as error:
            rejected = isinstance(error, AdWriteRejected)
            failure = AdWriteFailure(action, unknown=not rejected)
            with self._state_lock:
                # Record the result for the broadcaster that sent the POST,
                # regardless of which account is visible when it finishes.
                state._safety.write_failure = failure
                if action == "commercial" and (
                    not rejected or isinstance(error, AdWriteRejected) and error.status == 429
                ):
                    state._safety.commercial_uncertain_stream = stream_session
                self._invalidate_write_schedule(state, now)
            if rejected:
                raise
            raise ValueError(failure.message) from error

    def run_commercial(
        self,
        duration: int,
        *,
        now: datetime | None = None,
        expected_state: AdsState | None = None,
    ) -> dict:
        with self._ad_action():
            current = _aware(now or datetime.now(timezone.utc))
            with self._state_lock:
                state = self.state
                self._check_write(state, expected_state)
                if state.commercial_cooldown_unknown:
                    raise ValueError(COMMERCIAL_COOLDOWN_UNKNOWN)
                remaining = _remaining(state.manual_retry_until, current)
                if state.manual_retry_until is not None and state.manual_retry_until > current:
                    raise ValueError(f"Another commercial can run in {remaining} seconds.")
                stream_session = state.stream_session
            result = self._perform_write(
                state, "commercial",
                lambda: self.twitch.run_commercial(duration, expected_broadcaster_id=state.broadcaster_id),
                _valid_commercial_result, now=now, stream_session=stream_session,
            )
            retry_after = _nonnegative_int(result.get("retry_after"))
            completed = _aware(now or datetime.now(timezone.utc))
            with self._state_lock:
                # The POST confirms a cooldown, not an automatic ad schedule.
                state._safety.manual_retry_until = (
                    completed + timedelta(seconds=retry_after) if retry_after else None
                )
                self._invalidate_write_schedule(state, completed)
            return result

    def snooze(self, *, now: datetime | None = None, expected_state: AdsState | None = None) -> dict:
        with self._ad_action():
            with self._state_lock:
                state = self.state
                self._check_write(state, expected_state)
                current = _aware(now or datetime.now(timezone.utc))
                if not state.schedule_available or state.next_at is None or state.next_at <= current:
                    raise ValueError("No upcoming automatic ad is known.")
                if not state.snooze_count:
                    raise ValueError("No snoozes remaining.")
                revision = self.schedule_revision
            result = self._perform_write(
                state, "snooze",
                lambda: self.twitch.snooze_next_ad(expected_broadcaster_id=state.broadcaster_id),
                _valid_snooze_schedule, now=now,
            )
            with self._state_lock:
                if self.state is state and self.schedule_revision == revision:
                    self.schedule_revision += 1
                    self._apply_schedule(result, now=now, error="")
                else:
                    self._invalidate_write_schedule(state, now)
            return result

    def snooze_next_ad(self) -> dict:
        return self.snooze()

    def observe_ad_break(
        self,
        event: Mapping[str, object],
        *,
        received_at: datetime | None = None,
    ) -> AdsDomainEvent:
        with self._state_lock:
            return self._observe_ad_break(event, received_at=received_at)

    def _observe_ad_break(
        self,
        event: Mapping[str, object],
        *,
        received_at: datetime | None,
    ) -> AdsDomainEvent:
        fallback = _aware(received_at or datetime.now(timezone.utc))
        self.schedule_revision += 1
        started_at = _timestamp(event.get("started_at")) or fallback
        duration = _nonnegative_int(event.get("duration_seconds"))
        self.state.in_progress = True
        self.state.started_at = started_at
        self.state.duration = duration
        self.state.ends_at = started_at + timedelta(seconds=duration)
        automatic = event.get("is_automatic")
        if isinstance(automatic, bool):
            self.state.is_automatic = automatic
        elif automatic is None or not str(automatic).strip():
            self.state.is_automatic = None
        else:
            self.state.is_automatic = str(automatic).strip().casefold() in {
                "1", "true", "yes"
            }
        self.state.requester_id = str(
            event.get("requester_user_id") or ""
        ).strip()
        self.state.requester_name = str(
            event.get("requester_user_name")
            or event.get("requester_user_login")
            or ""
        ).strip()
        self.state.last_at = started_at
        return AdsDomainEvent("ads.started", self.event_context(now=fallback))

    def tick(self, now: datetime | None = None) -> tuple[AdsDomainEvent, ...]:
        with self._state_lock:
            return self._tick(now)

    def _tick(self, now: datetime | None) -> tuple[AdsDomainEvent, ...]:
        current = _aware(now or datetime.now(timezone.utc))
        events: list[AdsDomainEvent] = []
        if (
            self.state.in_progress
            and self.state.ends_at is not None
            and current >= self.state.ends_at
        ):
            context = self.event_context(now=current)
            self._finish_active_ad()
            events.append(AdsDomainEvent("ads.ended", context))

        if (
            self.state.channel_live
            and self.state.next_at is not None
            and self.state.next_at > current
        ):
            remaining = max(int((self.state.next_at - current).total_seconds()), 0)
            previous = self._previous_next_remaining
            for threshold, event_type in AD_WARNING_SECONDS.items():
                if (
                    threshold not in self._fired_warnings
                    and previous is not None
                    and previous > threshold >= remaining
                ):
                    self._fired_warnings.add(threshold)
                    events.append(
                        AdsDomainEvent(event_type, self.event_context(now=current))
                    )
            self._previous_next_remaining = remaining
        return tuple(events)

    def event_context(self, now: datetime | None = None) -> dict[str, str]:
        values = self.state.values(now)
        context = {
            f"ads.{name}": _context_value(value)
            for name, value in values.items()
            if value is not None
        }
        if self.state.requester_id:
            context["ads.requester.id"] = self.state.requester_id
        if self.state.requester_name:
            context["ads.requester.name"] = self.state.requester_name
        return context

    def _finish_active_ad(self) -> None:
        self.state.in_progress = False
        self.state.started_at = None
        self.state.ends_at = None
        self.state.duration = 0
        self.state.is_automatic = None
        self.state.requester_id = ""
        self.state.requester_name = ""


def _timestamp(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    # Live Helix Ads responses use Unix seconds (and zero for no timestamp),
    # while EventSub and the documented Ads examples use RFC3339 strings.
    # Both are current Twitch wire formats, not saved-data compatibility.
    try:
        seconds = int(text)
    except ValueError:
        pass
    else:
        if seconds <= 0:
            return None
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        return _aware(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except (OverflowError, ValueError):
        return None


def _valid_snooze_schedule(value: object) -> bool:
    if not isinstance(value, Mapping):
        return False
    count = value.get("snooze_count")
    if type(count) is not int or count < 0:
        return False
    next_at = value.get("next_ad_at")
    return _zero_timestamp(next_at) or _timestamp(next_at) is not None


def _zero_timestamp(value: object) -> bool:
    return (type(value) is int and value == 0) or value == "0"


def _valid_commercial_result(value: object) -> bool:
    if not isinstance(value, Mapping):
        return False
    retry_after = value.get("retry_after")
    return type(retry_after) is int and retry_after >= 0


def _aware(value: datetime) -> datetime:
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _remaining(value: datetime | None, now: datetime) -> int | None:
    return max(int((value - now).total_seconds()), 0) if value is not None else None


def _nonnegative_int(value: object) -> int:
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError):
        return 0


def _context_value(value: object) -> str:
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)
