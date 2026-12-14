from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from hashlib import sha256
from pathlib import Path
from threading import RLock, local
from typing import Any, Callable, Generic, Iterable, TypeVar
from uuid import uuid4

from shared.streamhouse_runtime.logger import Logger
from shared.streamhouse_runtime.store_presence import (
    established_store, publish_store, retire_store, verify_store_inventory, verify_store_reader,
)


JsonValidator = Callable[[Any], None]
ParsedJson = TypeVar("ParsedJson")


class UnsupportedJsonSchemaError(ValueError):
    """An intentionally unsupported persisted schema, not file corruption."""


class JsonMigrationRequired(ValueError):
    """A supported input requires a staged migration before runtime use."""


class JsonDependencyMismatch(ValueError):
    """The data is valid in isolation but not against its required stores."""


class JsonLoadState(Enum):
    ABSENT = "absent"
    READY = "ready"
    MIGRATION_REQUIRED = "migration_required"
    INCOMPATIBLE = "incompatible"
    CORRUPT = "corrupt"
    UNAVAILABLE = "unavailable"
    INCONSISTENT = "inconsistent"


@dataclass(frozen=True)
class JsonGeneration(Generic[ParsedJson]):
    state: JsonLoadState
    value: ParsedJson | None = None
    fingerprint: str | None = None
    error: BaseException | None = None


@dataclass(frozen=True)
class JsonStoreInspection(Generic[ParsedJson]):
    primary: JsonGeneration[ParsedJson]
    backup: JsonGeneration[ParsedJson]
    expected: bool

    @property
    def state(self) -> JsonLoadState:
        if self.primary.state is JsonLoadState.ABSENT:
            if self.backup.state not in (JsonLoadState.ABSENT, JsonLoadState.READY):
                return self.backup.state
            if self.expected or self.backup.state is JsonLoadState.READY:
                return JsonLoadState.INCONSISTENT
        if self.primary.state is JsonLoadState.READY and self.backup.state is not JsonLoadState.ABSENT:
            return self.backup.state
        return self.primary.state


def inspect_json_store(
    path: Path, parser: Callable[[Any], ParsedJson], *, expected: bool,
    backup_parser: Callable[[Any], ParsedJson] | None = None,
) -> JsonStoreInspection[ParsedJson]:
    """Classify both generations in place. Never recover, quarantine, or grant write access.

    The caller supplies a pure parser and sets expected for known membership or
    other recovery/transaction evidence. A backup is never the live value.
    """
    path = Path(path)
    return JsonStoreInspection(
        _inspect_json_generation(path, parser),
        _inspect_json_generation(path.with_suffix(path.suffix + ".bak"), backup_parser or parser),
        expected,
    )


def _inspect_json_generation(
    path: Path, parser: Callable[[Any], ParsedJson],
) -> JsonGeneration[ParsedJson]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        # A dangling link (or a file that appeared after the read) is not an
        # invitation to initialize a new store.
        try:
            path.lstat()
        except FileNotFoundError:
            return JsonGeneration(JsonLoadState.ABSENT)
        except OSError:
            pass
        return JsonGeneration(JsonLoadState.UNAVAILABLE)
    except OSError:
        return JsonGeneration(JsonLoadState.UNAVAILABLE)

    try:
        value = parser(json.loads(raw.decode("utf-8")))
    except JsonMigrationRequired as error:
        return JsonGeneration(JsonLoadState.MIGRATION_REQUIRED, error=error)
    except UnsupportedJsonSchemaError as error:
        return JsonGeneration(JsonLoadState.INCOMPATIBLE, error=error)
    except JsonDependencyMismatch as error:
        return JsonGeneration(JsonLoadState.INCONSISTENT, error=error)
    except OSError:
        return JsonGeneration(JsonLoadState.UNAVAILABLE)
    except (TypeError, ValueError, KeyError, RecursionError, OverflowError) as error:
        return JsonGeneration(JsonLoadState.CORRUPT, error=error)
    return JsonGeneration(JsonLoadState.READY, value, sha256(raw).hexdigest())


class JsonStoreCorruptionError(ValueError):
    """A persisted JSON file could not be parsed or validated safely."""

    def __init__(self, path: Path, quarantine_path: Path | None, reason: BaseException) -> None:
        preserved = (
            f" Preserved the unreadable file as {quarantine_path.name}."
            if quarantine_path is not None
            else ""
        )
        super().__init__(f"Could not load {path.name}: {reason}.{preserved}")
        self.path = path
        self.quarantine_path = quarantine_path
        self.reason = reason


class JsonWriteBlocked(OSError):
    """The owner has no current, validated generation to write from."""


def _entries(path: Path) -> list[Path]:
    try:
        return list(path.iterdir())
    except FileNotFoundError:
        return []


def _has_recovery_evidence(path: Path) -> bool:
    names = (path.name, f"{path.name}.bak")
    return any(
        any(entry.name in {f"{name}.tmp", f"{name}.restore", f"{name}.rollback", f"{name}.deleting"}
            or (entry.name.startswith(f".{name}.") and entry.suffix == ".tmp")
            for name in names)
        for entry in _entries(path.parent)
    ) or any(
        (entry.name.startswith(f"{path.stem}-") and entry.suffix == path.suffix)
        or (entry.name.startswith(f"{path.name}-") and entry.suffix == ".bak")
        for entry in _entries(path.parent / "corrupt")
    )


def _generation(path: Path) -> str | None:
    try:
        return sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        try:
            path.lstat()
        except FileNotFoundError:
            return None
        raise JsonWriteBlocked(f"Cannot verify {path.name} in place.") from None


_GUARDED_PUBLICATION = RLock()
_PAIRED_PUBLICATION = local()


def guarded_publication():
    """Serialize a profile publication decision with cooperating store writers."""
    return _GUARDED_PUBLICATION


@contextmanager
def guarded_pair_publication():
    """Do not let a Restore reservation split a legacy synchronous store pair."""
    with _GUARDED_PUBLICATION:
        previous = getattr(_PAIRED_PUBLICATION, "active", False)
        _PAIRED_PUBLICATION.active = True
        try:
            yield
        finally:
            _PAIRED_PUBLICATION.active = previous


def paired_publication_in_progress() -> bool:
    return getattr(_PAIRED_PUBLICATION, "active", False)


class GuardedBytesStore(Generic[ParsedJson]):
    """One validated generation, without copying private data to a backup."""

    def __init__(self, path: Path, parse: Callable[[bytes], ParsedJson]) -> None:
        self.path = path
        self._parse = parse
        self._permitted = False
        self._unopened = True
        self._fingerprint: str | None = None
        self._expected = False

    def invalidate(self) -> None:
        self._permitted = self._unopened = False

    def load(self) -> ParsedJson | None:
        with _GUARDED_PUBLICATION:
            self.invalidate()
            verify_store_reader(self.path)
            try:
                raw = self.path.read_bytes()
            except FileNotFoundError:
                if (self._expected or established_store(self.path)
                    or _generation(self.path) is not None or self._has_evidence()):
                    raise JsonWriteBlocked(f"Previously established {self.path.name} is missing.")
                self._permitted = True
                return None
            except OSError:
                self._expected = True
                raise
            self._expected = True
            value = self._parse(raw)
            self._fingerprint = sha256(raw).hexdigest()
            self._permitted = True
            return value

    def require_current(self) -> None:
        if self._unopened:
            self._unopened = False
            self._permitted = (
                _generation(self.path) is None
                and not established_store(self.path)
                and not self._has_evidence()
            )
        if not self._permitted or _generation(self.path) != self._fingerprint:
            self.invalidate()
            raise JsonWriteBlocked(f"Reload {self.path.name} before writing it.")

    def _has_evidence(self) -> bool:
        return _generation(self.path.with_suffix(self.path.suffix + ".bak")) is not None or _has_recovery_evidence(self.path)

    def save(self, data: bytes) -> None:
        with _GUARDED_PUBLICATION:
            self.require_current()
            self._parse(data)
            try:
                with publish_store(self.path):
                    atomic_write_bytes(self.path, data, before_replace=self.require_current)
            except OSError:
                self.invalidate()
                raise
            self._fingerprint = sha256(data).hexdigest()
            self._expected = True

    def clear(self) -> None:
        with _GUARDED_PUBLICATION:
            self.require_current()
            if self._fingerprint is not None:
                try:
                    verify_store_inventory(self.path)
                    self.path.unlink()
                    retire_store(self.path)
                except OSError:
                    self.invalidate()
                    raise
                self._fingerprint = None
                self._expected = False


class GuardedJsonStore(Generic[ParsedJson]):
    """Owner-local permission bound to both on-disk copies; reload to renew it.

    Hub callers hold the profile's exclusive writer lock. This is not a
    multi-file transaction or protection from a non-cooperating concurrent writer.
    """

    def __init__(self, path: Path, parser: Callable[[Any], ParsedJson], *, backup_parser=None) -> None:
        self.path = path
        self.backup = path.with_suffix(path.suffix + ".bak")
        self._parse = parser
        self._backup_parser = backup_parser
        self._permit: tuple[str | None, str | None] | None = None
        self._unopened = True
        self._expected = False

    def invalidate(self) -> None:
        self._permit = None
        self._unopened = False

    def adopt_loaded_permission(self, source: GuardedJsonStore) -> None:
        """Adopt the permit alongside the exact values loaded by a detached owner."""
        if self.path != source.path or source._permit is None:
            raise ValueError("A validated generation for the same store is required.")
        self._permit = source._permit
        self._expected = source._expected
        self._unopened = False

    def loaded_generation(self) -> tuple[str | None, str | None] | None:
        return self._permit

    def load(self, *, expected: bool = False) -> ParsedJson | None:
        with _GUARDED_PUBLICATION:
            self.invalidate()
            verify_store_reader(self.path)
            return self._load(expected=expected)

    def _load(self, *, expected: bool) -> ParsedJson | None:
        self._expected = self._expected or expected or established_store(self.path)
        result = inspect_json_store(self.path, self._parse, expected=self._expected,
                                    backup_parser=self._backup_parser)
        state = result.state
        if state is JsonLoadState.ABSENT and _has_recovery_evidence(self.path):
            state = JsonLoadState.INCONSISTENT
        self._expected = state is not JsonLoadState.ABSENT
        failed_path, failure = (
            (self.path, result.primary) if result.primary.state is state
            else (self.backup, result.backup)
        )
        if state is JsonLoadState.CORRUPT:
            raise JsonStoreCorruptionError(failed_path, None, failure.error or ValueError("invalid generation"))
        if state not in (JsonLoadState.ABSENT, JsonLoadState.READY):
            if failure.error is not None:
                raise failure.error
            raise JsonWriteBlocked(f"Cannot open {self.path.name}: {state.value}.")
        self._permit = (result.primary.fingerprint, result.backup.fingerprint)
        return result.primary.value

    def require_current(self, *, check_evidence: bool = True) -> None:
        try:
            current = (_generation(self.path), _generation(self.backup))
            if self._unopened:
                self._unopened = False
                if current != (None, None) or _has_recovery_evidence(self.path) or established_store(self.path):
                    self._expected = True
                elif not self._expected:
                    self._permit = current
            if self._permit is None or current != self._permit:
                raise JsonWriteBlocked(f"Reload {self.path.name} before writing it.")
            if check_evidence and current == (None, None) and _has_recovery_evidence(self.path):
                raise JsonWriteBlocked(f"Recovery evidence exists for {self.path.name}.")
        except OSError:
            self.invalidate()
            raise

    def save(self, payload: Any) -> None:
        # Multiple owners in one process must not both pass the final check
        # against the same generation. The Hub profile lock is the OS boundary.
        with _GUARDED_PUBLICATION:
            self._save(payload)

    def _encode(self, payload: Any, parser: Callable[[Any], Any] | None = None) -> bytes:
        raw = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
        try:
            (parser or self._parse)(json.loads(raw))
        except (ValueError, TypeError, KeyError, OverflowError) as error:
            raise JsonWriteBlocked(f"Refusing an invalid save for {self.path.name}.") from error
        return raw

    def _save(self, payload: Any) -> None:
        try:
            self.require_current()
            self._publish(self._encode(payload))
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            self.invalidate()
            raise

    def _publish(self, raw: bytes) -> None:
        try:
            self.require_current()
            verify_store_inventory(self.path)
            primary, backup = self._permit  # type: ignore[misc]
            if primary is not None and backup is None:
                old = self.path.read_bytes()
                if sha256(old).hexdigest() != primary:
                    raise JsonWriteBlocked(f"{self.path.name} changed before backup.")
                atomic_write_bytes(self.backup, old, before_replace=self.require_current)
                backup = primary
                self._permit = (primary, backup)
            with publish_store(self.path):
                atomic_write_bytes(self.path, raw, before_replace=lambda: self.require_current(check_evidence=False))
            self._permit = (sha256(raw).hexdigest(), backup)
            self._expected = True
        except (OSError, ValueError, TypeError, KeyError):
            self.invalidate()
            raise


def save_guarded_json_batch(
    writes: Iterable[tuple[GuardedJsonStore, Any, Callable[[Any], Any] | None]],
) -> None:
    """Validate every write before publishing; compensate in-process I/O failures.

    A seeded backup is retained on failure. A shutdown between replacements
    still requires the profile-level transaction protocol, not automatic repair.
    """
    with guarded_pair_publication():
        prepared = []
        committed = []
        try:
            for store, payload, parser in writes:
                store.require_current()
                previous = store.path.read_bytes() if store._permit[0] is not None else None
                if previous is not None and sha256(previous).hexdigest() != store._permit[0]:
                    store.invalidate()
                    raise JsonWriteBlocked(f"{store.path.name} changed before staging.")
                prepared.append((store, store._encode(payload, parser), previous, store._permit))
            for store, raw, previous, _ in prepared:
                store._publish(raw)
                committed.append((store, previous))
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            try:
                for store, previous in reversed(committed):
                    store.require_current()
                    if previous is None:
                        store.path.unlink()
                        retire_store(store.path)
                    else:
                        atomic_write_bytes(
                            store.path, previous,
                            before_replace=lambda: store.require_current(check_evidence=False),
                        )
            finally:
                for store, _, _, permit in prepared:
                    store.invalidate()
                    current = (_generation(store.path), _generation(store.backup))
                    # Keep authority only if rollback is verified byte-for-byte.
                    # A newly seeded copy of the restored primary is safe too.
                    if current == permit or current == (permit[0], permit[0]):
                        store._permit = current
                        store._expected = current[0] is not None
            raise


def _read_and_validate(path: Path, validator: JsonValidator | None) -> Any:
    with path.open(encoding="utf-8") as source:
        payload = json.load(source)
    if validator is not None:
        validator(payload)
    return payload


def _quarantine(path: Path) -> Path | None:
    if not path.exists():
        return None
    directory = path.parent / "corrupt"
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    destination = directory / f"{path.stem}-{stamp}-{uuid4().hex[:8]}{path.suffix}"
    try:
        os.replace(path, destination)
    except OSError as error:
        Logger.error(
            f"Could not preserve unreadable local data {path.name}: {error}",
            source="DATA",
        )
        return None
    return destination


def _cleanup_stale_temps(path: Path) -> None:
    # A valid live file is always authoritative. Interrupted, uncommitted files
    # are never promoted automatically. Fresh unique temps may belong to an
    # active writer, especially until Hub gains a single-instance guard.
    cutoff = time.time() - (24 * 60 * 60)
    candidates = [*path.parent.glob(f".{path.name}.*.tmp")]
    legacy = path.with_suffix(path.suffix + ".tmp")
    if legacy.exists():
        candidates.append(legacy)
    for candidate in candidates:
        try:
            if candidate.stat().st_mtime < cutoff:
                candidate.unlink()
        except OSError:
            pass


def json_store_exists(path: Path) -> bool:
    path = Path(path)
    return path.exists() or path.with_suffix(path.suffix + ".bak").exists()


def load_json_with_backup(
    path: Path,
    *,
    validator: JsonValidator | None = None,
) -> Any:
    """Load validated JSON, preserving corrupt data and using a known-good backup.

    Validators should raise :class:`UnsupportedJsonSchemaError` for obsolete
    pre-Alpha schemas. Those inputs remain distinct from current-schema
    corruption and are left to the owning store's reset policy.
    """
    path = Path(path)
    _cleanup_stale_temps(path)
    backup_path = path.with_suffix(path.suffix + ".bak")
    try:
        return _read_and_validate(path, validator)
    except FileNotFoundError:
        if not backup_path.exists():
            raise
        recovered = _read_and_validate(backup_path, validator)
        _durable_copy(backup_path, path)
        Logger.warning(
            f"Recovered missing local data from backup: {path.name}",
            source="DATA",
        )
        return recovered
    except UnsupportedJsonSchemaError:
        raise
    except OSError:
        raise
    except (TypeError, ValueError, json.JSONDecodeError) as primary_error:
        try:
            recovered = _read_and_validate(backup_path, validator)
        except UnsupportedJsonSchemaError as backup_error:
            quarantine = _quarantine(path)
            raise JsonStoreCorruptionError(
                path, quarantine, primary_error
            ) from backup_error
        except OSError as backup_error:
            quarantine = _quarantine(path)
            raise JsonStoreCorruptionError(path, quarantine, primary_error) from backup_error
        except (TypeError, ValueError, json.JSONDecodeError) as backup_error:
            primary_quarantine = _quarantine(path)
            _quarantine(backup_path)
            raise JsonStoreCorruptionError(path, primary_quarantine, primary_error) from backup_error

        quarantine = _quarantine(path)
        Logger.warning(
            f"Recovered unreadable local data from backup: {path.name}"
            + (f"; preserved original as {quarantine.name}" if quarantine else ""),
            source="DATA",
        )
        try:
            _durable_copy(backup_path, path)
        except OSError as error:
            Logger.error(
                f"Could not restore the known-good live copy for {path.name}: {error}",
                source="DATA",
            )
        return recovered


def load_validated_json(
    path: Path,
    parser: Callable[[Any], ParsedJson],
) -> ParsedJson:
    """Load JSON and return only a completely parsed, validated store state."""
    parsed: list[ParsedJson] = []

    def validate(payload: Any) -> None:
        value = parser(payload)
        parsed.clear()
        parsed.append(value)

    load_json_with_backup(path, validator=validate)
    return parsed[0]


def _durable_copy(source: Path, destination: Path) -> None:
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=destination.parent,
            prefix=f".{destination.name}.",
            suffix=".tmp",
            delete=False,
        ) as target:
            temporary = Path(target.name)
            with source.open("rb") as current:
                shutil.copyfileobj(current, target)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, destination)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def atomic_write_bytes(
    path: Path, payload: bytes, *, before_replace: Callable[[], None] | None = None,
) -> None:
    """Durably write bytes to a same-directory temp file, then replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as destination:
            temporary = Path(destination.name)
            destination.write(payload)
            destination.flush()
            os.fsync(destination.fileno())
        if before_replace is not None:
            before_replace()
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def atomic_write_json(path: Path, payload: Any) -> None:
    """Durably serialize then atomically replace JSON, retaining one prior version."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    backup_path = path.with_suffix(path.suffix + ".bak")
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as destination:
            temporary_path = Path(destination.name)
            json.dump(payload, destination, indent=2)
            destination.write("\n")
            destination.flush()
            os.fsync(destination.fileno())

        # Prove serialization is readable before touching either durable copy.
        with temporary_path.open(encoding="utf-8") as source:
            json.load(source)

        if path.exists():
            _durable_copy(path, backup_path)
        for attempt in range(4):
            try:
                os.replace(temporary_path, path)
                temporary_path = None
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.02 * (attempt + 1))
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
