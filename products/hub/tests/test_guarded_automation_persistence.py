import json

import pytest

from products.hub.automation.core_triggers import CoreTriggerStore
from products.hub.automation.routines import RoutineStore
from products.hub.core.backup import BackupError, BackupManager
from products.hub.core.profile_compatibility import admit_profile
from products.hub.integrations.music_player import MUSIC_EVENT_TRACK_CHANGED
from products.hub.integrations.music_triggers import MusicTriggerStore
from products.hub.obs_service.triggers import ObsTriggerStore
from products.hub.twitch.automation_triggers import TwitchEventTriggerStore
from shared.streamhouse_runtime.json_store import JsonWriteBlocked, UnsupportedJsonSchemaError


@pytest.mark.parametrize(
    ("factory", "event", "options"),
    [
        (CoreTriggerStore, "application.started", {}),
        (MusicTriggerStore, MUSIC_EVENT_TRACK_CHANGED, {}),
        (ObsTriggerStore, "CurrentProgramSceneChanged", {"filters": {"sceneName": "Gameplay"}}),
        (TwitchEventTriggerStore, "channel.follow", {}),
    ],
)
def test_provider_rejects_stale_or_failed_load_before_touching_routine_links(tmp_path, factory, event, options):
    path = tmp_path / "triggers.json"
    routines = RoutineStore(tmp_path / "routines.json")
    routine = routines.add("Owner")
    writer = factory(path, routines)
    saved = writer.add(routine.routine_id, event, **options)
    writer.save()
    backup = path.with_suffix(".json.bak")
    good_backup = backup.read_bytes()
    stale = factory(path, routines)
    stale.load()
    payload = json.loads(path.read_bytes())
    payload["triggers"][0]["event_type"] = "future.unsupported"
    path.write_text(json.dumps(payload), encoding="utf-8")
    before = {item.name: item.read_bytes() for item in tmp_path.iterdir() if item.is_file()}

    with pytest.raises(JsonWriteBlocked):
        stale.delete(saved.trigger_id)
    with pytest.raises(UnsupportedJsonSchemaError):
        stale.load()
    with pytest.raises(JsonWriteBlocked):
        stale.add(routine.routine_id, event, **options)

    assert {item.name: item.read_bytes() for item in tmp_path.iterdir() if item.is_file()} == before
    assert routines.get(routine.routine_id).trigger_ids == (saved.trigger_id,)
    assert backup.read_bytes() == good_backup
    assert not (tmp_path / "corrupt").exists()


def test_bad_provider_backup_blocks_archive_and_restore_for_marked_profile(tmp_path):
    admit_profile(tmp_path, tmp_path / "unused-legacy-root", False)
    routines = RoutineStore(tmp_path / "automation/routines.json")
    routine = routines.add("Track")
    path = tmp_path / "automation/music_triggers.json"
    store = MusicTriggerStore(path, routines)
    store.add(routine.routine_id, MUSIC_EVENT_TRACK_CHANGED)
    backup = path.with_suffix(".json.bak")
    payload = json.loads(path.read_bytes())
    payload["triggers"][0]["event_type"] = "future.unsupported"
    backup.write_text(json.dumps(payload), encoding="utf-8")
    manager = BackupManager(tmp_path)
    manager.automatic_directory.mkdir(parents=True)
    retained = manager.automatic_directory / ("known-good" + manager.EXTENSION)
    retained.write_bytes(b"retained archive")
    before = path.read_bytes(), backup.read_bytes()

    with pytest.raises(BackupError, match="Automatic backup blocked"):
        manager.create_daily_if_needed()
    with pytest.raises(BackupError, match="Restore blocked"):
        manager.restore(retained)

    assert (path.read_bytes(), backup.read_bytes()) == before
    assert list(manager.automatic_directory.iterdir()) == [retained]
    assert retained.read_bytes() == b"retained archive"
