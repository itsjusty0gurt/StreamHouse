from __future__ import annotations

import os

from PySide6.QtCore import QSettings

from shared.streamhouse_runtime.paths import DATA_DIRECTORY_ENV, bound_data_profile, user_data_root


ORGANIZATION_NAME = "Streamhouse"
HUB_APPLICATION_NAME = "Streamhouse Hub"
AI_APPLICATION_NAME = "Streamhouse AI"


def streamhouse_qsettings(application_name: str) -> QSettings:
    if application_name == HUB_APPLICATION_NAME and (
        bound_data_profile() is not None or os.environ.get(DATA_DIRECTORY_ENV)
    ):
        # An explicit Hub profile must not read or write the native user settings.
        settings = QSettings(str(user_data_root() / "hub-ui.ini"), QSettings.Format.IniFormat)
        settings.setFallbacksEnabled(False)
        return settings
    return QSettings(ORGANIZATION_NAME, application_name)
