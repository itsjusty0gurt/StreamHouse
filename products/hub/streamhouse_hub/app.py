from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from products.hub.core.events import Events
from products.hub.core.diagnostics import DiagnosticsService
from shared.streamhouse_runtime.logger import Logger
from products.hub.ui.main_window import MainWindow
from products.hub.core.resources import resource_path
from shared.streamhouse_runtime.paths import smoke_test_enabled, user_data_root
from shared.streamhouse_runtime.qt_settings import (
    HUB_APPLICATION_NAME,
    ORGANIZATION_NAME,
    streamhouse_qsettings,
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

    window_settings = streamhouse_qsettings(HUB_APPLICATION_NAME)
    data_root = _resolved_data_root(diagnostics)
    module_registry = create_bundled_module_registry()
    window = MainWindow(
        window_state_store=WindowStateStore(window_settings),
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

    exit_code = application.exec()

    Logger.info(
        f"Qt event loop ended with exit code {exit_code}.",
        source="UI",
    )

    if diagnostics is not None:
        diagnostics.checkpoint("shutdown started")
    shutdown_application()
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
