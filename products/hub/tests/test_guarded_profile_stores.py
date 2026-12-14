import json
from dataclasses import asdict

import pytest

from products.hub.automation.custom_variables import CustomVariableStore
from products.hub.automation.routines import RoutineStore
from products.hub.core.backup import BackupComponent, BackupError, BackupManager, BackupPreset
from products.hub.core.profile_compatibility import admit_profile
from products.hub.core.settings import AppSettings, SettingsStore
from products.hub.core.single_instance import HubInstanceLock
from products.hub.counters.models import CounterDefinition
from products.hub.counters.store import CounterStore
from products.hub.obs_service.config import ObsConfigStore, ObsConnectionConfig
from products.hub.soundboard.relay import SoundboardRelayConfig, SoundboardRelayConfigStore
from products.hub.twitch.channel_information import ChannelInformation, ChannelInformationStore
from shared.streamhouse_runtime.json_store import JsonWriteBlocked
from shared.streamhouse_runtime.paths import bind_data_profile
from shared.streamhouse_runtime.store_presence import bind_store_inventory


@pytest.mark.parametrize(
    ("store_type", "save"),
    [
        (SettingsStore, lambda store: store.save(AppSettings())),
        (CustomVariableStore, lambda store: store.save()),
        (RoutineStore, lambda store: store.save()),
        (ChannelInformationStore, lambda store: store.save(ChannelInformation(schedule="Saturday"))),
    ],
)
def test_store_cannot_save_after_a_newer_generation_or_failed_reload(tmp_path, store_type, save):
    path = tmp_path / "store.json"
    store = store_type(path)
    save(store)
    save(store)
    backup = path.with_suffix(".json.bak")
    original_backup = backup.read_bytes()
    # Change the bytes without changing the schema or invalidating the JSON.
    path.write_bytes(path.read_bytes() + b"\n")
    live = path.read_bytes()
    with pytest.raises(JsonWriteBlocked):
        save(store)
    assert path.read_bytes() == live
    assert backup.read_bytes() == original_backup
    store.load()
    save(store)
    assert backup.read_bytes() == original_backup

    bad = b'{"version": 999, "_version": 999}'
    path.write_bytes(bad)
    with pytest.raises(ValueError):
        store.load()
    with pytest.raises(JsonWriteBlocked):
        save(store)
    assert path.read_bytes() == bad
    assert backup.read_bytes() == original_backup


def test_missing_established_counter_does_not_authorize_zero_replacement(tmp_path):
    store = CounterStore(tmp_path)
    counter = CounterDefinition(
        counter_id="points", display_name="Points", singular="point", plural="points",
    )
    store.create(counter)
    path = tmp_path / "points.json"
    path.unlink()
    with pytest.raises(JsonWriteBlocked):
        store.mutate_data("points", lambda data: data.update(channel_total="1"))
    with pytest.raises(JsonWriteBlocked):
        store.delete("points")
    assert not path.exists()
    assert store.list_definitions() == [counter]


@pytest.mark.parametrize(
    ("store_type", "config", "invalid"),
    [
        (ObsConfigStore, ObsConnectionConfig(), {"host": "https://invalid"}),
        (SoundboardRelayConfigStore, SoundboardRelayConfig(channel_id="123"), {"channel_id": "invalid"}),
    ],
)
def test_failed_connection_config_load_cannot_clear_paired_secret(tmp_path, monkeypatch, store_type, config, invalid):
    path = tmp_path / "connection.json"
    store = store_type(path)
    secret = store.secret_store.path
    secret.write_bytes(b"opaque credential fixture")
    monkeypatch.setattr(store.secret_store, "load", lambda: pytest.fail("must not load secret"))
    monkeypatch.setattr(store.secret_store, "save", lambda _: pytest.fail("must not change secret"))
    path.write_text(json.dumps({"version": 1, **asdict(config), **invalid}), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(ValueError):
        store.load()
    with pytest.raises(JsonWriteBlocked):
        store.save(config, "")
    assert path.read_bytes() == before
    assert secret.read_bytes() == b"opaque credential fixture"
    assert not path.with_suffix(".json.bak").exists()


@pytest.mark.parametrize("backup_type", ["manual", "safety", "automatic"])
@pytest.mark.parametrize("keep_recovery_copy", [False, True])
def test_missing_established_settings_cannot_publish_restorable_defaults(
    tmp_path, tmp_path_factory, backup_type, keep_recovery_copy,
):
    inventory = admit_profile(tmp_path, tmp_path.parent / "unused-legacy", False)
    manager = BackupManager(tmp_path)
    options = {"preset": BackupPreset.CUSTOM, "components": [BackupComponent.HUB_SETTINGS]}
    with bind_data_profile(tmp_path), bind_store_inventory(inventory):
        path = tmp_path / "config/settings.json"
        settings = SettingsStore(path)
        settings.save(AppSettings(startup_page="Logs"))
        settings.save(AppSettings(startup_page="Automation"))
        healthy = manager.create(backup_type, **options)

        private_backup = path.with_suffix(".json.bak")
        if not keep_recovery_copy:
            private_backup.unlink()
        path.unlink()
        before = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

        with pytest.raises(BackupError, match=r"config/settings\.json is missing or inaccessible"):
            manager.create(backup_type, destination=healthy, **options)
        if backup_type == "manual":
            with pytest.raises(BackupError, match=r"config/settings\.json is missing or inaccessible"):
                manager.summarize(BackupPreset.CUSTOM, [BackupComponent.HUB_SETTINGS])

        assert {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before

    destination = tmp_path_factory.mktemp("restore-profile")
    legacy = tmp_path.parent / "unused-legacy"
    target = destination / "config/settings.json"
    with HubInstanceLock(destination) as lock:
        inventory = admit_profile(destination, legacy, False, recovery_lock=lock)
        with bind_data_profile(destination), bind_store_inventory(inventory):
            SettingsStore(target).save(AppSettings(startup_page="Logs"))
            assert BackupManager(destination).restore(healthy, stage_for_restart=True).restart_required
            assert SettingsStore(target).load().startup_page == "Logs"
    with HubInstanceLock(destination) as lock:
        admit_profile(destination, legacy, False, recovery_lock=lock)
    assert SettingsStore(target).load().startup_page == "Automation"


@pytest.mark.parametrize("backup_type", ["manual", "safety", "automatic"])
@pytest.mark.parametrize("version", [999, SettingsStore.VERSION])
def test_source_change_between_staging_and_publication_retains_archive(tmp_path, monkeypatch, version, backup_type):
    admit_profile(tmp_path, tmp_path.parent / "unused-legacy", False)
    manager = BackupManager(tmp_path)
    manager.AUTOMATIC_RETENTION = 1
    path = tmp_path / "config/settings.json"
    SettingsStore(path).save(AppSettings())
    archive = manager.create(backup_type)
    prior = archive.read_bytes()
    read_archive = manager._read_archive

    def change_source_after_read(candidate):
        result = read_archive(candidate)
        if candidate.suffix == ".tmp":
            path.write_text(
                json.dumps({**asdict(AppSettings(startup_page="Logs")), "_version": version}),
                encoding="utf-8",
            )
        return result

    monkeypatch.setattr(manager, "_read_archive", change_source_after_read)
    with pytest.raises(BackupError, match="profile sources (did not validate|changed during staging)"):
        manager.create(backup_type, destination=archive)
    assert sorted(archive.parent.iterdir()) == [archive]
    assert archive.read_bytes() == prior
