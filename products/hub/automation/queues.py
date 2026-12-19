from __future__ import annotations

from collections import defaultdict, deque
from copy import deepcopy
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import RLock
from time import monotonic
from typing import TYPE_CHECKING, Iterable
from uuid import uuid4

from products.hub.automation.cancellation import AutomationCancellation
from products.hub.automation.models import (
    DEFAULT_AUTOMATION_QUEUE_ID,
    DEFAULT_AUTOMATION_QUEUE_NAME,
    TriggerEvent,
)
from shared.streamhouse_runtime.json_store import (
    UnsupportedJsonSchemaError,
    GuardedJsonStore,
    JsonWriteBlocked,
    guarded_publication,
)
from shared.streamhouse_runtime.paths import user_data_root

if TYPE_CHECKING:
    from products.hub.automation.routines import RoutineStore


DUPLICATE_POLICIES = frozenset({"allow", "ignore", "replace"})
OVERFLOW_POLICIES = {
    "reject_new": "Reject New",
    "drop_oldest": "Drop Oldest Pending",
    "keep_latest": "Keep Latest Pending",
}
DEFAULT_PENDING_LIMIT = 25


@dataclass(slots=True)
class AutomationQueueDefinition:
    queue_id: str
    name: str
    paused: bool = False
    max_length: int = DEFAULT_PENDING_LIMIT
    duplicate_policy: str = "allow"
    delay_seconds: float = 0.0
    overflow_policy: str = "reject_new"

    @classmethod
    def from_dict(cls, values: dict) -> AutomationQueueDefinition:
        return cls(
            queue_id=str(values.get("queue_id", "")),
            name=str(values.get("name", "")),
            paused=bool(values.get("paused", False)),
            max_length=int(values.get("max_length", DEFAULT_PENDING_LIMIT)),
            duplicate_policy=str(values.get("duplicate_policy", "allow")),
            delay_seconds=float(values.get("delay_seconds", 0)),
            overflow_policy=str(values.get("overflow_policy", "reject_new")),
        )


@dataclass(frozen=True, slots=True)
class QueuedRoutine:
    item_id: str
    queue_id: str
    routine_id: str
    routine_name: str
    trigger: TriggerEvent
    capture_at_execution: bool = False


@dataclass(frozen=True, slots=True)
class QueueAddResult:
    accepted: bool
    item: QueuedRoutine | None = None
    detail: str = ""
    outcome: str = ""


@dataclass(frozen=True, slots=True)
class PendingDisposition:
    queue_id: str
    routine_id: str
    event_id: str
    trigger_id: str
    trigger_service: str
    trigger_type: str
    status: str
    reason: str


class AutomationQueueStore:
    VERSION = 1

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or user_data_root() / "automation" / "queues.json"
        self.queues: list[AutomationQueueDefinition] = [self._default_queue()]
        self._storage = GuardedJsonStore(self.path, self._parse_payload)

    def load(
        self, *, required_queue_ids: Iterable[str] = (), initialize: bool = True,
    ) -> list[AutomationQueueDefinition]:
        required = set(required_queue_ids) - {"", DEFAULT_AUTOMATION_QUEUE_ID}
        queues = self._storage.load(expected=bool(required))
        if queues is None:
            if initialize:
                self.reset()
            return list(self.queues)
        self._require_assignments(required, queues)
        self.queues = queues
        return list(self.queues)

    def require_assignments(self, queue_ids: Iterable[str]) -> None:
        self._require_assignments(set(queue_ids) - {""}, self.queues)

    def _require_assignments(self, required: set[str], queues: Iterable[AutomationQueueDefinition]) -> None:
        if required - {queue.queue_id for queue in queues}:
            self._storage.invalidate()
            raise JsonWriteBlocked("Automation queues are missing a queue assigned to a routine.")

    def _parse_payload(self, payload: object) -> list[AutomationQueueDefinition]:
        if not isinstance(payload, dict):
            raise ValueError("Automation queues must contain a JSON object.")
        version = payload.get("version")
        if type(version) is not int or version != self.VERSION:
            raise UnsupportedJsonSchemaError(
                f"Unsupported Automation queue version {version}; "
                f"expected {self.VERSION}."
            )
        raw = payload.get("queues", [])
        if not isinstance(raw, list):
            raise ValueError("Automation queues must contain a queue list.")
        if any(not isinstance(value, dict) for value in raw):
            raise ValueError("Every Automation queue must be a JSON object.")
        queues = [AutomationQueueDefinition.from_dict(value) for value in raw]
        self._validate(queues)
        if queues[0].queue_id != DEFAULT_AUTOMATION_QUEUE_ID:
            raise ValueError("The Default Queue must be the first queue.")
        return queues

    def reset(self) -> AutomationQueueDefinition:
        defaults = [self._default_queue()]
        self._write(defaults)
        self.queues = defaults
        return self.queues[0]

    @staticmethod
    def _default_queue() -> AutomationQueueDefinition:
        return AutomationQueueDefinition(
            queue_id=DEFAULT_AUTOMATION_QUEUE_ID,
            name=DEFAULT_AUTOMATION_QUEUE_NAME,
            max_length=DEFAULT_PENDING_LIMIT,
        )

    def default(self) -> AutomationQueueDefinition:
        queue = self.get(DEFAULT_AUTOMATION_QUEUE_ID)
        if queue is None:
            raise RuntimeError("The Default Queue is unavailable.")
        return queue

    def resolve(self, queue_id: str) -> AutomationQueueDefinition:
        return self.get(queue_id) or self.default()

    def save(self) -> None:
        self._validate(self.queues)
        self._write(self.queues)

    def get(self, queue_id: str) -> AutomationQueueDefinition | None:
        return next((queue for queue in self.queues if queue.queue_id == queue_id), None)

    def add(
        self,
        name: str,
        *,
        max_length: int = DEFAULT_PENDING_LIMIT,
        duplicate_policy: str = "allow",
        delay_seconds: float = 0,
        overflow_policy: str = "reject_new",
    ) -> AutomationQueueDefinition:
        queue = AutomationQueueDefinition(
            uuid4().hex,
            name,
            max_length=max_length,
            duplicate_policy=duplicate_policy,
            delay_seconds=delay_seconds,
            overflow_policy=overflow_policy,
        )
        values = [*deepcopy(self.queues), queue]
        self._validate(values)
        self._write(values)
        self.queues = values
        return queue

    def update(self, queue_id: str, **changes) -> AutomationQueueDefinition:
        values = deepcopy(self.queues)
        queue = next((item for item in values if item.queue_id == queue_id), None)
        if queue is None:
            raise ValueError("The selected queue no longer exists.")
        if (
            queue_id == DEFAULT_AUTOMATION_QUEUE_ID
            and "name" in changes
            and str(changes["name"]).strip() != DEFAULT_AUTOMATION_QUEUE_NAME
        ):
            raise ValueError("The Default Queue cannot be renamed.")
        for key in ("name", "paused", "max_length", "duplicate_policy", "delay_seconds", "overflow_policy"):
            if key in changes:
                setattr(queue, key, changes[key])
        self._validate(values)
        self._write(values)
        self.queues = values
        return self.get(queue_id)  # type: ignore[return-value]

    def delete(self, queue_id: str) -> bool:
        if queue_id == DEFAULT_AUTOMATION_QUEUE_ID:
            return False
        queue = self.get(queue_id)
        if queue is None:
            return False
        values = [item for item in deepcopy(self.queues) if item.queue_id != queue_id]
        self._validate(values)
        self._write(values)
        self.queues = values
        return True

    def _write(self, queues: Iterable[AutomationQueueDefinition]) -> None:
        self._storage.save(
            {"version": self.VERSION, "queues": [asdict(queue) for queue in queues]},
        )

    def reserve_delete(self, queue_id: str, routines: RoutineStore, *, apply_now: bool = False) -> bool:
        """Plan removal and reassignment together without changing the live queue."""
        from products.hub.automation.routines import RoutineStore
        from products.hub.core.profile_transactions import reserve_guarded_json_changes

        with guarded_publication():
            # A live writer can be between its disk save and cache assignment.
            # Build the plan from independently loaded generations instead.
            source_routines = RoutineStore(routines.path)
            source_routines.load()
            source_queues = AutomationQueueStore(self.path)
            source_queues.load(required_queue_ids=(item.queue_id for item in source_routines.routines), initialize=False)
            if queue_id == DEFAULT_AUTOMATION_QUEUE_ID or source_queues.get(queue_id) is None:
                return False
            queues = [item for item in source_queues.queues if item.queue_id != queue_id]
            reassigned = deepcopy(source_routines.routines)
            for routine in reassigned:
                if routine.queue_id == queue_id:
                    routine.queue_id = DEFAULT_AUTOMATION_QUEUE_ID
            writes = [(source_queues._storage, {"version": self.VERSION, "queues": [asdict(queue) for queue in queues]}, None)]
            if reassigned != source_routines.routines:
                writes.append((source_routines._storage, {
                    "version": source_routines.VERSION,
                    "groups": [asdict(group) for group in source_routines.groups],
                    "routines": [asdict(routine) for routine in reassigned],
                }, None))
            return reserve_guarded_json_changes(writes, apply_now=apply_now)

    def delete_and_read(self, queue_id: str, routine_path: Path):
        """Publish, then load a matching pair for the UI without mutating live caches."""
        from products.hub.automation.routines import RoutineStore

        with guarded_publication():
            routines = RoutineStore(routine_path)
            if not self.reserve_delete(queue_id, routines, apply_now=True):
                raise ValueError("The queue no longer exists.")
            routines.load()
            queues = AutomationQueueStore(self.path)
            queues.load(required_queue_ids=(item.queue_id for item in routines.routines), initialize=False)
            return queues, routines

    def adopt_loaded(self, source: AutomationQueueStore) -> None:
        self._storage.adopt_loaded_permission(source._storage)
        self.queues = source.queues

    @staticmethod
    def _validate(queues: Iterable[AutomationQueueDefinition]) -> None:
        values = list(queues)
        ids = [queue.queue_id for queue in values]
        names: set[str] = set()
        if len(ids) != len(set(ids)):
            raise ValueError("Automation queue IDs must be unique.")
        if any(not queue_id for queue_id in ids):
            raise ValueError("Automation queues require stable IDs.")
        if ids.count(DEFAULT_AUTOMATION_QUEUE_ID) != 1:
            raise ValueError("Automation queues require exactly one Default Queue.")
        for queue in values:
            queue.name = queue.name.strip()
            if not queue.name:
                raise ValueError("Queue names cannot be empty.")
            if (
                queue.queue_id == DEFAULT_AUTOMATION_QUEUE_ID
                and queue.name != DEFAULT_AUTOMATION_QUEUE_NAME
            ):
                raise ValueError("The Default Queue must keep its system name.")
            folded = queue.name.casefold()
            if folded in names:
                raise ValueError("Queue names must be unique.")
            names.add(folded)
            queue.max_length = max(1, min(int(queue.max_length), 10_000))
            queue.delay_seconds = max(0.0, min(float(queue.delay_seconds), 3600.0))
            queue.duplicate_policy = queue.duplicate_policy.strip().casefold()
            if queue.duplicate_policy not in DUPLICATE_POLICIES:
                raise ValueError("Choose a valid duplicate policy.")
            queue.overflow_policy = queue.overflow_policy.strip().casefold()
            if queue.overflow_policy not in OVERFLOW_POLICIES:
                raise ValueError("Choose a valid overflow policy.")


class AutomationQueueManager:
    def __init__(self, store: AutomationQueueStore) -> None:
        self.store = store
        self.pending: dict[str, list[QueuedRoutine]] = {}
        self.current: dict[str, QueuedRoutine] = {}
        self._cancellations: dict[str, AutomationCancellation] = {}
        self.ready_at: dict[str, float] = {}
        self._rejected: dict[str, int] = defaultdict(int)
        self._cancelled: dict[str, int] = defaultdict(int)
        self._dispositions: deque[PendingDisposition] = deque(maxlen=200)
        self._lock = RLock()

    def enqueue(
        self,
        queue_id: str,
        routine_id: str,
        routine_name: str,
        trigger: TriggerEvent,
        *,
        capture_at_execution: bool = False,
    ) -> QueueAddResult:
        with self._lock:
            return self._enqueue(queue_id, routine_id, routine_name, trigger, capture_at_execution=capture_at_execution)

    def submit(
        self,
        queue_id: str,
        routine_id: str,
        routine_name: str,
        trigger: TriggerEvent,
    ) -> tuple[QueueAddResult, QueuedRoutine | None]:
        """Atomically enqueue and claim the item when its queue is idle."""
        with self._lock:
            queue = self.store.resolve(queue_id)
            queue_id = queue.queue_id
            was_busy = bool(self.pending.get(queue_id)) or queue_id in self.current
            result = self._enqueue(
                queue_id,
                routine_id,
                routine_name,
                trigger,
            )
            if not result.accepted or was_busy:
                return result, None
            return result, self._take_ready(queue_id)

    def _enqueue(
        self,
        queue_id: str,
        routine_id: str,
        routine_name: str,
        trigger: TriggerEvent,
        *,
        capture_at_execution: bool = False,
    ) -> QueueAddResult:
        queue = self.store.resolve(queue_id)
        queue_id = queue.queue_id
        items = self.pending.setdefault(queue_id, [])
        duplicate = any(item.routine_id == routine_id for item in items) or (
            self.current.get(queue_id) is not None
            and self.current[queue_id].routine_id == routine_id
        )
        if duplicate and queue.duplicate_policy == "ignore":
            self._rejected[queue_id] += 1
            return QueueAddResult(False, detail=f'Ignored duplicate routine "{routine_name}".')
        if duplicate and queue.duplicate_policy == "replace":
            for item in items:
                if item.routine_id == routine_id:
                    self._displace(item, "Superseded", "Replaced by a newer matching routine.")
            items[:] = [item for item in items if item.routine_id != routine_id]
        if len(items) >= queue.max_length:
            if queue.overflow_policy == "reject_new":
                self._rejected[queue_id] += 1
                return QueueAddResult(False, detail=f'Queue "{queue.name}" is full.', outcome="Rejected")
            if queue.overflow_policy == "drop_oldest":
                # An edited limit may be below the existing backlog.
                displaced = items[:len(items) - queue.max_length + 1]
                del items[:len(displaced)]
            else:
                displaced = items[:]
                items.clear()
            for previous in displaced:
                self._displace(previous, "Superseded", f"Queue overflow: {OVERFLOW_POLICIES[queue.overflow_policy]}.")
        item = QueuedRoutine(
            uuid4().hex,
            queue_id,
            routine_id,
            routine_name,
            trigger,
            capture_at_execution=capture_at_execution,
        )
        items.append(item)
        return QueueAddResult(True, item, f'Queued in "{queue.name}".')

    def take_ready(self, queue_id: str, *, now: float | None = None) -> QueuedRoutine | None:
        with self._lock:
            return self._take_ready(queue_id, now=now)

    def _take_ready(
        self, queue_id: str, *, now: float | None = None
    ) -> QueuedRoutine | None:
        queue = self.store.resolve(queue_id)
        queue_id = queue.queue_id
        current_time = monotonic() if now is None else now
        if (
            queue.paused
            or queue_id in self.current
            or current_time < self.ready_at.get(queue_id, 0)
        ):
            return None
        items = self.pending.get(queue_id, [])
        if not items:
            return None
        item = items.pop(0)
        self.current[queue_id] = item
        self._cancellations[queue_id] = AutomationCancellation(
            queue_id,
            item.item_id,
        )
        return item

    def complete(self, queue_id: str, *, now: float | None = None) -> None:
        with self._lock:
            queue = self.store.get(queue_id)
            self.current.pop(queue_id, None)
            self._cancellations.pop(queue_id, None)
            if queue is None:
                self.ready_at.pop(queue_id, None)
                return
            self.ready_at[queue_id] = (
                (monotonic() if now is None else now) + queue.delay_seconds
            )

    def remove(self, queue_id: str, item_id: str) -> bool:
        with self._lock:
            items = self.pending.get(queue_id, [])
            item = next((value for value in items if value.item_id == item_id), None)
            if item is None:
                return False
            items.remove(item)
            self._displace(item, "Cancelled", "Pending execution removed by user.")
            return True

    def _displace(self, item: QueuedRoutine, status: str, reason: str) -> None:
        self._cancelled[item.queue_id] += 1
        trigger = item.trigger
        self._dispositions.append(PendingDisposition(
            item.queue_id, item.routine_id, trigger.event_id, trigger.trigger_id,
            trigger.service, trigger.trigger_type, status, reason,
        ))

    def clear(self, queue_id: str, reason: str = "Pending queue cleared.") -> int:
        with self._lock:
            items = self.pending.get(queue_id, [])
            count = len(items)
            for item in items:
                self._displace(item, "Cancelled", reason)
            items.clear()
            return count

    def clear_all_pending(self, reason: str) -> int:
        with self._lock:
            return sum(self.clear(queue_id, reason) for queue_id in self.pending)

    def outcome_counts(self, queue_id: str) -> tuple[int, int]:
        with self._lock:
            return self._rejected.get(queue_id, 0), self._cancelled.get(queue_id, 0)

    def drain_dispositions(self) -> tuple[PendingDisposition, ...]:
        with self._lock:
            results = tuple(self._dispositions)
            self._dispositions.clear()
            return results

    def record_active_cancelled(self, queue_id: str) -> None:
        with self._lock:
            self._cancelled[queue_id] += 1

    def cancellation_for(self, item: QueuedRoutine) -> AutomationCancellation:
        with self._lock:
            current = self.current.get(item.queue_id)
            cancellation = self._cancellations.get(item.queue_id)
            if (
                current is None
                or current.item_id != item.item_id
                or cancellation is None
            ):
                raise RuntimeError("The queued routine is no longer current.")
            return cancellation

    def cancel_current(
        self,
        queue_id: str,
        reason: str = "Cancelled by user.",
    ) -> bool:
        with self._lock:
            cancellation = self._cancellations.get(queue_id)
            return cancellation.cancel(reason) if cancellation is not None else False

    def stop(
        self,
        queue_id: str,
        reason: str = "Queue stopped by user.",
    ) -> tuple[bool, int]:
        """Cancel the current routine and remove every waiting queue item."""
        with self._lock:
            cleared = self.clear(queue_id, reason)
            cancellation = self._cancellations.get(queue_id)
            cancelled = (
                cancellation.cancel(reason)
                if cancellation is not None
                else False
            )
            return cancelled, cleared

    def current_cancelled(self, queue_id: str) -> bool:
        with self._lock:
            cancellation = self._cancellations.get(queue_id)
            return bool(cancellation is not None and cancellation.cancelled)

    def cancel_all_current(self, reason: str = "Automation cancelled.") -> int:
        with self._lock:
            cancellations = tuple(self._cancellations.values())
            return sum(cancellation.cancel(reason) for cancellation in cancellations)

    def reorder(self, queue_id: str, item_ids: Iterable[str]) -> None:
        with self._lock:
            items = self.pending.get(queue_id, [])
            ordered = list(item_ids)
            existing = [item.item_id for item in items]
            if len(ordered) != len(set(ordered)) or set(ordered) != set(existing):
                raise ValueError("The queue order must contain every pending item exactly once.")
            by_id = {item.item_id: item for item in items}
            self.pending[queue_id] = [by_id[item_id] for item_id in ordered]

    def count(self, queue_id: str) -> int:
        with self._lock:
            return len(self.pending.get(queue_id, []))

    def state(
        self, queue_id: str
    ) -> tuple[QueuedRoutine | None, tuple[QueuedRoutine, ...]]:
        """Return one consistent queue snapshot for UI and diagnostics."""
        with self._lock:
            return (
                self.current.get(queue_id),
                tuple(self.pending.get(queue_id, ())),
            )
