from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from pathlib import Path

from shared.streamhouse_runtime.json_store import GuardedBytesStore


class _DataBlob(ctypes.Structure):
    _fields_ = (("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte)))


class SecretStore:
    """Small Windows-DPAPI encrypted secret file."""

    DPAPI_FLAGS = 0x1  # CRYPTPROTECT_UI_FORBIDDEN; current-user scope.

    def __init__(
        self,
        path: Path,
        description: str = "Streamhouse secret",
    ) -> None:
        self.path = path
        self.description = description
        self._storage = GuardedBytesStore(path, self._decode)

    @staticmethod
    def _blob(data: bytes) -> tuple[_DataBlob, object]:
        buffer = ctypes.create_string_buffer(data)
        return (
            _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte))),
            buffer,
        )

    def save(self, value: str) -> None:
        if not value:
            self.clear()
            return
        self._storage.require_current()
        self._storage.save(self._protect(value))

    def _protect(self, value: str) -> bytes:
        if os.name != "nt":
            raise OSError("Secure secret storage requires Windows.")
        source, source_buffer = self._blob(value.encode("utf-8"))
        output = _DataBlob()
        # UI-forbidden, current-user DPAPI. Do not use LOCAL_MACHINE scope:
        # LocalAppData ACLs are useful defense, but the encrypted payload itself
        # must remain bound to the Windows account that owns it.
        if not ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(source), self.description, None, None, None, self.DPAPI_FLAGS,
            ctypes.byref(output),
        ):
            raise ctypes.WinError()
        try:
            encrypted = ctypes.string_at(output.pbData, output.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(output.pbData)
            del source_buffer
        return encrypted

    def reserve_with_configuration(self, configuration, payload, value: str, *, apply_now: bool = False) -> bool:
        """Prepare a DPAPI pair on the worker and renew the permits after live publication."""
        from products.hub.core.profile_compatibility import ProfileStartupBlocked, profile_store_generation
        from products.hub.core.profile_transactions import PROTECTED_PAIRS, StoreChange
        from shared.streamhouse_runtime.json_store import guarded_publication
        from shared.streamhouse_runtime.paths import bound_data_profile
        from shared.streamhouse_runtime.store_presence import bound_inventory_for

        root = bound_data_profile()
        if root is None or (inventory := bound_inventory_for(root)) is None:
            raise ProfileStartupBlocked("A protected pair requires the active Hub profile.")
        config_name = configuration.path.absolute().relative_to(root).as_posix()
        secret_name = self.path.absolute().relative_to(root).as_posix()
        if PROTECTED_PAIRS.get(config_name) != secret_name:
            raise ProfileStartupBlocked("The configuration does not own this credential role.")
        with guarded_publication():
            configuration.require_current()
            self.require_current()
            generation = profile_store_generation(root)
            verified = dict(generation)
            if configuration._permit != (verified.get(config_name), verified.get(config_name + ".bak")):
                raise ProfileStartupBlocked("Configuration changed while preparing the protected pair.")
            encoded = configuration._encode(payload)
            protected = None if not value else self._protect(value)
            changed = inventory.authorize_restart_transaction([
                StoreChange(config_name, verified.get(config_name), encoded),
                StoreChange(secret_name, self._storage._fingerprint, protected),
            ], generation, protected_pair=config_name, apply_now=apply_now)
            if changed and apply_now:
                configuration.load()
                # An explicit retirement removed this role from the inventory.
                # The old writer still correctly considers an unexpected loss unsafe;
                # load the authorized post-transaction generation with a new permit.
                current = GuardedBytesStore(self.path, self._decode)
                current.load()
                self._storage = current
            return changed

    def load(self) -> str:
        return self._storage.load() or ""

    def require_current(self) -> None:
        self._storage.require_current()

    def _decode(self, raw: bytes) -> str:
        if os.name != "nt":
            raise OSError("Secure secret storage requires Windows.")
        source, source_buffer = self._blob(raw)
        output = _DataBlob()
        if not ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(source), None, None, None, None, self.DPAPI_FLAGS,
            ctypes.byref(output),
        ):
            raise ctypes.WinError()
        try:
            secret = ctypes.string_at(output.pbData, output.cbData).decode("utf-8")
            if not secret:
                raise ValueError("A protected secret file cannot be empty.")
            return secret
        finally:
            ctypes.windll.kernel32.LocalFree(output.pbData)
            del source_buffer

    def clear(self) -> None:
        self._storage.clear()
