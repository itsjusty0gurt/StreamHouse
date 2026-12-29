"""Cold-profile activation for an approved, staged Alpha migration.

The sibling receipt is the commit decision. Before it exists, a candidate is
inert. Once it exists, only that exact candidate may be published. The legacy
root remains read-only and is never a recovery input after the decision.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
from collections.abc import Callable
from hashlib import file_digest
from pathlib import Path
from uuid import UUID, uuid4

from products.hub.core.profile_compatibility import (
    MANIFEST_FILENAME,
    MIGRATION_WORK_PREFIX,
    PREFERENCE_NAME,
    SECRET_NAMES,
    ProfileStartupBlocked,
    _check_manifest,
    _check_private_stores,
    _check_stores,
    _payload,
    _profile_headers,
    _tracked_store,
    admit_profile,
)
from products.hub.core.single_instance import HubInstanceLock, InstanceLockError
from shared.streamhouse_runtime.json_store import atomic_write_bytes
from shared.streamhouse_runtime.paths import bound_data_profile


def _entry(path: Path) -> os.stat_result | None:
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(entry.st_mode) or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ProfileStartupBlocked("Migration paths must not contain filesystem links.")
    return entry


def _generation(root: Path) -> dict[str, str]:
    """Hash file contents without reading large managed assets into memory."""
    result = {}
    pending = [root]
    while pending:
        directory = pending.pop()
        entry = _entry(directory)
        if entry is None or not stat.S_ISDIR(entry.st_mode):
            raise ProfileStartupBlocked("The migration profile directory is missing or invalid.")
        for path in directory.iterdir():
            entry = _entry(path)
            name = path.relative_to(root).as_posix()
            if entry is not None and stat.S_ISDIR(entry.st_mode):
                pending.append(path)
                result[name + "/"] = "directory"
            elif entry is not None and stat.S_ISREG(entry.st_mode):
                with path.open("rb") as stream:
                    result[name] = file_digest(stream, "sha256").hexdigest()
            else:
                raise ProfileStartupBlocked("A migration entry is missing or not a regular file.")
    return result


def convert_released_core_triggers(payload: object) -> dict:
    """Convert the v2 envelope shipped by every public Alpha installer."""
    from products.hub.automation.core_triggers import CoreTriggerStore

    fields = {"trigger_id", "routine_id", "event_type", "enabled", "timer_mode", "timer_minimum",
              "timer_minimum_unit", "timer_maximum", "timer_maximum_unit"}
    events = {"application.started", "application.closing", "timer"}
    if (not isinstance(payload, dict) or set(payload) != {"version", "triggers"} or type(payload["version"]) is not int
        or payload["version"] != CoreTriggerStore.LEGACY_VERSION or not isinstance(payload["triggers"], list)):
        raise ProfileStartupBlocked("The legacy Core trigger envelope is not a supported public format.")
    ids = set()
    for trigger in payload["triggers"]:
        if (not isinstance(trigger, dict) or set(trigger) != fields
            or type(trigger["enabled"]) is not bool
            or any(not isinstance(trigger[key], str) for key in fields - {"enabled"})
            or trigger["event_type"] not in events or trigger["trigger_id"] in ids):
            raise ProfileStartupBlocked("A legacy Core trigger has an unsupported or ambiguous definition.")
        ids.add(trigger["trigger_id"])
    # All v2 fields have the same meaning in v3; keep their exact values. The
    # current stage's dependency validators must still accept every link.
    return {"version": CoreTriggerStore.VERSION, "triggers": payload["triggers"]}


def stage_released_credentials(source: Path, stage: Path) -> None:
    """Retain protected bytes and role paths; never export decrypted values."""
    for name in sorted(SECRET_NAMES):
        path = source / name
        for part in path.relative_to(source).parents:
            _entry(source / part)
            _entry(stage / part)
        existing = _entry(path)
        if existing is None:
            continue
        if not stat.S_ISREG(existing.st_mode) or _entry(stage / name) is not None:
            raise ProfileStartupBlocked("A protected credential has an invalid migration path.")
        atomic_write_bytes(stage / name, path.read_bytes())
    _check_private_stores(stage)


def convert_released_chatter(payload: dict, history) -> tuple[dict, dict[str, str]]:
    """Project released v8 records into the current schema and group assignments."""
    if type(payload.get("version")) is not int:
        raise ProfileStartupBlocked("Legacy chatter history has an invalid format.")
    records, _, _, version = history._parse_payload(payload)
    if version == history.VERSION:
        return payload, {}
    if set(payload) != {"version", "chatters"}:
        raise ProfileStartupBlocked("Legacy chatter history has unrecognized fields.")
    manual, converted = {}, {}
    for user_id, record in payload["chatters"].items():
        if user_id not in records or user_id != record.get("user_id"):
            raise ProfileStartupBlocked("Legacy chatter history contains inconsistent user IDs.")
        group = record.get("manual_group", "")
        if group not in ("", "Bots", "Regulars", "Viewers"):
            raise ProfileStartupBlocked("Legacy chatter history contains an unrecognized group assignment.")
        if group:
            manual[user_id] = group
        converted[user_id] = {key: value for key, value in record.items() if key != "manual_group"}
    return {"version": history.VERSION, "chatters": converted}, manual


def stage_released_chatter(source: Path, stage: Path) -> None:
    """Project v8 manual designations without rewriting the original history."""
    from products.hub.twitch.chatter_history import ChatterHistoryStore
    from products.hub.twitch.user_groups import UserGroupService, UserGroupStore

    relative = "memory/twitch_chatters.json"
    payload = _payload(source / relative)
    history = ChatterHistoryStore(stage / relative)
    converted, manual = convert_released_chatter(payload, history)
    if payload["version"] == history.VERSION:
        atomic_write_bytes(stage / relative, (source / relative).read_bytes())
        return
    group_store = UserGroupStore(stage / "memory/user_groups.json")
    group_store.load()
    groups = UserGroupService(group_store)
    groups.apply_released_assignments(manual)
    group_store.save()
    atomic_write_bytes(stage / relative, json.dumps(converted).encode("utf-8"))


_LEGACY_DIAGNOSTIC_MARKERS = frozenset({
    "diagnostics/active-session.json",
    "diagnostics/active-session.json.bak",
})
_LEGACY_CHATTER_SAFETY = frozenset({
    "memory/twitch_chatters-v8-safety.json",
    "memory/migrations/twitch_chatters-v8-safety.json",
})
# The released JSON store writes <stem>-<UTC timestamp>-<id><suffix>.
# For a .json.bak input, Path.stem retains the .json component.
_LEGACY_TWITCH_QUARANTINE = re.compile(
    r"twitch/corrupt/(?P<stem>[a-z0-9_-]+)(?P<backup>\.json)?"
    r"-[0-9]{8}-[0-9]{6}-[0-9a-f]{8}\.(?(backup)bak|json)"
)


def _legacy_recovery_primary(relative: str, headers: dict[str, int]) -> str | None:
    if relative in _LEGACY_CHATTER_SAFETY:
        return "memory/twitch_chatters.json"
    match = _LEGACY_TWITCH_QUARANTINE.fullmatch(relative)
    if match is None:
        return None
    primary = f"twitch/{match['stem']}.json"
    return primary if primary in headers and _tracked_store(primary) else None


def stage_released_profile(
    source: Path, stage: Path, *, read_native_preferences, preference_conflict_source: str | None = None,
) -> None:
    """Build a closed, validated Alpha candidate, leaving legacy recovery data in place."""
    from products.hub.core.preferences import LegacyPreferenceConflict, stage_legacy_preferences

    headers = _profile_headers(source)
    generation = _generation(source)
    for relative in generation:
        if relative.endswith("/"):
            continue
        primary = relative.removesuffix(".bak")
        if primary in headers and _tracked_store(primary):
            if relative != primary and primary not in generation:
                raise ProfileStartupBlocked(f"{primary} is missing but a legacy recovery copy exists.")
            continue
        if relative in SECRET_NAMES or relative == PREFERENCE_NAME:
            continue
        if relative in _LEGACY_DIAGNOSTIC_MARKERS:
            continue
        recovery_primary = _legacy_recovery_primary(relative, headers)
        if recovery_primary is not None:
            # Evidence can coexist with a valid active store; it cannot replace
            # a missing store or supply records/links to the staged profile.
            if recovery_primary not in generation:
                raise ProfileStartupBlocked(f"{recovery_primary} is missing but legacy recovery evidence exists.")
            continue
        if relative.startswith(("logs/", "crashes/", "runtime/", "support/")):
            continue
        if relative.startswith("backups/") and relative.endswith(".streamhousebackup"):
            continue
        # Unknown files may contain user state or indicate a previously failed
        # load. Do not pretend a subset of such a profile is a complete upgrade.
        raise ProfileStartupBlocked("The legacy profile contains unrecognized data. Its original files were preserved.")

    admit_profile(stage, source, False)
    for relative in sorted(generation):
        primary = relative.removesuffix(".bak")
        if primary not in headers:
            continue
        if primary == "memory/twitch_chatters.json":
            # A v8 recovery copy carries group state; it cannot become a
            # stand-alone v9 backup. Keep it byte-for-byte with the old root.
            if relative == primary:
                continue
            if _payload(source / relative).get("version") == 8:
                continue
        if primary == "automation/core_triggers.json":
            payload = _payload(source / relative)
            if payload.get("version") != headers[primary]:
                payload = convert_released_core_triggers(payload)
                atomic_write_bytes(stage / relative, json.dumps(payload).encode("utf-8"))
                continue
        atomic_write_bytes(stage / relative, (source / relative).read_bytes())

    stage_released_credentials(source, stage)
    if PREFERENCE_NAME in generation:
        atomic_write_bytes(stage / PREFERENCE_NAME, (source / PREFERENCE_NAME).read_bytes())
    try:
        stage_legacy_preferences(
            read_native_preferences, stage / PREFERENCE_NAME,
            conflict_source=preference_conflict_source,
        )
    except LegacyPreferenceConflict as error:
        raise ProfileStartupBlocked(str(error)) from None
    if "memory/twitch_chatters.json" in generation:
        stage_released_chatter(source, stage)
    admit_profile(stage, source, False)


class ProfileMigration:
    """Publish a validated sibling stage without replacing a destination.

    The caller holds the destination lock, and a release-qualified builder
    supplies an entire current profile from a locked, read-only source. This
    coordinator does not decide which released data is safe to convert.
    """

    def __init__(self, ownership: HubInstanceLock) -> None:
        self.ownership = ownership
        self.root = ownership.data_root
        # Use the canonical destination identity, including on case-insensitive filesystems.
        self.work = self.root.parent / (MIGRATION_WORK_PREFIX + ownership.identity)
        self.receipt = self.work / "receipt.json"

    def _require_ownership(self) -> None:
        if not self.ownership.owned_by_current_thread or bound_data_profile() is not None:
            raise ProfileStartupBlocked("Migration requires an exclusive, unbound destination profile.")

    def _read_receipt(self) -> dict | None:
        entry = _entry(self.receipt)
        if entry is None:
            return None
        try:
            if not stat.S_ISREG(entry.st_mode):
                raise ValueError
            value = json.loads(self.receipt.read_bytes())
            if type(value["version"]) is not int or value["version"] != 1:
                raise ValueError
            UUID(value["profile_id"])
            if value["state"] == "pending":
                if (set(value) != {"version", "profile_id", "state", "stage", "files"}
                    or not re.fullmatch(r"[0-9a-f]{32}", value["stage"])
                    or not isinstance(value["files"], dict)):
                    raise ValueError
            elif value["state"] != "complete" or set(value) != {"version", "profile_id", "state"}:
                raise ValueError
        except (TypeError, ValueError, KeyError, AttributeError):
            raise ProfileStartupBlocked("The migration receipt is invalid. Recovery evidence was preserved.") from None
        return value

    def consider_default_import(
        self, legacy: Path, *, read_native_preferences=None, preference_conflict_source: str | None = None,
    ) -> None:
        """Resume before admission, or select an absent default destination once."""
        self._require_ownership()
        if _entry(self.work) is not None:
            previous = self._read_receipt()
            if previous is not None:
                self._complete(previous)
                self._cleanup_stages()
                return
            self._cleanup_stages()
        if os.name != "nt" or _entry(self.root) is not None:
            return
        if _entry(legacy) is None or not any(legacy.iterdir()):
            return
        if read_native_preferences is None:
            from PySide6.QtCore import QSettings
            from shared.streamhouse_runtime.qt_settings import HUB_APPLICATION_NAME, ORGANIZATION_NAME

            def read_native_preferences():
                return QSettings(ORGANIZATION_NAME, HUB_APPLICATION_NAME)

        self.run(legacy, lambda old, stage: stage_released_profile(
            old, stage, read_native_preferences=read_native_preferences,
            preference_conflict_source=preference_conflict_source,
        ))

    def _write_receipt(self, value: dict) -> None:
        atomic_write_bytes(self.receipt, (json.dumps(value, sort_keys=True) + "\n").encode("utf-8"))

    def _stage_marker(self, stage_id: str) -> bytes:
        return f"streamhouse-migration-stage-v1 {self.ownership.identity} {stage_id}\n".encode("ascii")

    def _cleanup_stages(self) -> None:
        """Only a positively owned, unanchored stage can be removed."""
        self._require_ownership()
        receipt = self._read_receipt()
        pending = receipt["stage"] if receipt and receipt["state"] == "pending" else None
        for marker in self.work.glob("*.owner"):
            stage_id = marker.stem
            if not re.fullmatch(r"[0-9a-f]{32}", stage_id) or stage_id == pending:
                continue
            try:
                entry = _entry(marker)
                if entry is None or not stat.S_ISREG(entry.st_mode) or marker.read_bytes() != self._stage_marker(stage_id):
                    continue
                stage = self.work / stage_id
                if _entry(stage) is not None:
                    _generation(stage)  # Reject links and special files before deleting any entries.
                    shutil.rmtree(stage)
                marker.unlink()
            except (OSError, ProfileStartupBlocked):
                from shared.streamhouse_runtime.logger import Logger

                Logger.warning("Inactive profile migration evidence could not be cleaned safely.", source="DATA")

    def _verify_destination(self, path: Path, value: dict) -> None:
        directory = _entry(path)
        manifest = _entry(path / MANIFEST_FILENAME)
        if (directory is None or not stat.S_ISDIR(directory.st_mode)
            or manifest is None or not stat.S_ISREG(manifest.st_mode)):
            raise ProfileStartupBlocked("The migrated profile identity could not be verified.")
        if _check_manifest(path / MANIFEST_FILENAME)["profile_id"] != value["profile_id"]:
            raise ProfileStartupBlocked("The migration receipt belongs to a different profile.")

    def _complete(self, value: dict) -> None:
        if value["state"] == "complete":
            if _entry(self.root) is None:
                raise ProfileStartupBlocked("The migrated profile is missing. Hub will not reimport old data or credentials.")
            self._verify_destination(self.root, value)
            return

        stage = self.work / value["stage"]
        active = _entry(self.root) is not None
        if active and _entry(stage) is not None:
            raise ProfileStartupBlocked("Migration cannot replace an existing profile. Both copies were preserved.")
        candidate = self.root if active else stage
        if _generation(candidate) != value["files"]:
            raise ProfileStartupBlocked("The committed migration candidate changed. Recovery will not overwrite it.")
        self._verify_destination(candidate, value)
        if not active:
            # The supported Alpha release platform guarantees os.rename does
            # not replace an existing destination. Do not use POSIX rename's
            # replace-empty-directory semantics as a fallback.
            if os.name != "nt":
                raise ProfileStartupBlocked("Automatic migration activation requires Windows.")
            stage.rename(self.root)
        self._write_receipt({"version": 1, "state": "complete", "profile_id": value["profile_id"]})

    def run(self, source: Path, build: Callable[[Path, Path], None]) -> None:
        """Resume a prior decision, or stage exactly one migration under both locks."""
        self._require_ownership()
        work = _entry(self.work)
        if work is not None:
            if not stat.S_ISDIR(work.st_mode):
                raise ProfileStartupBlocked("The migration work area is not a directory.")
            previous = self._read_receipt()
            if previous is not None:
                self._complete(previous)
                self._cleanup_stages()
                return
            self._cleanup_stages()
        if _entry(self.root) is not None:
            raise ProfileStartupBlocked("Migration needs an absent destination; it will not replace an existing path.")
        source = source.absolute()
        if source != source.resolve() or any(
            source.is_relative_to(path) or path.is_relative_to(source) for path in (self.root, self.work)
        ):
            raise ProfileStartupBlocked("Migration requires separate, non-redirected source and destination profiles.")
        try:
            with HubInstanceLock(source):
                initial = _generation(source)
                self.work.mkdir(parents=True, exist_ok=True)
                stage = self.work / uuid4().hex
                atomic_write_bytes(stage.with_suffix(".owner"), self._stage_marker(stage.name))
                stage.mkdir()
                build(source, stage)
                files = _generation(stage)
                profile = _check_manifest(stage / MANIFEST_FILENAME)
                if "pending_transaction" in profile:
                    raise ProfileStartupBlocked("A migration candidate cannot contain an unfinished store transaction.")
                _check_stores(stage)
                _check_private_stores(stage)
                if _generation(stage) != files or _generation(source) != initial:
                    raise ProfileStartupBlocked("The migration source or candidate changed during validation.")
                decision = {"version": 1, "state": "pending", "profile_id": profile["profile_id"],
                            "stage": stage.name, "files": files}
                self._write_receipt(decision)
                self._complete(decision)
                self._cleanup_stages()
        except InstanceLockError:
            raise ProfileStartupBlocked("Close the legacy Hub before migrating its profile.") from None
