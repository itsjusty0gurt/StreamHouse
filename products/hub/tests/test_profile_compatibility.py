from __future__ import annotations

import json
import os
from pathlib import Path
from types import ModuleType

import pytest

from products.hub.hub_main import main
from products.hub.core.profile_compatibility import (
    MANIFEST_FILENAME, PROFILE_DIRECTORY, ProfileStartupBlocked, admit_profile, resolve_profile,
)
from shared.streamhouse_runtime.paths import bind_data_profile, user_data_root


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes()
            for path in root.rglob("*") if path.is_file()}


@pytest.fixture
def roots(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("STREAMHOUSE_DATA_DIR", raising=False)
    return resolve_profile(None)


def test_legacy_default_blocks_before_profile_or_diagnostics_are_created(roots):
    root, legacy, _ = roots
    legacy.mkdir()
    (legacy / "original").write_bytes(b"untouched")
    before = _snapshot(legacy)
    notices = []
    assert main(diagnostics_factory=lambda _: pytest.fail("diagnostics must not start"),
                notice=notices.append) == 1
    expected = "unrecognized data" if os.name == "nt" else "staged upgrade"
    assert expected in notices[0]
    assert not root.exists()
    assert _snapshot(legacy) == before
    assert resolve_profile(root)[2]


def test_fresh_root_admission_and_profile_preferences_are_process_local(roots):
    from products.hub.core.preferences import hub_preferences

    root, legacy, is_default = roots
    assert root.parent.name == PROFILE_DIRECTORY and root != legacy
    assert not root.exists()
    admit_profile(root, legacy, is_default)
    marker = (root / MANIFEST_FILENAME).read_bytes()
    with bind_data_profile(root):
        assert user_data_root() == root
        assert "STREAMHOUSE_DATA_DIR" not in os.environ
        assert Path(hub_preferences().fileName()) == root / "hub-ui.ini"
    admit_profile(root, legacy, is_default)
    assert (root / MANIFEST_FILENAME).read_bytes() == marker
    assert not legacy.exists()


@pytest.mark.skipif(os.name != "nt", reason="Automatic Alpha migration is Windows-only")
@pytest.mark.parametrize("choice", [None, "profile", "windows"])
def test_default_startup_automatically_activates_a_qualified_alpha_profile(roots, monkeypatch, tmp_path, choice):
    from types import SimpleNamespace
    from PySide6.QtCore import QSettings
    from products.hub.core.profile_migration import ProfileMigration

    root, legacy, _ = roots
    source = legacy / "automation/core_triggers.json"
    source.parent.mkdir(parents=True)
    source.write_bytes(b'{"version":2,"triggers":[]}')
    native_path = tmp_path / "legacy-native-fixture.ini"
    if choice is not None:
        (legacy / "hub-ui.ini").write_bytes(b"[window]\nautomation_tab=2\n")
        windows = QSettings(str(native_path), QSettings.Format.IniFormat)
        windows.setValue("window/automation_tab", 3)
        windows.sync()
    before = _snapshot(legacy)
    start = ProfileMigration.consider_default_import

    def isolated_preferences(self, legacy_root, **kwargs):
        start(self, legacy_root, read_native_preferences=lambda: QSettings(
            str(native_path), QSettings.Format.IniFormat,
        ), **kwargs)

    monkeypatch.setattr(ProfileMigration, "consider_default_import", isolated_preferences)
    monkeypatch.setattr("products.hub.hub_main.Logger.setup", lambda **_: None)
    monkeypatch.setattr("products.hub.hub_main.Logger.info", lambda *_, **__: None)
    def diagnostics(path):
        assert path == root
        assert json.loads((root / "automation/core_triggers.json").read_bytes())["version"] == 3
        return SimpleNamespace(
            session_id="test", logs_directory=root / "logs", NORMAL_LOG_RETENTION=1,
            install_exception_hooks=lambda: None, checkpoint=lambda _: None,
        )
    if choice is not None:
        from products.hub.core.preferences import GuardedHubPreferences

        notices = []
        assert main(diagnostics_factory=lambda _: pytest.fail("Diagnostics must not start"),
                    notice=notices.append) == 1
        assert "--legacy-preference-source=profile" in notices[0]
        assert "--legacy-preference-source=windows" in notices[0]
        assert not root.exists() and _snapshot(legacy) == before

    assert main(diagnostics_factory=diagnostics, runner=lambda _: None, notice=pytest.fail,
                legacy_preference_source=choice) == 0
    assert _snapshot(legacy) == before
    if choice is not None:
        assert GuardedHubPreferences(root / "hub-ui.ini").value("window/automation_tab", type=int) == (
            2 if choice == "profile" else 3
        )


def test_explicit_unmarked_data_is_not_adopted(roots, tmp_path):
    _, legacy, _ = roots
    override = tmp_path / "existing"
    override.mkdir()
    (override / "routines.json.bak").write_bytes(b"evidence")
    before = _snapshot(override)
    with pytest.raises(ProfileStartupBlocked, match="staged upgrade"):
        admit_profile(override, legacy, False)
    assert _snapshot(override) == before
    with pytest.raises(ProfileStartupBlocked, match="overlaps"):
        resolve_profile(legacy / "child")


def test_nested_profile_path_cannot_get_a_separate_writable_lock(roots):
    root, legacy, is_default = roots
    admit_profile(root, legacy, is_default)
    nested = root / "automation" / "new-profile"
    with pytest.raises(ProfileStartupBlocked, match="inside another Hub profile"):
        resolve_profile(nested)
    assert not nested.exists()


@pytest.mark.parametrize("condition,expected", [
    ("epoch", "epoch"), ("capability", "capabilities"), ("manifest-json", "valid JSON"),
    ("primary-json", "valid JSON"), ("future-version", "unsupported storage version"),
    ("backup-only", "recovery copy"), ("same-schema-event", "event type"),
    ("missing-link", "routine links"),
])
def test_incompatible_or_failed_preflight_leaves_primary_and_backup_bytes(roots, condition, expected):
    root, legacy, is_default = roots
    admit_profile(root, legacy, is_default)
    marker = root / MANIFEST_FILENAME
    manifest = json.loads(marker.read_bytes())
    if condition == "epoch":
        manifest["storage_epoch"] += 1
    if condition == "capability":
        manifest["required_reader_capabilities"].append("future-trigger-catalog")
    marker.write_text("{" if condition == "manifest-json" else json.dumps(manifest), encoding="utf-8")
    store = root / "twitch/event_triggers.json"
    store.parent.mkdir()
    base = {"version": 4, "first_message": {"raid_suppression_enabled": True,
            "raid_suppression_minutes": 3}, "triggers": []}
    store.with_suffix(".json.bak").write_text(json.dumps(base), encoding="utf-8")
    if condition != "backup-only":
        if condition == "future-version":
            base["version"] = 10
        if condition in ("same-schema-event", "missing-link"):
            base["triggers"].append({"event_type": "future.event" if condition == "same-schema-event"
                                    else "channel.follow", "trigger_id": "t", "routine_id": "r"})
        store.write_text("{" if condition == "primary-json" else json.dumps(base), encoding="utf-8")
    before = _snapshot(root)
    notices = []
    assert main(data_root=root, diagnostics_factory=lambda _: pytest.fail("diagnostics must not start"),
                notice=notices.append) == 1
    assert expected in notices[0]
    assert _snapshot(root) == before


@pytest.mark.parametrize(("release_directory", "released_version"), [
    ("0.1.0", "0.1.0"),
    ("0.2.0", "0.2.0-alpha"),
    ("0.2.1", "0.2.1-alpha"),
    ("0.3.0", "0.3.0-alpha"),
])
def test_packaged_public_legacy_resolver_cannot_find_new_default(roots, release_directory, released_version):
    # Execute only the released resolver from its actual Windows package. The
    # old GUI would unconditionally open the real user's native QSettings.
    artifacts = os.environ.get("STREAMHOUSE_RELEASED_ALPHA_EXES")
    if not artifacts:
        pytest.skip("Set STREAMHOUSE_RELEASED_ALPHA_EXES to verified extracted release artifacts")
    exe = Path(artifacts) / release_directory / "StreamhouseHub.exe"
    from PyInstaller.archive.readers import CArchiveReader

    pyz = CArchiveReader(exe).open_embedded_archive("PYZ.pyz")
    version_module = ModuleType("released_version")
    if release_directory == "0.1.0":
        exec(pyz.extract("shared.streamhouse_runtime.version"), version_module.__dict__)
        assert version_module.VERSION == released_version
    else:
        exec(pyz.extract("products.hub.version"), version_module.__dict__)
        assert version_module.HUB_VERSION == released_version
    name = "shared.streamhouse_runtime.paths"
    legacy_module = ModuleType(name)
    exec(pyz.extract(name), legacy_module.__dict__)
    root, legacy, is_default = roots
    admit_profile(root, legacy, is_default)
    (root / "hub-ui.ini").write_bytes(b"[General]\nfixture=private\n")
    before = _snapshot(root)
    with bind_data_profile(root):
        legacy_target = legacy_module.user_data_root().resolve()
        assert legacy_target == legacy
        (legacy_target / "legacy-test").write_bytes(b"disposable legacy write")
    assert _snapshot(root) == before


def test_invalid_queues_do_not_reach_startup_reset(roots):
    root, legacy, is_default = roots
    admit_profile(root, legacy, is_default)
    path = root / "automation/queues.json"
    path.parent.mkdir()
    path.write_text('{"version": 1, "queues": "not a list"}', encoding="utf-8")
    before = _snapshot(root)
    notices = []
    assert main(data_root=root, diagnostics_factory=lambda _: pytest.fail("unexpected startup"),
                notice=notices.append) == 1
    assert "queues" in notices[0]
    assert _snapshot(root) == before


@pytest.mark.parametrize("queue_file_exists", [False, True])
def test_missing_assigned_queue_never_normalizes_routine_on_startup(roots, queue_file_exists):
    from products.hub.automation.queues import AutomationQueueStore
    from products.hub.automation.routines import RoutineStore

    root, legacy, is_default = roots
    admit_profile(root, legacy, is_default)
    RoutineStore(root / "automation/routines.json").add("Linked", queue_id="missing-queue")
    queue = AutomationQueueStore(root / "automation/queues.json")
    if queue_file_exists:
        queue.load()
    before = _snapshot(root)
    notices = []
    assert main(data_root=root, diagnostics_factory=lambda _: pytest.fail("unexpected startup"),
                notice=notices.append) == 1
    assert "queues.json" in notices[0]
    assert _snapshot(root) == before


def test_saved_hub_settings_header_is_admitted_on_restart(roots):
    from products.hub.core.settings import AppSettings, SettingsStore

    root, legacy, is_default = roots
    from shared.streamhouse_runtime.paths import bind_data_profile
    from shared.streamhouse_runtime.store_presence import bind_store_inventory

    inventory = admit_profile(root, legacy, is_default)
    with bind_data_profile(root), bind_store_inventory(inventory):
        SettingsStore(root / "config/settings.json").save(AppSettings())
    before = _snapshot(root)
    admit_profile(root, legacy, is_default)
    assert _snapshot(root) == before


def test_quarantined_twitch_data_does_not_become_a_writable_empty_store(roots):
    root, legacy, is_default = roots
    admit_profile(root, legacy, is_default)
    archive = root / "twitch/corrupt/event_triggers-synthetic.json"
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b"preserved")
    before = _snapshot(root)
    with pytest.raises(ProfileStartupBlocked, match="quarantined copies"):
        admit_profile(root, legacy, is_default)
    assert _snapshot(root) == before
