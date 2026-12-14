from __future__ import annotations

from pathlib import Path
from threading import RLock
from typing import Any, Callable

from products.hub.counters.models import (
    CounterDefinition,
    counter_number_to_storage,
    parse_counter_number,
    validate_counter_id,
)
from shared.streamhouse_runtime.json_store import (
    GuardedJsonStore,
    UnsupportedJsonSchemaError,
    guarded_pair_publication,
)
from shared.streamhouse_runtime.store_presence import retire_store, verify_store_inventory

INDEX_VERSION = 2
COUNTER_VERSION = 2


class UnsupportedCounterVersion(UnsupportedJsonSchemaError):
    def __init__(self, actual: Any, expected: int, label: str) -> None:
        super().__init__(f"Unsupported {label} version {actual!r}; expected {expected}.")
        self.actual = actual
        self.expected = expected


def empty_counter_payload(
    counter_id: str,
    reset_value: Any = "0",
    numeric_type: str = "integer",
) -> dict[str, Any]:
    stored = counter_number_to_storage(reset_value, numeric_type)
    return {
        "version": COUNTER_VERSION,
        "counter_id": validate_counter_id(counter_id),
        "channel_total": stored,
        "current_stream": {"stream_id": "", "value": stored},
        "viewers": {},
    }


class CounterStore:
    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self.index_path = self.directory / "index.json"
        self._index_storage = GuardedJsonStore(self.index_path, self._definitions_from_payload)
        self._index_lock = RLock()
        self._locks_guard = RLock()
        self._counter_locks: dict[str, RLock] = {}

    def _lock_for(self, counter_id: str) -> RLock:
        counter_id = validate_counter_id(counter_id)
        with self._locks_guard:
            return self._counter_locks.setdefault(counter_id, RLock())

    def _counter_path(self, counter_id: str) -> Path:
        return self.directory / f"{validate_counter_id(counter_id)}.json"

    @staticmethod
    def _check_version(payload: dict[str, Any], expected: int, label: str) -> None:
        actual = payload.get("version")
        if type(actual) is not int or actual != expected:
            raise UnsupportedCounterVersion(actual, expected, label)

    @classmethod
    def _definitions_from_payload(cls, payload: Any) -> list[CounterDefinition]:
        if not isinstance(payload, dict):
            raise ValueError("Counter index must be a JSON object.")
        cls._check_version(payload, INDEX_VERSION, "counter index")
        raw = payload.get("counters")
        if not isinstance(raw, list):
            raise ValueError("Counter index counters must be a list.")
        if any(not isinstance(item, dict) for item in raw):
            raise ValueError("Every counter definition must be a JSON object.")
        definitions = [CounterDefinition.from_dict(item) for item in raw]
        ids = [item.counter_id for item in definitions]
        if len(ids) != len(set(ids)):
            raise ValueError("Counter index contains duplicate IDs.")
        return sorted(definitions, key=lambda item: item.counter_id)

    def list_definitions(self) -> list[CounterDefinition]:
        with self._index_lock:
            expected = any(self.directory.glob("*.json*"))
            return self._index_storage.load(expected=expected) or []

    def save_definitions(self, definitions: list[CounterDefinition]) -> None:
        with self._index_lock:
            if not self.index_path.exists() and any(self.directory.glob("*.json*")):
                self._index_storage.load(expected=True)
            self._save_definitions(definitions)

    def _save_definitions(self, definitions: list[CounterDefinition]) -> None:
        ordered = sorted(definitions, key=lambda item: item.counter_id)
        self._index_storage.save({
            "version": INDEX_VERSION,
            "counters": [item.to_dict() for item in ordered],
        })

    def create(self, definition: CounterDefinition) -> None:
        with self._index_lock:
            definitions = self.list_definitions()
            if any(item.counter_id == definition.counter_id for item in definitions):
                raise ValueError(f'Counter ID "{definition.counter_id}" already exists.')
            path = self._counter_path(definition.counter_id)
            with self._lock_for(definition.counter_id), guarded_pair_publication():
                self._index_storage.require_current()
                if path.exists():
                    raise ValueError(f'Counter data file "{path.name}" already exists.')
                self._data_storage(definition.counter_id).save(
                    empty_counter_payload(
                        definition.counter_id,
                        definition.reset_value,
                        definition.numeric_type,
                    ),
                )
                try:
                    self._save_definitions([*definitions, definition])
                except Exception:
                    path.unlink(missing_ok=True)
                    retire_store(path)
                    raise

    def update_definition(self, definition: CounterDefinition) -> None:
        with self._index_lock:
            definitions = self.list_definitions()
            if not any(item.counter_id == definition.counter_id for item in definitions):
                raise KeyError(definition.counter_id)
            self.save_definitions([definition if item.counter_id == definition.counter_id else item for item in definitions])

    def reserve_create(self, definition: CounterDefinition, *, apply_now: bool = False) -> bool:
        """Prepare the index and initial value file together for cold publication."""
        from products.hub.core.profile_transactions import reserve_guarded_json_changes

        counter_id = definition.counter_id
        with self._index_lock, self._lock_for(counter_id):
            definitions = self.list_definitions()
            if any(item.counter_id == counter_id for item in definitions) or self._counter_path(counter_id).exists():
                raise ValueError(f'Counter ID "{counter_id}" already exists.')
            ordered = sorted([*definitions, definition], key=lambda item: item.counter_id)
            return reserve_guarded_json_changes((
                (self._data_storage(counter_id), empty_counter_payload(
                    counter_id, definition.reset_value, definition.numeric_type,
                ), None),
                (self._index_storage, {"version": INDEX_VERSION,
                                       "counters": [item.to_dict() for item in ordered]}, None),
            ), apply_now=apply_now)

    def reserve_delete(self, counter_id: str, *, apply_now: bool = False) -> bool:
        """Reserve an explicit retirement; the coordinator preserves both generations."""
        from products.hub.core.profile_compatibility import ProfileStartupBlocked, profile_store_generation
        from shared.streamhouse_runtime.json_store import guarded_publication
        from shared.streamhouse_runtime.paths import bound_data_profile
        from shared.streamhouse_runtime.store_presence import bound_inventory_for

        counter_id = validate_counter_id(counter_id)
        root = bound_data_profile()
        if root is None or self.directory.resolve() != root / "counters" or (owner := bound_inventory_for(root)) is None:
            raise ProfileStartupBlocked("Counter retirement requires the active Hub profile.")
        with self._index_lock, self._lock_for(counter_id), guarded_publication():
            generation = profile_store_generation(root)
            if not any(item.counter_id == counter_id for item in self.list_definitions()):
                raise KeyError(counter_id)
            self._data_storage(counter_id).load(expected=True)
            return owner.authorize_restart_transaction((), generation, retire_counter=counter_id, apply_now=apply_now)

    def _data_storage(self, counter_id: str) -> GuardedJsonStore:
        return GuardedJsonStore(
            self._counter_path(counter_id),
            lambda payload: self._validate_counter_payload(payload, counter_id),
        )

    @classmethod
    def _validate_counter_payload(cls, payload: Any, counter_id: str) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError(f"Counter {counter_id} data must be a JSON object.")
        cls._check_version(payload, COUNTER_VERSION, f"counter {counter_id}")
        viewers = payload.get("viewers")
        current_stream = payload.get("current_stream")
        if payload.get("counter_id") != counter_id or not isinstance(viewers, dict) or not isinstance(current_stream, dict):
            raise ValueError(f"Counter {counter_id} data is invalid.")
        try:
            parse_counter_number(payload["channel_total"])
            parse_counter_number(current_stream["value"])
            for user_id, viewer in viewers.items():
                if not str(user_id).strip() or not isinstance(viewer, dict) or not isinstance(viewer.get("current_stream", {}), dict):
                    raise ValueError
                parse_counter_number(viewer.get("total", "0"))
                parse_counter_number(viewer.get("current_stream", {}).get("value", "0"))
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"Counter {counter_id} data is invalid.") from error
        return payload

    def read_data(self, counter_id: str) -> dict[str, Any]:
        with self._lock_for(counter_id):
            return self._data_storage(counter_id).load(expected=True)

    def mutate_data(self, counter_id: str, mutation: Callable[[dict[str, Any]], Any]) -> Any:
        with self._index_lock, self._lock_for(counter_id):
            if not any(item.counter_id == counter_id for item in self.list_definitions()):
                raise KeyError(counter_id)
            storage = self._data_storage(counter_id)
            original = storage.load(expected=True)
            working = {**original, "current_stream": dict(original.get("current_stream", {})), "viewers": {str(key): {**value, "current_stream": dict(value.get("current_stream", {}))} for key, value in original.get("viewers", {}).items() if isinstance(value, dict)}}
            result = mutation(working)
            self._index_storage.require_current()
            storage.save(working)
            return result

    def delete(self, counter_id: str) -> None:
        from shared.streamhouse_runtime.store_presence import bound_inventory_for

        if bound_inventory_for(self.directory.parent) is not None:
            raise OSError("Deleting a Counter in the active Hub profile requires transactional publication.")
        counter_id = validate_counter_id(counter_id)
        with self._index_lock, self._lock_for(counter_id), guarded_pair_publication():
            definitions = self.list_definitions()
            if not any(item.counter_id == counter_id for item in definitions):
                raise KeyError(counter_id)
            storage = self._data_storage(counter_id)
            storage.load(expected=True)
            storage.require_current()
            self._index_storage.require_current()
            path = self._counter_path(counter_id)
            verify_store_inventory(path)
            backup = path.with_suffix(".json.bak")
            staged: list[tuple[Path, Path]] = []
            try:
                for source in (path, backup):
                    if source.exists():
                        destination = source.with_suffix(source.suffix + ".deleting")
                        source.replace(destination)
                        staged.append((source, destination))
            except OSError:
                for source, destination in reversed(staged):
                    if destination.exists():
                        destination.replace(source)
                raise
            try:
                self.save_definitions([item for item in definitions if item.counter_id != counter_id])
            except Exception:
                for source, destination in reversed(staged):
                    if destination.exists():
                        destination.replace(source)
                raise
            for _source, destination in staged:
                destination.unlink(missing_ok=True)
            retire_store(path)
