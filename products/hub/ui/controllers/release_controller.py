from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from products.hub.core.backup import (
    BackupComponent,
    BackupInspection,
    BackupManager,
    BackupPreset,
    BackupSummary,
    RestoreReport,
)
from shared.streamhouse_runtime.paths import user_data_root


@dataclass(frozen=True)
class RestoreOnExit:
    archive: Path
    components: tuple[BackupComponent, ...]
    active_stream_id: str = ""


class ReleaseController:
    """Own Hub data backup and restore workflows."""

    def __init__(self, project_root: Path | None = None) -> None:
        self.project_root = project_root or user_data_root()
        self.backups = BackupManager(self.project_root)

    @property
    def backup_directory(self) -> Path:
        return self.backups.backup_directory

    def automatic_backup(self, *, enabled: bool = True) -> Path | None:
        if not enabled:
            return None
        return self.backups.create_daily_if_needed()

    def summarize_backup(
        self,
        preset: BackupPreset,
        components: tuple[BackupComponent, ...] = (),
    ) -> BackupSummary:
        return self.backups.summarize(preset, components)

    def create_backup(
        self,
        preset: BackupPreset = BackupPreset.RECOMMENDED,
        components: tuple[BackupComponent, ...] = (),
        destination: Path | None = None,
    ) -> Path:
        return self.backups.create(
            "manual",
            preset=preset,
            components=components,
            destination=destination,
        )

    def inspect_backup(self, archive: Path) -> BackupInspection:
        return self.backups.inspect(archive)

    def scrub_viewer_data(self, user_id: str) -> int:
        return self.backups.scrub_viewer(user_id)

    def reserve_restore_after_shutdown(self, request: RestoreOnExit, *, shutdown_ok: bool) -> RestoreReport:
        if not shutdown_ok:
            from products.hub.core.backup import BackupError

            raise BackupError("Restore was not queued because Hub could not finish saving the active profile.")
        return self.backups.restore(
            request.archive, request.components, active_stream_id=request.active_stream_id, stage_for_restart=True,
        )
