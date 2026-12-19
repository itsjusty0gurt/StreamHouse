from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from shared.streamhouse_runtime.json_store import (
    UnsupportedJsonSchemaError,
    GuardedJsonStore,
    guarded_pair_publication,
    guarded_publication,
)
from shared.streamhouse_runtime.paths import user_data_root
from products.hub.core.secret_store import SecretStore


@dataclass(slots=True)
class ObsConnectionConfig:
    host: str = "127.0.0.1"
    port: int = 4455
    auto_connect: bool = False
    default_mute_input: str = ""

    def validate(self) -> None:
        if any(marker in self.host for marker in ("@", "/", "?", "#")):
            raise ValueError(
                "Enter an OBS host name or IP address without credentials or a URL."
            )
        if not 1 <= self.port <= 65535:
            raise ValueError("OBS WebSocket port must be between 1 and 65535.")

    @classmethod
    def from_dict(cls, values: dict[str, Any]) -> ObsConnectionConfig:
        host = str(values.get("host", "127.0.0.1")).strip() or "127.0.0.1"
        if any(marker in host for marker in ("@", "/", "?", "#")):
            host = "127.0.0.1"
        try:
            port = int(values.get("port", 4455))
        except (TypeError, ValueError):
            port = 4455
        return cls(
            host=host[:255],
            port=min(max(port, 1), 65535),
            auto_connect=bool(values.get("auto_connect", False)),
            default_mute_input=str(values.get("default_mute_input", "")).strip()[:255],
        )


class ObsConfigStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or user_data_root() / "obs" / "connection.json"
        self._storage = GuardedJsonStore(self.path, self._parse_payload)
        self.secret_store = SecretStore(
            self.path.with_name("password.dat"), "Streamhouse OBS password"
        )

    def load(self) -> tuple[ObsConnectionConfig, str]:
        with guarded_publication():
            return self.load_config(), self.secret_store.load()

    def load_config(self) -> ObsConnectionConfig:
        with guarded_publication():
            return self._storage.load() or ObsConnectionConfig()

    @staticmethod
    def _parse_payload(payload: object) -> ObsConnectionConfig:
        if not isinstance(payload, dict):
            raise ValueError("OBS connection settings must be a JSON object.")
        version = payload.get("version")
        if type(version) is not int or version != 1:
            raise UnsupportedJsonSchemaError(
                f"Unsupported OBS connection version {version}; expected 1."
            )
        host = payload.get("host", "127.0.0.1")
        port = payload.get("port", 4455)
        auto_connect = payload.get("auto_connect", False)
        mute_input = payload.get("default_mute_input", "")
        if (
            not isinstance(host, str) or not host.strip() or len(host) > 255
            or type(port) is not int or type(auto_connect) is not bool
            or not isinstance(mute_input, str) or len(mute_input) > 255
        ):
            raise ValueError("Invalid OBS connection settings.")
        config = ObsConnectionConfig(host, port, auto_connect, mute_input)
        config.validate()
        return config

    def save(self, config: ObsConnectionConfig, password: str) -> None:
        config.validate()
        with guarded_pair_publication():
            self._storage.require_current()
            self.secret_store.require_current()
            self._storage.save({"version": 1, **asdict(config)})
            self.secret_store.save(password)

    def reserve_save(self, config: ObsConnectionConfig, password: str, *, apply_now: bool = False) -> bool:
        config.validate()
        return self.secret_store.reserve_with_configuration(self._storage, {"version": 1, **asdict(config)}, password, apply_now=apply_now)
