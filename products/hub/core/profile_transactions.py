"""Cold-profile, write-ahead transactions. The manifest, not the journal, commits."""

from __future__ import annotations

import base64
import json
import ntpath
import os
import re
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from products.hub.core.profile_compatibility import (
    INVENTORY_CAPABILITY,
    COUNTER_RETIREMENT_CAPABILITY,
    MANIFEST_FILENAME,
    PROTECTED_TRANSACTION_CAPABILITY,
    TRANSACTION_CAPABILITY,
    ProfileStartupBlocked,
    _check_manifest,
    _check_private_stores,
    _check_stores,
    _profile_headers,
    _tracked_store,
)
from products.hub.core.single_instance import HubInstanceLock
from shared.streamhouse_runtime.json_store import atomic_write_bytes, guarded_publication
from shared.streamhouse_runtime.paths import bound_data_profile
from shared.streamhouse_runtime.store_presence import bound_inventory_for


JOURNAL_DIRECTORY = ".profile-transactions"
JOURNAL_VERSION = 1
PROTECTED_JOURNAL_VERSION = 2
COUNTER_RETIREMENT_VERSION = 3
COUNTER_RECOVERY_DIRECTORY = ".counter-recovery"
COUNTER_INDEX = "counters/index.json"
PROTECTED_PAIRS = {
    "obs/connection.json": "obs/password.dat",
    "twitch/soundboard-relay.json": "twitch/soundboard-relay-key.dat",
}


class TransactionBlocked(ProfileStartupBlocked):
    """Recovery could not establish authority to proceed."""


def _id(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


def _hash(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def fingerprint(data: bytes | None) -> str | None:
    return sha256(data).hexdigest() if data is not None else None


def validate_manifest_transaction(document: dict) -> None:
    last = document.get("last_profile_transaction")
    anchor = document.get("pending_transaction")
    if (
        INVENTORY_CAPABILITY not in document["required_reader_capabilities"]
        or ("last_profile_transaction" in document and not _id(last))
        or (anchor is None and ("pending_transaction" in document or last is None))
        or (anchor is not None and (
            not isinstance(anchor, dict) or set(anchor) != {"id", "sha256"}
            or not _id(anchor["id"]) or not _hash(anchor["sha256"]) or anchor["id"] == last
        ))
    ):
        raise TransactionBlocked("Invalid or stale profile transaction metadata.")


def _primary(name: object) -> bool:
    return (
        isinstance(name, str) and name.endswith(".json")
        and not ntpath.isreserved(name) and _tracked_store(name)
    )


def _encode(document: dict) -> bytes:
    return (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _pack(data: bytes | None) -> str | None:
    return base64.b64encode(data).decode("ascii") if data is not None else None


def _unpack(data: object) -> bytes | None:
    if data is None:
        return None
    if not isinstance(data, str):
        raise ValueError("Invalid journal image.")
    return base64.b64decode(data, validate=True)


def scrub_counter_recovery(root: Path, user_id: str) -> int:
    """Apply viewer erasure to verified, non-live Counter retirement copies."""
    from products.hub.counters.store import CounterStore

    def verify_path(path: Path) -> None:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise TransactionBlocked("Counter recovery evidence is redirected.")

    with guarded_publication():
        directory = root / COUNTER_RECOVERY_DIRECTORY
        try:
            verify_path(directory)
        except FileNotFoundError:
            return 0
        if "pending_transaction" in _check_manifest(root / MANIFEST_FILENAME):
            raise TransactionBlocked("Reopen Hub to recover the pending transaction before changing Counter recovery copies.")
        changed = 0
        for path in directory.glob("*.json"):
            if not _id(path.stem):
                continue
            verify_path(path)
            raw = path.read_bytes()
            removed = False
            try:
                record = json.loads(raw)
                if type(record["version"]) is not int or record["version"] != 1:
                    raise ValueError
                for name in ("value", "recovery_copy"):
                    stored = _unpack(record[name])
                    if stored is None and name == "recovery_copy":
                        continue
                    values = CounterStore._validate_counter_payload(json.loads(stored), record["counter_id"])
                    if user_id in values["viewers"]:
                        del values["viewers"][user_id]
                        record[name] = _pack(_encode(values))
                        removed = True
            except (AttributeError, KeyError, TypeError, ValueError):
                raise TransactionBlocked("Counter recovery evidence could not be validated.") from None
            if removed:
                def unchanged():
                    verify_path(path)
                    if path.read_bytes() != raw:
                        raise TransactionBlocked("Counter recovery evidence changed before erasure.")

                atomic_write_bytes(path, _encode(record), before_replace=unchanged)
                changed += 1
        return changed


@dataclass(frozen=True)
class StoreChange:
    relative_path: str
    expected_sha256: str | None
    replacement: bytes | None


def reserve_guarded_json_changes(writes, *, apply_now: bool = False) -> bool:
    """Convert loaded store permissions into a publication request on a worker."""
    from products.hub.core.profile_compatibility import profile_store_generation

    root = bound_data_profile()
    if root is None or (inventory := bound_inventory_for(root)) is None:
        raise TransactionBlocked("Paired publication requires the active Hub profile.")
    with guarded_publication():
        generation = profile_store_generation(root)
        expected = dict(generation)
        changes = []
        for store, payload, parser in writes:
            name = store.path.absolute().relative_to(root).as_posix()
            store.require_current()
            if store._permit != (expected.get(name), expected.get(name + ".bak")):
                raise TransactionBlocked(f"{name} changed while preparing paired publication.")
            changes.append(StoreChange(name, expected.get(name), store._encode(payload, parser)))
        return inventory.authorize_restart_transaction(changes, generation, apply_now=apply_now)


class ProfileTransactionCoordinator:
    """Stage under exclusive ownership and recover before a profile is bound.

    Ordinary requests can target only JSON primaries. A protected request is
    scoped to one registered configuration and its DPAPI credential. Existing
    recovery copies are generation guards, not write targets.
    """

    def __init__(self, root: Path, ownership: HubInstanceLock | None, *, restart_inventory=None) -> None:
        self.root = root.resolve()
        self.ownership = ownership
        self.manifest = self.root / MANIFEST_FILENAME
        self._restart_inventory = restart_inventory

    def _require_ownership(self) -> None:
        if self._restart_inventory is not None:
            if (self.ownership is not None and self.ownership.acquired
                and self.ownership.data_root == self.root
                and bound_inventory_for(self.root) is self._restart_inventory):
                return
            raise TransactionBlocked("The active profile no longer owns this Restore reservation.")
        if (
            self.ownership is None or not self.ownership.owned_by_current_thread
            or self.ownership.data_root != self.root or bound_data_profile() is not None
        ):
            raise TransactionBlocked("Profile recovery requires an exclusive, unbound profile.")

    def _path(self, relative: str) -> Path:
        current = self.root
        for part in relative.split("/"):
            current /= part
            try:
                entry = current.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(entry.st_mode) or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise TransactionBlocked("A transaction path is redirected; nothing was opened there.")
        return current

    def _read(self, relative: str) -> bytes | None:
        path = self._path(relative)
        try:
            if not stat.S_ISREG(path.lstat().st_mode):
                raise TransactionBlocked("A transaction source is not a regular file.")
            return path.read_bytes()
        except FileNotFoundError:
            return None

    def _read_manifest(self) -> tuple[bytes, dict]:
        raw = self._read(MANIFEST_FILENAME)
        if raw is None:
            raise TransactionBlocked("The profile manifest is missing.")
        document = _check_manifest(self.manifest)
        self._require_manifest(raw)
        return raw, document

    def _require_manifest(self, raw: bytes) -> None:
        self._require_ownership()
        if self._read(MANIFEST_FILENAME) != raw:
            raise TransactionBlocked("The profile manifest changed during the transaction.")

    def cleanup(self) -> None:
        """Remove only owned journal payloads that the manifest cannot replay."""
        if self._restart_inventory is not None and not self._restart_inventory.owns_inline_publication():
            raise TransactionBlocked("Recovery cleanup requires an unbound profile.")
        raw, document = self._read_manifest()
        directory = self._path(JOURNAL_DIRECTORY)
        if not directory.exists():
            return
        active = document.get("pending_transaction", {}).get("id")
        for marker in directory.glob("*.owner"):
            transaction = marker.stem
            if not _id(transaction) or transaction == active:
                continue
            relative = f"{JOURNAL_DIRECTORY}/{transaction}"
            try:
                value = json.loads(self._read(relative + ".owner") or b"")
                if (set(value) != {"version", "profile", "id", "sha256"}
                    or type(value["version"]) is not int or value["version"] != 1
                    or value["profile"] != document["profile_id"] or value["id"] != transaction
                    or not _hash(value["sha256"])):
                    continue
                journal = self._read(relative + ".json")
                if journal is not None and fingerprint(journal) != value["sha256"]:
                    continue
                # Preparing files can be incomplete. Their exact name and
                # ownership were recorded before any journal bytes were written.
                temporary = self._path(relative + ".preparing")
                try:
                    if not stat.S_ISREG(temporary.lstat().st_mode):
                        continue
                except FileNotFoundError:
                    pass
                self._require_manifest(raw)
                temporary.unlink(missing_ok=True)
                self._path(relative + ".json").unlink(missing_ok=True)
                self._path(relative + ".owner").unlink()
            except (OSError, TypeError, AttributeError, KeyError, ValueError, TransactionBlocked):
                from shared.streamhouse_runtime.logger import Logger

                Logger.warning("Inactive profile transaction evidence could not be cleaned safely.", source="DATA")

    def _generation(self, protected_pair: str | None = None, recovery_file: str | None = None) -> dict[str, str]:
        current = {}
        self._path("counters")
        for name in _profile_headers(self.root):
            if not _primary(name):
                raise TransactionBlocked("The profile contains an unrecognized JSON store.")
            for relative in (name, name + ".bak"):
                data = self._read(relative)
                if data is not None:
                    current[relative] = fingerprint(data)
        if protected_pair is not None:
            secret = PROTECTED_PAIRS[protected_pair]
            contents = self._read(secret)
            if contents is not None:
                current[secret] = fingerprint(contents)
        if recovery_file is not None:
            contents = self._read(recovery_file)
            if contents is not None:
                current[recovery_file] = fingerprint(contents)
        return current

    def _validate_candidate(
        self, manifest: dict, unchanged: dict[str, str],
        changes: dict, *, protected_pair: str | None = None, recovery_file: str | None = None,
    ) -> None:
        secret = PROTECTED_PAIRS.get(protected_pair)
        with TemporaryDirectory(prefix="hub-transaction-validation-") as directory:
            stage = Path(directory)
            # Credentials and Qt preferences stay in place and are independently checked.
            projected = {**manifest, "established_stores": [
                name for name in manifest["established_stores"] if _primary(name)
            ]}
            (stage / MANIFEST_FILENAME).write_bytes(_encode(projected))
            for name, digest in unchanged.items():
                data = self._read(name)
                if data is None or fingerprint(data) != digest:
                    raise TransactionBlocked("An unchanged store changed during validation.")
                if name == secret:
                    continue
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            for name, (_, after) in changes.items():
                if name == recovery_file:
                    continue  # This is independent recovery evidence, not an active store.
                if name == secret:
                    if after is not None:
                        from products.hub.core.secret_store import SecretStore

                        try:
                            SecretStore(self._path(name))._decode(after)
                        except (OSError, ValueError):
                            raise TransactionBlocked("The replacement is not a valid protected credential.") from None
                    continue
                if after is not None:
                    target = stage / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(after)
            _check_stores(stage)
        _check_private_stores(self.root)

    def commit(self, changes: Iterable[StoreChange]) -> str:
        """Validate and commit all changes, or require recovery before reuse."""
        if self._restart_inventory is not None:
            raise TransactionBlocked("Restore may only reserve a transaction for restart.")
        transaction = self.prepare(changes)
        self.recover()
        return transaction

    def _counter_retirement(self, counter_id: str, recovery_file: str) -> tuple[list[StoreChange], str]:
        from products.hub.counters.models import validate_counter_id
        from products.hub.counters.store import CounterStore

        if validate_counter_id(counter_id) != counter_id or counter_id == "index":
            raise TransactionBlocked("Invalid Counter retirement target.")
        value_file = f"counters/{counter_id}.json"
        backup_file = value_file + ".bak"
        index_raw, value_raw, backup_raw = map(self._read, (COUNTER_INDEX, value_file, backup_file))
        if index_raw is None or value_raw is None or self._read(recovery_file) is not None:
            raise TransactionBlocked("Counter retirement requires established values and an unused recovery path.")
        index = json.loads(index_raw)
        definitions = CounterStore._definitions_from_payload(index)
        if not any(item.counter_id == counter_id for item in definitions):
            raise TransactionBlocked("The Counter no longer has a definition.")
        for raw in (value_raw, backup_raw):
            if raw is not None:
                CounterStore._validate_counter_payload(json.loads(raw), counter_id)
        definition, = (item for item in index["counters"] if item["counter_id"] == counter_id)
        retained = dict(index, counters=[item for item in index["counters"] if item["counter_id"] != counter_id])
        artifact = _encode({"version": 1, "counter_id": counter_id, "definition": definition,
                            "value": _pack(value_raw), "recovery_copy": _pack(backup_raw)})
        return [
            StoreChange(recovery_file, None, artifact),
            StoreChange(COUNTER_INDEX, fingerprint(index_raw), _encode(retained)),
            StoreChange(value_file, fingerprint(value_raw), None),
            StoreChange(backup_file, fingerprint(backup_raw), None),
        ], backup_file

    def prepare(
        self, changes: Iterable[StoreChange], *, protected_pair: str | None = None, retire_counter: str | None = None,
    ) -> str:
        """Durably reserve a validated change set; do not publish the store images."""
        self._require_ownership()
        raw, document = self._read_manifest()
        if INVENTORY_CAPABILITY not in document["required_reader_capabilities"] or "pending_transaction" in document:
            raise TransactionBlocked("Admit or recover the profile before committing a transaction.")
        changes = tuple(changes)
        transaction = uuid4().hex
        recovery_file = None
        retiring_backup = None
        if retire_counter is not None:
            if protected_pair is not None or changes:
                raise TransactionBlocked("Counter retirement cannot be combined with other changes.")
            recovery_file = f"{COUNTER_RECOVERY_DIRECTORY}/{transaction}.json"
            changes, retiring_backup = self._counter_retirement(retire_counter, recovery_file)
        secret = PROTECTED_PAIRS.get(protected_pair)
        if protected_pair is not None and (secret is None or len(changes) != 2
            or {change.relative_path for change in changes} != {protected_pair, secret}
            or any(change.relative_path == protected_pair and change.replacement is None for change in changes)):
            raise TransactionBlocked("Only an exact registered configuration and credential pair is allowed.")
        generation = self._generation(protected_pair, recovery_file)
        _check_stores(self.root)
        unchanged = generation.copy()
        images: dict[str, tuple[bytes | None, bytes | None]] = {}
        names = set(document["established_stores"])
        for change in changes:
            name = change.relative_path
            special = name is not None and name in {secret, retiring_backup, recovery_file}
            if (not _primary(name) and not special) or name in images:
                raise TransactionBlocked("Duplicate or ineligible profile transaction target.")
            before = self._read(name)
            before_hash = fingerprint(before)
            if before_hash != change.expected_sha256 or before_hash != unchanged.get(name):
                raise TransactionBlocked(f"{name} changed before staging. Reload it and retry.")
            after = change.replacement
            if after is not None and not isinstance(after, bytes):
                raise TransactionBlocked("Transaction images must contain bytes.")
            if before == after:
                continue
            unchanged.pop(name, None)
            images[name] = before, after
            if name in {retiring_backup, recovery_file}:
                continue  # Auxiliary files never join the active inventory.
            if after is None:
                names.discard(name)
            else:
                names.add(name)
        if not images:
            if self._restart_inventory is not None:
                return ""
            raise TransactionBlocked("The transaction has no changes to commit.")

        capabilities = set(document["required_reader_capabilities"]) | {TRANSACTION_CAPABILITY}
        journal_data = {
            "version": JOURNAL_VERSION if protected_pair is None else PROTECTED_JOURNAL_VERSION,
            "id": transaction,
            "profile": document["profile_id"],
            "previous": document.get("last_profile_transaction"),
            "unchanged": unchanged,
            "changes": {name: [fingerprint(before) if name == secret else _pack(before), _pack(after)]
                        for name, (before, after) in images.items()},
        }
        if protected_pair is not None:
            capabilities.add(PROTECTED_TRANSACTION_CAPABILITY)
            journal_data["protected_pair"] = protected_pair
        if retire_counter is not None:
            capabilities.add(COUNTER_RETIREMENT_CAPABILITY)
            journal_data["version"] = COUNTER_RETIREMENT_VERSION
            journal_data["retired_counter"] = retire_counter
        journal = _encode(journal_data)
        pending = {
            **document,
            "required_reader_capabilities": sorted(capabilities),
            "established_stores": sorted(names),
            "pending_transaction": {"id": transaction, "sha256": fingerprint(journal)},
        }
        self._validate_candidate(pending, unchanged, images, protected_pair=protected_pair, recovery_file=recovery_file)
        relative_journal = f"{JOURNAL_DIRECTORY}/{transaction}.json"
        journal_path = self._path(relative_journal)

        def before_prepare() -> None:
            self._require_manifest(raw)
            if self._read(relative_journal) is not None:
                raise TransactionBlocked("A journal already exists for this transaction identity.")

        before_prepare()
        owner = self._path(f"{JOURNAL_DIRECTORY}/{transaction}.owner")
        atomic_write_bytes(owner, _encode({"version": 1, "profile": document["profile_id"],
                                           "id": transaction, "sha256": fingerprint(journal)}))
        preparing = self._path(f"{JOURNAL_DIRECTORY}/{transaction}.preparing")
        with preparing.open("xb") as output:
            output.write(journal)
            output.flush()
            os.fsync(output.fileno())
        before_prepare()
        preparing.rename(journal_path)

        def before_commit() -> None:
            self._require_manifest(raw)
            if self._generation(protected_pair, recovery_file) != generation or self._read(relative_journal) != journal:
                raise TransactionBlocked("Profile data changed while preparing the transaction.")

        atomic_write_bytes(self.manifest, _encode(pending), before_replace=before_commit)
        return transaction

    def _load_journal(
        self, document: dict, anchor: dict,
    ) -> tuple[dict[str, str], dict[str, tuple[str | None, bytes | None]], str | None, str | None]:
        data = self._read(f"{JOURNAL_DIRECTORY}/{anchor['id']}.json")
        if data is None or fingerprint(data) != anchor["sha256"]:
            raise TransactionBlocked("The committed transaction journal is missing or has changed.")
        try:
            journal = json.loads(data)
            if (
                type(journal["version"]) is not int or journal["version"] not in {
                    JOURNAL_VERSION, PROTECTED_JOURNAL_VERSION, COUNTER_RETIREMENT_VERSION,
                }
                or journal["id"] != anchor["id"] or journal["profile"] != document["profile_id"]
                or journal["previous"] != document.get("last_profile_transaction")
            ):
                raise ValueError
            protected_pair = None
            if journal["version"] == PROTECTED_JOURNAL_VERSION:
                protected_pair = journal["protected_pair"]
                if (protected_pair not in PROTECTED_PAIRS
                    or PROTECTED_TRANSACTION_CAPABILITY not in document["required_reader_capabilities"]):
                    raise ValueError
            elif "protected_pair" in journal:
                raise ValueError
            secret = PROTECTED_PAIRS.get(protected_pair)
            recovery_file = retiring_value = retiring_backup = None
            if journal["version"] == COUNTER_RETIREMENT_VERSION:
                from products.hub.counters.models import validate_counter_id

                counter_id = journal["retired_counter"]
                if (validate_counter_id(counter_id) != counter_id or counter_id == "index"
                    or COUNTER_RETIREMENT_CAPABILITY not in document["required_reader_capabilities"]):
                    raise ValueError
                recovery_file = f"{COUNTER_RECOVERY_DIRECTORY}/{anchor['id']}.json"
                retiring_value = f"counters/{counter_id}.json"
                retiring_backup = retiring_value + ".bak"
            elif "retired_counter" in journal:
                raise ValueError
            unchanged = journal["unchanged"]
            changes = {}
            if not isinstance(unchanged, dict) or any(
                (not _primary(name.removesuffix(".bak")) and name != secret) or not _hash(digest)
                for name, digest in unchanged.items()
            ):
                raise ValueError
            for name, pair in journal["changes"].items():
                if ((not _primary(name) and name not in {secret, retiring_backup, recovery_file})
                    or name in unchanged or not isinstance(pair, list) or len(pair) != 2):
                    raise ValueError
                if protected_pair is not None and (name not in {protected_pair, secret}
                                                    or (name == protected_pair and pair[1] is None)):
                    raise ValueError
                before = pair[0] if name == secret else fingerprint(_unpack(pair[0]))
                after = _unpack(pair[1])
                if (before is not None and not _hash(before)) or before == fingerprint(after):
                    raise ValueError
                if name not in {retiring_backup, recovery_file} and (after is not None) != (name in document["established_stores"]):
                    raise ValueError
                changes[name] = before, after
            if not changes:
                raise ValueError
            if recovery_file is not None:
                required = {recovery_file, COUNTER_INDEX, retiring_value}
                if set(changes) not in (required, required | {retiring_backup}):
                    raise ValueError
                prior, content = changes[recovery_file]
                if prior is not None or content is None or changes[COUNTER_INDEX][1] is None:
                    raise ValueError
                artifact = json.loads(content)
                for name, key in ((retiring_value, "value"), (retiring_backup, "recovery_copy")):
                    previous, replacement = changes.get(name, (None, None))
                    if replacement is not None or fingerprint(_unpack(artifact[key])) != previous:
                        raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise TransactionBlocked("The committed journal is malformed, stale, or belongs to another profile.") from error
        return unchanged, changes, protected_pair, recovery_file

    def recover(self) -> bool:
        """Replay only an anchored commit; inert or completed journals are never used."""
        if self._restart_inventory is not None:
            raise TransactionBlocked("A staged Restore may only recover before profile binding.")
        return self._replay()

    def publish_bound(self) -> None:
        """Complete a live worker's own decision while profile readers are excluded."""
        if self._restart_inventory is None or not self._restart_inventory.owns_inline_publication():
            raise TransactionBlocked("Only the active profile may publish its live transaction.")
        if not self._replay():
            raise TransactionBlocked("The live publication has no reserved transaction.")

    def _replay(self) -> bool:
        self._require_ownership()
        raw, document = self._read_manifest()
        anchor = document.get("pending_transaction")
        if anchor is None:
            return False
        unchanged, changes, protected_pair, recovery_file = self._load_journal(document, anchor)
        self._validate_candidate(document, unchanged, changes, protected_pair=protected_pair, recovery_file=recovery_file)

        def check_generation(*, final: bool = False) -> None:
            self._require_manifest(raw)
            if fingerprint(self._read(f"{JOURNAL_DIRECTORY}/{anchor['id']}.json")) != anchor["sha256"]:
                raise TransactionBlocked("The committed transaction journal changed during recovery.")
            current = self._generation(protected_pair, recovery_file)
            for name, (before, after) in changes.items():
                actual = current.pop(name, None)
                allowed = (fingerprint(after),) if final else (before, fingerprint(after))
                if actual not in allowed:
                    raise TransactionBlocked(f"{name} has an unexpected generation. Recovery was blocked.")
            if current != unchanged:
                raise TransactionBlocked("Other profile files changed since the transaction was prepared.")

        check_generation()
        for name, (before, after) in sorted(changes.items(), key=lambda item: item[0] != recovery_file):
            path = self._path(name)
            if self._read(name) == after:
                continue

            def before_replace() -> None:
                check_generation()
                if fingerprint(self._read(name)) != before:
                    raise TransactionBlocked(f"{name} changed during recovery.")

            if after is None:
                before_replace()
                path.unlink()
            else:
                atomic_write_bytes(path, after, before_replace=before_replace)

        _check_stores(self.root)
        completed = {**document, "last_profile_transaction": anchor["id"]}
        del completed["pending_transaction"]
        # A checkpoint with an older anchored journal may predate markers.
        # Only the still-live, already verified anchor can confer ownership.
        owner = self._path(f"{JOURNAL_DIRECTORY}/{anchor['id']}.owner")
        if not owner.exists():
            check_generation(final=True)
            atomic_write_bytes(owner, _encode({"version": 1, "profile": document["profile_id"],
                                               "id": anchor["id"], "sha256": anchor["sha256"]}))
        atomic_write_bytes(self.manifest, _encode(completed), before_replace=lambda: check_generation(final=True))
        self.cleanup()
        return True
