"""Compatibility and inventory checks before writable Hub startup."""

from __future__ import annotations

import json
import os
import stat
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from threading import RLock, get_ident
from types import SimpleNamespace
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from shared.streamhouse_runtime.json_store import atomic_write_bytes
from shared.streamhouse_runtime.paths import DATA_DIRECTORY_ENV, DATA_DIRECTORY_NAME

if TYPE_CHECKING:
    from products.hub.core.single_instance import HubInstanceLock

PROFILE_DIRECTORY = "Streamhouse Hub Profiles"
MIGRATION_WORK_PREFIX = ".hub-profile-migration-"
MANIFEST_FILENAME = "profile.json"
STORAGE_EPOCH = 1
INVENTORY_CAPABILITY = "established-stores-v1"
TRANSACTION_CAPABILITY = "profile-transactions-v1"
PROTECTED_TRANSACTION_CAPABILITY = "profile-protected-pairs-v1"
COUNTER_RETIREMENT_CAPABILITY = "profile-counter-retirement-v1"
BASE_READER_CAPABILITIES = frozenset({"hub-profile-v1", "twitch-trigger-catalog-0.4", INVENTORY_CAPABILITY})
READER_CAPABILITIES = BASE_READER_CAPABILITIES | {
    TRANSACTION_CAPABILITY, PROTECTED_TRANSACTION_CAPABILITY, COUNTER_RETIREMENT_CAPABILITY,
}
SECRET_NAMES = frozenset({
    "twitch-token.dat", "twitch-bot-token.dat",
    "obs/password.dat", "twitch/soundboard-relay-key.dat",
})
PREFERENCE_NAME = "hub-ui.ini"

# Pass 1 admits current headers only. Public legacy inputs will be handled by
# migration, not by the old startup reset paths. Owners still own field schemas.
_HEADERS = {
    "config/settings.json": 4, "config/modules.json": 1,
    "automation/routines.json": 5, "automation/queues.json": 1,
    "automation/variables.json": 3, "automation/quick_actions.json": 2,
    "automation/core_triggers.json": 3, "automation/music_triggers.json": 1,
    "twitch/event_triggers.json": 4, "twitch/first_message_state.json": 2,
    "twitch/commands.json": 6, "twitch/external-commands.json": 1,
    "twitch/channel-information.json": 3, "twitch/soundboard.json": 1,
    "twitch/soundboard-relay.json": 1, "obs/triggers.json": 1,
    "obs/connection.json": 1, "memory/twitch_chatters.json": 9,
    "memory/twitch_activity.json": 2, "memory/stream_sessions.json": 1,
    "memory/user_groups.json": 1, "counters/index.json": 2,
}


class ProfileStartupBlocked(RuntimeError):
    """A user-facing reason for refusing writable startup."""


def _tracked_store(name: str) -> bool:
    if name in _HEADERS or name in SECRET_NAMES or name == PREFERENCE_NAME:
        return True
    parent, _, filename = name.rpartition("/")
    if parent != "counters" or not filename.endswith(".json"):
        return False
    from products.hub.counters.models import validate_counter_id
    try:
        return validate_counter_id(filename[:-5]) == filename[:-5]
    except ValueError:
        return False


class ProfileStoreInventory:
    """Record establishment before publication; retire only explicit deletions."""

    def __init__(self, root: Path, ownership: HubInstanceLock | None = None) -> None:
        self.manifest = root / MANIFEST_FILENAME
        self._ownership = ownership
        self._lock = RLock()
        self._inline_publisher: int | None = None
        self._reads_blocked = False
        self._reload()

    def _reload(self) -> None:
        self._raw = self.manifest.read_bytes()
        self._document = json.loads(self._raw)
        if "pending_transaction" in self._document:
            raise ProfileStartupBlocked("The profile has an unfinished transaction.")
        self._names = set(self._document.get("established_stores", ()))

    def authorize_restart_transaction(
        self, changes, expected_generation, *, protected_pair: str | None = None,
        retire_counter: str | None = None, apply_now: bool = False,
    ) -> bool:
        """Reserve a restore on its worker while this process still owns the profile."""
        from products.hub.core.profile_transactions import ProfileTransactionCoordinator
        from shared.streamhouse_runtime.json_store import guarded_publication, paired_publication_in_progress
        from shared.streamhouse_runtime.store_presence import bound_inventory_for

        root = self.manifest.parent
        with guarded_publication(), self._lock:
            if paired_publication_in_progress():
                raise ProfileStartupBlocked("Restore cannot be reserved during a paired store write.")
            if (bound_inventory_for(root) is not self or self._ownership is None
                or not self._ownership.acquired or self._ownership.data_root != root):
                raise ProfileStartupBlocked("Restore requires the active, exclusively owned Hub profile.")
            self._require_current()
            if profile_store_generation(root) != expected_generation:
                raise ProfileStartupBlocked("Profile stores changed while preparing Restore. No data was replaced.")
            coordinator = ProfileTransactionCoordinator(root, self._ownership, restart_inventory=self)
            reserved = coordinator.prepare(changes, protected_pair=protected_pair, retire_counter=retire_counter)
            if reserved and apply_now:
                self._reads_blocked = True
                self._inline_publisher = get_ident()
                try:
                    coordinator.publish_bound()
                    self._reload()
                    self._reads_blocked = False
                finally:
                    self._inline_publisher = None
            return bool(reserved)

    def owns_inline_publication(self) -> bool:
        return self._inline_publisher == get_ident()

    @property
    def recovery_required(self) -> bool:
        return self._reads_blocked and self._inline_publisher is None

    def verify_reader(self) -> None:
        with self._lock:
            if self._reads_blocked and not self.owns_inline_publication():
                raise OSError("Profile publication was interrupted. Reopen Hub before reading the profile.")

    def contains(self, name: str) -> bool:
        with self._lock:
            return name in self._names

    def _require_current(self) -> None:
        if self.manifest.read_bytes() != self._raw:
            raise OSError("Profile inventory changed; restart before writing.")

    def _save(self, names: set[str]) -> None:
        candidate = {
            **self._document,
            "established_stores": sorted(names),
            "required_reader_capabilities": sorted(
                set(self._document["required_reader_capabilities"]) | BASE_READER_CAPABILITIES
            ),
        }
        raw = (json.dumps(candidate, indent=2) + "\n").encode("utf-8")
        atomic_write_bytes(self.manifest, raw, before_replace=self._require_current)
        self._document, self._raw, self._names = candidate, raw, names

    def adopt_verified(self, names: set[str]) -> None:
        if names - self._names or INVENTORY_CAPABILITY not in self._document["required_reader_capabilities"]:
            self._save(self._names | names)

    @contextmanager
    def publishing(self, name: str, path: Path):
        if not _tracked_store(name):
            yield
            return
        with self._lock:
            self._require_current()
            new = name not in self._names
            if new:
                self._save(self._names | {name})
            try:
                yield
            except Exception:
                if new and not path.exists():
                    self.retire(name)
                raise

    def retire(self, name: str) -> None:
        with self._lock:
            if name in self._names:
                try:
                    (self.manifest.parent / name).lstat()
                except FileNotFoundError:
                    pass
                else:
                    raise OSError("Cannot retire a store that is still present.")
                self._save(self._names - {name})

    def verify(self, name: str) -> None:
        if _tracked_store(name):
            with self._lock:
                self._require_current()


def resolve_profile(explicit: Path | None) -> tuple[Path, Path, bool]:
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home()).expanduser()
    legacy = local.resolve() / DATA_DIRECTORY_NAME
    override = os.environ.get(DATA_DIRECTORY_ENV)
    selected = explicit if explicit is not None else Path(override) if override else None
    default = local.resolve() / PROFILE_DIRECTORY / "default"
    root = default if selected is None else selected
    root = root.expanduser().resolve()
    if any(part.casefold().startswith(MIGRATION_WORK_PREFIX) for part in root.parts):
        raise ProfileStartupBlocked("A migration work directory cannot be opened as a writable profile.")
    canonical_legacy = legacy.resolve()
    if root == canonical_legacy or root.is_relative_to(canonical_legacy) or canonical_legacy.is_relative_to(root):
        raise ProfileStartupBlocked("The selected location overlaps the legacy Hub profile.")
    if selected is None and not root.is_relative_to(local.resolve() / PROFILE_DIRECTORY):
        raise ProfileStartupBlocked("The default profile resolves outside its protected location.")
    for parent in root.parents:
        try:
            (parent / MANIFEST_FILENAME).lstat()
        except FileNotFoundError:
            continue
        raise ProfileStartupBlocked("The selected location is inside another Hub profile.")
    return root, legacy, selected is None or root == default.resolve()


def _entries(path: Path) -> list[Path]:
    try:
        return list(path.iterdir())
    except FileNotFoundError:
        return []


def _payload(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, ValueError) as error:
        raise ProfileStartupBlocked(f"{path.name} could not be read as valid JSON.") from error
    if not isinstance(value, dict):
        raise ProfileStartupBlocked(f"{path.name} has an invalid document structure.")
    return value


def _check_manifest(path: Path) -> dict:
    value = _payload(path)
    if type(value.get("storage_epoch")) is not int or value["storage_epoch"] != STORAGE_EPOCH:
        raise ProfileStartupBlocked("This Hub build does not support the profile's storage epoch.")
    required = value.get("required_reader_capabilities")
    if not isinstance(required, list) or not all(isinstance(item, str) and item for item in required):
        raise ProfileStartupBlocked("The profile's reader capability list is invalid.")
    if "hub-profile-v1" not in required or set(required) - READER_CAPABILITIES:
        raise ProfileStartupBlocked("This profile requires capabilities that this Hub build does not have.")
    if ({PROTECTED_TRANSACTION_CAPABILITY, COUNTER_RETIREMENT_CAPABILITY}.intersection(required)
        and TRANSACTION_CAPABILITY not in required):
        raise ProfileStartupBlocked("Specialized recovery requires the transaction capability.")
    names = value.get("established_stores")
    if INVENTORY_CAPABILITY in required or names is not None:
        if (INVENTORY_CAPABILITY not in required or not isinstance(names, list)
            or not all(isinstance(name, str) and _tracked_store(name) for name in names)
            or len(names) != len(set(names))):
            raise ProfileStartupBlocked("The profile's established-store inventory is invalid.")
    try:
        UUID(value["profile_id"])
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise ProfileStartupBlocked("The profile identity is missing or invalid.") from error
    if TRANSACTION_CAPABILITY in required:
        from products.hub.core.profile_transactions import validate_manifest_transaction

        validate_manifest_transaction(value)
    elif "pending_transaction" in value or "last_profile_transaction" in value:
        raise ProfileStartupBlocked("Transaction metadata has no required reader capability.")
    return value


def _profile_headers(root: Path) -> dict[str, int]:
    headers = dict(_HEADERS)
    for child in _entries(root / "counters"):
        name = child.name.removesuffix(".bak")
        if name.endswith(".json"):
            headers.setdefault(f"counters/{name}", 2)
    return headers


def profile_store_generation(root: Path) -> tuple[tuple[str, str], ...]:
    """Backup compares the exact validated source generations around staging."""
    fingerprints = []
    for relative in sorted((*_profile_headers(root), MANIFEST_FILENAME)):
        for name in (relative, relative + ".bak"):
            path = root / name
            if not path.resolve().is_relative_to(root):
                raise ProfileStartupBlocked(f"{name} points outside the protected profile.")
            try:
                content = path.read_bytes()
            except FileNotFoundError:
                continue
            fingerprints.append((name, sha256(content).hexdigest()))
    return tuple(fingerprints)


def _check_stores(root: Path) -> None:
    manifest = root / MANIFEST_FILENAME
    if manifest.exists():
        for relative in _payload(manifest).get("established_stores", ()):
            path = root / relative
            if not path.is_file() or not path.resolve().is_relative_to(root):
                raise ProfileStartupBlocked(f"Previously established store {relative} is missing or inaccessible.")
    documents: dict[str, dict] = {}
    for relative, version in _profile_headers(root).items():
        primary = root / relative
        backup = primary.with_suffix(".json.bak")
        if not primary.resolve().is_relative_to(root) or not backup.resolve().is_relative_to(root):
            raise ProfileStartupBlocked(f"{relative} points outside the protected profile.")
        for path in (primary, backup):
            try:
                value = _payload(path)
            except FileNotFoundError:
                continue
            marker = "_version" if relative == "config/settings.json" else "version"
            if type(value.get(marker)) is not int or value[marker] != version:
                raise ProfileStartupBlocked(f"{relative} has an unsupported storage version.")
            if path == primary:
                documents[relative] = value
            else:
                if relative not in documents:
                    raise ProfileStartupBlocked(f"{relative} is missing but a recovery copy exists.")
                if relative == "twitch/event_triggers.json":
                    _check_twitch_catalog(value)
    _check_core_automation(root, documents)
    _check_guarded_stores(root)


def _check_private_stores(root: Path) -> None:
    from products.hub.core.preferences import GuardedHubPreferences
    from products.hub.core.secret_store import SecretStore
    from products.hub.twitch.token_store import TwitchTokenStore

    for name in (*sorted(SECRET_NAMES), PREFERENCE_NAME):
        path = root / name
        if not path.resolve().is_relative_to(root):
            raise ProfileStartupBlocked(f"{name} points outside the protected profile.")
        try:
            if name == PREFERENCE_NAME:
                GuardedHubPreferences(path)
            elif name.startswith("twitch-"):
                TwitchTokenStore(path).load()
            else:
                SecretStore(path).load()
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            raise ProfileStartupBlocked(f"{name} could not be validated. Its contents were preserved.") from None


def _check_guarded_stores(root: Path) -> None:
    """Validate the scoped write owners before writable startup or Backup."""
    from products.hub.automation.core_triggers import CoreTriggerStore
    from products.hub.automation.custom_variables import CustomVariableStore
    from products.hub.automation.quick_actions import QuickActionStore
    from products.hub.automation.queues import AutomationQueueStore
    from products.hub.automation.routines import RoutineStore
    from products.hub.core.settings import SettingsStore
    from products.hub.counters.store import CounterStore
    from products.hub.integrations.music_triggers import MusicTriggerStore
    from products.hub.modules.settings import ModuleEnablementStore
    from products.hub.obs_service.config import ObsConfigStore
    from products.hub.obs_service.triggers import ObsTriggerStore
    from products.hub.soundboard.store import SoundboardStore
    from products.hub.soundboard.relay import SoundboardRelayConfigStore
    from products.hub.twitch.activity_history import ActivityHistoryStore
    from products.hub.twitch.automation_triggers import TwitchEventTriggerStore
    from products.hub.twitch.chatter_history import ChatterHistoryStore
    from products.hub.twitch.channel_information import ChannelInformationStore
    from products.hub.twitch.commands import TwitchCommandTriggerStore
    from products.hub.twitch.session_history import StreamSessionStore
    from products.hub.twitch.user_groups import UserGroupStore

    routine_store = RoutineStore(root / "automation/routines.json")
    queue = AutomationQueueStore(root / "automation/queues.json")
    commands = TwitchCommandTriggerStore(root / "twitch/commands.json", routine_store)
    counters = CounterStore(root / "counters")
    obs = ObsConfigStore(root / "obs/connection.json")
    relay = SoundboardRelayConfigStore(root / "twitch/soundboard-relay.json")

    def check_counters() -> None:
        for definition in counters.list_definitions():
            counters.read_data(definition.counter_id)

    checks = (
        (routine_store.path, routine_store.load),
        (queue.path, lambda: queue.load(
            required_queue_ids=(routine.queue_id for routine in routine_store.routines), initialize=False,
        )),
        (commands.path, lambda: commands.load(initialize=False)),
        (counters.index_path, check_counters),
        (obs.path, obs.load_config),
        (relay.path, relay.load_config),
        (root / "config/modules.json", lambda: ModuleEnablementStore(root / "config/modules.json")),
        *((store.path, store.load) for store in (
            SettingsStore(root / "config/settings.json"),
            CustomVariableStore(root / "automation/variables.json"),
            QuickActionStore(root / "automation/quick_actions.json"),
            CoreTriggerStore(root / "automation/core_triggers.json", routine_store),
            MusicTriggerStore(root / "automation/music_triggers.json", routine_store),
            ObsTriggerStore(root / "obs/triggers.json", routine_store),
            TwitchEventTriggerStore(root / "twitch/event_triggers.json", routine_store),
            SoundboardStore(root / "twitch/soundboard.json"),
            ChannelInformationStore(root / "twitch/channel-information.json"),
            ActivityHistoryStore(root / "memory/twitch_activity.json"),
            ChatterHistoryStore(root / "memory/twitch_chatters.json"),
            StreamSessionStore(root / "memory/stream_sessions.json"),
            UserGroupStore(root / "memory/user_groups.json"),
        )),
    )
    for path, check in checks:
        try:
            check()
        except (OSError, ValueError, TypeError, KeyError, OverflowError) as error:
            raise ProfileStartupBlocked(
                f"{path.relative_to(root).as_posix()} could not be opened safely: {error}"
            ) from error


def _check_twitch_catalog(payload: dict) -> None:
    from products.hub.twitch.automation_triggers import TWITCH_AUTOMATION_EVENT_TYPES

    triggers = payload.get("triggers")
    if not isinstance(triggers, list) or not all(isinstance(item, dict) for item in triggers):
        raise ProfileStartupBlocked("The Twitch trigger list is invalid.")
    if any(item.get("event_type") not in TWITCH_AUTOMATION_EVENT_TYPES for item in triggers):
        raise ProfileStartupBlocked("The Twitch trigger store uses an event type this Hub build does not support.")


def _check_core_automation(root: Path, documents: dict[str, dict]) -> None:
    from products.hub.automation.queues import AutomationQueueStore
    from products.hub.automation.routines import RoutineStore
    from products.hub.twitch.automation_triggers import TwitchEventTriggerStore

    twitch_data = documents.get("twitch/event_triggers.json")
    routine_data = documents.get("automation/routines.json")
    queue_data = documents.get("automation/queues.json")
    if queue_data is not None:
        try:
            AutomationQueueStore(path=root / "automation/queues.json")._parse_payload(queue_data)
        except (TypeError, ValueError, KeyError) as error:
            raise ProfileStartupBlocked("Automation queues could not be validated.") from error
    if twitch_data is not None:
        _check_twitch_catalog(twitch_data)
    if routine_data is None:
        if twitch_data is not None and twitch_data["triggers"]:
            raise ProfileStartupBlocked("Twitch trigger definitions and routine links could not be validated.")
        routines = []
    else:
        try:
            _, routines, _ = RoutineStore(path=root / "automation/routines.json")._parse_payload(routine_data)
        except (TypeError, ValueError, KeyError) as error:
            raise ProfileStartupBlocked("Automation routines could not be validated.") from error
    if twitch_data is None:
        # Do not treat a previous quarantine as a never-initialized store.
        if any(path.name.startswith("event_triggers") for path in _entries(root / "twitch/corrupt")):
            raise ProfileStartupBlocked("Twitch trigger data is missing and quarantined copies exist.")
        return
    try:
        # Call the pure parsers, never their load methods (which can publish recovery).
        owners = {routine.routine_id: routine for routine in routines}
        store = TwitchEventTriggerStore(
            path=root / "twitch/event_triggers.json", routine_store=SimpleNamespace(get=owners.get),
        )
        store._parse_payload(twitch_data)
    except (TypeError, ValueError, KeyError) as error:
        raise ProfileStartupBlocked("Twitch trigger definitions and routine links could not be validated.") from error


def admit_profile(
    root: Path, legacy: Path, is_default: bool, *, recovery_lock: HubInstanceLock | None = None,
) -> ProfileStoreInventory:
    """Caller holds the canonical profile mutex throughout preflight and use."""
    entries = _entries(root)
    manifest = root / MANIFEST_FILENAME
    if manifest in entries:
        # Inspect before reading: runtime logs, Qt settings and protected stores
        # are not all JSON. A Windows junction can redirect those writes too.
        for entry in entries:
            item = entry.lstat()
            if stat.S_ISLNK(item.st_mode) or getattr(item, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ProfileStartupBlocked(f"{entry.name} is a linked entry in the protected profile.")
        document = _check_manifest(manifest)
        if "pending_transaction" in document or recovery_lock is not None:
            from products.hub.core.profile_transactions import ProfileTransactionCoordinator

            coordinator = ProfileTransactionCoordinator(root, recovery_lock)
            if "pending_transaction" in document:
                coordinator.recover()
            elif (root / ".profile-transactions").exists():
                coordinator.cleanup()
        _check_stores(root)
        _check_private_stores(root)
        inventory = ProfileStoreInventory(root, recovery_lock)
        inventory.adopt_verified({
            name for name in (*_profile_headers(root), *SECRET_NAMES, PREFERENCE_NAME)
            if _tracked_store(name) and (root / name).is_file()
        })
        return inventory
    if entries or (is_default and _entries(legacy)):
        raise ProfileStartupBlocked(
            "Existing Hub data needs a staged upgrade. Automatic import requires the supported "
            "legacy default and an absent destination. The existing files were preserved."
        )
    atomic_write_bytes(manifest, json.dumps({
        "profile_id": str(uuid4()),
        "storage_epoch": STORAGE_EPOCH,
        "required_reader_capabilities": sorted(BASE_READER_CAPABILITIES),
        "established_stores": [],
    }, indent=2).encode("utf-8") + b"\n")
    return ProfileStoreInventory(root, recovery_lock)
