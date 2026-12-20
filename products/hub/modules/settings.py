from __future__ import annotations

from pathlib import Path
from typing import Any

from products.hub.modules.contracts import ModuleDescriptor, validate_stable_id
from shared.streamhouse_runtime.json_store import (
    GuardedJsonStore,
    UnsupportedJsonSchemaError,
)
from shared.streamhouse_runtime.paths import user_data_root


class ModuleEnablementStore:
    """Core-owned next-start enablement preferences for bundled modules."""

    SCHEMA_VERSION = 1

    def __init__(self, path: Path | None = None) -> None:
        self.path = (
            Path(path)
            if path is not None
            else user_data_root() / "config" / "modules.json"
        )
        self._storage = GuardedJsonStore(self.path, self._parse)
        self._enabled = self._storage.load() or {}

    @classmethod
    def _parse(cls, payload: Any) -> dict[str, bool]:
        if not isinstance(payload, dict) or payload.get("version") != cls.SCHEMA_VERSION:
            raise UnsupportedJsonSchemaError("Unsupported module enablement settings version.")
        enabled = payload.get("enabled")
        if not isinstance(enabled, dict):
            raise ValueError("Module enablement settings must contain an enabled map.")
        result: dict[str, bool] = {}
        for module_id, value in enabled.items():
            clean_id = validate_stable_id(module_id, label="Module ID")
            if not isinstance(value, bool):
                raise ValueError(f'Enabled state for "{clean_id}" must be true or false.')
            result[clean_id] = value
        return result

    def desired_enabled(self, descriptor: ModuleDescriptor) -> bool:
        return self._enabled.get(descriptor.module_id, descriptor.enabled_by_default)

    def set_enabled(self, module_id: str, enabled: bool) -> None:
        clean_id = validate_stable_id(module_id, label="Module ID")
        if not isinstance(enabled, bool):
            raise TypeError("Module enabled state must be true or false.")
        candidate = {**self._enabled, clean_id: enabled}
        self._storage.save(
            {
                "version": self.SCHEMA_VERSION,
                "enabled": dict(sorted(candidate.items())),
            },
        )
        self._enabled = candidate

    def overrides(self) -> dict[str, bool]:
        return dict(self._enabled)
