import json
import os
from threading import Event, get_ident

import pytest
from PySide6.QtCore import QByteArray, QSettings
from PySide6.QtWidgets import QApplication, QMainWindow, QSplitter

from products.hub.automation.quick_actions import QuickActionStore
from products.hub.core.profile_compatibility import ProfileStartupBlocked, admit_profile
from products.hub.core.secret_store import SecretStore
from products.hub.core.single_instance import HubInstanceLock
from products.hub.core.window_state import WindowStateStore
from products.hub.counters.models import CounterDefinition
from products.hub.counters.store import CounterStore
from products.hub.integrations.music_player import MusicPlayerConfig, MusicPlayerConfigStore
from products.hub.twitch.auth import TwitchToken
from products.hub.twitch.token_store import TwitchTokenStore
from shared.streamhouse_runtime.json_store import JsonWriteBlocked
from shared.streamhouse_runtime.paths import bind_data_profile
from products.hub.core.preferences import GuardedHubPreferences
from shared.streamhouse_runtime.store_presence import bind_store_inventory


@pytest.fixture
def profile(tmp_path):
    path = tmp_path / "profile"
    return path, tmp_path / "unused-legacy"


def _inventory(root):
    return set(json.loads((root / "profile.json").read_bytes())["established_stores"])


@pytest.mark.parametrize("relative", ["automation/quick_actions.json", "hub-ui.ini"])
def test_missing_previously_optional_store_blocks_new_owner_and_restart(profile, relative):
    root, legacy = profile
    inventory = admit_profile(root, legacy, False)
    assert not _inventory(root)
    path = root / relative
    with bind_data_profile(root), bind_store_inventory(inventory):
        if path.suffix == ".ini":
            prefs = GuardedHubPreferences(path)
            prefs.setValue("window/layout_mode", "portrait")
            prefs.sync()
            load = lambda: GuardedHubPreferences(path)
        else:
            QuickActionStore(path).add("Example", "stable-routine")
            load = QuickActionStore(path).load
        assert relative in _inventory(root)
        path.unlink()
        with pytest.raises(JsonWriteBlocked):
            load()
    before = (root / "profile.json").read_bytes()
    with pytest.raises(ProfileStartupBlocked, match="Previously established store"):
        admit_profile(root, legacy, False)
    assert not path.exists()
    assert (root / "profile.json").read_bytes() == before


def test_inventory_adopts_valid_preexisting_files_once_and_not_missing_modules(profile):
    root, legacy = profile
    admit_profile(root, legacy, False)
    marker = root / "profile.json"
    old = json.loads(marker.read_bytes())
    old.pop("established_stores")
    old["required_reader_capabilities"].remove("established-stores-v1")
    marker.write_text(json.dumps(old), encoding="utf-8")
    actions = root / "automation/quick_actions.json"
    QuickActionStore(actions).add("Existing", "stable-routine")
    evidence = actions.read_bytes()
    admit_profile(root, legacy, False)
    assert _inventory(root) == {"automation/quick_actions.json"}
    assert actions.read_bytes() == evidence
    before = marker.read_bytes()
    admit_profile(root, legacy, False)
    assert marker.read_bytes() == before


def test_explicit_counter_deletion_retires_the_value_store(profile):
    root, legacy = profile
    with HubInstanceLock(root) as lock:
        inventory = admit_profile(root, legacy, False, recovery_lock=lock)
        with bind_data_profile(root), bind_store_inventory(inventory):
            store = CounterStore(root / "counters")
            store.create(CounterDefinition("points", "Points", "point", "points"))
            assert "counters/points.json" in _inventory(root)
            with pytest.raises(OSError, match="requires transactional"):
                store.delete("points")
            assert store.reserve_delete("points", apply_now=True)
            assert "counters/points.json" not in _inventory(root)
    admit_profile(root, legacy, False)
    assert store.list_definitions() == []


@pytest.mark.parametrize("interrupted", [False, True])
def test_failed_first_publication_reserves_membership_or_rolls_back_cleanly(profile, monkeypatch, interrupted):
    from shared.streamhouse_runtime import json_store

    class Interrupted(BaseException):
        pass

    root, legacy = profile
    inventory = admit_profile(root, legacy, False)
    path = root / "automation/quick_actions.json"

    def fail_publication(target, data, **options):
        assert target == path
        assert "automation/quick_actions.json" in _inventory(root)
        if interrupted:
            raise Interrupted
        raise OSError("fixture I/O error")

    with bind_data_profile(root), bind_store_inventory(inventory):
        with monkeypatch.context() as patch:
            patch.setattr(json_store, "atomic_write_bytes", fail_publication)
            with pytest.raises(Interrupted if interrupted else OSError):
                QuickActionStore(path).add("Example", "stable-routine")
        assert not path.exists()
        if not interrupted:
            QuickActionStore(path).add("Example", "stable-routine")

    if interrupted:
        with pytest.raises(ProfileStartupBlocked, match="Previously established"):
            admit_profile(root, legacy, False)
    else:
        admit_profile(root, legacy, False)


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI integration")
def test_dpapi_renewal_stale_clear_and_explicit_sign_out(profile):
    root, legacy = profile
    inventory = admit_profile(root, legacy, False)
    with bind_data_profile(root), bind_store_inventory(inventory):
        broadcaster = TwitchTokenStore()
        bot = TwitchTokenStore.bot_account()
        old = TwitchToken("fixture-access", "fixture-refresh", 100, [], "1")
        renewed = TwitchToken("fixture-rotated", "fixture-rotated-refresh", 200, [], "1")
        broadcaster.save(old)
        bot.save(old)
        assert b"fixture-access" not in broadcaster.path.read_bytes()
        stale = TwitchTokenStore(broadcaster.path)
        assert stale.load() == old
        broadcaster.save(renewed)
        with pytest.raises(JsonWriteBlocked):
            stale.clear()
        with pytest.raises(JsonWriteBlocked):
            stale.save(old)
        assert TwitchTokenStore(broadcaster.path).load() == renewed
        broadcaster.clear()
        assert not broadcaster.path.exists()
        assert bot.load() == old
        assert _inventory(root) == {"twitch-bot-token.dat"}
    admit_profile(root, legacy, False)
    assert not list(root.rglob("*.dat.bak"))


def test_corrupt_dpapi_file_never_authorizes_replacement_or_clear(profile):
    root, legacy = profile
    inventory = admit_profile(root, legacy, False)
    target = root / "obs/password.dat"
    target.parent.mkdir()
    target.write_bytes(b"invalid encrypted evidence")
    with bind_data_profile(root), bind_store_inventory(inventory):
        store = SecretStore(target)
        with pytest.raises(OSError):
            store.load()
        with pytest.raises(JsonWriteBlocked):
            store.save("synthetic value")
        with pytest.raises(JsonWriteBlocked):
            store.clear()
    before = (root / "profile.json").read_bytes()
    with pytest.raises(ProfileStartupBlocked, match="password.dat could not be validated"):
        admit_profile(root, legacy, False)
    assert target.read_bytes() == b"invalid encrypted evidence"
    assert (root / "profile.json").read_bytes() == before


def test_qt_updates_preserve_unknown_keys_and_stale_writer_cannot_overwrite(profile):
    root, legacy = profile
    inventory = admit_profile(root, legacy, False)
    path = root / "hub-ui.ini"
    path.write_bytes(b"[future]\nuntouched=keep me\n")
    with bind_data_profile(root), bind_store_inventory(inventory):
        stale = GuardedHubPreferences(path)
        current = GuardedHubPreferences(path)
        MusicPlayerConfigStore(settings=current).save(MusicPlayerConfig(auto_connect=True))
        current.setValue("window/layout_mode", "landscape")
        current.sync()
        assert GuardedHubPreferences(path).value("future/untouched") == "keep me"
        expected = path.read_bytes()
        stale.setValue("window/layout_mode", "portrait")
        stale.sync()
        assert path.read_bytes() == expected
    assert "hub-ui.ini" in _inventory(root)
    admit_profile(root, legacy, False)


@pytest.mark.parametrize("bad", [b"[window]\nautomation_tab=not-an-index\n", b""])
def test_invalid_qt_preferences_block_startup_without_rewriting(profile, bad):
    root, legacy = profile
    admit_profile(root, legacy, False)
    path = root / "hub-ui.ini"
    path.write_bytes(bad)
    with pytest.raises(ProfileStartupBlocked, match="hub-ui.ini could not be validated"):
        admit_profile(root, legacy, False)
    assert path.read_bytes() == bad


def test_qt_invalid_pending_preference_cannot_replace_good_file(profile):
    root, legacy = profile
    inventory = admit_profile(root, legacy, False)
    path = root / "hub-ui.ini"
    with bind_data_profile(root), bind_store_inventory(inventory):
        owner = GuardedHubPreferences(path)
        owner.setValue("window/layout_mode", "portrait")
        owner.sync()
        before = path.read_bytes()
        owner.setValue("window/automation_tab", "not-an-index")
        owner.setValue("window/layout_mode", "landscape")
        owner.sync()
        assert path.read_bytes() == before


def test_qt_rejected_layout_is_not_replaced_by_shutdown_defaults(profile):
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    root, legacy = profile
    admit_profile(root, legacy, False)
    path = root / "hub-ui.ini"
    seed = QSettings(str(path), QSettings.Format.IniFormat)
    # The version and size look valid, but Qt rejects the missing dock marker.
    seed.setValue("window/main_state", QByteArray(b"\0\0\0\xff" + bytes(38)))
    seed.sync()
    before = path.read_bytes()
    store = WindowStateStore(GuardedHubPreferences(path))
    window = QMainWindow()
    assert not store.restore(window)
    store.save(window)
    assert path.read_bytes() == before
    window.close()


def test_real_qt_state_round_trips_after_first_save(profile):
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    root, legacy = profile
    inventory = admit_profile(root, legacy, False)
    with bind_data_profile(root), bind_store_inventory(inventory):
        window = QMainWindow()
        splitter = QSplitter(window)
        splitter.setObjectName("automationSplitter")
        window.setCentralWidget(splitter)
        store = WindowStateStore()
        store.save(window)
        assert (root / "hub-ui.ini").is_file()
        assert WindowStateStore().restore(window)
        window.close()
    admit_profile(root, legacy, False)


def test_live_preferences_flush_ordered_updates_off_the_caller_thread(profile, monkeypatch):
    root, legacy = profile
    inventory = admit_profile(root, legacy, False)
    path = root / "hub-ui.ini"
    entered, release = Event(), Event()
    caller = get_ident()
    threads = []
    with bind_data_profile(root), bind_store_inventory(inventory):
        owner = GuardedHubPreferences(path)
        write = owner._write

        def delayed(snapshot):
            threads.append(get_ident())
            entered.set()
            if release.wait(timeout=5):
                write(snapshot)

        monkeypatch.setattr(owner, "_write", delayed)
        owner.start_worker()
        try:
            owner.setValue("window/layout_mode", "portrait")
            owner.sync()
            assert entered.wait(timeout=5)
            assert not path.exists()
            owner.setValue("window/layout_mode", "landscape")
            owner.sync()
            assert owner.value("window/layout_mode") == "landscape"
        finally:
            release.set()
            owner.finish()
        assert len(threads) == 2 and len(set(threads)) == 1 and caller not in threads
        assert GuardedHubPreferences(path).value("window/layout_mode") == "landscape"
