from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

from products.hub.core.diagnostics import DiagnosticsService
from products.hub.core.profile_compatibility import ProfileStartupBlocked, admit_profile, resolve_profile
from products.hub.core.profile_migration import ProfileMigration
from products.hub.core.single_instance import HubInstanceLock, InstanceLockError
from products.hub.version import HUB_VERSION
from shared.streamhouse_runtime.logger import Logger
from shared.streamhouse_runtime.paths import bind_data_profile
from shared.streamhouse_runtime.store_presence import bind_store_inventory


def _show_startup_notice(message: str) -> None:
    from PySide6.QtWidgets import QApplication, QMessageBox

    application = QApplication.instance() or QApplication(sys.argv)
    application.setApplicationName("Streamhouse Hub")
    QMessageBox.information(None, "Streamhouse Hub", message)


def main(
    *,
    data_root: Path | None = None,
    lock_factory: Callable[[Path], HubInstanceLock] = HubInstanceLock,
    diagnostics_factory: Callable[[Path], DiagnosticsService] = DiagnosticsService,
    runner: Callable[[DiagnosticsService], None] | None = None,
    notice: Callable[[str], None] = _show_startup_notice,
    legacy_preference_source: str | None = None,
) -> int:
    try:
        resolved_root, legacy, is_default = resolve_profile(data_root)
        ownership = lock_factory(resolved_root)
        acquired = ownership.try_acquire()
    except ProfileStartupBlocked as error:
        notice(f"Writable startup was blocked.\n\n{error}")
        return 1
    except (InstanceLockError, OSError, RuntimeError):
        notice(
            "Streamhouse Hub could not secure exclusive access to this setup "
            "and will not start."
        )
        return 1
    if not acquired:
        notice(
            "Streamhouse Hub is already running.\n\n"
            "Only one Hub instance can use this setup at a time."
        )
        return 0

    try:
        try:
            if is_default:
                ProfileMigration(ownership).consider_default_import(
                    legacy, preference_conflict_source=legacy_preference_source
                )
            inventory = admit_profile(resolved_root, legacy, is_default, recovery_lock=ownership)
        except ProfileStartupBlocked as error:
            notice(f"Writable startup was blocked.\n\n{error}")
            return 1
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, OverflowError):
            notice("Writable startup was blocked because Hub could not safely access this profile.")
            return 1

        with bind_data_profile(resolved_root), bind_store_inventory(inventory):
            diagnostics = diagnostics_factory(resolved_root)
            Logger.setup(
                session_id=diagnostics.session_id,
                product_name="StreamhouseHub",
                product_version=HUB_VERSION,
                log_directory=diagnostics.logs_directory,
                retained_sessions=diagnostics.NORMAL_LOG_RETENTION,
            )
            diagnostics.install_exception_hooks()
            diagnostics.checkpoint("session logging initialized")

            Logger.info("Starting Streamhouse Hub...", source="APP")

            if runner is None:
                from products.hub.streamhouse_hub.app import run

                runner = run
            runner(diagnostics)
            return 0
    finally:
        # app.run() completes writable teardown, diagnostics, and logging first.
        # SystemExit still unwinds through this finally block.
        ownership.release()


def _parse_startup_args(args: list[str]) -> tuple[str | None, list[str]]:
    from argparse import ArgumentParser

    from products.hub.core.preferences import LEGACY_PREFERENCE_SOURCES

    parser = ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--legacy-preference-source", choices=LEGACY_PREFERENCE_SOURCES)
    parsed, qt_args = parser.parse_known_args(args)
    return parsed.legacy_preference_source, qt_args


if __name__ == "__main__":
    preference_source, qt_args = _parse_startup_args(sys.argv[1:])
    sys.argv[1:] = qt_args
    sys.exit(main(legacy_preference_source=preference_source))
