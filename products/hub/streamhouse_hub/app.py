from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox
from shared.streamhouse_runtime.store_presence import bound_inventory_for

from products.hub.core.events import Events
from products.hub.core.diagnostics import DiagnosticsService
from products.hub.core.preferences import GuardedHubPreferences
from shared.streamhouse_runtime.logger import Logger
from products.hub.ui.main_window import MainWindow
from products.hub.core.resources import resource_path
from shared.streamhouse_runtime.paths import smoke_test_enabled, user_data_root
from shared.streamhouse_runtime.qt_settings import (
    HUB_APPLICATION_NAME,
    ORGANIZATION_NAME,
)
from products.hub.core.window_state import WindowStateStore
from products.hub.version import HUB_VERSION, read_bundled_development_build
from products.hub.modules.bootstrap import create_bundled_module_registry


def register_events() -> None:
    """
    Register application-wide event listeners.

    This will later connect the UI, Twitch, AI, voice, memory,
    OBS, and plugin systems.
    """

    Logger.info(
        "Registering application events.",
        source="APP",
    )

    Logger.info(
        (
            f"Registered {Events.listener_count()} "
            "application event listener(s)."
        ),
        source="APP",
    )


def shutdown_application() -> None:
    """Perform application cleanup before exiting."""

    Logger.info(
        "Application shutdown beginning.",
        source="APP",
    )

    removed_listeners = Events.clear()

    Logger.info(
        (
            f"Removed {removed_listeners} "
            "application event listener(s)."
        ),
        source="APP",
    )

    Logger.info(
        "Application cleanup complete.",
        source="APP",
    )


def configure_application(application: QApplication) -> None:
    application.setApplicationName(HUB_APPLICATION_NAME)
    application.setOrganizationName(ORGANIZATION_NAME)
    application.setApplicationVersion(HUB_VERSION)
    application.setWindowIcon(
        QIcon(
            str(
                resource_path(
                    "assets/streamhouse-icons/streamhouse-hub.png"
                )
            )
        )
    )


def _resolved_data_root(diagnostics: DiagnosticsService | None) -> Path:
    root = diagnostics.root if diagnostics is not None else user_data_root()
    return Path(root).expanduser().resolve()


def run(diagnostics: DiagnosticsService | None = None) -> None:
    """Create and run the Streamhouse Hub desktop application."""

    Logger.timer_start("Application startup")
    development_build = read_bundled_development_build()
    if development_build is not None:
        Logger.info(
            f"Development build: {development_build.label}; "
            f"source commit: {development_build.source_commit or 'unavailable'}.",
            source="APP",
        )
    window_state = WindowStateStore()

    Logger.info(
        "Creating Qt application.",
        source="UI",
    )

    application = QApplication(sys.argv)
    configure_application(application)
    if diagnostics is not None:
        diagnostics.install_qt_message_handler()

    register_events()

    Logger.info(
        "Creating main window.",
        source="UI",
    )

    data_root = _resolved_data_root(diagnostics)
    module_registry = create_bundled_module_registry()
    window = MainWindow(
        window_state_store=window_state,
        diagnostics_service=diagnostics,
        module_registry=module_registry,
        data_root=data_root,
        development_version_label=development_build.label if development_build else None,
    )
    if diagnostics is not None:
        diagnostics.checkpoint("MainWindow created")
    window.show()
    QTimer.singleShot(0, window, window.fire_application_started_trigger)
    QTimer.singleShot(0, window, window.start_local_integration)
    QTimer.singleShot(100, window, window.start_music_player_integration)
    QTimer.singleShot(350, window, window.auto_connect_soundboard_relay)

    if smoke_test_enabled():
        QTimer.singleShot(750, window, window.close)
        QTimer.singleShot(900, application, application.quit)

    Logger.info(
        "Main window displayed.",
        source="UI",
    )

    Logger.timer_end(
        "Application startup",
        source="APP",
    )

    Logger.info(
        "Qt event loop started.",
        source="UI",
    )
    if diagnostics is not None:
        diagnostics.checkpoint("startup complete")

    preferences = window_state.settings
    if isinstance(preferences, GuardedHubPreferences):
        preferences.start_worker()
    try:
        exit_code = application.exec()
    finally:
        window.finish_profile_publication()
        if isinstance(preferences, GuardedHubPreferences):
            inventory = bound_inventory_for(window.data_root)
            if inventory is not None and inventory.recovery_required:
                preferences.block_writes()
            preferences.finish()

    Logger.info(
        f"Qt event loop ended with exit code {exit_code}.",
        source="UI",
    )

    if diagnostics is not None:
        diagnostics.checkpoint("shutdown started")
    shutdown_application()
    if (request := window.restore_on_exit) is not None:
        # Finalize only after Qt, profile publications, backups, and preference
        # writes have drained, while hub_main still holds the canonical lock.
        window.backup_thread_pool.waitForDone()
        try:
            report = window.release_controller.reserve_restore_after_shutdown(
                request,
                shutdown_ok=(exit_code == 0 and window.persistence_shutdown_ok
                             and not (isinstance(preferences, GuardedHubPreferences) and preferences.writes_blocked)),
            )
        except (OSError, ValueError, RuntimeError) as error:
            Logger.warning(f"Restore not queued: {error}", source="DATA")
            QMessageBox.warning(None, "Restore Not Queued", str(error))
        else:
            if report.restart_required:
                Logger.info("Restore queued. Reopen Hub to apply it.", source="DATA")
    Logger.info("Streamhouse Hub shut down.", source="APP")

    if exit_code != 0:
        Logger.warning(
            (
                "Application exited with a "
                f"non-zero exit code: {exit_code}."
            ),
            source="APP",
        )

    if diagnostics is not None:
        if exit_code == 0 and window.persistence_shutdown_ok:
            diagnostics.clean_shutdown()
        else:
            diagnostics.uninstall_hooks()
    Logger.shutdown()
    sys.exit(exit_code)
