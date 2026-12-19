from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from shared.streamhouse_runtime.json_store import (
    UnsupportedJsonSchemaError,
    GuardedJsonStore,
)
from shared.streamhouse_runtime.paths import user_data_root


@dataclass(frozen=True, slots=True)
class PersistedActivity:
    category: str
    text: str
    color: str
    occurred_at: str
    user_id: str = ""

    @classmethod
    def from_dict(cls, values: dict[str, Any]) -> PersistedActivity:
        occurred_at = str(values.get("occurred_at", ""))
        datetime.fromisoformat(occurred_at)
        return cls(
            category=str(values.get("category", "Other"))[:50],
            text=str(values.get("text", ""))[:500],
            color=str(values.get("color", "#adadb8"))[:20],
            occurred_at=occurred_at,
            user_id=str(values.get("user_id", ""))[:100],
        )

    def age_text(self, now: datetime | None = None) -> str:
        occurred = datetime.fromisoformat(self.occurred_at)
        if occurred.tzinfo is None:
            occurred = occurred.replace(tzinfo=timezone.utc)
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        elapsed_seconds = max(
            int((current - occurred).total_seconds()),
            0,
        )
        if elapsed_seconds < 60:
            age = "just now"
        elif elapsed_seconds < 60 * 60:
            age = f"{elapsed_seconds // 60}m ago"
        elif elapsed_seconds < 24 * 60 * 60:
            age = f"{elapsed_seconds // (60 * 60)}h ago"
        elif elapsed_seconds <= 7 * 24 * 60 * 60:
            age = f"{elapsed_seconds // (24 * 60 * 60)}d ago"
        else:
            age = f"{elapsed_seconds // (7 * 24 * 60 * 60)}w ago"
        return age

    def display_text(self, now: datetime | None = None) -> str:
        return f"{self.text}  -  {self.age_text(now)}"


class ActivityHistoryStore:
    VERSION = 2
    LIMIT = 200
    MINUTE_MS = 60_000
    HOUR_MS = 60 * MINUTE_MS
    DAY_MS = 24 * HOUR_MS
    WEEK_MS = 7 * DAY_MS

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or user_data_root() / "memory" / "twitch_activity.json"
        self._storage = GuardedJsonStore(self.path, self._parse_payload)
        self.entries: list[PersistedActivity] = []
        self.defer_save: Callable[[], bool] = lambda: False
        self.dirty = False

    def load(self) -> list[PersistedActivity]:
        entries = self._storage.load() or []
        self.entries = entries
        self.dirty = False
        return list(entries)

    def _parse_payload(self, values: object) -> list[PersistedActivity]:
        if not isinstance(values, dict):
            raise ValueError("Activity history must contain a JSON object.")
        if int(values.get("version", 0)) != self.VERSION:
            raise UnsupportedJsonSchemaError(
                "Activity history uses an unsupported schema version."
            )
        raw_entries = values.get("events", [])
        if not isinstance(raw_entries, list):
            raise ValueError("Activity history events must be a list.")
        entries: list[PersistedActivity] = []
        if len(raw_entries) > self.LIMIT:
            raise ValueError("Activity history exceeds the supported retention limit.")
        for value in raw_entries:
            if not isinstance(value, dict):
                raise ValueError("Every activity event must be a JSON object.")
            try:
                entry = PersistedActivity.from_dict(value)
            except (TypeError, ValueError) as error:
                raise ValueError("Activity history contains an invalid event.") from error
            if not entry.text:
                raise ValueError("Activity history contains an empty event.")
            entries.append(entry)
        return entries

    def add(self, entry: PersistedActivity) -> None:
        self.entries.insert(0, entry)
        del self.entries[self.LIMIT :]
        self.dirty = True
        self.save()

    def delete_user(self, user_id: str) -> int:
        """Remove activity associated with a stable Twitch user ID."""
        clean_id = user_id.strip()
        retained = [
            entry
            for entry in self.entries
            if not (clean_id and entry.user_id == clean_id)
        ]
        removed = len(self.entries) - len(retained)
        if removed:
            self.entries[:] = retained
            self.dirty = True
            self.save()
        return removed

    def refresh_interval_ms(self, now: datetime | None = None) -> int | None:
        if not self.entries:
            return None
        occurred = datetime.fromisoformat(self.entries[0].occurred_at)
        if occurred.tzinfo is None:
            occurred = occurred.replace(tzinfo=timezone.utc)
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        elapsed_seconds = max((current - occurred).total_seconds(), 0)
        if elapsed_seconds < 60 * 60:
            return self.MINUTE_MS
        if elapsed_seconds < 24 * 60 * 60:
            return self.HOUR_MS
        if elapsed_seconds <= 7 * 24 * 60 * 60:
            return self.DAY_MS
        return self.WEEK_MS

    def save(self) -> None:
        if self.defer_save():
            self.dirty = True
            return
        payload = {
            "version": self.VERSION,
            "events": [asdict(entry) for entry in self.entries],
        }
        self._storage.save(payload)
        self.dirty = False

    def flush_pending(self) -> None:
        if self.dirty:
            self.save()
