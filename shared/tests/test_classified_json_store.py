import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import pytest

from shared.streamhouse_runtime.json_store import (
    GuardedJsonStore,
    JsonDependencyMismatch,
    JsonLoadState,
    JsonMigrationRequired,
    JsonWriteBlocked,
    UnsupportedJsonSchemaError,
    inspect_json_store,
)


def parse_trigger(payload):
    if not isinstance(payload, dict):
        raise TypeError("expected a trigger object")
    match payload.get("version"):
        case 3:
            raise JsonMigrationRequired("a supported old format")
        case 4:
            pass
        case _:
            raise UnsupportedJsonSchemaError("unknown version")
    if payload["event"] != "supported":
        raise UnsupportedJsonSchemaError("unsupported event in the current schema")
    if payload["routine"] != "existing":
        raise JsonDependencyMismatch("routine missing")
    return payload["routine"]


READY = b'{"version":4,"event":"supported","routine":"existing"}'


@pytest.mark.parametrize(
    ("primary_bytes", "state"),
    [
        (b'{"version":3}', JsonLoadState.MIGRATION_REQUIRED),
        (b'{"version":5}', JsonLoadState.INCOMPATIBLE),
        (b'{"version":4,"event":"new"}', JsonLoadState.INCOMPATIBLE),
        (b'{"version":4,"event":"supported","routine":"missing"}', JsonLoadState.INCONSISTENT),
        (b'{"version":4', JsonLoadState.CORRUPT),
        (b'[]', JsonLoadState.CORRUPT),
        (b'\xff', JsonLoadState.CORRUPT),
    ],
)
def test_rejected_generations_never_recover_or_quarantine(tmp_path, primary_bytes, state):
    primary = tmp_path / "events.json"
    backup = tmp_path / "events.json.bak"
    leftover = tmp_path / ".events.json.interrupted.tmp"
    primary.write_bytes(primary_bytes)
    backup.write_bytes(READY)
    leftover.write_bytes(b"retained evidence")
    before = {entry.name: entry.read_bytes() for entry in tmp_path.iterdir()}

    result = inspect_json_store(primary, parse_trigger, expected=True)

    assert result.state is state
    assert result.primary.value is None
    assert result.backup.state is JsonLoadState.READY
    assert result.backup.value == "existing"
    assert {entry.name: entry.read_bytes() for entry in tmp_path.iterdir()} == before


def test_absence_requires_no_expected_membership_or_recovery_copy(tmp_path):
    primary = tmp_path / "events.json"
    backup = tmp_path / "events.json.bak"
    assert inspect_json_store(primary, parse_trigger, expected=False).state is JsonLoadState.ABSENT
    assert inspect_json_store(primary, parse_trigger, expected=True).state is JsonLoadState.INCONSISTENT
    assert list(tmp_path.iterdir()) == []

    backup.write_bytes(READY)
    result = inspect_json_store(primary, parse_trigger, expected=False)
    assert result.state is JsonLoadState.INCONSISTENT
    assert result.primary.state is JsonLoadState.ABSENT
    assert not primary.exists()
    assert backup.read_bytes() == READY


def test_access_denial_never_becomes_absence(tmp_path):
    primary = tmp_path / "events.json"
    primary.write_bytes(READY)
    real_read = Path.read_bytes

    def read(path):
        if path == primary:
            raise PermissionError("injected")
        return real_read(path)

    with patch.object(Path, "read_bytes", autospec=True, side_effect=read):
        result = inspect_json_store(primary, parse_trigger, expected=False)

    assert result.state is JsonLoadState.UNAVAILABLE
    assert result.primary.fingerprint is None
    assert primary.read_bytes() == READY


def test_valid_primary_does_not_authorize_discard_of_incompatible_backup(tmp_path):
    primary = tmp_path / "events.json"
    backup = tmp_path / "events.json.bak"
    primary.write_bytes(READY)
    backup.write_bytes(b'{"version":5}')

    result = inspect_json_store(primary, parse_trigger, expected=True)

    assert result.state is JsonLoadState.INCOMPATIBLE
    assert result.primary.state is JsonLoadState.READY
    assert result.backup.state is JsonLoadState.INCOMPATIBLE
    assert backup.read_bytes() == b'{"version":5}'
    # The fingerprint covers the actual bytes, not just parsed equivalence.
    primary.write_text(json.dumps(json.loads(READY), indent=2), encoding="utf-8")
    assert inspect_json_store(primary, parse_trigger, expected=True).primary.fingerprint != result.primary.fingerprint


def test_guarded_save_pins_known_good_backup_and_blocks_interrupted_publication(tmp_path):
    path = tmp_path / "events.json"
    backup = path.with_suffix(".json.bak")
    store = GuardedJsonStore(path, parse_trigger)
    payload = json.loads(READY)
    assert store.load() is None
    store.save(payload)
    first = path.read_bytes()
    store.save({**payload, "revision": 2})
    assert backup.read_bytes() == first
    store.save({**payload, "revision": 3})
    before = path.read_bytes(), backup.read_bytes()
    with patch("shared.streamhouse_runtime.json_store.os.replace", side_effect=PermissionError("interrupted")):
        with pytest.raises(PermissionError, match="interrupted"):
            store.save({**payload, "revision": 4})
    assert (path.read_bytes(), backup.read_bytes()) == before
    assert before[1] == first
    assert sorted(entry.name for entry in tmp_path.iterdir()) == [path.name, backup.name]
    with pytest.raises(JsonWriteBlocked, match="Reload"):
        store.save(payload)


@pytest.mark.parametrize("changed_copy", ["primary", "backup"])
def test_guard_detects_generation_change_during_staging(tmp_path, changed_copy):
    from shared.streamhouse_runtime import json_store

    path = tmp_path / "events.json"
    backup = path.with_suffix(".json.bak")
    path.write_bytes(READY)
    backup.write_bytes(READY)
    changed = path if changed_copy == "primary" else backup
    update = READY + b"\n"
    store = GuardedJsonStore(path, parse_trigger)
    store.load()
    fsync = json_store.os.fsync

    def stage_then_change(fd):
        fsync(fd)
        changed.write_bytes(update)

    with patch.object(json_store.os, "fsync", side_effect=stage_then_change):
        with pytest.raises(JsonWriteBlocked, match="Reload"):
            store.save({**json.loads(READY), "revision": 2})
    assert changed.read_bytes() == update
    assert (backup if changed == path else path).read_bytes() == READY


def test_guard_does_not_initialize_over_interrupted_creation(tmp_path):
    path = tmp_path / "events.json"
    staged = tmp_path / ".events.json.uncommitted.tmp"
    staged.write_bytes(READY)
    store = GuardedJsonStore(path, parse_trigger)
    with pytest.raises(JsonWriteBlocked):
        store.load()
    with pytest.raises(JsonWriteBlocked):
        store.save(json.loads(READY))
    assert not path.exists()
    assert staged.read_bytes() == READY


def test_explicit_reload_cannot_reinitialize_a_known_disappeared_generation(tmp_path):
    path = tmp_path / "events.json"
    store = GuardedJsonStore(path, parse_trigger)
    store.save(json.loads(READY))
    path.unlink()  # simulate loss of the only committed generation
    with pytest.raises(JsonWriteBlocked, match="inconsistent"):
        store.load()
    with pytest.raises(JsonWriteBlocked):
        store.save(json.loads(READY))
    assert not path.exists()


def test_competing_writers_cannot_both_commit_from_the_same_generation(tmp_path):
    path = tmp_path / "events.json"
    payload = json.loads(READY)
    first = GuardedJsonStore(path, parse_trigger)
    first.save(payload)
    second = GuardedJsonStore(path, parse_trigger)
    second.load()
    start = Barrier(2, timeout=5)

    def save(store, revision):
        start.wait()
        try:
            store.save({**payload, "revision": revision})
        except JsonWriteBlocked:
            return None
        return revision

    with ThreadPoolExecutor(max_workers=2) as workers:
        attempts = [workers.submit(save, store, revision) for revision, store in enumerate((first, second), 1)]
        outcomes = [job.result(timeout=5) for job in attempts]
    assert outcomes.count(None) == 1
    winner = next(outcome for outcome in outcomes if outcome is not None)
    assert json.loads(path.read_bytes())["revision"] == winner
    assert json.loads(path.with_suffix(".json.bak").read_bytes()) == payload
