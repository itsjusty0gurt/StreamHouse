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
    MANIFEST_FILENAME,
    TRANSACTION_CAPABILITY,
    ProfileStartupBlocked,
    _check_manifest,
    _check_private_stores,
    _check_stores,
    _profile_headers,
    _tracked_store,
)
from products.hub.core.single_instance import HubInstanceLock
from shared.streamhouse_runtime.json_store import atomic_write_bytes
from shared.streamhouse_runtime.paths import bound_data_profile


JOURNAL_DIRECTORY = ".profile-transactions"
JOURNAL_VERSION = 1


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


@dataclass(frozen=True)
class StoreChange:
    relative_path: str
    expected_sha256: str | None
    replacement: bytes | None


class ProfileTransactionCoordinator:
    """Requires exclusive ownership of an unbound, admitted Hub profile.

    3A admits registered JSON primaries only. Recovery copies and all other
    JSON stores are generation guards, not implicit write targets.
    """

    def __init__(self, root: Path, ownership: HubInstanceLock | None) -> None:
        self.root = root.resolve()
        self.ownership = ownership
        self.manifest = self.root / MANIFEST_FILENAME

    def _require_ownership(self) -> None:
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

    def _generation(self) -> dict[str, str]:
        current = {}
        self._path("counters")
        for name in _profile_headers(self.root):
            if not _primary(name):
                raise TransactionBlocked("The profile contains an unrecognized JSON store.")
            for relative in (name, name + ".bak"):
                data = self._read(relative)
                if data is not None:
                    current[relative] = fingerprint(data)
        return current

    def _validate_candidate(
        self, manifest: dict, unchanged: dict[str, str],
        changes: dict[str, tuple[bytes | None, bytes | None]],
    ) -> None:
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
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            for name, (_, after) in changes.items():
                if after is not None:
                    target = stage / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(after)
            _check_stores(stage)
        _check_private_stores(self.root)

    def commit(self, changes: Iterable[StoreChange]) -> str:
        """Validate and commit all changes, or require recovery before reuse."""
        self._require_ownership()
        raw, document = self._read_manifest()
        if INVENTORY_CAPABILITY not in document["required_reader_capabilities"] or "pending_transaction" in document:
            raise TransactionBlocked("Admit or recover the profile before committing a transaction.")
        generation = self._generation()
        _check_stores(self.root)
        unchanged = generation.copy()
        images: dict[str, tuple[bytes | None, bytes | None]] = {}
        names = set(document["established_stores"])
        for change in changes:
            name = change.relative_path
            if not _primary(name) or name in images:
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
            if after is None:
                names.discard(name)
            else:
                names.add(name)
        if not images:
            raise TransactionBlocked("The transaction has no changes to commit.")

        transaction = uuid4().hex
        journal = _encode({
            "version": JOURNAL_VERSION,
            "id": transaction,
            "profile": document["profile_id"],
            "previous": document.get("last_profile_transaction"),
            "unchanged": unchanged,
            "changes": {name: [_pack(before), _pack(after)] for name, (before, after) in images.items()},
        })
        pending = {
            **document,
            "required_reader_capabilities": sorted(
                set(document["required_reader_capabilities"]) | {TRANSACTION_CAPABILITY}
            ),
            "established_stores": sorted(names),
            "pending_transaction": {"id": transaction, "sha256": fingerprint(journal)},
        }
        self._validate_candidate(pending, unchanged, images)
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
            if self._generation() != generation or self._read(relative_journal) != journal:
                raise TransactionBlocked("Profile data changed while preparing the transaction.")

        atomic_write_bytes(self.manifest, _encode(pending), before_replace=before_commit)
        self.recover()
        return transaction

    def _load_journal(
        self, document: dict, anchor: dict,
    ) -> tuple[dict[str, str], dict[str, tuple[bytes | None, bytes | None]]]:
        data = self._read(f"{JOURNAL_DIRECTORY}/{anchor['id']}.json")
        if data is None or fingerprint(data) != anchor["sha256"]:
            raise TransactionBlocked("The committed transaction journal is missing or has changed.")
        try:
            journal = json.loads(data)
            if (
                type(journal["version"]) is not int or journal["version"] != JOURNAL_VERSION
                or journal["id"] != anchor["id"] or journal["profile"] != document["profile_id"]
                or journal["previous"] != document.get("last_profile_transaction")
            ):
                raise ValueError
            unchanged = journal["unchanged"]
            changes = {}
            if not isinstance(unchanged, dict) or any(
                not _primary(name.removesuffix(".bak")) or not _hash(digest)
                for name, digest in unchanged.items()
            ):
                raise ValueError
            for name, pair in journal["changes"].items():
                if not _primary(name) or name in unchanged or not isinstance(pair, list) or len(pair) != 2:
                    raise ValueError
                before, after = map(_unpack, pair)
                if before == after or ((after is not None) != (name in document["established_stores"])):
                    raise ValueError
                changes[name] = before, after
            if not changes:
                raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise TransactionBlocked("The committed journal is malformed, stale, or belongs to another profile.") from error
        return unchanged, changes

    def recover(self) -> bool:
        """Replay only an anchored commit; inert or completed journals are never used."""
        self._require_ownership()
        raw, document = self._read_manifest()
        anchor = document.get("pending_transaction")
        if anchor is None:
            return False
        unchanged, changes = self._load_journal(document, anchor)
        self._validate_candidate(document, unchanged, changes)

        def check_generation(*, final: bool = False) -> None:
            self._require_manifest(raw)
            if fingerprint(self._read(f"{JOURNAL_DIRECTORY}/{anchor['id']}.json")) != anchor["sha256"]:
                raise TransactionBlocked("The committed transaction journal changed during recovery.")
            current = self._generation()
            for name, (before, after) in changes.items():
                actual = current.pop(name, None)
                allowed = (fingerprint(after),) if final else (fingerprint(before), fingerprint(after))
                if actual not in allowed:
                    raise TransactionBlocked(f"{name} has an unexpected generation. Recovery was blocked.")
            if current != unchanged:
                raise TransactionBlocked("Other profile files changed since the transaction was prepared.")

        check_generation()
        for name, (before, after) in changes.items():
            path = self._path(name)
            if self._read(name) == after:
                continue

            def before_replace() -> None:
                check_generation()
                if self._read(name) != before:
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
