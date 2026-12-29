import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from products.hub.core.profile_compatibility import ProfileStartupBlocked, admit_profile, resolve_profile
from products.hub.core.preferences import (
    GuardedHubPreferences, LegacyPreferenceConflict, stage_legacy_preferences,
)
from products.hub.core.profile_migration import (
    ProfileMigration,
    stage_released_credentials,
    stage_released_profile,
)
from products.hub.core.single_instance import HubInstanceLock


def test_second_preference_source_does_not_overwrite_an_existing_file(tmp_path):
    from PySide6.QtCore import QSettings

    native = tmp_path / "legacy.ini"
    current = tmp_path / "hub-ui.ini"
    current.write_bytes(b"[window]\nautomation_selected_routine=previous\n")
    earlier = current.read_bytes()
    legacy = QSettings(str(native), QSettings.Format.IniFormat)
    legacy.setValue("window/automation_selected_routine", "another source")
    legacy.sync()
    native_bytes = native.read_bytes()
    with pytest.raises(LegacyPreferenceConflict, match=r"disagree on 1 setting.*--legacy-preference-source=profile"):
        stage_legacy_preferences(lambda: QSettings(str(native), QSettings.Format.IniFormat), current)
    assert current.read_bytes() == earlier
    assert native.read_bytes() == native_bytes


@pytest.mark.parametrize("choice", ["profile", "windows"])
def test_explicit_preference_choice_only_changes_conflicts_in_staged_profile(profiles, tmp_path, choice):
    from PySide6.QtCore import QSettings

    source, destination, migration = profiles
    (source / "asset").unlink()
    profile_ini = source / "hub-ui.ini"
    windows_ini = tmp_path / "disposable-native.ini"
    profile = QSettings(str(profile_ini), QSettings.Format.IniFormat)
    native = QSettings(str(windows_ini), QSettings.Format.IniFormat)
    profile.setValue("window/automation_selected_routine", "profile-choice")
    profile.setValue("window/automation_tab", "2")
    profile.setValue("window/activity_filter", "profile-only")
    native.setValue("window/automation_selected_routine", "windows-choice")
    native.setValue("window/automation_tab", 2)
    native.setValue("raid/open_raided_channel_in_browser", False)
    profile.sync()
    native.sync()
    original_bytes = profile_ini.read_bytes(), windows_ini.read_bytes()
    preferences = lambda: QSettings(str(windows_ini), QSettings.Format.IniFormat)

    def stage(old, new, winner=None):
        stage_released_profile(
            old, new, read_native_preferences=preferences,
            preference_conflict_source=winner,
        )

    with pytest.raises(ProfileStartupBlocked, match=r"disagree on 1 setting"):
        migration.run(source, stage)
    assert not destination.exists() and not migration.receipt.exists()
    assert (profile_ini.read_bytes(), windows_ini.read_bytes()) == original_bytes

    migration.run(source, lambda old, new: stage(old, new, choice))
    merged = GuardedHubPreferences(destination / "hub-ui.ini")
    assert merged.value("window/automation_selected_routine") == f"{choice}-choice"
    assert merged.value("window/automation_tab", type=int) == 2
    assert merged.value("window/activity_filter") == "profile-only"
    assert merged.value("raid/open_raided_channel_in_browser", type=bool) is False
    assert (profile_ini.read_bytes(), windows_ini.read_bytes()) == original_bytes
    migration.run(source, lambda *_: pytest.fail("A completed migration cannot change its choice"))


def test_preferences_merge_without_choice_when_overlap_is_equivalent(tmp_path):
    from PySide6.QtCore import QSettings

    staged = tmp_path / "staged.ini"
    profile = QSettings(str(staged), QSettings.Format.IniFormat)
    profile.setValue("window/automation_tab", "2")
    profile.setValue("window/activity_filter", "local")
    profile.sync()
    native = QSettings(str(tmp_path / "native.ini"), QSettings.Format.IniFormat)
    native.setValue("window/automation_tab", 2)
    native.setValue("raid/open_raided_channel_in_browser", False)
    native.sync()

    stage_legacy_preferences(lambda: native, staged)

    merged = GuardedHubPreferences(staged)
    assert merged.value("window/automation_tab", type=int) == 2
    assert merged.value("window/activity_filter") == "local"
    assert merged.value("raid/open_raided_channel_in_browser", type=bool) is False


def test_choosing_profile_does_not_bypass_invalid_windows_preferences(tmp_path):
    from PySide6.QtCore import QSettings

    staged = tmp_path / "staged.ini"
    staged.write_bytes(b"[window]\nautomation_tab=2\n")
    original = staged.read_bytes()
    native = QSettings(str(tmp_path / "native.ini"), QSettings.Format.IniFormat)
    native.setValue("window/automation_tab", "invalid")
    native.sync()
    with pytest.raises(ValueError, match="Invalid saved integer preference"):
        stage_legacy_preferences(lambda: native, staged, conflict_source="profile")
    assert staged.read_bytes() == original


def test_startup_flag_is_explicit_and_preserves_qt_arguments():
    from products.hub.hub_main import _parse_startup_args

    assert _parse_startup_args(["-platform", "offscreen"]) == (None, ["-platform", "offscreen"])
    assert _parse_startup_args(["--legacy-preference-source=windows", "-platform", "offscreen"]) == (
        "windows", ["-platform", "offscreen"],
    )
    with pytest.raises(SystemExit):
        _parse_startup_args(["--legacy-preference-source=latest"])


def test_changed_preferences_do_not_publish_the_candidate(profiles, tmp_path):
    from PySide6.QtCore import QSettings

    source, destination, migration = profiles
    native = QSettings(str(tmp_path / "legacy.ini"), QSettings.Format.IniFormat)
    key = "window/automation_selected_routine"
    native.setValue(key, "original")
    native.sync()
    reads = 0

    def changing_preferences():
        nonlocal reads
        if reads:
            native.setValue(key, "new value")
            native.sync()
        reads += 1
        return native

    def build_with_preferences(src, stage):
        build(src, stage)
        stage_legacy_preferences(changing_preferences, stage / "hub-ui.ini")

    with pytest.raises(ValueError, match="changed during migration"):
        migration.run(source, build_with_preferences)
    assert not destination.exists()
    assert not migration.receipt.exists()
    assert native.value(key) == "new value"


@pytest.fixture
def profiles(tmp_path):
    source, destination = tmp_path / "legacy", tmp_path / "current"
    source.mkdir()
    (source / "asset").write_bytes(b"source fixture")
    with HubInstanceLock(destination) as lock:
        yield source, destination, ProfileMigration(lock)


def build(source: Path, stage: Path) -> None:
    admit_profile(stage, source, False)
    (stage / "asset").write_bytes((source / "asset").read_bytes())


def test_one_time_activation_never_reimports_or_overwrites_later_edits(profiles):
    source, destination, migration = profiles
    migration.run(source, build)
    assert (destination / "asset").read_bytes() == b"source fixture"
    (destination / "asset").write_bytes(b"later edit")
    migration.run(source, lambda *_: pytest.fail("Unexpected reimport"))
    assert (destination / "asset").read_bytes() == b"later edit"
    assert (source / "asset").read_bytes() == b"source fixture"
    destination.rename(destination.with_name("moved"))
    with pytest.raises(ProfileStartupBlocked, match="will not reimport"):
        migration.run(source, build)
    assert not destination.exists()


@pytest.mark.parametrize("point", ["before_decision", "after_decision", "after_activation"])
def test_restart_at_each_durable_publication_boundary(profiles, monkeypatch, point):
    source, destination, migration = profiles
    write_receipt = migration._write_receipt

    def interrupt(value):
        if point == "before_decision" or (point == "after_activation" and value["state"] == "complete"):
            raise InterruptedError(point)
        write_receipt(value)
        if point == "after_decision":
            raise InterruptedError(point)

    with monkeypatch.context() as patch:
        patch.setattr(migration, "_write_receipt", interrupt)
        with pytest.raises(InterruptedError):
            migration.run(source, build)
    assert destination.exists() == (point == "after_activation")
    assert migration.receipt.exists() == (point != "before_decision")
    restarted = ProfileMigration(migration.ownership)
    if point == "before_decision":
        restarted.run(source, build)
    else:
        restarted.run(source, lambda *_: pytest.fail("An anchored stage must not be rebuilt"))
    assert (destination / "asset").read_bytes() == b"source fixture"
    assert restarted._read_receipt()["state"] == "complete"
    assert (source / "asset").read_bytes() == b"source fixture"


def test_incompatible_candidate_preserves_source_and_does_not_activate(profiles):
    source, destination, migration = profiles

    def invalid(src, stage):
        build(src, stage)
        (stage / "automation").mkdir()
        (stage / "automation" / "core_triggers.json").write_text('{"version": 999}', encoding="utf-8")

    with pytest.raises(ProfileStartupBlocked, match="unsupported storage version"):
        migration.run(source, invalid)
    assert not destination.exists()
    assert not migration.receipt.exists()
    assert (source / "asset").read_bytes() == b"source fixture"


def test_unreadable_protected_credential_does_not_authorize_activation(profiles):
    source, destination, migration = profiles
    original = source / "twitch-bot-token.dat"
    original.write_bytes(b"not a DPAPI record")

    def build_with_credentials(src, stage):
        build(src, stage)
        stage_released_credentials(src, stage)

    with pytest.raises(ProfileStartupBlocked, match="twitch-bot-token.dat could not be validated"):
        migration.run(source, build_with_credentials)
    assert original.read_bytes() == b"not a DPAPI record"
    assert not destination.exists()
    assert not migration.receipt.exists()


@pytest.mark.parametrize("relative,message", [
    ("twitch/commands.json.bak", "missing but a legacy recovery copy exists"),
    ("twitch/corrupt/event_triggers.json", "contains unrecognized data"),
    ("twitch/corrupt/unknown-20261206-172407-a1b2c3d4.json", "contains unrecognized data"),
    ("twitch/corrupt/event_triggers-20261206-172407-a1b2c3d4.bak", "contains unrecognized data"),
    ("diagnostics/unknown.json", "contains unrecognized data"),
    ("memory/unknown-safety.json", "contains unrecognized data"),
    ("twitch/corrupt/event_triggers-20261206-172407-a1b2c3d4.json", "missing but legacy recovery evidence exists"),
    ("memory/twitch_chatters-v8-safety.json", "missing but legacy recovery evidence exists"),
])
def test_incomplete_released_profile_cannot_activate(profiles, relative, message):
    from PySide6.QtCore import QSettings

    source, destination, migration = profiles
    (source / "asset").unlink()
    evidence = source / relative
    evidence.parent.mkdir(parents=True)
    evidence.write_bytes(b"{}")
    with pytest.raises(ProfileStartupBlocked, match=message):
        migration.run(source, lambda old, stage: stage_released_profile(
            old, stage, read_native_preferences=lambda: QSettings(str(source / "unused.ini"), QSettings.Format.IniFormat),
        ))
    assert not destination.exists()
    assert not migration.receipt.exists()
    assert evidence.read_bytes() == b"{}"


def test_released_profile_preserves_inactive_recovery_without_importing_it(profiles, tmp_path):
    from PySide6.QtCore import QSettings

    from products.hub.automation.routines import RoutineStore
    from products.hub.twitch.automation_triggers import TwitchEventTriggerStore
    from products.hub.twitch.chatter_history import ChatterHistoryStore

    source, destination, migration = profiles
    (source / "asset").unlink()
    routines_path = "automation/routines.json"
    triggers_path = "twitch/event_triggers.json"
    history_path = "memory/twitch_chatters.json"
    routines = RoutineStore(source / routines_path)
    routines.load()
    routine = routines.add("Keep live link")
    triggers = TwitchEventTriggerStore(source / triggers_path, routines)
    triggers.load()
    active = triggers.add(routine.routine_id, "channel.follow")
    retired = triggers.add(routine.routine_id, "channel.subscribe")
    quarantined = (source / triggers_path).read_bytes()
    triggers.delete(retired.trigger_id)
    routines.link_trigger(routine.routine_id, retired.trigger_id)

    history = ChatterHistoryStore(source / history_path)
    history.load()
    history.observe_message("12345", "fixture")
    history.save()

    evidence = {
        "twitch/corrupt/event_triggers-20261206-172407-a1b2c3d4.json": quarantined,
        "twitch/corrupt/event_triggers.json-20261206-172407-a1b2c3d4.bak": b"opaque old backup",
        "memory/twitch_chatters-v8-safety.json": b"legacy safety bytes",
        "memory/migrations/twitch_chatters-v8-safety.json": b"archived safety bytes",
        "diagnostics/active-session.json": b"old process marker",
        "diagnostics/active-session.json.bak": b"old process marker backup",
    }
    for relative, content in evidence.items():
        file = source / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)
    before = {p.relative_to(source).as_posix(): p.read_bytes() for p in source.rglob("*") if p.is_file()}
    preferences = lambda: QSettings(str(tmp_path / "empty.ini"), QSettings.Format.IniFormat)
    migration.run(source, lambda old, stage: stage_released_profile(
        old, stage, read_native_preferences=preferences,
    ))

    assert migration._read_receipt()["state"] == "complete"
    migration.run(source, lambda *_: pytest.fail("Restart must not reimport historical evidence"))
    assert {p.relative_to(source).as_posix(): p.read_bytes() for p in source.rglob("*") if p.is_file()} == before
    assert all(not (destination / relative).exists() for relative in evidence)
    new_routines = RoutineStore(destination / routines_path)
    new_routines.load()
    assert new_routines.get(routine.routine_id).trigger_ids == (active.trigger_id, retired.trigger_id)
    assert (destination / routines_path).read_bytes() == before[routines_path]
    new_triggers = TwitchEventTriggerStore(destination / triggers_path, new_routines)
    assert [trigger.trigger_id for trigger in new_triggers.load()] == [active.trigger_id]
    assert (destination / history_path).read_bytes() == before[history_path]


def test_released_profile_does_not_recover_an_invalid_primary_from_quarantine(profiles, tmp_path):
    from PySide6.QtCore import QSettings

    source, destination, migration = profiles
    (source / "asset").unlink()
    primary = source / "twitch/event_triggers.json"
    suspended = source / "twitch/corrupt/event_triggers-20261206-172407-a1b2c3d4.json"
    suspended.parent.mkdir(parents=True)
    primary.write_bytes(b'{"version": 999, "triggers": []}')
    suspended.write_bytes(b'{"version": 4, "triggers": []}')
    preferences = lambda: QSettings(str(tmp_path / "empty.ini"), QSettings.Format.IniFormat)
    with pytest.raises(ProfileStartupBlocked, match="unsupported storage version"):
        migration.run(source, lambda old, stage: stage_released_profile(
            old, stage, read_native_preferences=preferences,
        ))
    assert not destination.exists()
    assert not migration.receipt.exists()
    assert b"999" in primary.read_bytes()
    assert suspended.read_bytes() == b'{"version": 4, "triggers": []}'


def test_recovery_refuses_changed_or_missing_stage_and_conflicting_destination(profiles, monkeypatch):
    source, destination, migration = profiles
    with monkeypatch.context() as patch:
        def interrupt(_):
            raise InterruptedError

        patch.setattr(migration, "_complete", interrupt)
        with pytest.raises(InterruptedError):
            migration.run(source, build)
    stage = migration.work / migration._read_receipt()["stage"]
    with pytest.raises(ProfileStartupBlocked, match="work directory"):
        resolve_profile(stage)
    destination.mkdir()
    with pytest.raises(ProfileStartupBlocked, match="cannot replace"):
        migration.run(source, build)
    destination.rmdir()
    (stage / "asset").write_bytes(b"tampering")
    with pytest.raises(ProfileStartupBlocked, match="candidate changed"):
        migration.run(source, build)
    stage.rename(stage.with_name("held-evidence"))
    with pytest.raises(ProfileStartupBlocked, match="missing or invalid"):
        migration.run(source, build)
    assert not destination.exists()
    assert (source / "asset").read_bytes() == b"source fixture"


def test_requires_both_locks(profiles):
    source, destination, migration = profiles
    with pytest.raises(ProfileStartupBlocked, match="exclusive"):
        ProfileMigration(HubInstanceLock(destination)).run(source, build)
    with HubInstanceLock(source):
        with pytest.raises(ProfileStartupBlocked, match="Close the legacy Hub"):
            migration.run(source, build)
    assert not destination.exists()


def test_work_directory_is_never_accepted_as_the_source(profiles):
    _, destination, migration = profiles
    migration.work.mkdir()
    with pytest.raises(ProfileStartupBlocked, match="separate"):
        migration.run(migration.work, build)
    assert not list(migration.work.iterdir())
    assert not destination.exists()


def test_interrupted_cleanup_resumes_without_touching_unowned_stages(profiles, monkeypatch):
    source, destination, migration = profiles
    from products.hub.core import profile_migration

    def fail_before_receipt(_):
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(migration, "_write_receipt", fail_before_receipt)
        with pytest.raises(InterruptedError):
            migration.run(source, build)
    owner, = migration.work.glob("*.owner")
    abandoned = migration.work / owner.stem
    unowned = migration.work / "unknown-recovery-evidence"
    unowned.mkdir()
    (unowned / "do-not-erase").write_bytes(b"unknown")

    def interrupt_cleanup(path):
        assert path == abandoned
        (path / "asset").unlink()
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(profile_migration.shutil, "rmtree", interrupt_cleanup)
        migration._cleanup_stages()
    assert owner.is_file() and abandoned.is_dir()
    migration.run(source, build)
    assert not owner.exists() and not abandoned.exists()
    assert (unowned / "do-not-erase").read_bytes() == b"unknown"
    assert (destination / "asset").read_bytes() == b"source fixture"


@pytest.mark.parametrize("published", [False, True])
def test_process_exit_releases_locks_and_recovers_exact_candidate(tmp_path, published):
    source, destination = tmp_path / "legacy", tmp_path / "current"
    source.mkdir()
    (source / "asset").write_bytes(b"source fixture")
    outcome = subprocess.run([sys.executable, "-c", """
import os
import sys
from pathlib import Path
from products.hub.core.profile_compatibility import admit_profile
from products.hub.core.profile_migration import ProfileMigration
from products.hub.core.single_instance import HubInstanceLock

source, destination = map(Path, sys.argv[1:3])
published = sys.argv[3] == 'True'
def build(src, stage):
    admit_profile(stage, src, False)
    (stage / 'asset').write_bytes((src / 'asset').read_bytes())

with HubInstanceLock(destination) as lock:
    migration = ProfileMigration(lock)
    write_receipt = migration._write_receipt
    def interrupt(value):
        if published and value['state'] == 'complete':
            os._exit(73)
        write_receipt(value)
        if not published and value['state'] == 'pending':
            os._exit(73)
    migration._write_receipt = interrupt
    migration.run(source, build)
""", str(source), str(destination), str(published)], timeout=20)
    assert outcome.returncode == 73
    assert destination.exists() == published
    with HubInstanceLock(source), HubInstanceLock(destination) as lock:
        ProfileMigration(lock).run(source, lambda *_: pytest.fail("Anchored recovery must not reimport"))
    assert (destination / "asset").read_bytes() == b"source fixture"
    assert (source / "asset").read_bytes() == b"source fixture"


@pytest.mark.parametrize("version,chatter_version", [("0.1.0", 8), ("0.2.0", 9), ("0.2.1", 9), ("0.3.0", 9)])
def test_serializers_from_actual_released_packages(tmp_path, version, chatter_version):
    artifact_root = os.environ.get("STREAMHOUSE_RELEASED_ALPHA_EXES")
    if not artifact_root:
        pytest.skip("Set STREAMHOUSE_RELEASED_ALPHA_EXES to verified extracted release artifacts")
    exe = Path(artifact_root) / version / "StreamhouseHub.exe"
    source = tmp_path / "Streamhouse"
    destination = tmp_path / "current"
    # Execute only bundled owners. Use a random native QSettings namespace, never
    # the distribution's regular preference key, OAuth, or normal data root.
    name = "StreamhouseMigrationTest-" + uuid4().hex

    def read_native():
        from PySide6.QtCore import QSettings

        return QSettings(name, "Streamhouse Hub")

    try:
        _exercise_released_artifact(exe, source, destination, chatter_version, name, read_native)
    finally:
        native = read_native()
        native.setFallbacksEnabled(False)
        native.clear()
        native.sync()


def _exercise_released_artifact(exe, source, destination, chatter_version, native_name, read_native):
    subprocess.run([sys.executable, "-c", """
import importlib.abc
import importlib.util
import os
import sys
from pathlib import Path
from PyInstaller.archive.readers import CArchiveReader

assert not any(name.startswith(('products.', 'shared.')) for name in sys.modules)
archive = CArchiveReader(sys.argv[1]).open_embedded_archive('PYZ.pyz')

class ReleasedModules(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path=None, target=None):
        if not name.startswith(('products', 'shared')):
            return None
        if name not in archive.toc:
            raise ImportError(f'Module is not present in the public package: {name}')
        return importlib.util.spec_from_loader(name, self, is_package=archive.toc[name][0] in (1, 3))

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        code = archive.extract(module.__name__)
        if code is not None:
            module.__file__ = str(Path(os.environ['STREAMHOUSE_DATA_DIR']) / '.frozen' / code.co_filename)
            exec(code, module.__dict__)

sys.meta_path.insert(0, ReleasedModules())
from products.hub.automation.core_triggers import CoreTriggerStore
from products.hub.automation.custom_variables import CustomVariableStore
from products.hub.automation.queues import AutomationQueueStore
from products.hub.automation.routines import RoutineStore
from products.hub.core.backup import BackupManager, BackupPreset
from products.hub.core.secret_store import SecretStore
from products.hub.core.window_state import WindowStateStore
from products.hub.counters.models import CounterDefinition
from products.hub.counters.store import CounterStore
from products.hub.twitch.auth import TwitchToken
from products.hub.twitch.automation_triggers import TwitchEventTriggerStore
from products.hub.twitch.chatter_history import ChatterHistoryStore
from products.hub.twitch.token_store import TwitchTokenStore
from shared.streamhouse_runtime import qt_settings
from shared.streamhouse_runtime.paths import user_data_root

root = user_data_root()
queues = AutomationQueueStore()
queues.load()
queue = queues.add('Migration fixture queue')
routines = RoutineStore()
routine = routines.add('Migration test routine', queue_id=queue.queue_id)
CoreTriggerStore(routine_store=routines).add(routine.routine_id, 'application.started')
TwitchEventTriggerStore(routine_store=routines).add(routine.routine_id, 'channel.follow')
media = root.parent / 'fixture-audio.wav'
media.write_bytes(b'fixture')
routines.add_task(routine.routine_id, task_type='core.play_audio', name='Fixture audio', config={'file': str(media)})
variables = CustomVariableStore()
variables.set('global', 'fixture', 'kept')
variables.save()
CounterStore(root / 'counters').create(CounterDefinition('fixture', 'Fixture', 'item', 'items'))
TwitchTokenStore().save(TwitchToken('synthetic', 'synthetic', 123.0, [], '59001', 'fixture-broadcaster'))
TwitchTokenStore.bot_account().save(TwitchToken('synthetic', 'synthetic', 123.0, [], '59002', 'fixture-bot'))
SecretStore(root / 'obs/password.dat').save('synthetic')
SecretStore(root / 'twitch/soundboard-relay-key.dat').save('synthetic')
qt_settings.ORGANIZATION_NAME = sys.argv[2]
override = os.environ.pop('STREAMHOUSE_DATA_DIR')
try:
    native = qt_settings.streamhouse_qsettings(qt_settings.HUB_APPLICATION_NAME)
finally:
    os.environ['STREAMHOUSE_DATA_DIR'] = override
assert sys.argv[2] in native.fileName(), 'The fixture must not write the default settings key.'
from PySide6.QtWidgets import QApplication, QMainWindow
application = QApplication([])
window = QMainWindow()
window.resize(910, 620)
WindowStateStore(native).save(window)
native.setValue('window/automation_selected_routine', routine.routine_id)
native.setValue('window/automation_tab', 2)
native.setValue('raid/open_raided_channel_in_browser', False)
native.sync()
assert native.status() == native.Status.NoError, 'Cannot write disposable Windows preference fixture.'
history = ChatterHistoryStore()
if history.VERSION == 8:
    history.observe_message('12345', 'synthetic-viewer')
    record = history.records['12345']
    record.active_days = [f'2026-01-{day:02}' for day in range(1, 25)]
    record.message_count = 1000
    assert history.is_regular('12345')
    history.set_manual_group('12345', 'Viewers')
else:
    from products.hub.twitch.user_groups import UserGroupService, UserGroupStore
    history.observe_message('12345', 'synthetic-viewer')
    groups = UserGroupService(UserGroupStore())
    group = groups.create_group('Fixture group')
    groups.assign_member(group.group_id, '12345')
history.dirty = True
history.save()
BackupManager(root).create(preset=BackupPreset.EVERYTHING_ELIGIBLE)
""", str(exe), native_name], env={**os.environ, "STREAMHOUSE_DATA_DIR": str(source)}, timeout=25, check=True)
    originals = {path.relative_to(source).as_posix(): path.read_bytes()
                 for path in source.rglob("*") if path.is_file()}
    trigger_file = "automation/core_triggers.json"
    routine_file = "automation/routines.json"
    legacy = json.loads(originals[trigger_file])
    assert legacy["version"] == 2
    chatter = json.loads(originals["memory/twitch_chatters.json"])
    assert chatter["version"] == chatter_version
    if chatter_version == 8:
        assert chatter["chatters"]["12345"]["manual_group"] == "Viewers"

    with HubInstanceLock(destination) as lock:
        ProfileMigration(lock).run(source, lambda old, stage: stage_released_profile(old, stage, read_native_preferences=read_native))
    converted = json.loads((destination / trigger_file).read_bytes())
    assert converted == {"version": 3, "triggers": legacy["triggers"]}
    for path in (routine_file, routine_file + ".bak", "automation/queues.json", "automation/variables.json",
                 "twitch/event_triggers.json", "counters/index.json", "counters/fixture.json"):
        assert (destination / path).read_bytes() == originals[path]
    prefs = GuardedHubPreferences(destination / "hub-ui.ini")
    assert prefs.value("window/automation_selected_routine") == legacy["triggers"][0]["routine_id"]
    assert bytes(prefs.value("window/main_geometry")) == bytes(read_native().value("window/main_geometry"))
    assert prefs.value("window/automation_tab", type=int) == 2
    assert prefs.value("raid/open_raided_channel_in_browser", type=bool) is False
    from products.hub.twitch.chatter_history import ChatterHistoryStore
    from products.hub.twitch.token_store import TwitchTokenStore
    from products.hub.twitch.user_groups import SYSTEM_REGULAR_SUPPRESSION_ID, UserGroupService, UserGroupStore

    history = ChatterHistoryStore(destination / "memory/twitch_chatters.json")
    history.load()
    if chatter_version == 8:
        groups = UserGroupStore(destination / "memory/user_groups.json")
        groups.load()
        service = UserGroupService(groups)
        assert history.qualifies_as_regular("12345")
        assert service.is_member("12345", SYSTEM_REGULAR_SUPPRESSION_ID)
        service.sync_chatter_record(history, "12345")
        assert not service.is_regular("12345")
        service.remove_member(SYSTEM_REGULAR_SUPPRESSION_ID, "12345")
        service.sync_chatter_record(history, "12345")
        assert service.is_regular("12345")
    else:
        assert (destination / "memory/user_groups.json").read_bytes() == originals["memory/user_groups.json"]
        assert (destination / "memory/twitch_chatters.json").read_bytes() == originals["memory/twitch_chatters.json"]

    assert TwitchTokenStore(destination / "twitch-token.dat").load().user_id == "59001"
    assert TwitchTokenStore(destination / "twitch-bot-token.dat").load().user_id == "59002"
    protected = {path for path in originals if path.endswith(".dat")}
    assert protected == {"twitch-token.dat", "twitch-bot-token.dat", "obs/password.dat", "twitch/soundboard-relay-key.dat"}
    for path in protected:
        assert (destination / path).read_bytes() == originals[path]
    from products.hub.core.backup import BackupManager

    historical, = (path for path in originals if path.startswith("backups/") and path.endswith(".streamhousebackup"))
    restore_root = destination.parent / "restored"
    restore_root.mkdir()
    report = BackupManager(restore_root).restore(source / historical, create_safety=False)
    assert "routines" in report.restored_components
    restored_core = json.loads((restore_root / trigger_file).read_bytes())
    assert restored_core == converted
    if chatter_version == 8:
        restored_groups = UserGroupStore(restore_root / "memory/user_groups.json")
        restored_groups.load()
        assert UserGroupService(restored_groups).is_member("12345", SYSTEM_REGULAR_SUPPRESSION_ID)
    assert not any((restore_root / path).exists() for path in protected)
    assert not (destination / "backups").exists()
    assert (destination.parent / "fixture-audio.wav").read_bytes() == b"fixture"
    packaged = os.environ.get("STREAMHOUSE_PACKAGED_MIGRATION_DRIVER")
    if packaged:
        _check_packaged_first_launch(packaged, source, originals, native_name, exe.parent.name)
    assert {path.relative_to(source).as_posix(): path.read_bytes()
            for path in source.rglob("*") if path.is_file()} == originals


def _check_packaged_first_launch(exe, source, originals, namespace, version):
    from products.hub.core.profile_compatibility import PROFILE_DIRECTORY

    root = source.parent / PROFILE_DIRECTORY / "default"
    (source.parent / ".disposable-profile-fixture").touch()

    def launch(operation="normal"):
        return subprocess.run([exe, operation, str(source.parent), namespace], capture_output=True, text=True, timeout=40)

    if version in {"0.1.0", "0.2.0"}:
        operation = "pending" if version == "0.1.0" else "activated"
        stopped = launch(operation)
        assert stopped.returncode == 73, stopped.stdout + stopped.stderr
        assert root.exists() == (operation == "activated")
    started = launch()
    assert started.returncode == 0, started.stdout + started.stderr
    manifest = (root / "profile.json").read_bytes()
    for name, expected in originals.items():
        if name.endswith(".dat") or name in {"automation/routines.json", "twitch/event_triggers.json"}:
            assert (root / name).read_bytes() == expected
    repeated = launch()
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    assert (root / "profile.json").read_bytes() == manifest
    root.rename(root.with_name("removed-fixture"))
    missing = launch()
    assert missing.returncode == 1, missing.stdout + missing.stderr
    assert "will not reimport" in missing.stdout
    assert not root.exists()
