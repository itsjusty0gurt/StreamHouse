from __future__ import annotations

import ctypes
import json
import math
import os
from ctypes import wintypes
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from shared.streamhouse_runtime.paths import user_data_root
from shared.streamhouse_runtime.json_store import GuardedBytesStore

if TYPE_CHECKING:
    from products.hub.twitch.auth import TwitchToken


class _DataBlob(ctypes.Structure):
    _fields_ = (("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte)))


class TwitchTokenStore:
    """Store Twitch OAuth tokens encrypted for the current Windows user."""

    DPAPI_FLAGS = 0x1  # CRYPTPROTECT_UI_FORBIDDEN; current-user scope.

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or user_data_root() / "twitch-token.dat"
        self._storage = GuardedBytesStore(self.path, self._decode)

    @classmethod
    def bot_account(cls) -> TwitchTokenStore:
        """Return the independent encrypted store for the bot chat identity."""
        return cls(user_data_root() / "twitch-bot-token.dat")

    @staticmethod
    def _blob(data: bytes) -> tuple[_DataBlob, object]:
        buffer = ctypes.create_string_buffer(data)
        blob = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
        return blob, buffer

    @staticmethod
    def _protect(data: bytes) -> bytes:
        if os.name != "nt":
            raise OSError("Secure Twitch token storage requires Windows.")
        source, source_buffer = TwitchTokenStore._blob(data)
        output = _DataBlob()
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        # Bind credentials to the current Windows account and forbid DPAPI UI.
        # Existing machine-scoped development files remain readable and are
        # rewritten with this stronger scope on the next successful auth save.
        if not crypt32.CryptProtectData(
            ctypes.byref(source), "Streamhouse Twitch token", None, None, None,
            TwitchTokenStore.DPAPI_FLAGS,
            ctypes.byref(output),
        ):
            raise ctypes.WinError()
        try:
            return ctypes.string_at(output.pbData, output.cbData)
        finally:
            kernel32.LocalFree(output.pbData)
            del source_buffer

    @staticmethod
    def _unprotect(data: bytes) -> bytes:
        if os.name != "nt":
            raise OSError("Secure Twitch token storage requires Windows.")
        source, source_buffer = TwitchTokenStore._blob(data)
        output = _DataBlob()
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        if not crypt32.CryptUnprotectData(
            ctypes.byref(source), None, None, None, None, TwitchTokenStore.DPAPI_FLAGS,
            ctypes.byref(output),
        ):
            raise ctypes.WinError()
        try:
            return ctypes.string_at(output.pbData, output.cbData)
        finally:
            kernel32.LocalFree(output.pbData)
            del source_buffer

    def load(self) -> TwitchToken | None:
        return self._storage.load()

    def _decode(self, raw: bytes) -> TwitchToken:
        from products.hub.twitch.auth import TwitchToken

        values = json.loads(self._unprotect(raw).decode("utf-8"))
        if (
            not isinstance(values, dict)
            or set(values) - {"access_token", "refresh_token", "expires_at", "scopes", "user_id", "login"}
            or any(not isinstance(values.get(key), str) or not values[key]
                   for key in ("access_token", "refresh_token"))
            or type(values.get("expires_at")) not in (int, float)
            or not math.isfinite(values["expires_at"])
            or not isinstance(values.get("scopes", []), list)
            or not all(isinstance(scope, str) for scope in values.get("scopes", []))
            or any(not isinstance(values.get(key, ""), str) for key in ("user_id", "login"))
        ):
            raise ValueError("Invalid saved Twitch credential record.")
        return TwitchToken.from_dict(values)

    def save(self, token: TwitchToken) -> None:
        self._storage.require_current()
        payload = json.dumps(asdict(token), separators=(",", ":")).encode("utf-8")
        protected = self._protect(payload)
        self._storage.save(protected)

    def clear(self) -> None:
        self._storage.clear()
