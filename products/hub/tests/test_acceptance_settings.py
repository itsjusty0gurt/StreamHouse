from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import QSettings

from products.hub.core.window_state import WindowStateStore
from products.hub.integrations.music_player import MusicPlayerConfig, MusicPlayerConfigStore
from shared.streamhouse_runtime.qt_settings import (
    AI_APPLICATION_NAME,
    HUB_APPLICATION_NAME,
    ORGANIZATION_NAME,
    streamhouse_qsettings,
)


def test_explicit_hub_profiles_keep_window_and_music_settings_separate(tmp_path, monkeypatch):
    first = tmp_path / "first-profile"
    second = tmp_path / "second-profile"
    monkeypatch.setenv("STREAMHOUSE_DATA_DIR", str(first))
    launch_settings = streamhouse_qsettings(HUB_APPLICATION_NAME)
    window = WindowStateStore(launch_settings)
    music = MusicPlayerConfigStore()

    for settings in (window.settings, music.settings):
        assert Path(settings.fileName()) == first / "hub-ui.ini"
        assert settings.format() == QSettings.Format.IniFormat
        assert not settings.fallbacksEnabled()

    window.settings.setValue("window/layout_mode", "offline-test")
    window.settings.sync()
    music.save(MusicPlayerConfig(auto_connect=True))
    assert (first / "hub-ui.ini").is_file()

    monkeypatch.setenv("STREAMHOUSE_DATA_DIR", str(second))
    second_window = WindowStateStore().settings
    assert Path(second_window.fileName()) == second / "hub-ui.ini"
    assert second_window.value("window/layout_mode") is None
    assert not MusicPlayerConfigStore().load().auto_connect

    monkeypatch.setenv("STREAMHOUSE_DATA_DIR", str(first))
    assert WindowStateStore().settings.value("window/layout_mode") == "offline-test"
    assert MusicPlayerConfigStore().load().auto_connect


@pytest.mark.parametrize("override", [None, ""])
def test_normal_hub_settings_keep_original_native_namespace(override, monkeypatch):
    if override is None:
        monkeypatch.delenv("STREAMHOUSE_DATA_DIR", raising=False)
    else:
        monkeypatch.setenv("STREAMHOUSE_DATA_DIR", override)
    with patch("shared.streamhouse_runtime.qt_settings.QSettings") as factory:
        assert streamhouse_qsettings(HUB_APPLICATION_NAME) is factory.return_value
        factory.assert_called_once_with(ORGANIZATION_NAME, HUB_APPLICATION_NAME)
        factory.return_value.setFallbacksEnabled.assert_not_called()


def test_hub_override_does_not_change_ai_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("STREAMHOUSE_DATA_DIR", str(tmp_path))
    with patch("shared.streamhouse_runtime.qt_settings.QSettings") as factory:
        assert streamhouse_qsettings(AI_APPLICATION_NAME) is factory.return_value
        factory.assert_called_once_with(ORGANIZATION_NAME, AI_APPLICATION_NAME)


def test_explicit_settings_injection_still_takes_precedence(tmp_path, monkeypatch):
    monkeypatch.setenv("STREAMHOUSE_DATA_DIR", str(tmp_path / "profile"))
    injected = QSettings(str(tmp_path / "injected.ini"), QSettings.Format.IniFormat)
    assert WindowStateStore(injected).settings is injected
    assert MusicPlayerConfigStore(settings=injected).settings is injected
    assert not (tmp_path / "profile").exists()
