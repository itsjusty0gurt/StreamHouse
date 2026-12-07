"""Non-mutating Hub startup checks, except first admission of an empty root."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from shared.streamhouse_runtime.json_store import atomic_write_bytes
from shared.streamhouse_runtime.paths import DATA_DIRECTORY_ENV, DATA_DIRECTORY_NAME

PROFILE_DIRECTORY = "Streamhouse Hub Profiles"
MANIFEST_FILENAME = "profile.json"
STORAGE_EPOCH = 1
READER_CAPABILITIES = frozenset({"hub-profile-v1", "twitch-trigger-catalog-0.4"})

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


def resolve_profile(explicit: Path | None) -> tuple[Path, Path, bool]:
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home()).expanduser()
    legacy = (local / DATA_DIRECTORY_NAME).resolve()
    override = os.environ.get(DATA_DIRECTORY_ENV)
    selected = explicit if explicit is not None else Path(override) if override else None
    default = local.resolve() / PROFILE_DIRECTORY / "default"
    root = default if selected is None else selected
    root = root.expanduser().resolve()
    if root == legacy or root.is_relative_to(legacy) or legacy.is_relative_to(root):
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


def _check_manifest(path: Path) -> None:
    value = _payload(path)
    if type(value.get("storage_epoch")) is not int or value["storage_epoch"] != STORAGE_EPOCH:
        raise ProfileStartupBlocked("This Hub build does not support the profile's storage epoch.")
    required = value.get("required_reader_capabilities")
    if not isinstance(required, list) or not all(isinstance(item, str) and item for item in required):
        raise ProfileStartupBlocked("The profile's reader capability list is invalid.")
    if "hub-profile-v1" not in required or set(required) - READER_CAPABILITIES:
        raise ProfileStartupBlocked("This profile requires capabilities that this Hub build does not have.")
    try:
        UUID(value["profile_id"])
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise ProfileStartupBlocked("The profile identity is missing or invalid.") from error


def _check_stores(root: Path) -> None:
    headers = dict(_HEADERS)
    for child in _entries(root / "counters"):
        name = child.name.removesuffix(".bak")
        if name.endswith(".json"):
            headers.setdefault(f"counters/{name}", 2)
    documents: dict[str, dict] = {}
    for relative, version in headers.items():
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


def admit_profile(root: Path, legacy: Path, is_default: bool) -> None:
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
        _check_manifest(manifest)
        _check_stores(root)
        return
    if entries or (is_default and _entries(legacy)):
        raise ProfileStartupBlocked(
            "Existing Hub data needs a staged upgrade. This Pass 1 build does not migrate it. "
            "Keep the existing profile intact and use an empty disposable profile for testing."
        )
    atomic_write_bytes(manifest, json.dumps({
        "profile_id": str(uuid4()),
        "storage_epoch": STORAGE_EPOCH,
        "required_reader_capabilities": sorted(READER_CAPABILITIES),
    }, indent=2).encode("utf-8") + b"\n")
