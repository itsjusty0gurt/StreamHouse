from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from products.hub.core import profile_compatibility as compatibility
from products.hub.core import profile_transactions as transactions
from products.hub.core.backup import BackupError, BackupManager
from products.hub.core.single_instance import HubInstanceLock
from products.hub.hub_main import main
from shared.streamhouse_runtime.paths import bind_data_profile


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
