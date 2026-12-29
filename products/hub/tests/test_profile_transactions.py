from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event

import pytest

from products.hub.core import profile_compatibility as compatibility
from products.hub.core import profile_transactions as transactions
from products.hub.core.backup import BackupComponent, BackupError, BackupManager, BackupPreset
from products.hub.core.settings import SettingsStore
from products.hub.core.single_instance import HubInstanceLock
from products.hub.hub_main import main
from products.hub.obs_service.config import ObsConfigStore, ObsConnectionConfig
from products.hub.soundboard.relay import SoundboardRelayConfig, SoundboardRelayConfigStore
from shared.streamhouse_runtime.paths import bind_data_profile
from shared.streamhouse_runtime.store_presence import bind_store_inventory


SETTINGS = "config/settings.json"
VARIABLES = "automation/variables.json"
ACTIONS = "automation/quick_actions.json"
MODULES = "config/modules.json"
BEFORE = b'{"_version":4,"startup_page":"Dashboard"}'
AFTER = b'{"_version":4,"startup_page":"Logs"}'
ACTION_BYTES = b'{"version":2,"button_size":"medium","actions":[]}'
MODULE_BYTES = b'{"version":1,"enabled":{}}'
NEW_VARIABLES = b'{"version":3,"global":{},"metadata":{}}'


def _snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _manifest(root: Path) -> dict:
    return json.loads((root / compatibility.MANIFEST_FILENAME).read_bytes())


def _put(root: Path, name: str, raw: bytes) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


def test_marked_backup_restore_only_applies_after_a_new_profile_session(profile):
    original = (profile / SETTINGS).read_bytes()
    known_good = (profile / (SETTINGS + ".bak")).read_bytes()
    source = profile.parent / "export-source"
    _put(source, SETTINGS, AFTER)
    _put(source, VARIABLES, NEW_VARIABLES)
    archive = BackupManager(source).create(
        preset=BackupPreset.CUSTOM,
        components=[BackupComponent.HUB_SETTINGS, BackupComponent.CUSTOM_VARIABLES],
    )
    manager = BackupManager(profile)
    with HubInstanceLock(profile) as lock:
        inventory = compatibility.admit_profile(profile, source, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            settings = SettingsStore(profile / SETTINGS)
            cached = settings.load()
            with ThreadPoolExecutor(max_workers=1) as worker:
                result = worker.submit(manager.restore, archive, create_safety=False, stage_for_restart=True).result(timeout=30)
            assert result.restart_required
            assert "pending_transaction" in _manifest(profile)
            assert (profile / SETTINGS).read_bytes() == original
            assert not (profile / VARIABLES).exists()
            assert settings.load() == cached
            with pytest.raises(OSError, match="restart"):
                settings.save(cached)
            with pytest.raises(BackupError, match="unfinished transaction"):
                manager.create("automatic")
    _interrupt(profile, VARIABLES)
    assert "pending_transaction" in _manifest(profile)
    assert (profile / SETTINGS).read_bytes() == original
    with HubInstanceLock(profile) as lock:
        compatibility.admit_profile(profile, source, False, recovery_lock=lock)
        assert "pending_transaction" not in _manifest(profile)
        assert json.loads((profile / SETTINGS).read_bytes())["startup_page"] == "Logs"
        assert (profile / VARIABLES).is_file()
        assert not transactions.ProfileTransactionCoordinator(profile, lock).recover()
    assert (profile / (SETTINGS + ".bak")).read_bytes() == known_good


def test_restore_rejects_profile_generation_changed_after_planning(profile, monkeypatch):
    source = profile.parent / "export-source"
    _put(source, SETTINGS, AFTER)
    archive = BackupManager(source).create(preset=BackupPreset.CUSTOM, components=[BackupComponent.HUB_SETTINGS])
    manager = BackupManager(profile)
    validate = manager._validate_staged
    edited = b'{"version":1,"enabled":{"streamhouse.twitch":false}}'

    def edit_after_validation(writes):
        validate(writes)
        _put(profile, MODULES, edited)

    monkeypatch.setattr(manager, "_validate_staged", edit_after_validation)
    with HubInstanceLock(profile) as lock:
        inventory = compatibility.admit_profile(profile, source, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            with pytest.raises(BackupError, match="changed while preparing Restore"):
                manager.restore(archive, create_safety=False, stage_for_restart=True)
    assert _manifest(profile).get("pending_transaction") is None
    assert (profile / MODULES).read_bytes() == edited
    assert (profile / SETTINGS).read_bytes() == BEFORE


def test_restore_on_exit_requires_successful_shutdown_and_reserves_without_writing_live(profile):
    from products.hub.ui.controllers.release_controller import ReleaseController, RestoreOnExit

    source = profile.parent / "restore-on-exit-source"
    _put(source, SETTINGS, AFTER)
    archive = BackupManager(source).create(preset=BackupPreset.CUSTOM, components=[BackupComponent.HUB_SETTINGS])
    request = RestoreOnExit(archive, (BackupComponent.HUB_SETTINGS,))
    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, source, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(owner):
            controller = ReleaseController(profile)
            before = _snapshot(profile)
            with pytest.raises(BackupError, match="only be restored on restart"):
                controller.backups.restore(archive)
            with pytest.raises(BackupError, match="could not finish saving"):
                controller.reserve_restore_after_shutdown(request, shutdown_ok=False)
            assert _snapshot(profile) == before
            assert controller.reserve_restore_after_shutdown(request, shutdown_ok=True).restart_required
            assert _manifest(profile)["pending_transaction"]
            assert (profile / SETTINGS).read_bytes() == BEFORE
    with HubInstanceLock(profile) as lock:
        compatibility.admit_profile(profile, source, False, recovery_lock=lock)
        assert json.loads((profile / SETTINGS).read_bytes())["startup_page"] == "Logs"


@pytest.mark.skipif(sys.platform != "win32", reason="Credential persistence uses Windows DPAPI")
@pytest.mark.parametrize("provider", ["obs", "relay"])
def test_restore_reservation_cannot_split_configuration_and_dpapi_write(profile, monkeypatch, provider):
    source = profile.parent / "export-source"
    _put(source, SETTINGS, AFTER)
    archive = BackupManager(source).create(preset=BackupPreset.CUSTOM, components=[BackupComponent.HUB_SETTINGS])
    manager = BackupManager(profile)
    if provider == "obs":
        store = ObsConfigStore(profile / "obs/connection.json")
        initial, replacement = ObsConnectionConfig(port=4455), ObsConnectionConfig(port=4456)
    else:
        store = SoundboardRelayConfigStore(profile / "twitch/soundboard-relay.json")
        initial, replacement = SoundboardRelayConfig(channel_id="1"), SoundboardRelayConfig(channel_id="2")

    at_credential = Event()
    resume_credential = Event()
    trying_reservation = Event()
    write_secret = store.secret_store.save
    with HubInstanceLock(profile) as lock:
        inventory = compatibility.admit_profile(profile, source, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            store.save(initial, "synthetic-initial")
            previous_generation = compatibility.profile_store_generation(profile)
            changes = [transactions.StoreChange(SETTINGS, transactions.fingerprint(BEFORE), AFTER)]

            def pause_secret(value):
                # Reentrant callers must not pass the reentrant publication lock.
                with pytest.raises(compatibility.ProfileStartupBlocked, match="paired store write"):
                    inventory.authorize_restart_transaction(changes, previous_generation)
                with pytest.raises(BackupError, match="paired store write"):
                    manager.create("automatic")
                at_credential.set()
                assert resume_credential.wait(10)
                write_secret(value)

            def reserve_stale_generation():
                trying_reservation.set()
                return inventory.authorize_restart_transaction(changes, previous_generation)

            monkeypatch.setattr(store.secret_store, "save", pause_secret)
            with ThreadPoolExecutor(max_workers=2) as workers:
                save = workers.submit(store.save, replacement, "synthetic-replacement")
                try:
                    assert at_credential.wait(10)
                    restore = workers.submit(reserve_stale_generation)
                    assert trying_reservation.wait(10)
                    assert not restore.done()
                    assert "pending_transaction" not in _manifest(profile)
                finally:
                    resume_credential.set()
                save.result(timeout=10)
                with pytest.raises(compatibility.ProfileStartupBlocked, match="changed while preparing Restore"):
                    restore.result(timeout=10)
            assert store.load() == (replacement, "synthetic-replacement")
            assert manager.restore(archive, create_safety=False, stage_for_restart=True).restart_required
            with pytest.raises(OSError, match="restart"):
                store.save(initial, "synthetic-initial")
            assert store.load() == (replacement, "synthetic-replacement")
    with HubInstanceLock(profile) as lock:
        compatibility.admit_profile(profile, source, False, recovery_lock=lock)
    assert store.load() == (replacement, "synthetic-replacement")


def test_only_one_concurrent_reservation_can_anchor_a_generation(profile):
    start = Barrier(2, timeout=10)
    candidates = (AFTER, b'{"_version":4,"startup_page":"Automation"}')
    with HubInstanceLock(profile) as lock:
        inventory = compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            generation = compatibility.profile_store_generation(profile)

            def attempt(replacement):
                start.wait()
                try:
                    return replacement if inventory.authorize_restart_transaction([
                        transactions.StoreChange(SETTINGS, transactions.fingerprint(BEFORE), replacement),
                    ], generation) else None
                except OSError as error:
                    assert "restart" in str(error)
                    return None

            with ThreadPoolExecutor(max_workers=2) as workers:
                winner, = (result for result in workers.map(attempt, candidates) if result is not None)
            assert (profile / SETTINGS).read_bytes() == BEFORE
    with HubInstanceLock(profile) as lock:
        compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        assert (profile / SETTINGS).read_bytes() == winner
        assert not transactions.ProfileTransactionCoordinator(profile, lock).recover()


def test_portable_routine_reservation_recovers_links_before_admission(profile):
    from products.hub.automation.core_triggers import CoreTriggerStore
    from products.hub.automation.routines import RoutineStore
    from products.hub.automation.tasks import TaskRegistry
    from products.hub.automation.transfer import FORMAT, VERSION, reserve_routine_import

    routine_file = "automation/routines.json"
    trigger_file = "automation/core_triggers.json"
    payload = {"format": FORMAT, "version": VERSION, "routine": {"name": "Portable fixture"},
               "triggers": {"core": [{"event_type": "application.started"}]}}
    with HubInstanceLock(profile) as lock:
        inventory = compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            with ThreadPoolExecutor(max_workers=1) as worker:
                imported = worker.submit(reserve_routine_import, payload, profile_root=profile,
                                         group_id="", task_registry=TaskRegistry()).result(timeout=30)
            assert not (profile / routine_file).exists()
            assert not (profile / trigger_file).exists()
            assert "pending_transaction" in _manifest(profile)
    _interrupt(profile, trigger_file)
    assert (profile / trigger_file).is_file() and not (profile / routine_file).exists()
    with pytest.raises(BackupError, match="unfinished transaction"):
        BackupManager(profile).create("automatic")
    with HubInstanceLock(profile) as lock:
        compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        routines = RoutineStore(profile / routine_file)
        definition, = routines.load()
        trigger, = CoreTriggerStore(profile / trigger_file, routines).load()
        assert definition.routine_id == imported.routine_id == trigger.routine_id
        assert definition.trigger_ids == imported.trigger_ids == (trigger.trigger_id,)
        assert not transactions.ProfileTransactionCoordinator(profile, lock).recover()


def test_portable_routine_reservation_rejects_a_stale_destination(profile, monkeypatch):
    from products.hub.automation.tasks import TaskRegistry
    from products.hub.automation.transfer import FORMAT, VERSION, reserve_routine_import

    payload = {"format": FORMAT, "version": VERSION, "routine": {"name": "Portable fixture"},
               "triggers": {"core": [{"event_type": "application.started"}]}}
    with HubInstanceLock(profile) as lock:
        inventory = compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        authorize = inventory.authorize_restart_transaction

        def modify_destination(changes, expected_generation):
            _put(profile, MODULES, MODULE_BYTES + b"\n")
            return authorize(changes, expected_generation)

        monkeypatch.setattr(inventory, "authorize_restart_transaction", modify_destination)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            with pytest.raises(compatibility.ProfileStartupBlocked, match="changed while preparing"):
                reserve_routine_import(payload, profile_root=profile, group_id="", task_registry=TaskRegistry())
    assert (profile / MODULES).read_bytes() == MODULE_BYTES + b"\n"
    assert "pending_transaction" not in _manifest(profile)
    assert not (profile / "automation/routines.json").exists()


def test_live_portable_import_adopts_group_routine_and_trigger_together(profile):
    from products.hub.automation.core_triggers import CoreTriggerStore
    from products.hub.automation.routines import RoutineStore
    from products.hub.automation.tasks import TaskRegistry
    from products.hub.automation.transfer import FORMAT, VERSION, publish_automation_edit, reserve_routine_import

    routines = RoutineStore(profile / "automation/routines.json")
    core = CoreTriggerStore(profile / "automation/core_triggers.json", routines)
    payload = {"format": FORMAT, "version": VERSION, "routine": {"name": "Portable fixture"},
               "triggers": {"core": [{"event_type": "application.started"}]}}
    with HubInstanceLock(profile) as lock:
        inventory = compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            published = publish_automation_edit(profile, lambda: reserve_routine_import(
                payload, profile_root=profile, group_name="Imported group", task_registry=TaskRegistry(), apply_now=True,
            ), ("core_store",))
            routine = published.adopt(routines, core_store=core)
            assert routines.get_group(routine.group_id).name == "Imported group"
            assert core.get(routine.trigger_ids[0]).routine_id == routine.routine_id
            assert "pending_transaction" not in _manifest(profile)


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    root = tmp_path / "profile"
    legacy = tmp_path / "unused-legacy"
    with HubInstanceLock(root):
        compatibility.admit_profile(root, legacy, False)
        _put(root, SETTINGS, BEFORE)
        _put(root, SETTINGS + ".bak", BEFORE)
        _put(root, ACTIONS, ACTION_BYTES)
        _put(root, MODULES, MODULE_BYTES)
        compatibility.admit_profile(root, legacy, False)
    return root


_INTERRUPT = """
import json, os, sys
from pathlib import Path
from products.hub.core import profile_transactions as t
from products.hub.core.single_instance import HubInstanceLock
root, boundary = Path(sys.argv[1]), sys.argv[2]
write = t.atomic_write_bytes
unlink = Path.unlink
rename = Path.rename

def interrupt_write(path, data, **options):
    write(path, data, **options)
    phase = path.relative_to(root).as_posix()
    if phase == "profile.json":
        phase = "committed" if "pending_transaction" in json.loads(data) else "completed"
    elif phase.endswith(".owner"):
        phase = "owned"
    if phase == boundary:
        os._exit(71)

def interrupt_unlink(path, *args, **kwargs):
    unlink(path, *args, **kwargs)
    if path.is_relative_to(root) and path.relative_to(root).as_posix() == boundary:
        os._exit(71)
    if path == root / "automation/quick_actions.json" and boundary == "deleted":
        os._exit(71)
    if path.parent.name == t.JOURNAL_DIRECTORY and path.suffix == ".json" and boundary == "pruned":
        os._exit(71)

def interrupt_rename(path, target):
    result = rename(path, target)
    if path.suffix == ".preparing" and boundary == "prepared":
        os._exit(71)
    return result

t.atomic_write_bytes = interrupt_write
Path.unlink = interrupt_unlink
Path.rename = interrupt_rename
with HubInstanceLock(root) as lock:
    coordinator = t.ProfileTransactionCoordinator(root, lock)
    if "pending_transaction" in json.loads((root / "profile.json").read_bytes()):
        coordinator.recover()
    else:
        coordinator.commit([
            t.StoreChange("automation/variables.json", None, b'{"version":3,"global":{},"metadata":{}}'),
            t.StoreChange("automation/quick_actions.json", t.fingerprint((root / "automation/quick_actions.json").read_bytes()), None),
            t.StoreChange("config/settings.json", t.fingerprint((root / "config/settings.json").read_bytes()),
                          b'{"_version":4,"startup_page":"Logs"}'),
        ])
"""


def _interrupt(root: Path, boundary: str) -> None:
    child = subprocess.run(
        [sys.executable, "-c", _INTERRUPT, str(root), boundary],
        cwd=Path(__file__).resolve().parents[3], capture_output=True, text=True, timeout=30,
    )
    assert child.returncode == 71, child.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="Credential persistence uses Windows DPAPI")
@pytest.mark.parametrize("provider", ["obs", "relay"])
@pytest.mark.parametrize("deleting", [False, True])
@pytest.mark.parametrize("boundary", ["configuration", "credential", "completed"])
def test_protected_pair_recovers_replacement_and_explicit_deletion(profile, provider, deleting, boundary):
    if provider == "obs":
        config, secret, factory = "obs/connection.json", "obs/password.dat", ObsConfigStore
        before, after = ObsConnectionConfig(port=4455), ObsConnectionConfig(port=4456)
    else:
        config, secret, factory = "twitch/soundboard-relay.json", "twitch/soundboard-relay-key.dat", SoundboardRelayConfigStore
        before, after = SoundboardRelayConfig(channel_id="1"), SoundboardRelayConfig(channel_id="2")
    legacy = profile.parent / "unused-legacy"
    old_value = "synthetic-first-value"
    new_value = "" if deleting else "synthetic-next-value"
    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(owner):
            store = factory(profile / config)
            store.save(before, old_value)
            store.save(before, old_value)
            established = (profile / secret).read_bytes()
            backup = (profile / (config + ".bak")).read_bytes()
            original = (profile / config).read_bytes()
            with ThreadPoolExecutor(max_workers=1) as worker:
                assert worker.submit(store.reserve_save, after, new_value).result(timeout=30)
            assert (profile / config).read_bytes() == original
            assert (profile / secret).read_bytes() == established
            anchor = _manifest(profile)["pending_transaction"]
            assert compatibility.PROTECTED_TRANSACTION_CAPABILITY in _manifest(profile)["required_reader_capabilities"]
            journal = json.loads((profile / transactions.JOURNAL_DIRECTORY / (anchor["id"] + ".json")).read_bytes())
            prior, replacement = journal["changes"][secret]
            assert prior == transactions.fingerprint(established)
            assert (replacement is None) == deleting
            if replacement is not None:
                assert new_value.encode() not in transactions._unpack(replacement)
            with pytest.raises(BackupError, match="unfinished transaction"):
                BackupManager(profile).create("automatic")

    _interrupt(profile, {"configuration": config, "credential": secret}.get(boundary, boundary))
    with HubInstanceLock(profile) as lock:
        compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        assert factory(profile / config).load() == (after, new_value)
        assert (profile / secret).exists() != deleting
        assert (secret in _manifest(profile)["established_stores"]) != deleting
        assert not transactions.ProfileTransactionCoordinator(profile, lock).recover()
    assert (profile / (config + ".bak")).read_bytes() == backup
    assert not list((profile / transactions.JOURNAL_DIRECTORY).glob("*.json"))


@pytest.mark.skipif(sys.platform != "win32", reason="Credential persistence uses Windows DPAPI")
def test_unprotected_or_cross_role_images_cannot_reserve_a_pair(profile):
    legacy = profile.parent / "unused-legacy"
    config = "obs/connection.json"
    secret = "obs/password.dat"
    payload = b'{"version":1,"host":"127.0.0.1","port":4456}'
    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(owner):
            generation = compatibility.profile_store_generation(profile)
            configuration = transactions.StoreChange(config, None, payload)
            invalid = transactions.StoreChange(secret, None, b"not DPAPI")
            with pytest.raises(transactions.TransactionBlocked, match="ineligible"):
                owner.authorize_restart_transaction([configuration, invalid], generation)
            with pytest.raises(transactions.TransactionBlocked, match="exact registered"):
                owner.authorize_restart_transaction([configuration, transactions.StoreChange(
                    "twitch/soundboard-relay-key.dat", None, b"not DPAPI",
                )], generation, protected_pair=config)
            with pytest.raises(transactions.TransactionBlocked, match="valid protected credential"):
                owner.authorize_restart_transaction([configuration, invalid], generation, protected_pair=config)
            assert compatibility.profile_store_generation(profile) == generation
            assert not (profile / secret).exists()
            assert "pending_transaction" not in _manifest(profile)


@pytest.mark.skipif(sys.platform != "win32", reason="Credential persistence uses Windows DPAPI")
def test_protected_recovery_refuses_a_valid_but_unexpected_credential_generation(profile):
    legacy = profile.parent / "unused-legacy"
    store = ObsConfigStore(profile / "obs/connection.json")
    before, after = ObsConnectionConfig(port=4455), ObsConnectionConfig(port=4456)
    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(owner):
            store.save(before, "synthetic-first")
            configuration = store.path.read_bytes()
            assert store.reserve_save(after, "synthetic-next")
    changed = store.secret_store._protect("synthetic-independent-write")
    store.secret_store.path.write_bytes(changed)
    with HubInstanceLock(profile) as lock:
        with pytest.raises(transactions.TransactionBlocked, match="unexpected generation"):
            compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
    assert store.path.read_bytes() == configuration
    assert store.secret_store.path.read_bytes() == changed
    assert "pending_transaction" in _manifest(profile)


@pytest.mark.parametrize("boundary", ["automation/routines.json", "twitch/channel-information.json", "twitch/commands.json"])
def test_managed_social_reservation_recovers_related_stores(profile, boundary):
    from products.hub.automation.routines import RoutineStore
    from products.hub.twitch.channel_information import ChannelInformation, ChannelInformationStore
    from products.hub.twitch.commands import TwitchCommandTriggerStore

    legacy = profile.parent / "unused-legacy"
    routine_path = profile / "automation/routines.json"
    command_path = profile / "twitch/commands.json"
    information_path = profile / "twitch/channel-information.json"
    url = "https://example.invalid/community"
    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(owner):
            routines = RoutineStore(routine_path)
            routines.load()
            commands = TwitchCommandTriggerStore(command_path, routines)
            commands.load(initialize=False)
            information = ChannelInformationStore(information_path)
            information.load()
            ChannelInformationStore(information_path).save(ChannelInformation(schedule="Newer unrelated setting"))
            prior_information = information_path.read_bytes()
            with ThreadPoolExecutor(max_workers=1) as worker:
                worker.submit(commands.commit_social, information, "discord", url, True,
                              stage_for_restart=True).result(timeout=30)
            assert not routine_path.exists() and not command_path.exists()
            assert information_path.read_bytes() == prior_information
            assert not routines.routines and not commands.triggers and not information.snapshot().social_links["discord"].url
    _interrupt(profile, boundary)
    with HubInstanceLock(profile) as lock:
        compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        routines = RoutineStore(routine_path)
        routines.load()
        commands = TwitchCommandTriggerStore(command_path, routines)
        commands.load(initialize=False)
        restored = ChannelInformationStore(information_path).load()
        assert restored.social_links["discord"].url == url
        assert restored.schedule == "Newer unrelated setting"
        assert commands.default("discord") is not None
        for command in commands.triggers:
            assert command.trigger_id in routines.get(command.routine_id).trigger_ids
        assert not transactions.ProfileTransactionCoordinator(profile, lock).recover()


def test_queue_retirement_and_reassignment_recover_together(profile):
    from products.hub.automation.models import DEFAULT_AUTOMATION_QUEUE_ID
    from products.hub.automation.queues import AutomationQueueStore
    from products.hub.automation.routines import RoutineStore

    legacy = profile.parent / "unused-legacy"
    routines = RoutineStore(profile / "automation/routines.json")
    queues = AutomationQueueStore(profile / "automation/queues.json")
    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(owner):
            custom = queues.add("Fixture queue")
            linked = routines.add("Fixture routine", queue_id=custom.queue_id)
            other = RoutineStore(routines.path)
            other.load()
            other.update(linked.routine_id, name="Updated before reservation")
            assert queues.reserve_delete(custom.queue_id, routines)
            assert queues.get(custom.queue_id) is not None
            assert routines.get(linked.routine_id).queue_id == custom.queue_id
    _interrupt(profile, "automation/queues.json")
    with HubInstanceLock(profile) as lock:
        compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        routines.load()
        queues.load(required_queue_ids=(routine.queue_id for routine in routines.routines))
        assert queues.get(custom.queue_id) is None
        assert routines.get(linked.routine_id).queue_id == DEFAULT_AUTOMATION_QUEUE_ID
        assert routines.get(linked.routine_id).name == "Updated before reservation"
        assert not transactions.ProfileTransactionCoordinator(profile, lock).recover()


def test_counter_creation_recovers_definition_and_values_together(profile):
    from products.hub.counters.models import CounterDefinition
    from products.hub.counters.store import CounterStore

    legacy = profile.parent / "unused-legacy"
    counter = CounterDefinition(counter_id="points", display_name="Points", singular="point", plural="points")
    counters = CounterStore(profile / "counters")
    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(owner):
            assert counters.reserve_create(counter)
            assert not (profile / "counters/index.json").exists()
            assert not (profile / "counters/points.json").exists()
    _interrupt(profile, "counters/index.json")
    with HubInstanceLock(profile) as lock:
        compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        assert counters.list_definitions() == [counter]
        assert counters.read_data("points")["channel_total"] == "0"
        assert not transactions.ProfileTransactionCoordinator(profile, lock).recover()


@pytest.mark.parametrize("boundary", ["artifact", "counters/index.json", "counters/points.json", "counters/points.json.bak", "completed"])
def test_counter_retirement_keeps_both_generations(profile, boundary):
    from products.hub.counters.models import CounterDefinition
    from products.hub.counters.store import CounterStore

    legacy = profile.parent / "unused-legacy"
    counter = CounterDefinition(counter_id="points", display_name="Points", singular="point", plural="points")
    counters = CounterStore(profile / "counters")
    value = profile / "counters/points.json"
    backup = value.with_suffix(".json.bak")
    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(owner):
            counters.create(counter)
            counters.mutate_data("points", lambda payload: payload.update(
                channel_total="3", viewers={"789": {"total": "3", "current_stream": {"value": "0"}}},
            ))
            original, original_backup = value.read_bytes(), backup.read_bytes()
            assert counters.reserve_delete("points")
            assert counters.list_definitions() == [counter]
            assert value.read_bytes() == original and backup.read_bytes() == original_backup
            relative = f'{transactions.COUNTER_RECOVERY_DIRECTORY}/{_manifest(profile)["pending_transaction"]["id"]}.json'
    _interrupt(profile, relative if boundary == "artifact" else boundary)
    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        assert counters.list_definitions() == []
        assert not value.exists() and not backup.exists()
        archive = json.loads((profile / relative).read_bytes())
        assert transactions._unpack(archive["value"]) == original
        assert transactions._unpack(archive["recovery_copy"]) == original_backup
        assert archive["definition"]["counter_id"] == "points"
        assert not transactions.ProfileTransactionCoordinator(profile, lock).recover()
        with bind_data_profile(profile), bind_store_inventory(owner):
            counters.create(counter)
            assert counters.read_data("points")["channel_total"] == "0"
            assert BackupManager(profile).scrub_viewer("789") >= 1
            archive = json.loads((profile / relative).read_bytes())
            assert "789" not in json.loads(transactions._unpack(archive["value"]))["viewers"]
            assert transactions._unpack(archive["recovery_copy"]) == original_backup


@pytest.mark.parametrize("provider,event,definition", [
    ("core", "application.started", "automation/core_triggers.json"),
    ("twitch", "channel.follow", "twitch/event_triggers.json"),
    ("obs", "CurrentProgramSceneChanged", "obs/triggers.json"),
    ("music", "track.changed", "automation/music_triggers.json"),
])
def test_provider_add_and_delete_reserve_definition_and_link_together(profile, provider, event, definition):
    from products.hub.automation.routines import RoutineStore
    from products.hub.automation.transfer import reserve_provider_edit

    legacy = profile.parent / "unused-legacy"
    routine_path = profile / "automation/routines.json"
    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(owner):
            routine = RoutineStore(routine_path).add("Provider fixture")
            trigger = reserve_provider_edit(profile, provider, "add", routine.routine_id, event)
            assert not (profile / definition).exists()
    _interrupt(profile, min(definition, "automation/routines.json"))
    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        stored, = RoutineStore(routine_path).load()
        assert stored.routine_id == routine.routine_id
        assert stored.trigger_ids == (trigger.trigger_id,)
        assert json.loads((profile / definition).read_bytes())["triggers"][0]["trigger_id"] == trigger.trigger_id
        with bind_data_profile(profile), bind_store_inventory(owner):
            assert reserve_provider_edit(profile, provider, "delete", trigger.trigger_id)
    _interrupt(profile, min(definition, "automation/routines.json"))
    with HubInstanceLock(profile) as lock:
        compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        stored, = RoutineStore(routine_path).load()
        assert stored.routine_id == routine.routine_id and stored.trigger_ids == ()
        assert json.loads((profile / definition).read_bytes())["triggers"] == []
        assert not transactions.ProfileTransactionCoordinator(profile, lock).recover()


@pytest.mark.parametrize("interrupt", [False, True])
def test_live_provider_publication_refreshes_or_blocks_readers(profile, monkeypatch, interrupt):
    from products.hub.automation.routines import RoutineStore
    from products.hub.automation.transfer import reserve_provider_edit

    legacy = profile.parent / "unused-legacy"
    routines = RoutineStore(profile / "automation/routines.json")
    definition = profile / "automation/core_triggers.json"
    write = transactions.atomic_write_bytes

    def fail_after_first_write(path, content, **kwargs):
        write(path, content, **kwargs)
        if path == definition:
            raise OSError("injected target publication failure")

    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(owner):
            routine = routines.add("Live provider fixture")
            if interrupt:
                monkeypatch.setattr(transactions, "atomic_write_bytes", fail_after_first_write)
            with ThreadPoolExecutor(max_workers=1) as worker:
                result = worker.submit(reserve_provider_edit, profile, "core", "add", routine.routine_id,
                                       "application.started", apply_now=True)
                if interrupt:
                    with pytest.raises(OSError, match="injected target"):
                        result.result(timeout=30)
                    with pytest.raises(OSError, match="before reading"):
                        routines.load()
                    with pytest.raises(BackupError, match="unfinished transaction"):
                        BackupManager(profile).create()
                else:
                    trigger = result.result(timeout=30)
                    with pytest.raises(OSError):
                        routines.save()
                    assert routines.load()[0].trigger_ids == (trigger.trigger_id,)
                    settings = SettingsStore(profile / SETTINGS)
                    settings.save(settings.load())
                    assert "pending_transaction" not in _manifest(profile)
    monkeypatch.setattr(transactions, "atomic_write_bytes", write)
    with HubInstanceLock(profile) as lock:
        compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        definition_id = json.loads(definition.read_bytes())["triggers"][0]["trigger_id"]
        assert routines.load()[0].trigger_ids == (definition_id,)


@pytest.mark.parametrize("boundary", ["automation/routines.json", "twitch/commands.json", "completed"])
def test_command_removal_keeps_routine_and_unrelated_trigger_after_recovery(profile, boundary):
    from products.hub.automation.routines import RoutineStore
    from products.hub.automation.transfer import reserve_provider_edit
    from products.hub.twitch.commands import TwitchCommandTriggerStore

    legacy = profile.parent / "unused-legacy"
    routines = RoutineStore(profile / "automation/routines.json")
    command_path = profile / "twitch/commands.json"
    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(owner):
            first = reserve_provider_edit(profile, "commands", "add", "first", apply_now=True)
            other = reserve_provider_edit(profile, "commands", "add", "other", apply_now=True)
            assert reserve_provider_edit(profile, "commands", "delete", first.trigger_id, delete_routine=False)
            assert {item.trigger_id for item in TwitchCommandTriggerStore(command_path, routines).load(initialize=False)} == {
                first.trigger_id, other.trigger_id,
            }
    _interrupt(profile, boundary)
    with HubInstanceLock(profile) as lock:
        compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        assert {item.trigger_id for item in TwitchCommandTriggerStore(command_path, routines).load(initialize=False)} == {
            other.trigger_id,
        }
        routines.load()
        assert routines.get(first.routine_id).trigger_ids == ()
        assert routines.get(other.routine_id).trigger_ids == (other.trigger_id,)
        assert not transactions.ProfileTransactionCoordinator(profile, lock).recover()


def test_live_counter_retirement_permits_normal_edits_after_publication(profile):
    from products.hub.counters.models import CounterDefinition
    from products.hub.counters.store import CounterStore

    legacy = profile.parent / "unused-legacy"
    store = CounterStore(profile / "counters")
    one = CounterDefinition(counter_id="one", display_name="One", singular="point", plural="points")
    two = CounterDefinition(counter_id="two", display_name="Two", singular="point", plural="points")
    with HubInstanceLock(profile) as lock:
        inventory = compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            store.create(one)
            store.create(two)
            original_two = (profile / "counters/two.json").read_bytes()
            with ThreadPoolExecutor(max_workers=1) as worker:
                assert worker.submit(store.reserve_delete, "one", apply_now=True).result(timeout=30)
            assert store.list_definitions() == [two]
            assert (profile / "counters/two.json").read_bytes() == original_two
            store.update_definition(two.updated(display_name="Renamed"))
            assert store.list_definitions()[0].display_name == "Renamed"
            assert "pending_transaction" not in _manifest(profile)


def test_counter_editor_publishes_and_reselects_only_remaining_counters(profile, monkeypatch):
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
    from products.hub.counters.models import CounterDefinition
    from products.hub.counters.service import CounterService
    from products.hub.counters.store import CounterStore
    from products.hub.ui.counters_page import CountersPage
    from products.hub.ui.profile_publication import ProfilePublication

    app = QApplication.instance() or QApplication([])
    owner = QWidget()
    publication = ProfilePublication(owner.close, owner)
    with HubInstanceLock(profile) as lock:
        inventory = compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            store = CounterStore(profile / "counters")
            for name in ("one", "two"):
                store.create(CounterDefinition(counter_id=name, display_name=name, singular="point", plural="points"))
            page = CountersPage(CounterService(store), lambda: "", parent=owner, publication=publication)
            page._select_counter("one")
            monkeypatch.setattr(QMessageBox, "warning", lambda *_: QMessageBox.StandardButton.Yes)
            observed = []
            page.counters_changed.connect(lambda: observed.append([item.counter_id for item in store.list_definitions()]))
            monkeypatch.setattr(QMessageBox, "critical", lambda *args: observed.append(args[2]))
            loop = QEventLoop()
            publication.busy_changed.connect(lambda busy: None if busy else loop.quit())
            page._delete()
            assert not page.isEnabled()
            QTimer.singleShot(5000, loop, loop.quit)
            loop.exec()
            publication.finish_after_event_loop()
            assert observed == [["two"]]
            assert page.isEnabled()
            assert not (profile / "counters/one.json").exists()
            owner.close()
    app.processEvents()


def test_provider_cache_handoff_carries_models_and_write_permits(profile):
    from products.hub.automation.core_triggers import CoreTriggerStore
    from products.hub.automation.routines import RoutineStore
    from products.hub.automation.transfer import publish_automation_edit, reserve_provider_edit

    routines = RoutineStore(profile / "automation/routines.json")
    core = CoreTriggerStore(profile / "automation/core_triggers.json", routines)
    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(owner):
            routine = routines.add("Cache fixture")
            core.load()
            published = publish_automation_edit(profile, lambda: reserve_provider_edit(
                profile, "core", "add", routine.routine_id, "application.started", apply_now=True,
            ), ("core_store",))
            with pytest.raises(OSError, match="Reload"):
                routines.save()
            assert not core.triggers
            trigger = published.adopt(routines, core_store=core)
            assert routines.get(routine.routine_id).trigger_ids == (trigger.trigger_id,)
            assert core.get(trigger.trigger_id).routine_id == routine.routine_id
            routines.update(routine.routine_id, name="After publication")
            assert RoutineStore(routines.path).load()[0].trigger_ids == (trigger.trigger_id,)


def test_main_window_registers_modules_on_a_protected_profile(profile):
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
    from products.hub.automation.routines import RoutineStore
    from products.hub.modules.bootstrap import create_bundled_module_registry
    from products.hub.obs_service.triggers import ObsTriggerStore
    from products.hub.ui.main_window import MainWindow

    application = QApplication.instance() or QApplication([])
    with HubInstanceLock(profile) as lock:
        routines = RoutineStore(profile / "automation/routines.json")
        routines.load()
        routine = routines.add("Persisted OBS routine")
        store = ObsTriggerStore(profile / "obs/triggers.json", routines)
        store.load()
        trigger = store.add(routine.routine_id, "CurrentProgramSceneChanged", filters={"sceneName": "Fixture"})
        original_triggers = store.path.read_bytes()
        inventory = compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            modules = create_bundled_module_registry()
            window = MainWindow(data_root=profile, module_registry=modules, auto_upgrade_permissions=False)
            try:
                provider = window.trigger_provider_registry.get("obs.automation")
                assert provider.store.get(trigger.trigger_id).routine_id == routine.routine_id
                assert window.automation_page.routine_store.get(routine.routine_id).trigger_ids == (trigger.trigger_id,)
                assert window.twitch_module._context.profile_publication is window.profile_publication
                assert not window.profile_publication.busy
                assert window.close()
                assert window.persistence_shutdown_ok
                assert store.path.read_bytes() == original_triggers
            finally:
                window.deleteLater()
                QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
                application.processEvents()


def test_deferred_activity_flush_refuses_a_changed_generation(profile):
    from products.hub.twitch.activity_history import ActivityHistoryStore, PersistedActivity

    with HubInstanceLock(profile) as lock:
        inventory = compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            live = ActivityHistoryStore(profile / "memory/twitch_activity.json")
            live.load()
            live.defer_save = lambda: True
            live.add(PersistedActivity("Synthetic", "Pending", "#123456", "2026-12-13T00:00:00+00:00"))
            assert not live.path.exists()
            newer = ActivityHistoryStore(live.path)
            newer.load()
            newer.add(PersistedActivity("Synthetic", "Newer", "#123456", "2026-12-13T00:00:01+00:00"))
            expected = live.path.read_bytes()
            live.defer_save = lambda: False
            with pytest.raises(OSError, match="Reload"):
                live.flush_pending()
            assert live.path.read_bytes() == expected
            assert live.dirty and live.entries[0].text == "Pending"


def test_provider_edit_rejects_the_editors_prior_generation(profile):
    from products.hub.automation.core_triggers import CoreTriggerStore
    from products.hub.automation.routines import RoutineStore
    from products.hub.automation.transfer import reserve_provider_edit

    routines = RoutineStore(profile / "automation/routines.json")
    core = CoreTriggerStore(profile / "automation/core_triggers.json", routines)
    with HubInstanceLock(profile) as lock:
        inventory = compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            routine = routines.add("Before")
            core.load()
            expected = {"automation/routines.json": routines._storage.loaded_generation(),
                        "automation/core_triggers.json": core._storage.loaded_generation()}
            other = RoutineStore(routines.path)
            other.load()
            other.update(routine.routine_id, name="Newer edit")
            with pytest.raises(compatibility.ProfileStartupBlocked, match="out of date"):
                reserve_provider_edit(profile, "core", "add", routine.routine_id, "application.started",
                                      apply_now=True, editor_generations=expected)
            assert RoutineStore(routines.path).load()[0].name == "Newer edit"
            assert not core.path.exists()
            assert "pending_transaction" not in _manifest(profile)


@pytest.mark.skipif(sys.platform != "win32", reason="Credential persistence uses Windows DPAPI")
@pytest.mark.parametrize("role", ["obs", "relay"])
def test_live_protected_pair_accepts_initial_secret_replacement_and_clear(profile, role):
    if role == "obs":
        store = ObsConfigStore(profile / "obs/connection.json")
        config = ObsConnectionConfig(port=4459)
    else:
        store = SoundboardRelayConfigStore(profile / "twitch/soundboard-relay.json")
        config = SoundboardRelayConfig(channel_id="123")
    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(owner):
            store.load()
            with ThreadPoolExecutor(max_workers=1) as worker:
                for password in ("synthetic-one", "synthetic-two", ""):
                    assert worker.submit(store.reserve_save, config, password, apply_now=True).result(timeout=30)
                    assert store.load() == (config, password)
                    assert "pending_transaction" not in _manifest(profile)
                    if password:
                        assert password.encode() not in store.secret_store.path.read_bytes()
            assert not store.secret_store.path.exists()


def test_channel_information_and_managed_default_publish_together(profile):
    from products.hub.automation.routines import RoutineStore
    from products.hub.automation.transfer import publish_channel_information
    from products.hub.twitch.channel_information import ChannelInformationStore
    from products.hub.twitch.commands import TwitchCommandTriggerStore

    information = ChannelInformationStore(profile / "twitch/channel-information.json")
    routines = RoutineStore(profile / "automation/routines.json")
    commands = TwitchCommandTriggerStore(profile / "twitch/commands.json", routines)
    with HubInstanceLock(profile) as lock:
        owner = compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(owner):
            information.load()
            candidate = information.snapshot()
            candidate.rules = "Keep chat kind."
            snapshot, saved_info = publish_channel_information(
                profile, candidate, "rules", expected=information._storage.loaded_generation(),
            )
            assert snapshot.adopt(routines, command_store=commands)
            information.adopt_loaded(saved_info)
            command = commands.default("rules")
            assert command.enabled and routines.get(command.routine_id).trigger_ids == (command.trigger_id,)
            assert information.snapshot().rules == "Keep chat kind."


def _seed_viewer_merge(profile):
    from products.hub.twitch.chatter_history import ChatterHistoryStore
    from products.hub.twitch.user_groups import UserGroupService, UserGroupStore

    history = ChatterHistoryStore(profile / "memory/twitch_chatters.json")
    history.load()
    for user_id in ("101", "202", "303"):
        history.observe_message(user_id, f"fixture-{user_id}", session_id="fixture-session")
    history.save()
    groups = UserGroupStore(profile / "memory/user_groups.json")
    groups.load()
    membership = UserGroupService(groups)
    group = membership.create_group("synthetic merge group")
    membership.assign_member(group.group_id, "101")
    return history, membership, group.group_id


@pytest.mark.parametrize("boundary", ["memory/twitch_chatters.json", "memory/user_groups.json", "completed"])
def test_viewer_merge_recovers_both_stores_after_interruption(profile, boundary):
    from products.hub.twitch.chatter_history import ChatterHistoryStore
    from products.hub.twitch.user_groups import UserGroupService, UserGroupStore
    from products.hub.twitch.viewer_merge import ViewerMerge

    legacy = profile.parent / "legacy"
    with HubInstanceLock(profile) as lock:
        inventory = compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            history, groups, group_id = _seed_viewer_merge(profile)
            before = history.path.read_bytes(), groups.store.path.read_bytes()
            ViewerMerge.capture(history, groups, "101", "202").publish(apply_now=False)
            assert (history.path.read_bytes(), groups.store.path.read_bytes()) == before
    _interrupt(profile, boundary)
    with HubInstanceLock(profile) as lock:
        compatibility.admit_profile(profile, legacy, False, recovery_lock=lock)
        saved = _snapshot(profile)
        assert not transactions.ProfileTransactionCoordinator(profile, lock).recover()
        assert _snapshot(profile) == saved
    merged = ChatterHistoryStore(history.path)
    merged.load()
    memberships = UserGroupStore(groups.store.path)
    memberships.load()
    assert set(merged.records) == {"202", "303"}
    assert merged.records["202"].message_count == 2
    assert merged.records["202"].session_messages == {"fixture-session": 2}
    assert UserGroupService(memberships).member_ids(group_id) == ("202",)


@pytest.mark.parametrize("store_name", ["history", "groups"])
def test_viewer_merge_rejects_stale_plan_without_writing(profile, store_name):
    from products.hub.twitch.viewer_merge import ViewerMerge

    with HubInstanceLock(profile) as lock:
        inventory = compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            history, groups, _ = _seed_viewer_merge(profile)
            merge = ViewerMerge.capture(history, groups, "101", "202")
            if store_name == "history":
                history.observe_message("303", "new observation")
                history.save()
            else:
                groups.create_group("newer group edit")
            before = _snapshot(profile)
            with pytest.raises(transactions.TransactionBlocked, match="Viewer data changed"):
                merge.publish()
            assert _snapshot(profile) == before


def test_viewer_merge_cache_handoff_keeps_concurrent_observations_exactly_once(profile, monkeypatch):
    from products.hub.twitch.chatter_history import ChatterHistoryStore
    from products.hub.twitch.user_groups import SYSTEM_BOTS_GROUP_ID
    from products.hub.twitch.viewer_merge import ViewerMerge

    reached, release = Event(), Event()
    write = transactions.atomic_write_bytes

    with HubInstanceLock(profile) as lock:
        inventory = compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            history, groups, group_id = _seed_viewer_merge(profile)
            history.observe_message("101", "unsaved before capture")
            merge = ViewerMerge.capture(history, groups, "101", "202")

            def pause(path, data, **kwargs):
                write(path, data, **kwargs)
                if path == history.path:
                    reached.set()
                    assert release.wait(10)

            monkeypatch.setattr(transactions, "atomic_write_bytes", pause)
            with ThreadPoolExecutor(max_workers=1) as worker:
                result = worker.submit(merge.publish)
                try:
                    assert reached.wait(10)
                    history.observe_message("101", "source arrival", is_bot=True, session_id="fixture-session")
                    history.observe_message("202", "target arrival", session_id="fixture-session")
                    history.observe_message("404", "unrelated arrival")
                    groups.sync_chatter_record(history, "101", observed_bot=True, save=False)
                finally:
                    release.set()
                merge.adopt(history, groups, result.result(timeout=30))
            assert set(history.records) == {"202", "303", "404"}
            assert history.records["202"].message_count == 5
            assert history.records["202"].session_messages == {"fixture-session": 4}
            assert groups.member_ids(group_id) == ("202",)
            assert groups.member_ids(SYSTEM_BOTS_GROUP_ID) == ("202",)
            history.save()
            groups.save_synced_memberships()
            reloaded = ChatterHistoryStore(history.path)
            reloaded.load()
            assert set(reloaded.records) == {"202", "303", "404"}
            assert reloaded.records["202"].message_count == 5
            # A channel snapshot queued before the handoff may still contain
            # the old ID. Count presence but do not transfer external roles.
            reloaded.observe_snapshot(
                [{"user_id": "101", "user_name": "stale source"}], moderator_ids={"101"},
                merged_ids={"101": "202"},
            )
            assert set(reloaded.records) == {"202", "303", "404"}
            assert reloaded.records["202"].user_name == "target arrival"
            assert reloaded.records["202"].roles == []
            assert reloaded.records["202"].snapshot_days == 1


def test_command_startup_defaults_commit_their_linked_routines_once(profile):
    from products.hub.automation.routines import RoutineStore
    from products.hub.twitch.commands import TwitchCommandTriggerStore

    with HubInstanceLock(profile) as lock:
        inventory = compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
        with bind_data_profile(profile), bind_store_inventory(inventory):
            routines = RoutineStore(profile / "automation/routines.json")
            commands = TwitchCommandTriggerStore(profile / "twitch/commands.json", routines)
            assert commands.load_for_startup()
            assert all(item.trigger_id in routines.get(item.routine_id).trigger_ids for item in commands.triggers)
            receipt = _manifest(profile)["last_profile_transaction"]
            saved = _snapshot(profile)
            commands.load_for_startup()
            assert _manifest(profile)["last_profile_transaction"] == receipt
            assert _snapshot(profile) == saved


@pytest.mark.parametrize("boundary", ["owned", "prepared", "completed", "pruned"])
def test_restart_prunes_only_receipted_inactive_journal_payloads(profile, boundary):
    _interrupt(profile, boundary)
    evidence = profile / transactions.JOURNAL_DIRECTORY
    unrelated = evidence / "unowned.json"
    unrelated.write_bytes(b"unowned evidence")
    before = (profile / SETTINGS).read_bytes()
    with HubInstanceLock(profile) as lock:
        coordinator = transactions.ProfileTransactionCoordinator(profile, lock)
        coordinator.cleanup()
        coordinator.cleanup()
    assert {entry.name for entry in evidence.iterdir()} == {"unowned.json"}
    assert (profile / SETTINGS).read_bytes() == before


@pytest.mark.parametrize("boundary", [
    "prepared", "committed", "deleted", VARIABLES, SETTINGS, "completed",
])
def test_startup_recovers_every_durable_boundary_and_is_idempotent(profile, boundary):
    import types

    _interrupt(profile, boundary)
    original = boundary == "prepared"
    seen = []

    def before_services(root):
        assert (root / SETTINGS).read_bytes() == (BEFORE if original else AFTER)
        assert (root / SETTINGS).with_suffix(".json.bak").read_bytes() == BEFORE
        assert (root / ACTIONS).exists() == original
        marker = _manifest(root)
        assert "pending_transaction" not in marker
        assert (ACTIONS in marker["established_stores"]) == original
        assert (VARIABLES in marker["established_stores"]) != original
        if not original:
            assert (root / VARIABLES).read_bytes() == NEW_VARIABLES
        seen.append(root)
        return types.SimpleNamespace(
            root=root, session_id="fixture", logs_directory=root / "logs", NORMAL_LOG_RETENTION=1,
            install_exception_hooks=lambda: None, checkpoint=lambda _step: None,
        )

    # No GUI, provider, or production diagnostics are started.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("products.hub.hub_main.Logger.setup", lambda **_: None)
        patch.setattr("products.hub.hub_main.Logger.info", lambda *_, **__: None)
        assert main(data_root=profile, diagnostics_factory=before_services, runner=lambda _: None) == 0
    assert seen == [profile]
    before = _snapshot(profile)
    with HubInstanceLock(profile) as lock:
        assert not transactions.ProfileTransactionCoordinator(profile, lock).recover()
        compatibility.admit_profile(profile, profile.parent / "legacy", False, recovery_lock=lock)
    assert _snapshot(profile) == before


@pytest.mark.parametrize("edit", ["target", "dependency", "backup"])
def test_recovery_checks_every_generation_before_writing(profile, edit):
    _interrupt(profile, "committed")
    if edit == "target":
        _put(profile, SETTINGS, b'{"_version":4,"startup_page":"Automation"}')
    elif edit == "dependency":
        _put(profile, MODULES, b'{"version":1,"enabled":{"streamhouse.twitch":false}}')
    else:
        _put(profile, SETTINGS + ".bak", AFTER)
    before = _snapshot(profile)
    with HubInstanceLock(profile) as lock:
        with pytest.raises(transactions.TransactionBlocked, match="changed|unexpected generation"):
            transactions.ProfileTransactionCoordinator(profile, lock).recover()
    assert _snapshot(profile) == before
    assert (profile / ACTIONS).exists() and not (profile / VARIABLES).exists()


def test_completed_journal_cannot_replay_over_an_edit_matching_the_before_image(profile):
    _interrupt(profile, "completed")
    _put(profile, SETTINGS, BEFORE)
    before = _snapshot(profile)
    with HubInstanceLock(profile) as lock:
        assert not transactions.ProfileTransactionCoordinator(profile, lock).recover()
    assert _snapshot(profile) == before


def test_recovery_can_be_interrupted_repeatedly_and_preserves_already_published_files(profile):
    _interrupt(profile, "committed")
    _interrupt(profile, "deleted")
    assert not (profile / ACTIONS).exists()
    _interrupt(profile, VARIABLES)
    prior_variables = (profile / VARIABLES).stat()
    _interrupt(profile, SETTINGS)
    assert "pending_transaction" in _manifest(profile)

    with HubInstanceLock(profile) as lock:
        coordinator = transactions.ProfileTransactionCoordinator(profile, lock)
        assert coordinator.recover()
        assert not coordinator.recover()
    assert (profile / SETTINGS).read_bytes() == AFTER
    assert (profile / VARIABLES).read_bytes() == NEW_VARIABLES
    assert (profile / VARIABLES).stat().st_mtime_ns == prior_variables.st_mtime_ns


@pytest.mark.parametrize("evidence", ["missing", "modified", "other-profile", "previous"])
def test_bad_or_stale_journal_blocks_startup_without_publishing(profile, evidence):
    _interrupt(profile, "committed")
    marker = _manifest(profile)
    anchor = marker["pending_transaction"]
    journal_path = profile / transactions.JOURNAL_DIRECTORY / f"{anchor['id']}.json"
    if evidence == "missing":
        journal_path.unlink()
    elif evidence == "modified":
        journal_path.write_bytes(journal_path.read_bytes() + b" ")
    elif evidence == "other-profile":
        marker["profile_id"] = "00000000-0000-0000-0000-000000000001"
    else:
        marker["last_profile_transaction"] = "0" * 32
    _put(profile, compatibility.MANIFEST_FILENAME, json.dumps(marker).encode())
    before = _snapshot(profile)
    notices = []
    result = main(
        data_root=profile, notice=notices.append,
        diagnostics_factory=lambda _: pytest.fail("blocked startup started diagnostics"),
    )
    assert result == 1
    assert "journal" in notices[0]
    assert _snapshot(profile) == before


def test_pass2_reader_and_backup_refuse_pending_profile(profile, monkeypatch):
    _interrupt(profile, "committed")
    before = _snapshot(profile)
    with monkeypatch.context() as patch:
        patch.setattr(compatibility, "READER_CAPABILITIES", compatibility.BASE_READER_CAPABILITIES)
        with pytest.raises(compatibility.ProfileStartupBlocked, match="capabilities"):
            compatibility.admit_profile(profile, profile.parent / "legacy", False)
    with pytest.raises(BackupError, match="unfinished transaction"):
        BackupManager(profile).create()
    assert _snapshot(profile) == before


def test_stale_permit_and_invalid_staged_profile_have_no_side_effects(profile):
    before = _snapshot(profile)
    with HubInstanceLock(profile) as lock:
        coordinator = transactions.ProfileTransactionCoordinator(profile, lock)
        with pytest.raises(transactions.TransactionBlocked, match="changed before staging"):
            coordinator.commit([transactions.StoreChange(SETTINGS, None, AFTER)])
        with pytest.raises(compatibility.ProfileStartupBlocked, match="unsupported storage version"):
            coordinator.commit([transactions.StoreChange(
                SETTINGS, transactions.fingerprint(BEFORE), b'{"_version":999}',
            )])
    assert _snapshot(profile) == before


def test_generation_change_between_prepare_and_commit_leaves_journal_inert(profile, monkeypatch):
    write = transactions.atomic_write_bytes
    edited = b'{"version":1,"enabled":{"streamhouse.twitch":false}}'
    marker = (profile / compatibility.MANIFEST_FILENAME).read_bytes()

    def edit_after_prepare(path, content, **options):
        write(path, content, **options)
        if path.parent.name == transactions.JOURNAL_DIRECTORY:
            _put(profile, MODULES, edited)

    monkeypatch.setattr(transactions, "atomic_write_bytes", edit_after_prepare)
    with HubInstanceLock(profile) as lock:
        coordinator = transactions.ProfileTransactionCoordinator(profile, lock)
        with pytest.raises(transactions.TransactionBlocked, match="changed while preparing"):
            coordinator.commit([transactions.StoreChange(SETTINGS, transactions.fingerprint(BEFORE), AFTER)])
        assert not coordinator.recover()
    assert (profile / SETTINGS).read_bytes() == BEFORE
    assert (profile / MODULES).read_bytes() == edited
    assert (profile / compatibility.MANIFEST_FILENAME).read_bytes() == marker


def test_ordinary_inventory_writes_keep_reader_capability_and_completion_receipt(profile):
    _interrupt(profile, "completed")
    completed = _manifest(profile)["last_profile_transaction"]
    (profile / "memory").mkdir()
    _put(profile, "memory/stream_sessions.json", b'{"version":1,"current":null,"sessions":[]}')
    compatibility.admit_profile(profile, profile.parent / "legacy", False)
    marker = _manifest(profile)
    assert marker["last_profile_transaction"] == completed
    assert compatibility.TRANSACTION_CAPABILITY in marker["required_reader_capabilities"]


@pytest.mark.parametrize("target", ["config/../profile.json", "counters/con.json", SETTINGS + ".bak", "twitch-token.dat"])
def test_coordinator_refuses_unsafe_or_out_of_scope_targets(profile, target):
    before = _snapshot(profile)
    with HubInstanceLock(profile) as lock:
        with pytest.raises(transactions.TransactionBlocked, match="ineligible"):
            transactions.ProfileTransactionCoordinator(profile, lock).commit([
                transactions.StoreChange(target, None, b"untrusted"),
            ])
    assert _snapshot(profile) == before


def test_write_failure_after_commit_keeps_evidence_and_allows_exact_replay(profile, monkeypatch):
    write = transactions.atomic_write_bytes

    def fail_settings(path, data, **options):
        if path == profile / SETTINGS:
            raise OSError("fixture: disk full")
        write(path, data, **options)

    with HubInstanceLock(profile) as lock:
        coordinator = transactions.ProfileTransactionCoordinator(profile, lock)
        with monkeypatch.context() as patch:
            patch.setattr(transactions, "atomic_write_bytes", fail_settings)
            with pytest.raises(OSError, match="disk full"):
                coordinator.commit([
                    transactions.StoreChange(VARIABLES, None, NEW_VARIABLES),
                    transactions.StoreChange(SETTINGS, transactions.fingerprint(BEFORE), AFTER),
                ])
        assert _manifest(profile)["pending_transaction"]
        assert (profile / SETTINGS).read_bytes() == BEFORE
        assert (profile / VARIABLES).read_bytes() == NEW_VARIABLES
        assert coordinator.recover()
    assert (profile / SETTINGS).read_bytes() == AFTER
    assert (profile / (SETTINGS + ".bak")).read_bytes() == BEFORE


def test_coordinator_cannot_commit_while_profile_is_bound_or_without_ownership(profile):
    with pytest.raises(transactions.TransactionBlocked, match="exclusive"):
        transactions.ProfileTransactionCoordinator(profile, None).recover()
    with HubInstanceLock(profile) as lock, bind_data_profile(profile):
        with pytest.raises(transactions.TransactionBlocked, match="unbound"):
            transactions.ProfileTransactionCoordinator(profile, lock).recover()


def test_coordinator_rejects_borrowing_another_threads_lock(profile):
    with HubInstanceLock(profile) as lock, ThreadPoolExecutor(max_workers=1) as workers:
        result = workers.submit(transactions.ProfileTransactionCoordinator(profile, lock).recover)
        with pytest.raises(transactions.TransactionBlocked, match="exclusive"):
            result.result(timeout=5)
