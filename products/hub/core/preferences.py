"""Validated preference persistence for Hub's bound profile."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock

from PySide6.QtCore import QByteArray, QSettings

from shared.streamhouse_runtime.json_store import GuardedBytesStore
from shared.streamhouse_runtime.logger import Logger
from shared.streamhouse_runtime.paths import bound_data_profile
from shared.streamhouse_runtime.qt_settings import HUB_APPLICATION_NAME, streamhouse_qsettings


_LAYOUT_HEADERS = {
    "window/main_geometry": b"\x01\xd9\xd0\xcb",
    "window/main_state": b"\x00\x00\x00\xff\x00\x00\x00\x00",
    "window/live_workspace_state": b"\x00\x00\x00\xff\x00\x00\x00\x01",
    **dict.fromkeys(
        ("window/channel_splitter", "window/memories_splitter", "window/automation_splitter"),
        b"\x00\x00\x00\xff",
    ),
}
_BOOLEANS = {
    "window/automation_routine_alphabetical",
    "integrations/music_player/auto_connect",
    "raid/open_raided_channel_in_browser",
}
_INDICES = {"window/automation_tab", "window/automation_editor_tab"}
_WIDTHS = "window/automation_variables_column_widths"
_DOCKS = "window/live_workspace_docks"


def _as_integer(value):
    if type(value) is int or (isinstance(value, str) and value.isascii() and value.isdecimal()):
        return int(value)
    raise ValueError("Invalid saved integer preference.")


def _validate_hub_preferences(values):
    for key, value in values.items():
        if key in _LAYOUT_HEADERS:
            header = _LAYOUT_HEADERS[key]
            if not isinstance(value, QByteArray) or not bytes(value).startswith(header):
                raise ValueError("Invalid saved layout preference.")
            if key == "window/main_geometry":
                # Geometry adds the screen width in v2 and a third QRect in v3.
                major = int.from_bytes(bytes(value[4:6]), "big")
                if major not in (1, 2, 3) or len(value) != {1: 46, 2: 50, 3: 66}[major]:
                    raise ValueError("Unsupported or truncated saved geometry.")
            elif key.endswith("_splitter"):
                if len(value) < 23:
                    raise ValueError("Truncated saved splitter state.")
            elif len(value) < 42:
                raise ValueError("Truncated saved dock state.")
        elif key in _BOOLEANS:
            if type(value) is not bool and value not in ("true", "false"):
                raise ValueError("Invalid saved Boolean preference.")
        elif key in _INDICES:
            if not 0 <= _as_integer(value) <= 10000:
                raise ValueError("Invalid saved tab preference.")
        elif key == _WIDTHS:
            entries = value if isinstance(value, (tuple, list)) else [value]
            if not all(0 < _as_integer(width) <= 16777215 for width in entries):
                raise ValueError("Invalid saved column widths.")
        elif key == _DOCKS:
            entries = value if isinstance(value, (tuple, list)) else [value]
            if not all(isinstance(dock, str) and dock for dock in entries):
                raise ValueError("Invalid saved dock identifiers.")
        elif key == "window/layout_mode" and value not in ("automatic", "landscape", "portrait"):
            raise ValueError("Unsupported saved orientation.")
        elif key in {"window/automation_selected_routine", "window/activity_filter"} and not isinstance(value, str):
            raise ValueError("Invalid saved text preference.")


def _ini(path: Path) -> QSettings:
    settings = QSettings(str(path), QSettings.Format.IniFormat)
    settings.setFallbacksEnabled(False)
    return settings


LEGACY_PREFERENCE_SOURCES = ("profile", "windows")


class LegacyPreferenceConflict(ValueError):
    def __init__(self, count: int) -> None:
        super().__init__(
            f"The legacy profile file and Windows settings disagree on {count} setting(s). "
            "Both originals were preserved. Relaunch with "
            "--legacy-preference-source=profile to use the profile values for conflicts, "
            "or --legacy-preference-source=windows to use the Windows values. "
            "Settings unique to either source are kept."
        )


def _migration_preference_value(key, value):
    # Native QSettings stores typed registry values; its INI backend may
    # return scalar text. Compare the known keys using their Hub types.
    if key in _INDICES:
        return _as_integer(value)
    if key in _BOOLEANS:
        return value is True or value == "true"
    if key in {_WIDTHS, _DOCKS}:
        entries = value if isinstance(value, (tuple, list)) else [value]
        return tuple(map(_as_integer, entries)) if key == _WIDTHS else tuple(entries)
    return type(value), value


def stage_legacy_preferences(
    read_native: Callable[[], QSettings], destination: Path, *, conflict_source: str | None = None,
) -> None:
    """Merge read-only native preferences with the legacy INI copy in an inactive stage."""
    if conflict_source is not None and conflict_source not in LEGACY_PREFERENCE_SOURCES:
        raise ValueError("Unknown source for conflicting legacy preferences.")

    def snapshot():
        legacy = read_native()
        values = {key: legacy.value(key) for key in legacy.allKeys()}
        if legacy.status() != QSettings.Status.NoError:
            raise ValueError("The legacy Hub preferences are not readable.")
        return values

    original = snapshot()
    _validate_hub_preferences(original)
    staged = GuardedHubPreferences(destination)
    profile = staged._values
    conflicts = {
        key for key in original.keys() & profile.keys()
        if _migration_preference_value(key, original[key])
        != _migration_preference_value(key, profile[key])
    }
    if conflicts and conflict_source is None:
        raise LegacyPreferenceConflict(len(conflicts))
    updates = {
        key: value for key, value in original.items()
        if key not in profile or (key in conflicts and conflict_source == "windows")
    }
    expected = {**profile, **updates}
    for key, value in updates.items():
        staged.setValue(key, value)
    staged.finish()
    # Read through the live owner, not through the writer's in-memory Qt cache.
    verified = GuardedHubPreferences(destination)
    if snapshot() != original:
        raise ValueError("Legacy Hub preferences changed during migration.")
    if (staged.writes_blocked or expected.keys() != verified._values.keys()
        or any(_migration_preference_value(key, value)
               != _migration_preference_value(key, verified._values[key])
               for key, value in expected.items())):
        raise ValueError("Legacy Hub preferences could not be preserved exactly.")


class GuardedHubPreferences:
    """Use Qt's INI codec on staged copies; never give it the live writable path."""

    def __init__(self, path: Path):
        self._storage = GuardedBytesStore(path, self._read)
        loaded = self._storage.load()
        self._raw, self._values = loaded if loaded is not None else (b"", {})
        self._pending = {}
        self._inflight = {}
        self._blocked = False
        self._lock = RLock()
        self._executor: ThreadPoolExecutor | None = None
        self._running = False
        self._requested = False

    @staticmethod
    def _read(raw: bytes):
        if not raw.strip():
            raise ValueError("A saved Hub preference file cannot be empty.")
        with TemporaryDirectory(prefix="hub-preferences-") as directory:
            path = Path(directory) / "settings.ini"
            path.write_bytes(raw)
            settings = _ini(path)
            settings.sync()
            values = {key: settings.value(key) for key in settings.allKeys()}
            if settings.status() != QSettings.Status.NoError:
                raise ValueError("Invalid Hub preference file.")
            _validate_hub_preferences(values)
        return raw, values

    def fileName(self) -> str:
        return str(self._storage.path)

    def value(self, key, default=None, *, type=None):
        with self._lock:
            value = self._pending.get(key, self._inflight.get(key, self._values.get(key, default)))
        if value is None:
            return default
        if type is bool and isinstance(value, str):
            return value == "true"
        if type is not None:
            return type(value)
        if key in {_WIDTHS, _DOCKS} and not isinstance(value, (list, tuple)):
            return [value]
        return value

    def setValue(self, key, value):
        with self._lock:
            if not self._blocked:
                self._pending[key] = value

    def remove(self, key):
        with self._lock:
            if not self._blocked and (key in self._pending or key in self._inflight or key in self._values):
                self._pending[key] = None

    def block_writes(self):
        with self._lock:
            if not self._blocked:
                Logger.warning("Hub preferences were not saved because the stored layout or file could not be validated.", source="DATA")
            self._blocked = True
            self._pending.clear()
            self._inflight.clear()
            self._storage.invalidate()

    def start_worker(self) -> None:
        """The live Hub queues preference I/O; startup/tests can use direct sync."""
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="HubPreferences")

    def finish(self) -> None:
        """Drain final writes after the event loop, before unlocking the profile."""
        self.sync()
        if self._executor is not None:
            self._executor.shutdown(wait=True)
            self._executor = None

    @property
    def writes_blocked(self) -> bool:
        with self._lock:
            return self._blocked

    def sync(self):
        with self._lock:
            if not self._pending or self._blocked:
                return
            self._requested = True
            if self._running:
                return
            self._running = True
            if self._executor is not None:
                self._executor.submit(self._drain)
                return
        self._drain()

    def _drain(self):
        while True:
            with self._lock:
                if self._blocked or not self._requested or not self._pending:
                    self._running = False
                    return
                self._requested = False
                snapshot, self._pending = self._pending, {}
                self._inflight = snapshot
            self._write(snapshot)

    def _write(self, snapshot):
        try:
            self._storage.require_current()
            with TemporaryDirectory(prefix="hub-preferences-") as directory:
                path = Path(directory) / "settings.ini"
                if self._raw:
                    path.write_bytes(self._raw)
                settings = _ini(path)
                for key, value in snapshot.items():
                    if value is None:
                        settings.remove(key)
                    else:
                        settings.setValue(key, value)
                settings.sync()
                if settings.status() != QSettings.Status.NoError:
                    raise OSError("Could not stage Hub preferences.")
                raw = path.read_bytes()
                # QSettings emits zero bytes when the last value is removed.
                # Keep a valid empty INI rather than deleting an established store.
                if not raw.strip():
                    raw = b"[General]\n"
                _, values = self._read(raw)
                self._storage.save(raw)
            with self._lock:
                self._raw, self._values = raw, values
                self._inflight = {}
        except (OSError, ValueError, TypeError, OverflowError, RuntimeError):
            self.block_writes()


def hub_preferences() -> QSettings | GuardedHubPreferences:
    profile = bound_data_profile()
    if profile is not None:
        return GuardedHubPreferences(profile / "hub-ui.ini")
    return streamhouse_qsettings(HUB_APPLICATION_NAME)
