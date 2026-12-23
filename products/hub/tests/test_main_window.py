import json
import logging
import os
import tempfile
import unittest
from threading import Event, Thread
from time import monotonic
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, PropertyMock, patch
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import (
    QByteArray,
    QCoreApplication,
    QEvent,
    QMimeData,
    QPoint,
    QRect,
    QSize,
    QThread,
    QTimer,
    Qt,
)
from PySide6.QtGui import QContextMenuEvent
from shiboken6 import isValid
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QBoxLayout,
    QComboBox,
    QDialog,
    QHeaderView,
    QInputDialog,
    QLabel,
    QListWidgetItem,
    QMenu,
    QMenuBar,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTabBar,
    QSizePolicy,
    QWidget,
)
from PySide6.QtTest import QSignalSpy, QTest
from shiboken6 import isValid

from shared.streamhouse_runtime.logger import Logger
from shared.streamhouse_shared.models import (
    ExtractedMemory,
    ResponseDecision,
    ResponseMessage,
)
from products.hub.core.settings import AppSettings, SettingsStore
from products.hub.core.events import Events
from products.hub.core.backup import BackupComponent
from products.hub.twitch.ads import AdWriteRejected
from products.hub.twitch.auth import TwitchAuthState, TwitchToken
from products.hub.config.twitch import TWITCH_BOT_SCOPES, TWITCH_SCOPES
from products.hub.twitch.chatter_history import ChatterHistoryStore, ChatterRecord
from products.hub.twitch.user_groups import (
    SYSTEM_BOTS_GROUP_ID,
    SYSTEM_REGULARS_GROUP_ID,
    UserGroupStore,
)
from products.hub.twitch.activity_history import PersistedActivity
from products.hub.automation.routines import RoutineStore
from products.hub.automation.variable_registry import VariableRegistry
from products.hub.counters.models import CounterDefinition
from products.hub.automation.models import (
    DEFAULT_AUTOMATION_QUEUE_ID,
    END_ROUTINE_ACTION,
    AutomationExecutionResult,
    RoutineExecutionResult,
    TaskDefinition,
    TaskExecutionResult,
    TriggerEvent,
)
from products.hub.obs_service.triggers import OBS_TRIGGER_TYPES
from products.hub.obs_service.models import ObsConnectionState, ObsEvent
from products.hub.modules import (
    ModuleContext,
    ModuleDescriptor,
    ModuleEnablementStore,
    ModuleLifecycle,
    ModuleRegistry,
    ModuleTabContribution,
    TriggerProviderRegistry,
)
from products.hub.modules.bootstrap import CORE_MODULE_CAPABILITIES
from products.hub.modules.bundled.obs import OBS_MODULE_ID, ObsModule
from products.hub.modules.bundled.twitch import TWITCH_MODULE_ID, TwitchModule
from products.hub.version import HUB_VERSION
from products.hub.soundboard.store import SoundboardStore
from products.hub.twitch.commands import TwitchCommandTriggerStore
from products.hub.twitch.channel_information import ChannelInformationStore
from products.hub.twitch.automation_triggers import (
    CHANNEL_POINT_REDEMPTION_EVENT_TYPE,
    OUTGOING_RAID_STARTED_EVENT_TYPE,
    TwitchEventTriggerStore,
    TwitchSubscriptionEventCorrelator,
)
from products.hub.twitch.raid_contract import (
    RAID_COUNTDOWN_SECONDS,
    OutgoingRaidStartedEvent,
)
from products.hub.twitch.service import TwitchConnectionState, TwitchTransportHealth
from products.hub.twitch.session_history import StreamSession
from products.hub.twitch.models import (
    TwitchChatNotice,
    TwitchCheermote,
    TwitchEmote,
    TwitchEvent,
    TwitchEventTransport,
    TwitchFragmentType,
    TwitchMessage,
    TwitchMessageFragment,
    TwitchReply,
)
from products.hub.twitch.parser import TwitchMessageParser
from products.hub.twitch.simulator import create_chat_notification
from products.hub.ui.main_window import MainWindow
from products.hub.ui.variable_picker import VariablePickerButton
from products.hub.integrations.music_player import (
    MUSIC_EVENT_TRACK_CHANGED,
    MusicConnectionState,
    MusicPlayerEvent,
)
from products.hub.integrations.music_triggers import MUSIC_TRIGGER_TYPES
from products.hub.ui.automation_page import (
    AutomationPage,
    KeywordPhraseTriggerDialog,
    NewRoutineDialog,
    RunHistoryDetailsDialog,
    TaskEditorDialog,
    TwitchEventTriggerDialog,
    TaskTestDialog,
)
from products.hub.ui.automation_task_cards import (
    IfTaskCardWidget,
    QueueCardWidget,
    RoutineCardWidget,
    TaskCardWidget,
    TriggerCardWidget,
    task_category_accent,
)
from shared.streamhouse_shared.protocol import PROTOCOL_VERSION
from products.hub.ui.channel_snapshot_worker import ChannelSnapshotResult
from products.hub.ui.memory_worker import MemoryExtractionResult
from products.hub.ui.response_worker import ResponseBatchResult
from products.hub.ui.streamhouse_ai_worker import StreamhouseAIHealthResult
from products.hub.streamhouse_hub.ai_client import StreamhouseAIStatus
from products.hub.streamhouse_hub.ai_lifecycle import AIConnectionState
from products.hub.ui.twitch_command_dialog import (
    ExternalCommandDialog,
    TwitchCommandDialog,
    TwitchCommandManagerDialog,
)

_REAL_SETTINGS_LOAD_FOR_STARTUP = SettingsStore.load_for_startup


class _NavigationTestModule:
    descriptor = ModuleDescriptor(
        module_id="streamhouse.youtube",
        display_name="YouTube",
        version="0.1.0",
        category="Streaming",
    )

    def register_catalog(self, _context: ModuleContext) -> None:
        return

    def register(self, context: ModuleContext) -> None:
        context.tabs.register(
            ModuleTabContribution(
                tab_id="youtube.workspace",
                owner_module_id=self.descriptor.module_id,
                label="YouTube",
                order=450,
                factory=lambda parent: QWidget(parent),
            )
        )

    def configure(self, _context: ModuleContext) -> None:
        return

    def start(self) -> None:
        return

    def stop(self) -> None:
        return


class MainWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.original_logger = Logger._logger
        Logger._logger = logging.Logger("StreamhouseUITest", logging.DEBUG)
        self.addCleanup(setattr, Logger, "_logger", self.original_logger)

        self.settings_patch = patch(
            "products.hub.ui.main_window.SettingsStore.load_for_startup",
            return_value=AppSettings(),
        )
        self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)
        self.window_state_store = Mock()
        self.window_state_store.restore.return_value = False
        self.chatter_history_store = Mock()
        self.chatter_history_store.records = {}
        self.chatter_history_store.qualifies_as_regular.return_value = False
        self.chatter_history_store.legacy_manual_groups = {}
        self.chatter_history_store.loaded_schema_version = ChatterHistoryStore.VERSION
        self.chatter_history_store.LEGACY_VERSION = ChatterHistoryStore.LEGACY_VERSION
        self.chatter_history_store.has_memory_consent.return_value = False
        self.chatter_history_store.can_create_keynotes.return_value = False
        self.chatter_history_store.REGULAR_ACTIVE_DAYS = 5
        self.chatter_history_store.REGULAR_MESSAGES = 25
        self.chatter_history_store.REGULAR_SNAPSHOT_DAYS = 10
        self.activity_history_store = Mock()
        self.activity_history_store.entries = []
        self.activity_history_store.load.return_value = []
        self.activity_history_store.refresh_interval_ms.return_value = 60_000
        self.activity_history_store.add.side_effect = lambda entry: (
            self.activity_history_store.entries.insert(0, entry)
        )
        self.session_store = Mock()
        self.session_store.current = None
        self.session_store.sessions = []
        self.session_store.LIMIT = 100
        self.session_store.retention_days = 365
        self.release_controller = Mock()
        self.release_controller.automatic_backup.return_value = None
        self.training_store = Mock()
        self.training_store.examples = []
        self.test_report_store = Mock()
        self.test_report_store.events = []
        self.test_report_store.summary.return_value = {
            "total": 0,
            "sent": 0,
            "ignored": 0,
            "missed": 0,
            "blocked": 0,
            "failed": 0,
            "average_latency_ms": 0,
        }
        self.test_report_store.selected_events.return_value = []
        self.twitch_command_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.twitch_command_directory.cleanup)
        command_root = Path(self.twitch_command_directory.name)
        self.diagnostics_service = Mock()
        self.diagnostics_service.previous_shutdown_abnormal = False
        self.diagnostics_service.logs_directory = command_root / "logs"
        self.diagnostics_service.support_directory = command_root / "support"
        self.diagnostics_service.create_support_bundle.return_value = (
            command_root / "support" / "StreamhouseHub-Support-test.zip"
        )
        self.diagnostics_service.diagnostic_summary.return_value = (
            "Streamhouse Hub Support Diagnostics\nSession: test-session"
        )
        self.twitch_command_trigger_store = TwitchCommandTriggerStore(
            command_root / "commands.json",
            RoutineStore(command_root / "routines.json"),
        )
        self.twitch_event_trigger_store = TwitchEventTriggerStore(
            command_root / "event_triggers.json",
            self.twitch_command_trigger_store.routine_store,
        )
        self.obs_module = ObsModule()
        self.twitch_module = TwitchModule()
        self.twitch_module.auth.restore = Mock()
        self.twitch_module.bot_auth.restore = Mock()
        # MainWindow UI tests use TwitchService's established local simulator.
        self.twitch_module.service.auth = None
        enablement = ModuleEnablementStore(command_root / "modules.json")
        if self._testMethodName in {
            "test_obs_catalog_precedes_enabled_main_window_ui",
            "test_disabled_obs_catalog_precedes_main_window_ui_without_runtime",
            "test_disabled_twitch_catalog_precedes_main_window_ui_without_runtime",
            "test_disabled_twitch_keeps_navigation_groups_ordered",
        }:
            if self._testMethodName.startswith("test_disabled_obs"):
                enablement.set_enabled(OBS_MODULE_ID, False)
            if self._testMethodName.startswith("test_disabled_twitch"):
                enablement.set_enabled(TWITCH_MODULE_ID, False)
        module_registry = ModuleRegistry(
            core_version=HUB_VERSION,
            core_capabilities=CORE_MODULE_CAPABILITIES,
            enablement_store=enablement,
        )
        module_registry.register(self.obs_module)
        module_registry.register(self.twitch_module)
        if self._testMethodName == "test_additional_module_tab_joins_primary_navigation":
            module_registry.register(_NavigationTestModule())
        self.window = MainWindow(
            window_state_store=self.window_state_store,
            chatter_history_store=self.chatter_history_store,
            activity_history_store=self.activity_history_store,
            session_store=self.session_store,
            release_controller=self.release_controller,
            diagnostics_service=self.diagnostics_service,
            training_store=self.training_store,
            test_report_store=self.test_report_store,
            twitch_command_trigger_store=self.twitch_command_trigger_store,
            channel_information_store=ChannelInformationStore(
                command_root / "channel-information.json"
            ),
            twitch_event_trigger_store=self.twitch_event_trigger_store,
            module_registry=module_registry,
            user_group_store=UserGroupStore(command_root / "user_groups.json"),
            soundboard_store=SoundboardStore(command_root / "soundboard.json"),
            data_root=command_root,
            auto_upgrade_permissions=False,
        )
        self.addCleanup(self._dispose_window, self.window)
        if self._testMethodName != "test_hub_starts_with_ai_disconnected":
            generation = self.window.ai_lifecycle.begin_verification(
                "http://127.0.0.1:8765"
            )
            self.window.ai_lifecycle.mark_ready(generation)

    def _dispose_window(self, window: MainWindow) -> None:
        if not isValid(window):
            return
        try:
            window.close()
        finally:
            # close() shuts down services but does not destroy this QObject tree.
            # Deliver this window's deletion before its disposable data goes away.
            window.deleteLater()
            QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
            self.application.processEvents()
            # Replaced Qt widgets can be detached before deleteLater().
            # processEvents() alone does not dispatch their deferred deletes.
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def _mock_automation_chat_send(self) -> None:
        service = self.window.twitch_service
        service.send_message = Mock(return_value=True)
        prepare = service.prepare_automation_write

        def prepare_fixture(method, *args, cancellation=None, **kwargs):
            if method == "send_message":
                return lambda: service.send_message(*args, **kwargs), lambda: True
            return prepare(method, *args, cancellation=cancellation, **kwargs)

        replacement = patch.object(service, "prepare_automation_write", prepare_fixture)
        replacement.start()
        self.addCleanup(replacement.stop)

    def test_fixture_destroys_closed_window_and_children_before_storage_cleanup(self) -> None:
        window = self.window
        account = window.twitch_account_page
        account_network = account._network
        raid_network = window.raid_page.network
        timer = window.chatter_history_save_timer
        destroyed = []
        window.destroyed.connect(lambda: destroyed.append(True))
        timer.start()

        self._dispose_window(window)

        self.assertEqual(destroyed, [True])
        self.assertFalse(isValid(window))
        self.assertFalse(isValid(account))
        self.assertFalse(isValid(account_network))
        self.assertFalse(isValid(raid_network))
        self.assertFalse(isValid(timer))
        self.assertTrue(Path(self.twitch_command_directory.name).is_dir())

    def test_window_destroys_hidden_ai_workspace_and_combo_popup(self) -> None:
        window = self.window
        workspace = window.ai_page
        combo = workspace.findChild(QComboBox)
        self.assertIsNotNone(combo)
        popup = combo.view().window()
        self.assertIsNot(popup, workspace)

        window.show()
        self.assertTrue(workspace.isHidden())
        self.assertEqual(window.ui.mainStack.indexOf(workspace), -1)
        self._dispose_window(window)

        self.assertFalse(isValid(workspace))
        self.assertFalse(isValid(combo))
        self.assertFalse(isValid(popup))

    def test_fixture_drains_deferred_deletes_outside_the_window_tree(self) -> None:
        window = self.window
        old_menu = window.menuBar()
        window.setMenuBar(QMenuBar(window))
        # Qt detaches the replaced menu before scheduling its deletion.
        self.assertIsNone(old_menu.parent())
        self.assertTrue(isValid(old_menu))

        self._dispose_window(window)

        self.assertFalse(isValid(old_menu))

    def _routine_group_item(self, group_id: str):
        tree = self.window.automation_page.routine_tree
        for index in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(index)
            if str(item.data(0, Qt.ItemDataRole.UserRole) or "") == group_id:
                return item
        self.fail(f"Routine group {group_id!r} is not visible.")

    def _routine_item(self, routine_id: str):
        tree = self.window.automation_page.routine_tree
        for group_index in range(tree.topLevelItemCount()):
            group_item = tree.topLevelItem(group_index)
            for routine_index in range(group_item.childCount()):
                item = group_item.child(routine_index)
                if str(item.data(0, Qt.ItemDataRole.UserRole) or "") == routine_id:
                    return item
        self.fail(f"Routine {routine_id!r} is not visible.")

    def test_navigation_selects_one_button_and_correct_page(self) -> None:
        self.assertEqual(self.window.windowTitle(), "Streamhouse Hub")
        cases = (
            (self.window.ui.dashboardButton, self.window.ui.dashboardPage),
            (self.window.live_button, self.window.live_workspace),
            (self.window.ui.twitchButton, self.window.ui.twitchPage),
            (self.window.automation_button, self.window.automation_page),
            (self.window.connections_button, self.window.connections_page),
            (self.window.ui.logsButton, self.window.ui.logsPage),
            (self.window.ui.settingsButton, self.window.settings_container),
        )
        buttons = [button for button, _ in cases]

        for button, page in cases:
            button.click()

            self.assertIs(self.window.ui.mainStack.currentWidget(), page)
            self.assertTrue(button.isChecked())
            self.assertEqual(
                sum(candidate.isChecked() for candidate in buttons),
                1,
            )
        self.assertEqual(self.window.statusBar().currentMessage(), "")

    def test_live_navigation_precedes_automation_and_module_tabs(self) -> None:
        self.assertEqual(
            [button.text() for button in self.window.primary_navigation_buttons],
            ["Dashboard", "Live", "Automation", "Twitch", "OBS"],
        )
        self.assertEqual(
            [button.text() for button in self.window.utility_navigation_buttons],
            ["Wiki", "Settings"],
        )
        spacer_index = self.window.ui.verticalLayout.indexOf(
            self.window.ui.verticalSpacer
        )
        self.assertTrue(
            all(
                self.window.ui.verticalLayout.indexOf(button) < spacer_index
                for button in self.window.primary_navigation_buttons
            )
        )
        self.assertTrue(
            all(
                self.window.ui.verticalLayout.indexOf(button) > spacer_index
                for button in self.window.utility_navigation_buttons
            )
        )
        self.assertTrue(self.window.connections_button.isHidden())
        self.assertTrue(self.window.ui.logsButton.isHidden())

    def test_additional_module_tab_joins_primary_navigation(self) -> None:
        self.assertEqual(
            [button.text() for button in self.window.primary_navigation_buttons],
            ["Dashboard", "Live", "Automation", "Twitch", "OBS", "YouTube"],
        )
        youtube_button = self.window.module_navigation_buttons["youtube.workspace"]
        youtube_button.click()
        self.assertIs(
            self.window.ui.mainStack.currentWidget(),
            self.window.module_pages["youtube.workspace"],
        )
        self.assertTrue(youtube_button.isChecked())

    def test_disabled_twitch_keeps_navigation_groups_ordered(self) -> None:
        self.assertEqual(
            [button.text() for button in self.window.primary_navigation_buttons],
            ["Dashboard", "Live", "Automation", "OBS"],
        )
        self.assertEqual(
            [button.text() for button in self.window.utility_navigation_buttons],
            ["Wiki", "Settings"],
        )
        self.assertNotIn("twitch.workspace", self.window.module_navigation_buttons)

    def test_live_workspace_reuses_twitch_widgets_and_runs_quick_action(self) -> None:
        self.assertIs(
            self.window.live_workspace.docks["twitch.chat"].widget(),
            self.window.ui.twitchChatTab,
        )
        self.assertIs(
            self.window.live_workspace.docks["twitch.activity"].widget(),
            self.window.activity_panel,
        )
        self.assertEqual(
            self.window.channel_tabs.indexOf(self.window.twitch_channel_splitter),
            -1,
        )
        routine = self.window.automation_page.routine_store.add("Live Test")
        action = self.window.quick_action_store.add("Run Test", routine.routine_id)
        self.window.quick_actions_panel.refresh()
        result = Mock()
        self.window.automation_service.run_routine = Mock(return_value=result)
        self.window.automation_page.record_execution = Mock()

        self.window.quick_actions_panel._buttons[action.action_id].click()

        self.window.automation_service.run_routine.assert_called_once_with(
            routine.routine_id
        )
        self.window.automation_page.record_execution.assert_called_once_with(
            result, "Live Test"
        )

    def test_live_quick_action_with_missing_routine_fails_safely(self) -> None:
        action = self.window.quick_action_store.add(
            "Missing Routine",
            "missing-routine-id",
        )
        self.window.quick_actions_panel.refresh()
        self.window.automation_service.run_routine = Mock()
        self.window.automation_page.record_execution = Mock()

        self.window.quick_actions_panel._buttons[action.action_id].click()

        self.window.automation_service.run_routine.assert_not_called()
        self.window.automation_page.record_execution.assert_not_called()
        self.assertIn(
            'Quick Action "Missing Routine" is unavailable',
            self.window.statusBar().currentMessage(),
        )

    def test_twitch_trigger_load_does_not_reset_unsupported_data(self) -> None:
        routines = self.twitch_command_trigger_store.routine_store
        routine = routines.add("Obsolete Twitch trigger")
        routines.link_trigger(routine.routine_id, "old-link")
        path = self.twitch_event_trigger_store.path
        path.write_text(json.dumps({"version": 3, "triggers": [
            {"trigger_id": "old-link", "routine_id": routine.routine_id, "event_type": "channel.follow"},
        ]}), encoding="utf-8")
        before = (path.read_bytes(), routines.path.read_bytes())
        with self.assertRaisesRegex(ValueError, "Unsupported Twitch event"):
            self.window.twitch_module._load_trigger_store()
        self.assertEqual((path.read_bytes(), routines.path.read_bytes()), before)
        self.assertIn("old-link", routines.get(routine.routine_id).trigger_ids)

    def test_startup_settings_boundary_preserves_unsupported_schema(self) -> None:
        settings_path = Path(self.twitch_command_directory.name) / "settings.json"
        settings_path.write_text(
            json.dumps({"_version": 3, "startup_page": "Logs"}),
            encoding="utf-8",
        )
        self.window.settings_store = SettingsStore(settings_path)
        before = settings_path.read_bytes()

        with patch.object(
            self.window.settings_store,
            "load_for_startup",
            side_effect=lambda: _REAL_SETTINGS_LOAD_FOR_STARTUP(
                self.window.settings_store
            ),
        ):
            with self.assertRaisesRegex(ValueError, "Unsupported Hub settings"):
                self.window._load_settings()

        self.assertEqual(settings_path.read_bytes(), before)
        self.assertFalse(settings_path.with_suffix(".json.bak").exists())

    def test_startup_initializes_commands_without_rewriting_unset_optional_stores(self) -> None:
        root = Path(self.twitch_command_directory.name)

        self.assertEqual(
            json.loads(self.twitch_command_trigger_store.path.read_text(encoding="utf-8"))[
                "version"
            ],
            TwitchCommandTriggerStore.VERSION,
        )
        self.assertFalse((root / "variables.json").exists())
        self.assertFalse((root / "channel-information.json").exists())

    def test_dashboard_connection_action_opens_connections_page(self) -> None:
        self.window.show_dashboard()

        self.window.dashboard_page.connections_button.click()

        self.assertIs(
            self.window.ui.mainStack.currentWidget(),
            self.window.connections_page,
        )
        self.assertTrue(self.window.connections_button.isChecked())

    def test_removed_ai_startup_destination_falls_back_to_dashboard(self) -> None:
        self.window.settings = AppSettings(startup_page="AI")
        self.window.show_logs()

        self.window._show_startup_page()

        self.assertIs(
            self.window.ui.mainStack.currentWidget(),
            self.window.ui.dashboardPage,
        )
        self.assertTrue(self.window.ui.dashboardButton.isChecked())

    def test_dashboard_reuses_live_twitch_and_obs_states(self) -> None:
        self.window._last_twitch_auth_state = TwitchAuthState.SIGNED_IN
        self.window.twitch_auth.missing_scopes = Mock(return_value=set())

        self.window.handle_twitch_status_changed(
            TwitchConnectionState.CONNECTED,
            "testchannel",
        )
        self.window._module_status_changed("obs", ObsConnectionState.CONNECTED)

        self.assertEqual(
            self.window.dashboard_page.twitch_status_label.text(),
            "Connected",
        )
        self.assertEqual(
            self.window.dashboard_page.obs_status_label.text(),
            "Connected",
        )

    def test_streamhouse_ai_presence_is_event_driven(self) -> None:
        self.assertFalse(hasattr(self.window, "ai_health_timer"))
        with patch.object(self.window, "_check_streamhouse_ai") as connect:
            self.window._handle_streamhouse_ai_presence(
                PROTOCOL_VERSION,
                9123,
            )
        self.assertEqual(
            self.window.ai_lifecycle.endpoint,
            "http://127.0.0.1:9123",
        )
        connect.assert_called_once_with()

        self.window._handle_streamhouse_ai_presence(PROTOCOL_VERSION, 0)
        self.assertIs(
            self.window.ai_connection_state,
            AIConnectionState.DISCONNECTED,
        )

    def test_hub_starts_with_ai_disconnected(self) -> None:
        self.assertTrue(self.window.settings.local_ai_enabled)
        self.assertTrue(self.window.settings.streamhouse_ai_endpoint)
        self.assertIs(
            self.window.ai_connection_state,
            AIConnectionState.DISCONNECTED,
        )
        self.training_store.connect.assert_not_called()
        self.test_report_store.connect.assert_not_called()

    def test_ai_presence_verifies_then_becomes_ready(self) -> None:
        self.window.ai_lifecycle.disconnect()
        with patch.object(self.window, "_check_streamhouse_ai"):
            self.window._handle_streamhouse_ai_presence(PROTOCOL_VERSION, 9123)
        generation = self.window.ai_connection_generation
        self.assertIs(self.window.ai_connection_state, AIConnectionState.VERIFYING)

        self.window._apply_streamhouse_ai_health(
            StreamhouseAIHealthResult(
                StreamhouseAIStatus(True, PROTOCOL_VERSION),
                {},
                generation,
            )
        )

        self.assertIs(self.window.ai_connection_state, AIConnectionState.READY)

    def test_stale_health_result_cannot_restore_ready(self) -> None:
        self.window.ai_lifecycle.disconnect()
        with patch.object(self.window, "_check_streamhouse_ai"):
            self.window._handle_streamhouse_ai_presence(PROTOCOL_VERSION, 9123)
        stale_generation = self.window.ai_connection_generation
        self.window._handle_streamhouse_ai_presence(PROTOCOL_VERSION, 0)

        self.window._apply_streamhouse_ai_health(
            StreamhouseAIHealthResult(
                StreamhouseAIStatus(True, PROTOCOL_VERSION),
                {},
                stale_generation,
            )
        )

        self.assertIs(
            self.window.ai_connection_state, AIConnectionState.DISCONNECTED
        )

    def test_portrait_mode_reflows_navigation_and_major_splitters(self) -> None:
        self.window._apply_responsive_layout(True)
        self.assertEqual(
            self.window.ui.horizontalLayout.direction(),
            QBoxLayout.Direction.TopToBottom,
        )
        self.assertEqual(
            self.window.ui.verticalLayout.direction(),
            QBoxLayout.Direction.LeftToRight,
        )
        self.assertEqual(
            self.window.twitch_channel_splitter.orientation(),
            Qt.Orientation.Horizontal,
        )
        self.assertEqual(
            self.window.automation_page.routines_splitter.orientation(),
            Qt.Orientation.Vertical,
        )
        self.assertEqual(
            self.window.channel_side_splitter.orientation(),
            Qt.Orientation.Vertical,
        )
        self.assertIs(
            self.window.stream_tools_layout.itemAt(0).widget(),
            self.window.stream_overview_group,
        )
        self.assertIs(
            self.window.stream_tools_layout.itemAt(1).widget(),
            self.window.ad_manager_group,
        )
        self.assertFalse(hasattr(self.window, "soundboard_page"))

    def test_timers_live_under_automation_navigation(self) -> None:
        navigation_buttons = (
            *self.window.primary_navigation_buttons,
            *self.window.utility_navigation_buttons,
        )

        for portrait in (True, False):
            self.window._apply_responsive_layout(portrait)
            for button in navigation_buttons:
                self.assertEqual(button.minimumWidth(), 0)
                self.assertEqual(
                    button.sizePolicy().horizontalPolicy(),
                    QSizePolicy.Policy.Expanding,
                )
                self.assertEqual(
                    button.sizePolicy().verticalPolicy(),
                    QSizePolicy.Policy.Fixed,
                )

        self.assertFalse(hasattr(self.window, "timers_button"))
        self.assertEqual(
            self.window.ui.mainStack.indexOf(self.window.timers_page),
            -1,
        )
        self.window.show_timers()
        self.assertIs(
            self.window.ui.mainStack.currentWidget(),
            self.window.automation_page,
        )
        self.assertIs(
            self.window.automation_page.tabs.currentWidget(),
            self.window.timers_page,
        )
        self.assertTrue(self.window.automation_button.isChecked())

    def test_twitch_chat_keeps_stacked_side_column_across_layouts(self) -> None:
        chatters = self.window.chatter_panel
        activity = self.window.activity_panel

        for portrait in (True, False, True):
            self.window._apply_responsive_layout(portrait)
            self.assertIs(
                self.window.live_workspace.docks["twitch.chatters"].widget(),
                chatters,
            )
            self.assertIs(
                self.window.live_workspace.docks["twitch.activity"].widget(),
                activity,
            )
            self.assertFalse(
                self.window.live_workspace.docks["twitch.chat"].isFloating()
            )

        self.window.ui.mainStack.setCurrentWidget(self.window.live_workspace)
        self.window.resize(1080, 1600)
        self.window.show()
        self.application.processEvents()
        self.assertIs(chatters.parentWidget(), self.window.live_workspace.docks["twitch.chatters"])
        self.assertIs(activity.parentWidget(), self.window.live_workspace.docks["twitch.activity"])
        self.assertIs(
            self.window.stream_tools_container.parentWidget(),
            self.window.live_workspace.docks["twitch.stream-tools"],
        )
        self.assertFalse(
            self.window.live_workspace.docks["twitch.stream-tools"].isHidden()
        )
        self.assertFalse(self.window.ad_manager_group.isHidden())

    def test_twitch_chat_history_fills_vertical_space_when_docked_tabbed_and_floating(self) -> None:
        ui = self.window.ui
        workspace = self.window.live_workspace
        chat = workspace.docks["twitch.chat"]
        activity = workspace.docks["twitch.activity"]
        composer = ui.twitchSendEdit.parentWidget()
        layout = ui.twitchChatTabLayout
        history = ui.twitchChatOutput
        ui.twitchSendEdit.setText("Unsent draft")

        def check_geometry(*, stacked: bool | None = None) -> None:
            self.application.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.assertTrue(composer.isVisible())
            self.assertEqual(composer.height(), composer.sizeHint().height())
            self.assertEqual(
                composer.y() - history.geometry().bottom() - 1, layout.spacing()
            )
            self.assertEqual(
                composer.geometry().bottom(),
                ui.twitchChatTab.contentsRect().bottom() - layout.contentsMargins().bottom(),
            )
            if stacked is not None:
                self.assertEqual(ui.twitchSendEdit.y() < ui.twitchSendButton.y() - 4, stacked)
            self.assertEqual(ui.twitchSendEdit.text(), "Unsent draft")

        self.window.resize(1500, 850)
        self.window.show()
        self.window.show_live()
        check_geometry()
        initial_height = history.height()
        self.window.resize(1500, 1100)
        check_geometry()
        self.assertGreater(history.height(), initial_height)

        workspace.host.tabifyDockWidget(chat, activity)
        self.assertIn(activity, workspace.host.tabifiedDockWidgets(chat))
        activity.raise_()
        self.application.processEvents()
        chat.raise_()
        check_geometry()

        chat.setFloating(True)
        self.assertTrue(chat.isFloating())
        chat.resize(700, 620)
        check_geometry(stacked=False)
        chat.resize(220, 620)
        check_geometry(stacked=True)
        chat.resize(700, 620)
        check_geometry(stacked=False)
        chat.setFloating(False)
        self.assertFalse(chat.isFloating())
        chat.raise_()
        check_geometry()

    def test_small_live_workspace_keeps_chat_controls_clear_of_dock_tabs(self) -> None:
        ui = self.window.ui
        workspace = self.window.live_workspace
        host = workspace.host
        chat = workspace.docks["twitch.chat"]
        activity = workspace.docks["twitch.activity"]
        chatters = workspace.docks["twitch.chatters"]
        scroll = workspace.findChild(QScrollArea, "liveDockScrollArea")
        self.assertIsNotNone(scroll)
        composer = ui.twitchSendEdit.parentWidget()
        ui.twitchSendEdit.setText("Unsent draft")

        def settle_layout() -> None:
            self.application.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.application.processEvents()

        self.window.resize(1500, 850)
        self.window.show()
        self.window.show_live()
        settle_layout()
        host.tabifyDockWidget(chatters, chat)
        chat.raise_()
        settle_layout()

        for mode, width, height in (
            ("landscape", 858, 437), ("portrait", 580, 740),
            ("landscape", 1300, 780), ("landscape", 520, 360),
        ):
            with self.subTest(mode=mode, width=width, height=height):
                combo = self.window.layout_mode_combo
                combo.setCurrentIndex(combo.findData(mode))
                self.window.resize(width, height)
                host.resizeDocks([activity, chatters], [600, 215], Qt.Orientation.Horizontal)
                chat.raise_()
                settle_layout()
                tabs, = (bar for bar in host.findChildren(QTabBar) if bar.isVisible())
                controls = QRect(composer.mapTo(host, QPoint()), composer.size())
                tab_rect = QRect(tabs.mapTo(host, QPoint()), tabs.size())
                self.assertEqual(self.window.size(), QSize(width, height))
                self.assertIn(chat, host.tabifiedDockWidgets(chatters))
                self.assertFalse(
                    controls.intersects(tab_rect),
                    (controls, tab_rect, host.size(), host.minimumSizeHint()),
                )
                self.assertTrue(
                    ui.twitchChatTab.rect().contains(composer.geometry()),
                    (ui.twitchChatTab.size(), composer.geometry()),
                )
                self.assertGreaterEqual(host.width(), host.minimumSizeHint().width())
                self.assertGreaterEqual(host.height(), host.minimumSizeHint().height())
                if width == 1300:
                    self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                    self.assertEqual(scroll.verticalScrollBar().maximum(), 0)
                elif width == 520:
                    self.assertGreater(scroll.horizontalScrollBar().maximum(), 0)
                    self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
                for control in (ui.twitchSendEdit, ui.twitchSendButton, self.window.twitch_chat_variable_picker):
                    scroll.ensureWidgetVisible(control, 0, 0)
                    bounds = QRect(control.mapTo(scroll.viewport(), QPoint()), control.size())
                    # Wide edit fields can exceed the viewport, but their start
                    # and both buttons must be reachable in the dock area.
                    self.assertTrue(scroll.viewport().rect().contains(bounds.topLeft()))
                    if control is not ui.twitchSendEdit:
                        self.assertTrue(scroll.viewport().rect().contains(bounds))
                self.assertEqual(ui.twitchSendEdit.text(), "Unsent draft")

    def test_stream_information_is_a_live_panel_and_not_the_saved_channel_page(self) -> None:
        workspace = self.window.live_workspace
        dock = workspace.docks["twitch.stream-information"]
        self.assertTrue(dock.isHidden())
        self.assertIn(dock.toggleViewAction(), workspace.panels_menu.actions())
        self.window.show()
        self.window.show_live()
        dock.toggleViewAction().trigger()
        self.application.processEvents()
        self.assertTrue(dock.isVisible())
        self.assertIn("Disconnected", dock.widget().status.text())
        self.assertFalse(dock.widget().apply_button.isEnabled())
        self.assertGreaterEqual(self.window.channel_tabs.indexOf(self.window.channel_information_page), 0)
        self.assertEqual(self.window.channel_tabs.indexOf(dock.widget()), -1)
        workspace.reset_to_default()
        self.assertTrue(dock.isHidden())

    def test_first_live_show_realizes_all_default_docks(self) -> None:
        self.window.live_workspace._defer_default_layout_until_shown()
        self.window.show_dashboard()
        self.window.show()
        self.application.processEvents()

        self.window.show_live()
        self.application.processEvents()

        self.assertTrue(
            all(
                dock.isVisible()
                for dock in self.window.live_workspace.docks.values()
                if bool(dock.property("visibleByDefault"))
            )
        )

    def test_automation_page_edits_grouped_routine_and_shows_tasks(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        group = store.add_group("Chat Commands")
        routine = store.add(
            "Welcome",
            group_id=group.group_id,
            description="Original description",
        )
        store.add_task(
            routine.routine_id,
            task_type="twitch.send_chat_message",
            name="Say hello",
            config={"message": "Hello {user.display_name}", "as_bot": True},
        )

        page = self.window.automation_page
        rows_inserted = QSignalSpy(page.task_list.model().rowsInserted)
        self.window.show_automation()
        page.select_routine(routine.routine_id)

        self.assertIs(self.window.ui.mainStack.currentWidget(), page)
        self.assertEqual(page.routine_title_label.text(), "Welcome")
        self.assertEqual(page.task_list.count(), 1)
        self.assertGreater(rows_inserted.count(), 0)
        self.assertIn("Say hello", page.task_list.item(0).text())
        self.assertEqual(page.editor_tabs.currentWidget(), page.task_list.parentWidget())
        self.assertIn("Chat Commands", page.routine_summary_label.text())
        page.settings_name_edit.setText("Welcome Everyone")
        page.settings_description_edit.setText("Updated description")
        page.save_settings_button.click()
        saved = store.get(routine.routine_id)
        self.assertEqual(saved.name, "Welcome Everyone")
        self.assertEqual(saved.description, "Updated description")

    def test_routine_context_test_captures_clicked_stable_id(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        clicked = store.add("Clicked routine")
        store.add_task(
            clicked.routine_id,
            task_type="core.wait",
            name="Clicked wait",
            config={"duration": "0", "unit": "seconds"},
        )
        selected_later = store.add("Selected later")
        store.add_task(
            selected_later.routine_id,
            task_type="core.wait",
            name="Other wait",
            config={"duration": "0", "unit": "seconds"},
        )
        page = self.window.automation_page
        page.refresh()
        menu = page._build_routine_context_menu(
            self._routine_item(clicked.routine_id)
        )

        page.select_routine(selected_later.routine_id)
        test_action = next(
            action for action in menu.actions() if action.text() == "Test Routine"
        )
        with patch.object(page, "_test_routine") as test_routine:
            test_action.trigger()

        test_routine.assert_called_once_with(clicked.routine_id)

    def test_routine_context_test_matches_existing_availability_and_run_path(
        self,
    ) -> None:
        store = self.twitch_command_trigger_store.routine_store
        empty = store.add("Empty routine")
        disabled = store.add("Disabled routine", enabled=False)
        store.add_task(
            disabled.routine_id,
            task_type="core.wait",
            name="Disabled wait",
            config={"duration": "0", "unit": "seconds"},
        )
        page = self.window.automation_page

        def context_action(routine_id: str):
            page.refresh()
            menu = page._build_routine_context_menu(self._routine_item(routine_id))
            return next(
                action
                for action in menu.actions()
                if action.text() == "Test Routine"
            )

        self.assertFalse(context_action(empty.routine_id).isEnabled())
        disabled_action = context_action(disabled.routine_id)
        self.assertTrue(disabled_action.isEnabled())
        self.assertTrue(page.test_routine_button.isEnabled())

        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ), patch.object(QMessageBox, "information") as information, patch.object(
            page.automation_service,
            "run_routine",
            wraps=page.automation_service.run_routine,
        ) as run_routine:
            disabled_action.trigger()

        self.assertEqual(run_routine.call_args.args[0], disabled.routine_id)
        self.assertIn("Routine failed", information.call_args.args[2])

    def test_routines_toolbar_new_button_reuses_existing_creation_flow(self) -> None:
        page = self.window.automation_page
        dialog = Mock()
        dialog.exec.return_value = QDialog.DialogCode.Rejected

        with patch(
            "products.hub.ui.automation_page.NewRoutineDialog",
            return_value=dialog,
        ) as dialog_type:
            page.new_routine_button.click()

        dialog_type.assert_called_once_with(
            page.routine_store,
            page,
        )

    def test_new_routine_dialog_collects_only_routine_metadata(self) -> None:
        page = self.window.automation_page
        dialog = NewRoutineDialog(page.routine_store, page)
        dialog.name_edit.setText("Manual helper")
        dialog.group_combo.setCurrentText("Ungrouped")
        dialog.description_edit.setText("Run manually or from another routine")

        self.assertEqual(
            dialog.values(),
            {
                "name": "Manual helper",
                "group_name": "Ungrouped",
                "group_id": "",
                "description": "Run manually or from another routine",
            },
        )
        self.assertFalse(hasattr(dialog, "trigger_combo"))
        self.assertFalse(hasattr(dialog, "enabled_check"))

    def test_routine_creation_is_metadata_only_and_selects_new_routine(self) -> None:
        page = self.window.automation_page
        dialog = Mock()
        dialog.exec.return_value = QDialog.DialogCode.Accepted
        dialog.values.return_value = {
            "name": "Reusable helper",
            "group_name": "Helpers",
            "group_id": "",
            "description": "Called by other routines",
        }

        with patch(
            "products.hub.ui.automation_page.NewRoutineDialog",
            return_value=dialog,
        ):
            routine = page.create_routine()

        self.assertIsNotNone(routine)
        assert routine is not None
        saved = page.routine_store.get(routine.routine_id)
        self.assertEqual(saved.name, "Reusable helper")
        self.assertEqual(saved.description, "Called by other routines")
        self.assertEqual(saved.trigger_ids, ())
        self.assertEqual(page._selected_routine_id, saved.routine_id)
        self.assertEqual(
            page.routine_store.get_group(saved.group_id).name,
            "Helpers",
        )

    def test_routine_group_expansion_survives_edit_add_delete_and_refresh(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        expanded_group = store.add_group("Expanded")
        collapsed_group = store.add_group("Collapsed")
        selected = store.add("Selected", group_id=expanded_group.group_id)
        temporary = store.add("Temporary", group_id=collapsed_group.group_id)
        page = self.window.automation_page
        page.refresh()
        self._routine_group_item(expanded_group.group_id).setExpanded(True)
        self._routine_group_item(collapsed_group.group_id).setExpanded(False)

        page.select_routine(selected.routine_id)
        page.settings_description_edit.setText("Edited")
        page.save_settings_button.click()
        self.assertTrue(self._routine_group_item(expanded_group.group_id).isExpanded())
        self.assertFalse(self._routine_group_item(collapsed_group.group_id).isExpanded())
        self.assertEqual(page._selected_routine_id, selected.routine_id)

        store.add("Added", group_id=expanded_group.group_id)
        page.refresh()
        self.assertTrue(self._routine_group_item(expanded_group.group_id).isExpanded())
        self.assertFalse(self._routine_group_item(collapsed_group.group_id).isExpanded())

        store.delete(temporary.routine_id)
        page.refresh()
        self.assertTrue(self._routine_group_item(expanded_group.group_id).isExpanded())
        self.assertFalse(self._routine_group_item(collapsed_group.group_id).isExpanded())

    def test_routine_group_expansion_uses_stable_id_across_move_and_rename(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        source = store.add_group("Source")
        destination = store.add_group("Destination")
        routine = store.add("Move me", group_id=source.group_id)
        page = self.window.automation_page
        page.refresh()
        self._routine_group_item(source.group_id).setExpanded(True)
        self._routine_group_item(destination.group_id).setExpanded(False)

        page._move_routine_to_group(routine.routine_id, destination.group_id)

        self.assertTrue(self._routine_group_item(source.group_id).isExpanded())
        self.assertFalse(self._routine_group_item(destination.group_id).isExpanded())
        store.update_group(source.group_id, name="Renamed Source")
        page.refresh()
        renamed = self._routine_group_item(source.group_id)
        self.assertTrue(renamed.isExpanded())
        self.assertTrue(renamed.text(0).startswith("Renamed Source"))

    def test_new_and_deleted_group_only_change_their_own_expansion_state(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        existing = store.add_group("Existing")
        page = self.window.automation_page
        page.refresh()
        self._routine_group_item(existing.group_id).setExpanded(False)

        with patch.object(QInputDialog, "getText", return_value=("New Group", True)):
            page._new_group()
        created = next(group for group in store.groups if group.name == "New Group")
        self.assertFalse(self._routine_group_item(existing.group_id).isExpanded())
        self.assertTrue(self._routine_group_item(created.group_id).isExpanded())

        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            page._delete_group(created.group_id)
        self.assertNotIn(created.group_id, page._group_expansion_state)
        self.assertFalse(self._routine_group_item(existing.group_id).isExpanded())

    def test_ungrouped_expansion_survives_full_refresh(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        store.add("Ungrouped routine")
        page = self.window.automation_page
        page.refresh()
        self._routine_group_item("").setExpanded(False)

        page.refresh()

        self.assertFalse(self._routine_group_item("").isExpanded())

    def test_automation_page_can_delete_orphaned_command_routine(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.create_managed(
            trigger_id="missing-command",
            name="Yippie",
            managed_by=self.twitch_command_trigger_store.MANAGED_BY,
            task_type="twitch.send_chat_message",
            task_name="Response",
            task_config={"message": "Yippie!", "as_bot": True},
        )
        page = self.window.automation_page
        page.select_routine(routine.routine_id)

        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            page._delete_routine()

        self.assertIsNone(store.get(routine.routine_id))

    def test_delete_routine_preserves_scroll_and_selects_nearby_routine(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routines = [store.add(f"Routine {index:02d}") for index in range(30)]
        page = self.window.automation_page
        page.routine_tree.setFixedHeight(180)
        page.refresh(routines[20].routine_id)
        page.routine_tree.scrollToItem(self._routine_item(routines[20].routine_id))
        QApplication.processEvents()
        previous_scroll = page.routine_tree.verticalScrollBar().value()
        self.assertGreater(previous_scroll, 0)

        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            page._delete_routine()

        self.assertIsNone(store.get(routines[20].routine_id))
        self.assertEqual(page._selected_routine_id, routines[21].routine_id)
        self.assertIs(
            page.routine_tree.currentItem(),
            self._routine_item(routines[21].routine_id),
        )
        self.assertGreater(page.routine_tree.verticalScrollBar().value(), 0)
        self.assertLessEqual(
            abs(page.routine_tree.verticalScrollBar().value() - previous_scroll),
            1,
        )

    def test_automation_queues_tab_assigns_and_displays_pending_routines(self) -> None:
        page = self.window.automation_page
        queue = self.window.automation_queue_store.add("Soundboard")
        self.window.automation_queue_store.update(queue.queue_id, paused=True)
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Play sound", trigger_id="sound", queue_id=queue.queue_id)
        store.add_task(
            routine.routine_id,
            task_type="core.wait",
            name="Tiny delay",
            config={"duration": "0", "unit": "seconds"},
        )

        execution = self.window.automation_service.publish_trigger(
            TriggerEvent("sound", "test", "event", {"user": "Viewer"})
        )
        page.refresh(routine.routine_id)
        page._refresh_queues(queue.queue_id)

        self.assertTrue(execution.succeeded)
        self.assertEqual(page.tabs.tabText(1), "Queues")
        self.assertEqual(page.pending_queue_list.count(), 1)
        self.assertIn("Play sound", page.pending_queue_list.item(0).text())
        queue_card = page.queue_list.itemWidget(page.queue_list.currentItem())
        self.assertIsInstance(queue_card, QueueCardWidget)
        self.assertEqual(queue_card.name_label.full_text, "Soundboard")
        self.assertEqual(queue_card.state_label.full_text, "Paused · 1 pending")
        self.assertTrue(queue_card.property("selected"))
        self.assertEqual(
            page.settings_queue_combo.currentData(),
            queue.queue_id,
        )

    def test_default_queue_is_visible_protected_and_used_by_routine_editor(self) -> None:
        page = self.window.automation_page
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Beginner routine")

        self.assertIs(
            self.window.command_automation_service.queue_manager,
            self.window.automation_queue_manager,
        )

        page.refresh(routine.routine_id)
        page._refresh_queues(DEFAULT_AUTOMATION_QUEUE_ID)

        self.assertEqual(page.queue_list.count(), 1)
        self.assertIn("Default Queue", page.queue_list.item(0).text())
        queue_card = page.queue_list.itemWidget(page.queue_list.item(0))
        self.assertIsInstance(queue_card, QueueCardWidget)
        self.assertEqual(queue_card.name_label.full_text, "Default Queue")
        self.assertEqual(queue_card.state_label.full_text, "Default")
        self.assertFalse(page.delete_queue_button.isEnabled())
        self.assertEqual(
            page.settings_queue_combo.currentData(),
            DEFAULT_AUTOMATION_QUEUE_ID,
        )
        self.assertEqual(page.settings_queue_combo.currentText(), "Default Queue")
        self.assertIn("Default Queue", page.routine_summary_label.text())

    def test_deleting_custom_queue_reassigns_routines_to_default(self) -> None:
        page = self.window.automation_page
        queue = self.window.automation_queue_store.add("Alerts")
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Alert routine",
            queue_id=queue.queue_id,
        )
        page._refresh_queues(queue.queue_id)

        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            page._delete_queue()

        self.assertIsNone(self.window.automation_queue_store.get(queue.queue_id))
        self.assertEqual(
            self.twitch_command_trigger_store.routine_store.get(
                routine.routine_id
            ).queue_id,
            DEFAULT_AUTOMATION_QUEUE_ID,
        )

    def test_queue_card_refresh_preserves_identity_after_rename(self) -> None:
        page = self.window.automation_page
        queue = self.window.automation_queue_store.add("Alerts")
        page._refresh_queues(queue.queue_id)

        self.window.automation_queue_store.update(queue.queue_id, name="OBS Effects")
        page._refresh_queues(queue.queue_id)

        self.assertEqual(page._selected_queue_id(), queue.queue_id)
        card = page.queue_list.itemWidget(page.queue_list.currentItem())
        self.assertIsInstance(card, QueueCardWidget)
        self.assertEqual(card.name_label.full_text, "OBS Effects")
        self.assertTrue(card.property("selected"))

    def test_context_menu_twitch_submenu_survives_reward_routine(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        edited = store.add("Editing routine")
        store.add_task(
            edited.routine_id,
            task_type="core.if",
            name="Outer If",
            then_tasks=[TaskDefinition(
                "nested-if", "core.if", "Nested If",
                else_tasks=[TaskDefinition("nested-task", "core.end_routine", "End")],
            )],
        )
        reward = store.add("Reward routine")
        store.add_task(reward.routine_id, task_type="twitch.get_stream_information", name="Read")
        self.twitch_event_trigger_store.add_channel_point_redemption(
            reward.routine_id, reward_id="menu-test-reward",
        )
        before = (store.get(edited.routine_id), store.get(reward.routine_id))
        page = self.window.automation_page
        self.window.show()
        self.window.show_automation()
        page.select_routine(edited.routine_id)
        self.application.processEvents()
        nested_list, _ = page._task_items_by_id["nested-task"]

        def open_submenu(parent, label):
            action = next(action for action in parent.actions() if action.text() == label)
            submenu = action.menu()
            self.assertTrue(isValid(submenu), f"Invalid {label} submenu")
            submenu.popup(parent.mapToGlobal(parent.actionGeometry(action).topRight()))
            return submenu

        for surface, open_menu in (
            ("trigger", lambda: page._trigger_context_menu(QPoint(1, 1))),
            ("task", lambda: page._task_context_menu(QPoint(1, 1))),
            ("nested Else", lambda: page._task_context_menu_for_list(nested_list, QPoint(1, 1))),
        ):
            for attempt in range(2):
                with self.subTest(surface=surface, attempt=attempt):
                    menus = []
                    errors = []
                    during_reward = []
                    publishers = []
                    read_started = Event()
                    release_read = Event()
                    gui_progress = []

                    def close_menus():
                        for menu in reversed(menus):
                            if isValid(menu):
                                menu.close()

                    def observe_reward():
                        during_reward.append(tuple(
                            isValid(menu) and menu.isVisible() for menu in menus
                        ))
                        QTimer.singleShot(0, close_menus)
                        return True

                    def read_stream():
                        read_started.set()
                        if not release_read.wait(1.5):
                            raise AssertionError("GUI could not release the pending read")
                        return {"id": "test-stream"}

                    def verify_gui_progress():
                        if not read_started.is_set():
                            return
                        heartbeat.stop()
                        gui_progress.append(tuple(
                            isValid(menu) and menu.isVisible() for menu in menus
                        ))
                        release_read.set()

                    def open_twitch_and_publish():
                        root = self.application.activePopupWidget()
                        try:
                            self.assertIsInstance(root, QMenu)
                            menus.append(root)
                            menus.append(open_submenu(root, "Add"))
                            menus.append(open_submenu(menus[-1], "Twitch"))
                            event = TwitchEvent(
                                CHANNEL_POINT_REDEMPTION_EVENT_TYPE, "1", datetime.now(timezone.utc),
                                uuid4().hex, "b", "b", "b", TwitchEventTransport.WEBSOCKET,
                                {"event": {"id": uuid4().hex, "status": "unfulfilled",
                                           "reward": {"id": "menu-test-reward", "title": "Reward"},
                                           "user_id": "u", "user_login": "u"}},
                            )
                            publisher = Thread(target=Events.emit, args=("twitch_event",),
                                               kwargs={"twitch_event": event}, daemon=True)
                            publishers.append(publisher)
                            publisher.start()
                        except Exception as error:
                            errors.append(error)
                            close_menus()

                    navigator = QTimer()
                    navigator.setSingleShot(True)
                    navigator.timeout.connect(open_twitch_and_publish)
                    watchdog = QTimer()
                    watchdog.setSingleShot(True)
                    watchdog.timeout.connect(close_menus)
                    heartbeat = QTimer()
                    heartbeat.timeout.connect(verify_gui_progress)
                    read = Mock(side_effect=read_stream)
                    with patch.object(self.window.twitch_service, "prepare_stream_information",
                                      side_effect=lambda: (read, observe_reward)):
                        try:
                            navigator.start(0)
                            watchdog.start(2500)
                            heartbeat.start(5)
                            open_menu()
                        finally:
                            navigator.stop()
                            watchdog.stop()
                            heartbeat.stop()
                            release_read.set()
                        for publisher in publishers:
                            publisher.join(timeout=1)
                        self.assertFalse(errors, errors)
                        read.assert_called_once()
                    self.assertEqual(during_reward, [(True, True, True)])
                    self.assertEqual(gui_progress, [(True, True, True)])
                    self.assertTrue(all(not isValid(menu) or not menu.isVisible() for menu in menus))
                    self.assertEqual((store.get(edited.routine_id), store.get(reward.routine_id)), before)

    def test_twitch_read_entry_points_keep_gui_and_another_queue_responsive(self) -> None:
        page = self.window.automation_page
        store = page.routine_store
        twitch = self.window.twitch_service
        token = TwitchToken("fixture-token", "", 999, ["moderator:read:followers"], user_id="1")
        auth = Mock(token=token, session_generation=1)
        other_queue = self.window.automation_queue_store.add("Independent read test queue")
        other = store.add("Independent routine", trigger_id="fixture.independent", queue_id=other_queue.queue_id)
        store.add_task(other.routine_id, task_type="core.comment", name="Independent comment")
        helix = Mock()
        tests = (
            ("task", "twitch.resolve_user", {"reference": "42"}, "get_user_by_id",
             {"id": "42", "login": "viewer"}),
            ("test run", "twitch.get_follow_relationship", {"user_id": "42"}, "get_follow_relationship",
             {"followed_at": "2024-01-01T00:00:00Z"}),
            ("quick action", "twitch.get_user_clip", {"target": "42", "selection_mode": "recent"},
             "get_clips", [{"id": "fixture", "title": "Fixture clip",
                            "url": "https://clips.twitch.tv/fixture",
                            "embed_url": "https://clips.twitch.tv/embed?clip=fixture"}]),
            ("soundboard", "twitch.get_user_info", {"target": "42"}, "get_channel_information",
             {"game_name": "Fixture category"}),
        )
        helix.get_user_by_id.return_value = {"id": "42", "login": "viewer"}
        with patch.object(twitch, "auth", auth), patch.object(twitch, "helix", helix):
            for entry, task_type, config, method, payload in tests:
                with self.subTest(entry=entry):
                    routine = store.add(f"Fixture {entry}")
                    task = store.add_task(routine.routine_id, task_type=task_type, name=entry, config=config)
                    page.select_routine(routine.routine_id)
                    page._select_task(task.task_id)
                    began, released = Event(), Event()
                    order = []
                    worker_qt = []

                    def read(*args, **kwargs):
                        worker_qt.append(QThread.isMainThread())
                        began.set()
                        if not released.wait(2):
                            raise AssertionError("GUI stopped processing while the Twitch read was pending")
                        return payload

                    def completed(*, task, routine, result, **kwargs):
                        if routine.routine_id in (other.routine_id, tested_id):
                            order.append((task.task_type, result.succeeded,
                                          QThread.isMainThread()))
                            if routine.routine_id == other.routine_id:
                                # The independent task has run. Queue bookkeeping
                                # and rendering need not finish before the read returns.
                                released.set()

                    tested_id = routine.routine_id
                    def heartbeat():
                        if not began.is_set():
                            return
                        timer.stop()
                        self.window.automation_service.publish_trigger(
                            TriggerEvent("fixture.independent", "test", "fixture", {}), defer=True,
                        )
                        page._poll_queues()

                    timer = QTimer()
                    timer.timeout.connect(heartbeat)
                    Events.subscribe("task_completed", completed)
                    try:
                        with patch.object(helix, method, side_effect=read) as lookup, \
                                patch.object(TaskTestDialog, "exec", return_value=QDialog.DialogCode.Accepted), \
                                patch.object(TaskTestDialog, "values", return_value={}), \
                                patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), \
                                patch.object(QMessageBox, "information"):
                            timer.start(5)
                            if entry == "task":
                                page._test_selected_task()
                            elif entry == "test run":
                                page._test_routine(tested_id)
                            elif entry == "quick action":
                                self.window._run_live_quick_action(tested_id)
                            else:
                                self.window._handle_soundboard_trigger("fixture-sound", tested_id, {})
                            lookup.assert_called_once()
                            self.assertIn(token, lookup.call_args.args)
                    finally:
                        timer.stop()
                        released.set()
                        Events.unsubscribe("task_completed", completed)
                    self.assertEqual(worker_qt, [False])
                    self.assertEqual(order, [("core.comment", True, True), (task_type, True, True)])

    def test_task_add_menu_is_grouped_by_service(self) -> None:
        menu = QMenu()
        add_menu = self.window.automation_page._add_task_submenu(menu)
        self.assertEqual(
            [action.text() for action in add_menu.actions()],
            ["Core", "Counters", "Music", "OBS", "Twitch"],
        )
        service_menus = {
            action.text(): action.menu() for action in add_menu.actions()
        }
        core_menu = service_menus["Core"]
        counters_menu = service_menus["Counters"]
        music_menu = service_menus["Music"]
        obs_menu = service_menus["OBS"]
        twitch_menu = service_menus["Twitch"]
        self.assertIn("Launch application", [action.text() for action in core_menu.actions()])
        scripts_menu = next(
            action.menu()
            for action in core_menu.actions()
            if action.text() == "Scripts"
        )
        self.assertEqual(
            [action.text() for action in scripts_menu.actions()],
            ["Run Python script"],
        )
        self.assertIn("Change scene", [action.text() for action in obs_menu.actions()])
        self.assertEqual(
            [action.text() for action in counters_menu.actions()],
            ["Increase", "Decrease", "Set", "Reset"],
        )
        twitch_groups = {action.text(): action.menu() for action in twitch_menu.actions()}
        self.assertEqual(list(twitch_groups), [
            "Chat", "Moderation", "Stream", "Users", "Clips", "Raids", "Channel Points",
            "Ads", "Polls", "Predictions", "Hype Train", "Utilities",
        ])
        self.assertIn("Send chat message", [action.text() for action in twitch_groups["Chat"].actions()])
        self.assertIn("Run commercial", [action.text() for action in twitch_groups["Ads"].actions()])
        self.assertEqual(
            [action.text() for action in music_menu.actions()],
            [
                "Play",
                "Pause",
                "Play/Pause",
                "Next Track",
                "Previous Track",
                "Set Volume",
                "Set Muted",
            ],
        )
        commercial_menu = next(
            action.menu()
            for action in twitch_groups["Ads"].actions()
            if action.text() == "Run commercial"
        )
        self.assertEqual(
            [
                action.text()
                for action in commercial_menu.actions()
                if not action.isSeparator()
            ],
            [
                "30 seconds",
                "60 seconds",
                "90 seconds",
                "180 seconds",
                "Customize…",
            ],
        )
        self.assertIn("Moderate user", [action.text() for action in twitch_groups["Moderation"].actions()])
        self.assertIn("Fulfill or refund redemption", [action.text() for action in twitch_groups["Channel Points"].actions()])

    def test_commercial_duration_menu_adds_configured_task_directly(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Commercial break"
        )
        page = self.window.automation_page
        page.select_routine(routine.routine_id)
        menu = QMenu()
        add_menu = page._add_task_submenu(menu)
        twitch_menu = next(
            action.menu()
            for action in add_menu.actions()
            if action.text() == "Twitch"
        )
        commercial_menu = next(
            action.menu()
            for action in next(group.menu() for group in twitch_menu.actions() if group.text() == "Ads").actions()
            if action.text() == "Run commercial"
        )

        commercial_menu.actions()[2].trigger()

        saved = self.twitch_command_trigger_store.routine_store.get(
            routine.routine_id
        )
        self.assertEqual(len(saved.tasks), 1)
        self.assertEqual(saved.tasks[0].task_type, "twitch.run_commercial")
        self.assertEqual(saved.tasks[0].config, {"length": 90})

    def test_trigger_add_menu_is_grouped_by_service(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add("Trigger menu")
        page = self.window.automation_page
        page.select_routine(routine.routine_id)
        menu = QMenu()
        add_menu = page._add_trigger_submenu(menu)
        self.assertEqual(
            [action.text() for action in add_menu.actions()],
            ["Core", "OBS", "Music", "Twitch"],
        )
        self.assertEqual(
            [action.text() for action in add_menu.actions()[0].menu().actions()],
            [
                "Program Event", "Timer…", "If…", "Custom Event…",
                "Scheduled Time / Cron…", "Hotkey…", "Process Started…",
                "Process Stopped…", "File Watcher…",
            ],
        )
        program_event_menu = add_menu.actions()[0].menu().actions()[0].menu()
        self.assertEqual(
            [action.text() for action in program_event_menu.actions()],
            ["Application Started", "Application Closing"],
        )
        self.assertEqual(
            [action.text() for action in add_menu.actions()[1].menu().actions()],
            list(OBS_TRIGGER_TYPES.values()),
        )
        self.assertEqual(
            [action.text() for action in add_menu.actions()[2].menu().actions()],
            list(MUSIC_TRIGGER_TYPES.values()),
        )
        self.assertEqual(
            [action.text() for action in add_menu.actions()[3].menu().actions()],
            ["Chat", "Ads", "Channel Point Redemption…", "Events"],
        )
        twitch_menu = add_menu.actions()[3].menu()
        self.assertEqual(
            [action.text() for action in twitch_menu.actions()[0].menu().actions()],
            ["Chat Command…", "Keyword / Phrase…", "First Message Of Stream"],
        )
        self.assertEqual(
            [action.text() for action in twitch_menu.actions()[1].menu().actions()],
            [
                "5 Minute Warning",
                "3 Minute Warning",
                "2 Minute Warning",
                "1 Minute Warning",
                "Ads Started",
                "Ads Ended",
            ],
        )
        self.assertEqual(
            [action.text() for action in twitch_menu.actions()[3].menu().actions()],
            [
                "Follow",
                "Subscribe",
                "Subscription › Gift",
                "Subscription › Message",
                "Cheer",
                "Incoming Raid",
                "Raid Out Started",
                "Outgoing Raid Completed",
                "User Banned",
                "User Timed Out",
                "User Unbanned",
                "Moderator Added",
                "Moderator Removed",
                "Unban Request Created",
                "Unban Request Resolved",
                "Stream › Online",
                "Stream › Offline",
                "Stream Information Updated",
                "Channel Point Redemption Updated",
                "Poll Began",
                "Poll Progressed",
                "Poll Ended",
                "Prediction Began",
                "Prediction Progressed",
                "Prediction Locked",
                "Prediction Ended",
                "Hype Train Began",
                "Hype Train Progressed",
                "Hype Train Ended",
                "Shield Mode Activated",
                "Shield Mode Deactivated",
                "Shoutout Created",
                "Shoutout Received",
            ],
        )

    def test_core_program_event_menu_adds_selected_trigger_directly(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Direct Core trigger"
        )
        page = self.window.automation_page
        page.select_routine(routine.routine_id)
        menu = QMenu()
        add_menu = page._add_trigger_submenu(menu)
        program_event_menu = add_menu.actions()[0].menu().actions()[0].menu()

        program_event_menu.actions()[0].trigger()

        triggers = page.core_trigger_store.for_routine(routine.routine_id)
        self.assertEqual(len(triggers), 1)
        self.assertEqual(triggers[0].event_type, "application.started")
        self.assertTrue(triggers[0].enabled)

    def test_twitch_eventsub_menu_adds_selected_trigger_directly(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Direct Twitch trigger"
        )
        page = self.window.automation_page
        page.select_routine(routine.routine_id)
        menu = QMenu()
        add_menu = page._add_trigger_submenu(menu)
        twitch_menu = add_menu.actions()[3].menu()
        event_menu = twitch_menu.actions()[3].menu()

        event_menu.actions()[0].trigger()

        triggers = page.event_trigger_store.for_routine(routine.routine_id)
        self.assertEqual(len(triggers), 1)
        self.assertEqual(triggers[0].event_type, "channel.follow")
        self.assertEqual(triggers[0].filters, {})
        self.assertTrue(triggers[0].enabled)

    def test_obs_menu_opens_selected_trigger_editor_before_adding(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Direct OBS trigger"
        )
        page = self.window.automation_page
        page.select_routine(routine.routine_id)
        menu = QMenu()
        add_menu = page._add_trigger_submenu(menu)
        obs_menu = add_menu.actions()[1].menu()

        with (
            patch(
                "products.hub.ui.automation_page.ObsTriggerDialog.exec",
                return_value=QDialog.DialogCode.Accepted,
            ),
            patch(
                "products.hub.ui.automation_page.ObsTriggerDialog.values",
                return_value={
                    "event_type": "CurrentProgramSceneChanged",
                    "filters": {"sceneName": "Gameplay"},
                    "enabled": True,
                },
            ),
        ):
            obs_menu.actions()[2].trigger()

        triggers = page.obs_trigger_store.for_routine(routine.routine_id)
        self.assertEqual(len(triggers), 1)
        self.assertEqual(triggers[0].event_type, "CurrentProgramSceneChanged")
        self.assertEqual(triggers[0].filters, {"sceneName": "Gameplay"})
        self.assertTrue(triggers[0].enabled)

    def test_music_menu_adds_selected_trigger_directly(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Direct Music trigger"
        )
        page = self.window.automation_page
        page.select_routine(routine.routine_id)
        menu = QMenu()
        add_menu = page._add_trigger_submenu(menu)
        music_menu = add_menu.actions()[2].menu()

        music_menu.actions()[0].trigger()

        triggers = page.music_trigger_store.for_routine(routine.routine_id)
        self.assertEqual(len(triggers), 1)
        self.assertEqual(triggers[0].event_type, "track.changed")
        self.assertTrue(triggers[0].enabled)

    def test_variable_help_does_not_fabricate_trigger_context(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add(
            "OBS variables"
        )
        self.window.automation_page.obs_trigger_store.add(
            routine.routine_id,
            "CurrentProgramSceneChanged",
        )
        values = self.window.automation_page._current_variable_values()
        definitions = {
            item.name for item in self.window.variable_registry.definitions()
        }

        self.assertNotIn("obs.scene", values)
        self.assertNotIn("user.name", values)
        self.assertNotIn("command.data", values)
        self.assertNotIn("keyword.message", values)
        self.assertIn("obs.scene", definitions)
        self.assertIn("user.name", definitions)
        self.assertIn("command.data", definitions)
        self.assertIn("keyword.message", definitions)

    def test_variable_help_does_not_fabricate_generated_output_values(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Random greeting"
        )
        self.twitch_command_trigger_store.routine_store.add_task(
            routine.routine_id,
            task_type="core.file_random_line",
            name="Choose greeting",
            config={"path": "greetings.txt", "variable": "random_line"},
        )
        routine = self.twitch_command_trigger_store.routine_store.get(
            routine.routine_id
        )

        values = self.window.automation_page._current_variable_values()
        outputs = self.window.automation_page._output_definitions_before(routine)

        self.assertNotIn("automation.random_line", values)
        self.assertEqual(
            tuple(definition.name for definition in outputs),
            ("automation.random_line",),
        )

    def test_generated_output_discovery_respects_task_order(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Ordered outputs")
        first = store.add_task(
            routine.routine_id,
            task_type="core.file_random_line",
            name="First output",
            config={"path": "first.txt", "variable": "first_value"},
        )
        consumer = store.add_task(
            routine.routine_id,
            task_type="twitch.send_chat_message",
            name="Consumer",
            config={"message": "{automation.first_value}", "as_bot": True},
        )
        store.add_task(
            routine.routine_id,
            task_type="core.file_random_line",
            name="Later output",
            config={"path": "later.txt", "variable": "later_value"},
        )
        routine = store.get(routine.routine_id)
        page = self.window.automation_page

        before_first = page._output_definitions_before(routine, first.task_id)
        before_consumer = page._output_definitions_before(routine, consumer.task_id)
        all_outputs = page._output_definitions_before(routine)

        self.assertEqual(before_first, ())
        self.assertEqual(
            tuple(item.name for item in before_consumer),
            ("automation.first_value",),
        )
        self.assertEqual(
            tuple(item.name for item in all_outputs),
            ("automation.first_value", "automation.later_value"),
        )
        values = page._current_variable_values()
        self.assertNotIn("automation.first_value", values)
        self.assertNotIn("automation.later_value", values)

    def test_twitch_command_manager_lists_existing_and_respects_routine_limit(self) -> None:
        existing = self.twitch_command_trigger_store.add("hello", "Hello!")
        empty_routine = self.twitch_command_trigger_store.routine_store.add(
            "Empty routine"
        )
        manager = TwitchCommandManagerDialog(
            self.twitch_command_trigger_store,
            empty_routine.routine_id,
        )
        self.assertEqual(manager.command_list.count(), 7)
        hello_row = next(
            row
            for row in range(manager.command_list.count())
            if "!hello" in manager.command_list.item(row).text()
        )
        self.assertTrue(manager.create_button.isEnabled())
        self.assertFalse(manager.edit_button.isEnabled())
        self.assertFalse(manager.select_button.isEnabled())
        manager.command_list.setCurrentRow(hello_row)
        self.assertTrue(manager.edit_button.isEnabled())
        self.assertTrue(manager.select_button.isEnabled())
        manager.select_button.click()
        self.assertEqual(manager.selected_trigger_id, existing.trigger_id)
        self.assertEqual(manager.selected_routine_id, existing.routine_id)
        manager.close()

        attached_manager = TwitchCommandManagerDialog(
            self.twitch_command_trigger_store,
            existing.routine_id,
        )
        self.assertFalse(attached_manager.create_button.isEnabled())
        attached_manager.close()

    def test_twitch_command_dialog_allows_trigger_only_command(self) -> None:
        dialog = TwitchCommandDialog(self.window)
        self.assertEqual(dialog.name_edit.placeholderText(), "example")
        self.assertEqual(dialog.aliases_edit.placeholderText(), "ex, example2")
        self.assertEqual(dialog.name_edit.text(), "")
        self.assertEqual(dialog.aliases_edit.text(), "")
        dialog.name_edit.setText("lights")

        values = dialog.values()

        self.assertEqual(values["response"], "")
        command = self.twitch_command_trigger_store.add(**values)
        self.assertEqual(
            self.twitch_command_trigger_store.response_for(command),
            "",
        )
        self.assertEqual(
            self.twitch_command_trigger_store.routine_store.get(
                command.routine_id
            ).tasks,
            [],
        )
        dialog.close()

    def test_task_drag_reorder_persists_to_routine(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Reorder me")
        first = store.add_task(
            routine.routine_id,
            task_type="core.wait",
            name="First",
            config={"duration": "1", "unit": "seconds"},
        )
        second = store.add_task(
            routine.routine_id,
            task_type="core.wait",
            name="Second",
            config={"duration": "2", "unit": "seconds"},
        )
        page = self.window.automation_page
        page.select_routine(routine.routine_id)
        page.task_list.task_moved.emit(
            routine.routine_id,
            first.task_id,
            "",
            "root",
            "",
            "root",
            2,
        )

        self.assertEqual(
            [task.task_id for task in store.get(routine.routine_id).tasks],
            [second.task_id, first.task_id],
        )
        self.assertEqual(page._selected_task().task_id, first.task_id)
        self.assertEqual(store.get(routine.routine_id).tasks[1].config["duration"], "1")
        self.assertEqual(
            {task.task_id for task in store.get(routine.routine_id).tasks},
            {first.task_id, second.task_id},
        )
        self.assertTrue(page.task_list.isEnabled())

    def test_task_drop_uses_full_card_halves_and_cleans_indicator(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Drop geometry")
        for name in ("First", "Second", "Third"):
            store.add_task(
                routine.routine_id,
                task_type="core.wait",
                name=name,
                config={"duration": "1", "unit": "seconds"},
            )
        page = self.window.automation_page
        page.select_routine(routine.routine_id)
        target = page.task_list.item(1)
        target_rect = QRect(0, 100, 400, 40)

        with patch.object(
            page.task_list,
            "visualItemRect",
            return_value=target_rect,
        ):
            upper_index, upper_before = page.task_list._drop_destination(target, 105)
            lower_index, lower_before = page.task_list._drop_destination(target, 135)

        self.assertEqual((upper_index, upper_before), (1, True))
        self.assertEqual((lower_index, lower_before), (2, False))
        page.task_list._show_drop_indicator(target_rect.top())
        self.assertFalse(page.task_list._drop_line.isHidden())
        page.task_list._clear_drop_indicator()
        self.assertTrue(page.task_list._drop_line.isHidden())

    def test_task_drop_handles_first_adjacent_and_multi_position_moves(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Position moves")
        tasks = [
            store.add_task(
                routine.routine_id,
                task_type="core.wait",
                name=name,
                config={"duration": str(index), "unit": "seconds"},
            )
            for index, name in enumerate(("A", "B", "C", "D"), start=1)
        ]
        page = self.window.automation_page
        page.select_routine(routine.routine_id)
        target_rect = QRect(0, 100, 400, 40)

        def drop(source_row: int, target_row: int, *, before: bool) -> None:
            page.task_list.setCurrentRow(source_row)
            source = page.task_list.item(source_row)
            target = page.task_list.item(target_row)
            event = Mock()
            mime = QMimeData()
            mime.setData(
                page.task_list.MIME_TYPE,
                QByteArray(
                    json.dumps(
                        {
                            "routine_id": routine.routine_id,
                            "task_id": source.data(Qt.ItemDataRole.UserRole),
                            "parent_task_id": "",
                            "branch": "root",
                            "index": source_row,
                        }
                    ).encode("utf-8")
                ),
            )
            event.mimeData.return_value = mime
            position = Mock()
            position.toPoint.return_value = QPoint(
                10,
                target_rect.top() + 5 if before else target_rect.bottom() - 5,
            )
            event.position.return_value = position
            with (
                patch.object(page.task_list, "itemAt", return_value=target),
                patch.object(
                    page.task_list,
                    "visualItemRect",
                    return_value=target_rect,
                ),
            ):
                page.task_list.dropEvent(event)
            self.application.processEvents()
            event.acceptProposedAction.assert_called_once_with()

        drop(3, 0, before=True)
        self.assertEqual(
            [task.task_id for task in store.get(routine.routine_id).tasks],
            [tasks[3].task_id, tasks[0].task_id, tasks[1].task_id, tasks[2].task_id],
        )
        drop(0, 1, before=False)
        self.assertEqual(
            [task.task_id for task in store.get(routine.routine_id).tasks],
            [tasks[0].task_id, tasks[3].task_id, tasks[1].task_id, tasks[2].task_id],
        )
        drop(1, 3, before=False)
        saved = store.get(routine.routine_id).tasks
        self.assertEqual([task.task_id for task in saved], [task.task_id for task in tasks])
        self.assertEqual([task.config["duration"] for task in saved], ["1", "2", "3", "4"])
        self.assertEqual(page._selected_task().task_id, tasks[3].task_id)

    def test_task_drag_preview_uses_visible_card_without_row_number(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Preview")
        store.add_task(
            routine.routine_id,
            task_type="core.wait",
            name="Wait visibly",
            config={"duration": "1", "unit": "seconds"},
        )
        page = self.window.automation_page
        page.select_routine(routine.routine_id)
        page.task_list.setCurrentRow(0)
        backing_text = page.task_list.item(0).text()
        page.task_list._show_drop_indicator(10)

        with patch("products.hub.ui.automation_page.QDrag") as drag_class:
            page.task_list.startDrag(Qt.DropAction.MoveAction)

        self.assertFalse(backing_text.startswith("1 "))
        self.assertTrue(page.task_list._drop_line.isHidden())
        drag_class.return_value.setPixmap.assert_called_once()
        drag_class.return_value.setMimeData.assert_called_once()

    def test_task_cards_show_category_name_summary_and_selection(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Card presentation")
        store.add_task(
            routine.routine_id,
            task_type="core.wait",
            name="Pause the alert",
            config={"duration": "1.5", "unit": "seconds"},
        )
        page = self.window.automation_page
        page.select_routine(routine.routine_id)

        item = page.task_list.item(0)
        card = page.task_list.itemWidget(item)

        self.assertIsInstance(card, TaskCardWidget)
        self.assertEqual(card.name_label.full_text, "Core — Wait")
        self.assertEqual(card.summary_label.full_text, "1.5 sec")
        self.assertEqual(card.accent_bar.styleSheet().find(task_category_accent("Core")) >= 0, True)
        task_tab_layout = page.editor_tabs.widget(1).layout()
        toolbar = task_tab_layout.itemAt(0).layout()
        self.assertFalse(
            any(
                isinstance(toolbar.itemAt(index).widget(), QLabel)
                for index in range(toolbar.count())
            )
        )
        self.assertTrue(page.task_hint_label.isHidden())
        page.task_list.setCurrentRow(0)
        self.assertTrue(card.property("selected"))

    def test_if_card_previews_then_else_and_nested_if_structure(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Outer")
        store.add_task(
            routine.routine_id,
            task_type="core.if",
            name="Outer If",
            config={
                "left": "{event.viewers}",
                "operator": "greater_than",
                "right": "20",
            },
            then_tasks=[
                TaskDefinition(
                    "inner-if",
                    "core.if",
                    "Inner If",
                    {
                        "left": "{counter.deaths.total}",
                        "operator": "greater_or_equal",
                        "right": "10",
                    },
                    then_tasks=[
                        TaskDefinition(
                            "end-here",
                            "core.end_routine",
                            "End here",
                        )
                    ],
                )
            ],
            else_tasks=[
                TaskDefinition(
                    "fallback",
                    "twitch.send_chat_message",
                    "Fallback message",
                    {"message": "Not yet", "as_bot": True},
                )
            ],
        )
        page = self.window.automation_page
        page.select_routine(routine.routine_id)

        card = page.task_list.itemWidget(page.task_list.item(0))

        self.assertIsInstance(card, IfTaskCardWidget)
        self.assertEqual(card.summary_label.full_text, "{event.viewers} > 20")
        self.assertEqual(len(card.branches), 2)
        self.assertEqual(
            [branch.findChild(QLabel, "automationIfBranchLabel").text()
             for branch in card.branches],
            ["IF", "ELSE"],
        )
        inner_list, inner_item = page._task_items_by_id["inner-if"]
        inner_card = inner_list.itemWidget(inner_item)
        self.assertIsInstance(inner_card, IfTaskCardWidget)
        fallback_list, fallback_item = page._task_items_by_id["fallback"]
        self.assertIsInstance(fallback_list.itemWidget(fallback_item), TaskCardWidget)
        end_list, end_item = page._task_items_by_id["end-here"]
        self.assertEqual(
            end_list.itemWidget(end_item).name_label.text(),
            "Core — End Routine",
        )

    def test_task_copy_and_paste_preserves_config_with_new_id(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        source = store.add("Source")
        original = store.add_task(
            source.routine_id,
            task_type="core.wait",
            name="Wait briefly",
            config={"duration": "2.5", "unit": "seconds"},
        )
        destination = store.add("Destination")
        page = self.window.automation_page
        page.select_routine(source.routine_id)
        page.task_list.setCurrentRow(0)
        page._copy_task()
        page.select_routine(destination.routine_id)

        page._paste_task()

        pasted = store.get(destination.routine_id).tasks[0]
        self.assertEqual(pasted.task_type, original.task_type)
        self.assertEqual(pasted.name, original.name)
        self.assertEqual(pasted.config, original.config)
        self.assertNotEqual(pasted.task_id, original.task_id)

    def test_if_copy_and_paste_preserves_branches_with_fresh_ids(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        source = store.add("Conditional source")
        original = store.add_task(
            source.routine_id,
            task_type="core.if",
            name="If coffee",
            config={"left": "coffee", "operator": "equals", "right": "coffee"},
            then_tasks=[TaskDefinition("then-child", "core.wait", "Then wait")],
            else_tasks=[TaskDefinition("else-child", "core.wait", "Else wait")],
        )
        destination = store.add("Conditional destination")
        page = self.window.automation_page
        page.select_routine(source.routine_id)
        page.task_list.setCurrentRow(0)
        page._copy_task()
        page.select_routine(destination.routine_id)

        page._paste_task()

        pasted = store.get(destination.routine_id).tasks[0]
        self.assertEqual(pasted.task_type, "core.if")
        self.assertEqual(pasted.then_tasks[0].name, "Then wait")
        self.assertEqual(pasted.else_tasks[0].name, "Else wait")
        self.assertNotEqual(pasted.task_id, original.task_id)
        self.assertNotEqual(pasted.then_tasks[0].task_id, "then-child")
        self.assertNotEqual(pasted.else_tasks[0].task_id, "else-child")

    def test_task_card_preserves_edit_duplicate_toggle_move_and_delete(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Card interactions")
        original = store.add_task(
            routine.routine_id,
            task_type="core.wait",
            name="Original",
            config={"duration": "1", "unit": "seconds"},
        )
        page = self.window.automation_page
        page.select_routine(routine.routine_id)
        page.task_list.setCurrentRow(0)

        with patch.object(
            TaskEditorDialog,
            "exec",
            return_value=QDialog.DialogCode.Accepted,
        ), patch.object(
            TaskEditorDialog,
            "values",
            return_value={
                "name": "Edited",
                "config": {"duration": "2", "unit": "seconds"},
                "enabled": True,
            },
        ):
            page._edit_task()
        self.assertEqual(store.get(routine.routine_id).tasks[0].name, "Edited")

        page._duplicate_task()
        self.assertEqual(len(store.get(routine.routine_id).tasks), 2)
        duplicate = page._selected_task()
        self.assertIsNotNone(duplicate)
        self.assertNotEqual(duplicate.task_id, original.task_id)

        page._toggle_task()
        self.assertFalse(store.get(routine.routine_id).tasks[1].enabled)
        page.task_list.setCurrentRow(1)
        page._move_task(-1)
        self.assertEqual(store.get(routine.routine_id).tasks[0].task_id, duplicate.task_id)

        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            page._delete_task()
        self.assertEqual(len(store.get(routine.routine_id).tasks), 1)

    def test_routine_drag_handler_persists_group_and_order(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        group = store.add_group("Moved here")
        first = store.add("First", group_id=group.group_id)
        second = store.add("Second")
        page = self.window.automation_page

        page._routine_dropped(second.routine_id, group.group_id, 0)

        self.assertEqual(
            [routine.routine_id for routine in store.grouped(group.group_id)],
            [second.routine_id, first.routine_id],
        )
        self.assertEqual(page._selected_routine_id, second.routine_id)

    def test_routine_drop_uses_card_halves_and_preserves_stable_ids(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        group = store.add_group("Ordered")
        first = store.add("First", group_id=group.group_id)
        second = store.add("Second", group_id=group.group_id)
        third = store.add("Third", group_id=group.group_id)
        page = self.window.automation_page
        page.refresh()
        group_item = self._routine_group_item(group.group_id)
        source_item = group_item.child(0)
        target_item = group_item.child(2)
        target_rect = QRect(20, 100, 400, 40)

        with patch.object(
            page.routine_tree,
            "visualItemRect",
            return_value=target_rect,
        ):
            upper = page.routine_tree._routine_drop_destination(target_item, 105)
            lower = page.routine_tree._routine_drop_destination(target_item, 135)
        self.assertEqual(upper, (group_item, 2, True))
        self.assertEqual(lower, (group_item, 3, False))

        page.routine_tree.setCurrentItem(source_item)
        event = Mock()
        position = Mock()
        position.toPoint.return_value = QPoint(30, 135)
        event.position.return_value = position
        with (
            patch.object(page.routine_tree, "itemAt", return_value=target_item),
            patch.object(
                page.routine_tree,
                "visualItemRect",
                return_value=target_rect,
            ),
        ):
            page.routine_tree.dropEvent(event)
        self.application.processEvents()

        self.assertEqual(
            [routine.routine_id for routine in store.grouped(group.group_id)],
            [second.routine_id, third.routine_id, first.routine_id],
        )
        self.assertEqual(
            {routine.routine_id for routine in store.grouped(group.group_id)},
            {first.routine_id, second.routine_id, third.routine_id},
        )
        self.assertEqual(page._selected_routine_id, first.routine_id)
        event.acceptProposedAction.assert_called_once_with()

    def test_routine_drag_preview_uses_visible_card(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Clean preview")
        page = self.window.automation_page
        page.refresh()
        routine_item = page.routine_tree.topLevelItem(0).child(0)
        page.routine_tree.setCurrentItem(routine_item)
        page.routine_tree._drop_line.show()

        with patch("products.hub.ui.automation_page.QDrag") as drag_class:
            page.routine_tree.startDrag(Qt.DropAction.MoveAction)

        self.assertTrue(page.routine_tree._drop_line.isHidden())
        drag_class.return_value.setPixmap.assert_called_once()
        drag_class.return_value.setMimeData.assert_called_once()
        self.assertEqual(
            routine_item.data(0, Qt.ItemDataRole.UserRole),
            routine.routine_id,
        )

    def test_group_drag_persists_order_without_changing_ids_or_membership(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        original_group_ids = [group.group_id for group in store.groups]
        first = store.add_group("First")
        second = store.add_group("Second")
        third = store.add_group("Third")
        routine = store.add("Stay in First", group_id=first.group_id)
        page = self.window.automation_page
        page.refresh()
        source_item = self._routine_group_item(third.group_id)
        target_item = self._routine_group_item(first.group_id)
        page.routine_tree.setCurrentItem(source_item)
        event = Mock()
        position = Mock()
        position.toPoint.return_value = QPoint(0, 0)
        event.position.return_value = position

        with (
            patch.object(page.routine_tree, "itemAt", return_value=target_item),
            patch.object(
                page.routine_tree,
                "dropIndicatorPosition",
                return_value=QAbstractItemView.DropIndicatorPosition.AboveItem,
            ),
        ):
            page.routine_tree.dropEvent(event)
        self.application.processEvents()

        self.assertEqual(
            [group.group_id for group in store.groups],
            [*original_group_ids, third.group_id, first.group_id, second.group_id],
        )
        self.assertEqual(store.get(routine.routine_id).group_id, first.group_id)
        self.assertEqual(
            page.routine_tree.currentItem().data(0, Qt.ItemDataRole.UserRole),
            third.group_id,
        )
        event.acceptProposedAction.assert_called_once_with()

        reloaded = RoutineStore(store.path)
        reloaded.load()
        self.assertEqual(
            [group.group_id for group in reloaded.groups],
            [*original_group_ids, third.group_id, first.group_id, second.group_id],
        )
        self.assertEqual(reloaded.get(routine.routine_id).group_id, first.group_id)

    def test_only_custom_groups_are_draggable(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        group = store.add_group("Custom")
        page = self.window.automation_page
        page.refresh()

        ungrouped = self._routine_group_item("")
        custom = self._routine_group_item(group.group_id)
        self.assertFalse(ungrouped.flags() & Qt.ItemFlag.ItemIsDragEnabled)
        self.assertTrue(custom.flags() & Qt.ItemFlag.ItemIsDragEnabled)

    def test_routine_filter_does_not_change_saved_group_order(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        first = store.add_group("Manual First")
        second = store.add_group("Manual Second")
        store.add("Needle routine", group_id=second.group_id)
        store.reorder_group(second.group_id, store.groups.index(first))
        saved_order = [group.group_id for group in store.groups]
        page = self.window.automation_page
        page.refresh()

        page.search_edit.setText("Needle")
        self.assertFalse(page.routine_tree.property("routine_reorder_enabled"))
        self.assertFalse(page.routine_tree.dragEnabled())
        self.assertEqual([group.group_id for group in store.groups], saved_order)

        page.search_edit.clear()
        self.assertTrue(page.routine_tree.property("routine_reorder_enabled"))
        self.assertEqual([group.group_id for group in store.groups], saved_order)
        displayed = [
            str(
                page.routine_tree.topLevelItem(index).data(
                    0, Qt.ItemDataRole.UserRole
                )
                or ""
            )
            for index in range(1, page.routine_tree.topLevelItemCount())
        ]
        self.assertEqual(displayed, saved_order)

    def test_routine_drag_does_not_expand_collapsed_destination_group(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        source_group = store.add_group("Source")
        destination_group = store.add_group("Destination")
        store.add("Move me", group_id=source_group.group_id)
        page = self.window.automation_page
        page.refresh()
        source_item = self._routine_group_item(source_group.group_id).child(0)
        destination_item = self._routine_group_item(destination_group.group_id)
        destination_item.setExpanded(False)
        page.routine_tree.setCurrentItem(source_item)
        event = Mock()
        position = Mock()
        position.toPoint.return_value = QPoint(0, 0)
        event.position.return_value = position

        with patch.object(
            page.routine_tree,
            "itemAt",
            return_value=destination_item,
        ):
            page.routine_tree.dropEvent(event)

        self.assertFalse(destination_item.isExpanded())
        event.acceptProposedAction.assert_called_once_with()

    def test_routine_drop_waits_until_drag_event_has_finished(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        group = store.add_group("Moved here")
        first = store.add("First", group_id=group.group_id)
        second = store.add("Second")
        page = self.window.automation_page

        page.routine_tree._schedule_routine_drop(
            second.routine_id,
            group.group_id,
            0,
        )

        self.assertEqual(
            [routine.routine_id for routine in store.grouped(group.group_id)],
            [first.routine_id],
        )

        self.application.processEvents()

        self.assertEqual(
            [routine.routine_id for routine in store.grouped(group.group_id)],
            [second.routine_id, first.routine_id],
        )
        self.assertEqual(page._selected_routine_id, second.routine_id)
        self.assertTrue(page.routine_tree.isEnabled())

    def test_ungrouped_routines_stay_above_custom_groups(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        group = store.add_group("Custom Group")
        store.add("Grouped", group_id=group.group_id)
        store.add("Loose Routine")

        page = self.window.automation_page
        page.refresh()

        self.assertTrue(page.routine_tree.topLevelItem(0).text(0).startswith("Ungrouped"))
        self.assertTrue(
            any(
                page.routine_tree.topLevelItem(index).text(0).startswith("Custom Group")
                for index in range(1, page.routine_tree.topLevelItemCount())
            )
        )

    def test_alphabetical_routine_view_keeps_ungrouped_first(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        zebra_group = store.add_group("Zebra")
        store.add_group("Alpha")
        ungrouped_zulu = store.add("Zulu")
        ungrouped_alpha = store.add("Alpha")
        store.add("Zulu grouped", group_id=zebra_group.group_id)
        store.add("Alpha grouped", group_id=zebra_group.group_id)
        page = self.window.automation_page

        page.sort_routines_button.setChecked(True)

        self.assertTrue(page.routine_tree.topLevelItem(0).text(0).startswith("Ungrouped"))
        self.assertTrue(page.routine_tree.topLevelItem(1).text(0).startswith("Alpha"))
        zebra_index = next(
            index
            for index in range(2, page.routine_tree.topLevelItemCount())
            if page.routine_tree.topLevelItem(index).text(0).startswith("Zebra")
        )
        ungrouped_item = page.routine_tree.topLevelItem(0)
        self.assertEqual(
            [
                ungrouped_item.child(index).data(0, Qt.ItemDataRole.UserRole)
                for index in range(ungrouped_item.childCount())
            ],
            [ungrouped_alpha.routine_id, ungrouped_zulu.routine_id],
        )
        zebra_item = page.routine_tree.topLevelItem(zebra_index)
        self.assertEqual(
            [
                store.get(
                    zebra_item.child(index).data(0, Qt.ItemDataRole.UserRole)
                ).name
                for index in range(zebra_item.childCount())
            ],
            ["Alpha grouped", "Zulu grouped"],
        )
        self.assertFalse(page.routine_tree.property("routine_reorder_enabled"))

        page.sort_routines_button.setChecked(False)

        self.assertTrue(
            any(
                page.routine_tree.topLevelItem(index).text(0).startswith("Zebra")
                for index in range(1, page.routine_tree.topLevelItemCount())
            )
        )
        self.assertEqual(
            [routine.routine_id for routine in store.grouped("")],
            [ungrouped_zulu.routine_id, ungrouped_alpha.routine_id],
        )
        self.assertTrue(page.routine_tree.property("routine_reorder_enabled"))

    def test_routine_cards_show_compact_name_queue_and_visual_states(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        queue = self.window.automation_page.queue_store.add(
            "Gaming Queue With A Long Descriptive Name"
        )
        routine = store.add(
            "Needs tasks with a very long name for elision",
            enabled=False,
            queue_id=queue.queue_id,
        )
        page = self.window.automation_page
        page.select_routine(routine.routine_id)
        item = page.routine_tree.topLevelItem(0).child(0)
        card = page.routine_tree.itemWidget(item, 0)

        self.assertIsInstance(card, RoutineCardWidget)
        self.assertEqual(card.name_label.full_text, routine.name)
        self.assertEqual(card.queue_label.full_text, queue.name)
        self.assertEqual(card.queue_label.toolTip(), queue.name)
        self.assertEqual(card.queue_label.maximumWidth(), 130)
        self.assertIsNone(card.findChild(QWidget, "automationRoutineTrigger"))
        self.assertEqual(card.minimumHeight(), 32)
        self.assertTrue(card.property("selected"))
        self.assertFalse(card.warning_label.isHidden())
        self.assertIn("disabled", card.accessibleName())
        self.assertIn("needs attention", card.accessibleName())
        self.assertIn("no tasks", card.toolTip().lower())
        self.assertEqual(card.name_label.toolTip(), routine.name)

    def test_routine_card_accents_use_existing_trigger_stores_without_summaries(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        command = self.twitch_command_trigger_store.add("death", "Deaths")
        raid_routine = store.add("Incoming raid")
        self.twitch_event_trigger_store.add(raid_routine.routine_id, "channel.raid")
        timer_routine = store.add("Discord promo")
        self.window.core_trigger_store.add(
            timer_routine.routine_id,
            "timer",
            timer_mode="random",
            timer_minimum="5",
            timer_minimum_unit="minutes",
            timer_maximum="10",
            timer_maximum_unit="minutes",
        )
        obs_routine = store.add("BRB scene")
        self.window.automation_page.obs_trigger_store.add(
            obs_routine.routine_id,
            "CurrentProgramSceneChanged",
            filters={"sceneName": "BRB"},
        )
        soundboard_routine = store.add("Air horn")
        soundboard_page = self.window.soundboard_store.snapshot()[0]
        self.window.soundboard_store.add_button(
            soundboard_page.page_id,
            "Air Horn",
            soundboard_routine.routine_id,
        )
        page = self.window.automation_page

        families = {
            routine_id: page._routine_card_content(
                store.get(routine_id),
                [],
            ).trigger_family
            for routine_id in (
                command.routine_id,
                raid_routine.routine_id,
                timer_routine.routine_id,
                obs_routine.routine_id,
                soundboard_routine.routine_id,
            )
        }

        self.assertEqual(families[command.routine_id], "Twitch")
        self.assertEqual(families[raid_routine.routine_id], "Twitch")
        self.assertEqual(families[timer_routine.routine_id], "Timer")
        self.assertEqual(families[obs_routine.routine_id], "OBS")
        self.assertEqual(families[soundboard_routine.routine_id], "Soundboard")
        self.assertEqual(store.get(command.routine_id).managed_by, "twitch.command")

    def test_run_history_exposes_task_details_and_duration(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("History details")
        task = store.add_task(
            routine.routine_id,
            task_type="core.wait",
            name="Short wait",
            config={"duration": "0", "unit": "seconds"},
        )
        page = self.window.automation_page
        page.record_execution(
            AutomationExecutionResult(
                event_id="event",
                trigger_id="manual",
                routine_results=(
                    RoutineExecutionResult(
                        routine_id=routine.routine_id,
                        succeeded=True,
                        task_results=(
                            TaskExecutionResult(
                                task.task_id,
                                task.task_type,
                                True,
                                "Waited.",
                                12,
                            ),
                        ),
                        queue_id=DEFAULT_AUTOMATION_QUEUE_ID,
                        started_at="2026-08-31T18:00:00+00:00",
                        finished_at="2026-08-31T18:00:00.012000+00:00",
                        duration_ms=12,
                        trigger_service="streamhouse",
                        trigger_type="manual",
                        context_values=(
                            ("command.data", "historical value"),
                            ("user.id", "viewer-1"),
                            ("event.oauth_token", "must not appear"),
                        ),
                    ),
                ),
            ),
            "Manual test",
        )

        self.assertIn("Short wait", page.history_details.toPlainText())
        self.assertIn("12 ms", page.history_details.toPlainText())
        self.assertIn("Waited.", page.history_details.toPlainText())
        entry = page.history[0]
        dialog = RunHistoryDetailsDialog(entry, page)
        self.assertEqual(dialog.summary_labels["Routine"].text(), "History details")
        self.assertEqual(dialog.summary_labels["Final status"].text(), "Completed")
        self.assertEqual(dialog.task_tree.topLevelItem(0).text(0), "Short wait")
        self.assertEqual(dialog.task_tree.topLevelItem(0).text(1), "Completed")
        self.assertEqual(dialog.context_table.item(0, 0).text(), "user.id")
        self.assertEqual(
            dialog.context_table.item(0, 1).text(),
            "viewer-1",
        )
        self.assertEqual(dialog.context_table.rowCount(), 1)
        with patch(
            "products.hub.ui.automation_page.RunHistoryDetailsDialog.exec",
            return_value=QDialog.DialogCode.Rejected,
        ) as open_details:
            page.history_table.selectRow(0)
            page._open_history_details(page.history_table)
            open_details.assert_called_once_with()
        dialog.deleteLater()

    def test_run_history_details_handles_nested_failure_and_missing_optional_data(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        child = store.add("Nested child")
        child_task = store.add_task(
            child.routine_id,
            task_type="core.wait",
            name="Child wait",
        )
        parent = store.add("Parent history")
        parent_task = store.add_task(
            parent.routine_id,
            task_type="core.run_routine",
            name="Run child",
        )
        nested = RoutineExecutionResult(
            routine_id=child.routine_id,
            succeeded=False,
            task_results=(
                TaskExecutionResult(
                    child_task.task_id,
                    child_task.task_type,
                    False,
                    "Child failed. Authorization: Bearer private-token",
                ),
            ),
            detail="Nested routine failed.",
        )
        page = self.window.automation_page
        page.record_execution(
            AutomationExecutionResult(
                "nested-event",
                "manual",
                (
                    RoutineExecutionResult(
                        parent.routine_id,
                        False,
                        (
                            TaskExecutionResult(
                                parent_task.task_id,
                                parent_task.task_type,
                                False,
                                "Parent stopped.",
                                nested_results=(nested,),
                            ),
                        ),
                        detail="Routine stopped after a failed task.",
                    ),
                ),
            )
        )

        dialog = RunHistoryDetailsDialog(page.history[0], page)
        parent_item = dialog.task_tree.topLevelItem(0)
        self.assertEqual(parent_item.text(1), "Failed")
        self.assertEqual(parent_item.child(0).text(0), "Nested child")
        self.assertEqual(parent_item.child(0).child(0).text(0), "Child wait")
        self.assertNotIn(
            "private-token",
            parent_item.child(0).child(0).text(3),
        )
        self.assertIn("[REDACTED]", parent_item.child(0).child(0).text(3))
        self.assertEqual(dialog.summary_labels["Started"].text(), "Not recorded")
        self.assertEqual(
            dialog.summary_labels["Failure reason"].text(),
            "Routine stopped after a failed task.",
        )
        self.assertEqual(dialog.context_table.rowCount(), 0)
        dialog.deleteLater()

    def test_run_history_details_shows_selected_if_branch_and_child_tasks(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Conditional history")
        condition = store.add_task(
            routine.routine_id,
            task_type="core.if",
            name="If coffee",
            config={"left": "coffee", "operator": "equals", "right": "coffee"},
            then_tasks=[TaskDefinition("child-wait", "core.wait", "Child wait")],
        )
        page = self.window.automation_page
        page.record_execution(
            AutomationExecutionResult(
                "if-event",
                "manual",
                (
                    RoutineExecutionResult(
                        routine.routine_id,
                        True,
                        (
                            TaskExecutionResult(
                                condition.task_id,
                                condition.task_type,
                                True,
                                "Then selected.",
                                child_results=(
                                    TaskExecutionResult(
                                        "child-wait",
                                        "core.wait",
                                        True,
                                        "Waited.",
                                    ),
                                ),
                                selected_branch="then",
                            ),
                        ),
                    ),
                ),
            )
        )

        dialog = RunHistoryDetailsDialog(page.history[0], page)
        condition_item = dialog.task_tree.topLevelItem(0)
        branch_item = condition_item.child(0)

        self.assertEqual(condition_item.text(0), "If coffee")
        self.assertEqual(branch_item.text(0), "Then branch")
        self.assertEqual(branch_item.text(1), "Selected")
        self.assertEqual(branch_item.child(0).text(0), "Child wait")
        dialog.deleteLater()

    def test_run_history_marks_end_routine_as_completed_early(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Early completion")
        task = store.add_task(
            routine.routine_id,
            task_type="core.end_routine",
            name="End Routine",
        )
        page = self.window.automation_page
        page.record_execution(
            AutomationExecutionResult(
                "end-event",
                "manual",
                (
                    RoutineExecutionResult(
                        routine.routine_id,
                        True,
                        (
                            TaskExecutionResult(
                                task.task_id,
                                task.task_type,
                                True,
                                "End Routine was reached; remaining tasks were skipped.",
                                flow_action=END_ROUTINE_ACTION,
                            ),
                        ),
                        detail="Routine completed early because End Routine was reached.",
                        flow_action=END_ROUTINE_ACTION,
                    ),
                ),
            )
        )

        entry = page.history[0]
        dialog = RunHistoryDetailsDialog(entry, page)

        self.assertEqual(entry["result"], "Completed Early")
        self.assertEqual(entry["failure_reason"], "")
        self.assertEqual(dialog.summary_labels["Final status"].text(), "Completed Early")
        self.assertEqual(dialog.task_tree.topLevelItem(0).text(0), "End Routine")
        self.assertIn("remaining tasks were skipped", dialog.task_tree.topLevelItem(0).text(3))
        dialog.deleteLater()

    def test_queue_stop_controls_and_cancelled_history_state(self) -> None:
        page = self.window.automation_page
        manager = self.window.automation_queue_manager
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Emergency recovery")
        task = store.add_task(
            routine.routine_id,
            task_type="core.wait",
            name="Long wait",
            config={"duration": "10", "unit": "seconds"},
        )
        trigger = TriggerEvent("manual", "test", "manual", {})
        manager.enqueue(
            DEFAULT_AUTOMATION_QUEUE_ID,
            routine.routine_id,
            routine.name,
            trigger,
        )
        current = manager.take_ready(DEFAULT_AUTOMATION_QUEUE_ID)
        self.assertIsNotNone(current)
        manager.enqueue(
            DEFAULT_AUTOMATION_QUEUE_ID,
            routine.routine_id,
            routine.name,
            trigger,
        )
        page._refresh_queues(DEFAULT_AUTOMATION_QUEUE_ID)

        self.assertTrue(page.stop_current_routine_button.isEnabled())
        self.assertTrue(page.stop_queue_button.isEnabled())
        page.stop_current_routine_button.click()
        self.assertTrue(manager.current_cancelled(DEFAULT_AUTOMATION_QUEUE_ID))
        self.assertEqual(manager.count(DEFAULT_AUTOMATION_QUEUE_ID), 1)
        self.assertFalse(page.stop_current_routine_button.isEnabled())

        page.stop_queue_button.click()
        self.assertEqual(manager.count(DEFAULT_AUTOMATION_QUEUE_ID), 0)
        self.assertFalse(page.stop_queue_button.isEnabled())
        manager.complete(DEFAULT_AUTOMATION_QUEUE_ID)

        page.record_execution(
            AutomationExecutionResult(
                event_id="cancelled-event",
                trigger_id="manual",
                routine_results=(
                    RoutineExecutionResult(
                        routine_id=routine.routine_id,
                        succeeded=False,
                        task_results=(
                            TaskExecutionResult(
                                task.task_id,
                                task.task_type,
                                False,
                                "Cancelled by user.",
                                15,
                                cancelled=True,
                            ),
                        ),
                        detail="Cancelled by user.",
                        cancelled=True,
                    ),
                ),
            ),
            "Manual test",
        )

        self.assertEqual(page.history[0]["result"], "Cancelled")
        self.assertIn("Long wait — Cancelled", page.history[0]["details"])
        dialog = RunHistoryDetailsDialog(page.history[0], page)
        self.assertEqual(dialog.summary_labels["Final status"].text(), "Cancelled")
        self.assertEqual(
            dialog.summary_labels["Failure reason"].text(),
            "Cancelled by user.",
        )
        self.assertEqual(dialog.task_tree.topLevelItem(0).text(1), "Cancelled")
        dialog.deleteLater()

    def test_automation_page_lists_command_event_and_core_triggers_together(self) -> None:
        command = self.twitch_command_trigger_store.add("hello", "Hello")
        event_trigger = self.twitch_event_trigger_store.add(
            command.routine_id,
            "channel.raid",
            filters={"from_broadcaster_user_login": "friend"},
        )
        core_trigger = self.window.core_trigger_store.add(
            command.routine_id, "application.started"
        )

        self.window.automation_page.select_routine(command.routine_id)

        page = self.window.automation_page
        self.assertEqual(page.trigger_list.count(), 3)
        self.assertEqual(page.editor_tabs.tabText(0), "Triggers (3)")
        cards = [
            page.trigger_list.itemWidget(page.trigger_list.item(index))
            for index in range(page.trigger_list.count())
        ]
        self.assertTrue(all(isinstance(card, TriggerCardWidget) for card in cards))
        self.assertIs(page.editor_tabs.widget(0).layout().itemAt(0).widget(), page.trigger_list)
        self.assertFalse(hasattr(page, "trigger_detail_label"))
        self.assertEqual(cards[0].title_label.full_text, "Twitch — Command")
        self.assertEqual(
            cards[0].summary_label.full_text,
            "!hello · Everyone · 10s global / 30s viewer",
        )
        self.assertEqual(cards[1].title_label.full_text, "Twitch — Incoming Raid")
        self.assertEqual(cards[1].summary_label.full_text, "From @friend")
        self.assertNotIn("from_broadcaster_user_login", cards[1].accessibleName())
        self.assertEqual(cards[2].title_label.full_text, "Core — Application Started")
        page._select_trigger("event", event_trigger.trigger_id)
        self.assertTrue(cards[1].property("selected"))
        page._select_trigger("core", core_trigger.trigger_id)
        self.assertTrue(cards[2].property("selected"))

    def test_trigger_cards_summarize_keyword_reward_obs_and_timers(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Card examples")
        self.twitch_event_trigger_store.add_keyword_phrase(
            routine.routine_id,
            "discord",
            match_type="contains",
        )
        self.twitch_event_trigger_store.add_channel_point_redemption(
            routine.routine_id,
            reward_id="reward-internal-id",
            reward_title="Hydrate",
        )
        self.twitch_event_trigger_store.add_channel_point_redemption(
            routine.routine_id,
        )
        self.twitch_event_trigger_store.add(
            routine.routine_id,
            "channel.raid",
        )
        self.window.automation_page.obs_trigger_store.add(
            routine.routine_id,
            "CurrentProgramSceneChanged",
            filters={"sceneName": "BRB"},
        )
        self.window.core_trigger_store.add_timer(
            routine.routine_id,
            timer_mode="fixed",
            timer_minimum="10",
            timer_minimum_unit="minutes",
        )
        self.window.core_trigger_store.add_timer(
            routine.routine_id,
            timer_mode="random",
            timer_minimum="5",
            timer_minimum_unit="minutes",
            timer_maximum="10",
            timer_maximum_unit="minutes",
            enabled=False,
        )
        self.window.music_trigger_store.add(routine.routine_id, "track.changed")

        page = self.window.automation_page
        page.select_routine(routine.routine_id)
        cards = [
            page.trigger_list.itemWidget(page.trigger_list.item(index))
            for index in range(page.trigger_list.count())
        ]
        contents = {(card.title_label.full_text, card.summary_label.full_text): card for card in cards}
        self.assertIn(
            (
                "Keyword / Phrase",
                "Contains “discord” · Ignore case · Whole word",
            ),
            contents,
        )
        self.assertIn(("Twitch — Channel Point Redemption", "Hydrate"), contents)
        self.assertIn(
            ("Twitch — Channel Point Redemption", "Any Custom Reward"),
            contents,
        )
        self.assertIn(("Twitch — Incoming Raid", "Any raid"), contents)
        self.assertIn(("OBS — Scene Changed", "Scene BRB"), contents)
        self.assertIn(
            ("Music — Track Changed", "When the local player reports this transition"),
            contents,
        )
        self.assertIn(("Timer", "Every 10 minutes"), contents)
        random_card = contents[("Timer", "Random: 5–10 minutes")]
        self.assertFalse(random_card.content.enabled)
        self.assertFalse(random_card.state_label.isHidden())
        self.assertNotIn("reward-internal-id", " ".join(card.accessibleName() for card in cards))

    def test_core_started_and_closing_triggers_execute_once(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        started = store.add("On startup")
        store.add_task(
            started.routine_id,
            task_type="twitch.send_chat_message",
            name="Started",
            config={"message": "Hub started", "as_bot": True},
        )
        closing = store.add("On closing")
        store.add_task(
            closing.routine_id,
            task_type="twitch.send_chat_message",
            name="Closing",
            config={"message": "Hub closing", "as_bot": True},
        )
        self.window.core_trigger_store.add(
            started.routine_id, "application.started"
        )
        self.window.core_trigger_store.add(
            closing.routine_id, "application.closing"
        )
        self._mock_automation_chat_send()

        self.window.fire_application_started_trigger()
        self.window.fire_application_started_trigger()
        self.window.close()
        self.window.close()

        self.assertEqual(
            self.window.twitch_service.send_message.call_args_list,
            [
                unittest.mock.call("Hub started", as_bot=True),
                unittest.mock.call("Hub closing", as_bot=True),
            ],
        )
        self.assertEqual(len(self.window.automation_page.history), 2)

    def test_shutdown_stops_daily_memory_expiry_timer(self) -> None:
        self.assertTrue(self.window.daily_memory_timer.isActive())

        self.window.close()

        self.assertFalse(self.window.daily_memory_timer.isActive())

    def test_shutdown_retains_worker_wrappers_when_pool_does_not_drain(self) -> None:
        worker = object()
        self.window._backup_workers.add(worker)

        with patch.object(
            self.window.backup_thread_pool,
            "waitForDone",
            return_value=False,
        ):
            self.window.close()

        self.assertTrue(self.window._shutting_down)
        self.assertTrue(self.window.chat_user_page._closing)
        self.assertIn(worker, self.window._backup_workers)

    def test_timer_trigger_uses_normal_execution_and_run_history(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add("Timer run")
        trigger = self.window.core_trigger_store.add_timer(
            routine.routine_id,
            timer_mode="fixed",
            timer_minimum="10",
            timer_minimum_unit="minutes",
        )

        self.window._handle_timer_automation_event(
            self.window.core_trigger_store.event_for(trigger.trigger_id),
            "Every 10 minutes",
        )

        self.assertEqual(len(self.window.automation_page.history), 1)
        self.assertEqual(
            self.window.automation_page.history[0]["trigger"],
            "Timer — Every 10 minutes",
        )

    def test_twitch_command_can_open_its_connected_automation_routine(self) -> None:
        command = self.twitch_command_trigger_store.add(
            "socials", "Links for {user.display_name}"
        )
        self.window._refresh_twitch_commands(command.trigger_id)

        tree = self.window.automation_page.routine_tree
        with patch.object(tree, "scrollToItem", wraps=tree.scrollToItem) as scroll:
            self.window.open_twitch_command_routine_button.click()

        self.assertIs(
            self.window.ui.mainStack.currentWidget(),
            self.window.automation_page,
        )
        self.assertEqual(
            self.window.automation_page._selected_routine_id,
            command.routine_id,
        )
        self.assertEqual(
            self.window.automation_page.routine_title_label.text(),
            "Command !socials",
        )
        self.assertEqual(
            str(scroll.call_args.args[0].data(0, Qt.ItemDataRole.UserRole)),
            command.routine_id,
        )

    def test_timer_open_routine_uses_shared_navigation_and_scrolls_target(
        self,
    ) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Timer target")
        trigger = self.window.core_trigger_store.add_timer(
            routine.routine_id,
            timer_mode="fixed",
            timer_minimum="10",
            timer_minimum_unit="minutes",
        )
        self.application.processEvents()
        card = self.window.timers_page.cards[trigger.trigger_id]
        tree = self.window.automation_page.routine_tree

        with patch.object(tree, "scrollToItem", wraps=tree.scrollToItem) as scroll:
            card.open_button.click()

        self.assertIs(
            self.window.ui.mainStack.currentWidget(),
            self.window.automation_page,
        )
        self.assertEqual(
            self.window.automation_page._selected_routine_id,
            routine.routine_id,
        )
        self.assertEqual(
            str(scroll.call_args.args[0].data(0, Qt.ItemDataRole.UserRole)),
            routine.routine_id,
        )

    def test_open_routine_expands_only_target_group_by_stable_id(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        target_group = store.add_group("Target Group")
        other_group = store.add_group("Other Group")
        target = store.add("Duplicate", group_id=target_group.group_id)
        other = store.add("Duplicate", group_id=other_group.group_id)
        page = self.window.automation_page
        page.refresh()
        self._routine_group_item(target_group.group_id).setExpanded(False)
        self._routine_group_item(other_group.group_id).setExpanded(False)

        self.assertTrue(self.window.open_routine(target.routine_id))

        self.assertEqual(page._selected_routine_id, target.routine_id)
        self.assertNotEqual(page._selected_routine_id, other.routine_id)
        self.assertTrue(
            self._routine_group_item(target_group.group_id).isExpanded()
        )
        self.assertFalse(
            self._routine_group_item(other_group.group_id).isExpanded()
        )

        store.update(
            target.routine_id,
            name="Renamed Duplicate",
            group_id=other_group.group_id,
        )
        page.refresh()
        self._routine_group_item(other_group.group_id).setExpanded(False)
        self.assertTrue(self.window.open_routine(target.routine_id))
        self.assertEqual(page._selected_routine_id, target.routine_id)
        self.assertTrue(self._routine_group_item(other_group.group_id).isExpanded())

    def test_open_routine_missing_stable_id_does_not_change_selection(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        selected = store.add("Keep selected")
        deleted = store.add("Delete me")
        self.window.open_routine(selected.routine_id)
        store.delete(deleted.routine_id)
        self.window.show_dashboard()

        self.assertFalse(self.window.open_routine(deleted.routine_id))

        self.assertIs(
            self.window.ui.mainStack.currentWidget(),
            self.window.ui.dashboardPage,
        )
        self.assertEqual(
            self.window.automation_page._selected_routine_id,
            selected.routine_id,
        )
        self.assertIn(
            "no longer available",
            self.window.statusBar().currentMessage(),
        )

    def test_memories_page_searches_and_shows_viewer_profile(self) -> None:
        self.chatter_history_store.records = {
            "42": ChatterRecord(
                user_id="42",
                user_name="KnownViewer",
                first_seen="2026-07-01T12:00:00+00:00",
                last_seen="2026-07-12T12:00:00+00:00",
                active_days=["2026-07-01", "2026-07-12"],
                message_count=18,
                snapshot_days=2,
                roles=["VIP"],
                tags=["friend"],
                session_messages={"2026-07-12T10:00:00+00:00": 4},
                timeline=[
                    {
                        "type": "channel.follow",
                        "text": "KnownViewer followed the channel",
                        "timestamp": "2026-07-12T09:00:00+00:00",
                        "session_id": "",
                    }
                ],
            )
        }
        self.window._refresh_memory_viewer_list()
        self.application.processEvents()
        self.assertEqual(self.window.memory_viewer_list.count(), 1)
        self.window.memory_viewer_list.setCurrentRow(0)
        self.assertEqual(self.window.memory_name_label.text(), "KnownViewer")
        self.assertEqual(self.window.memory_groups_label.text(), "VIP")
        self.assertEqual(self.window.memory_messages_label.text(), "18")
        self.assertEqual(self.window.memory_sessions_table.rowCount(), 1)
        self.assertEqual(self.window.memory_timeline_list.count(), 1)
        self.assertEqual(self.window.memory_tags_edit.text(), "friend")

        self.window.memory_search_edit.setText("missing")
        self.application.processEvents()
        self.assertEqual(self.window.memory_viewer_list.count(), 0)

    def test_memory_viewer_refresh_is_stable_during_task_context_menu(self) -> None:
        store = self.twitch_command_trigger_store.routine_store
        routine = store.add("Snapshot overlap")
        store.add_task(
            routine.routine_id,
            task_type="core.wait",
            name="Wait",
            config={"duration": "1", "unit": "seconds"},
        )
        page = self.window.automation_page
        page.select_routine(routine.routine_id)
        task_item = page.task_list.item(0)

        self.chatter_history_store.records = {
            "42": ChatterRecord(
                user_id="42",
                user_name="KnownViewer",
                first_seen="2026-07-01T12:00:00+00:00",
                last_seen="2026-07-12T12:00:00+00:00",
            )
        }
        self.window._refresh_memory_viewer_list()
        self.application.processEvents()
        self.window.memory_viewer_list.setCurrentRow(0)
        selection_changes = QSignalSpy(
            self.window.memory_viewer_list.currentItemChanged
        )
        result = ChannelSnapshotResult(
            request_id=self.window.channel_snapshot_request_id,
            snapshot={"stream": None},
            chatters=({"user_id": "42", "user_name": "KnownViewer"},),
            can_read_chatters=True,
        )

        menu = Mock()
        def apply_snapshot_during_menu(*_args) -> None:
            self.window._apply_chatter_groups(result)
            self.application.processEvents()

        menu.exec.side_effect = apply_snapshot_during_menu
        with (
            patch.object(page.task_list, "itemAt", return_value=task_item),
            patch(
                "products.hub.ui.automation_page.QMenu",
                return_value=menu,
            ),
        ):
            page._task_context_menu(QPoint(1, 1))

        self.assertIs(page.task_list.currentItem(), task_item)
        self.assertEqual(selection_changes.count(), 0)
        selected_viewer = self.window.memory_viewer_list.currentItem()
        self.assertIsNotNone(selected_viewer)
        self.assertEqual(
            selected_viewer.data(Qt.ItemDataRole.UserRole),
            "42",
        )

    def test_memory_viewer_refresh_from_worker_is_queued_to_gui_thread(
        self,
    ) -> None:
        self.chatter_history_store.records = {
            "42": ChatterRecord(
                user_id="42",
                user_name="KnownViewer",
                first_seen="2026-07-01T12:00:00+00:00",
                last_seen="2026-07-12T12:00:00+00:00",
            )
        }
        completed = Event()

        def refresh_from_worker() -> None:
            self.window._refresh_memory_viewer_list()
            completed.set()

        worker = Thread(target=refresh_from_worker)
        worker.start()
        worker.join(timeout=2)

        self.assertTrue(completed.is_set())
        self.assertEqual(self.window.memory_viewer_list.count(), 0)
        self.application.processEvents()
        self.assertEqual(self.window.memory_viewer_list.count(), 1)

    def test_memory_viewer_refresh_ignores_shutdown_or_deleted_widget(
        self,
    ) -> None:
        self.window._shutting_down = True
        with patch("products.hub.ui.main_window.isValid") as is_valid:
            self.window._refresh_memory_viewer_list()
        is_valid.assert_not_called()

        self.window._shutting_down = False
        with patch(
            "products.hub.ui.main_window.isValid",
            return_value=False,
        ):
            self.window._refresh_memory_viewer_list()

    def test_memory_viewer_refresh_survives_live_navigation_and_dock_changes(
        self,
    ) -> None:
        chat_dock = self.window.live_workspace.docks["twitch.chat"]
        for cycle in range(40):
            user_id = str(cycle % 5)
            self.chatter_history_store.records[user_id] = ChatterRecord(
                user_id=user_id,
                user_name=f"Viewer {user_id} update {cycle}",
                first_seen="2026-07-01T12:00:00+00:00",
                last_seen=f"2026-07-12T12:00:{cycle:02d}+00:00",
            )
            result = ChannelSnapshotResult(
                request_id=self.window.channel_snapshot_request_id,
                snapshot={"stream": None},
                chatters=tuple(
                    {
                        "user_id": record.user_id,
                        "user_name": record.user_name,
                    }
                    for record in self.chatter_history_store.records.values()
                ),
                can_read_chatters=True,
            )
            self.window._apply_chatter_groups(result)
            if cycle % 3 == 0:
                self.window.show_live()
                chat_dock.setVisible(not chat_dock.isVisible())
                chat_dock.setVisible(True)
            elif cycle % 3 == 1:
                self.window.show_twitch()
                self.window.channel_tabs.setCurrentWidget(
                    self.window.chat_user_page
                )
            else:
                self.window.show_dashboard()
            self.application.processEvents()

        self.assertEqual(
            self.window.memory_viewer_list.count(),
            len(self.chatter_history_store.records),
        )
        self.assertFalse(self.window._memory_viewer_refresh_timer.isActive())

    def test_memory_viewer_refresh_reuses_rows_and_cancels_for_shutdown(
        self,
    ) -> None:
        record = ChatterRecord(
            user_id="42",
            user_name="KnownViewer",
            first_seen="2026-07-01T12:00:00+00:00",
            last_seen="2026-07-12T12:00:00+00:00",
        )
        self.chatter_history_store.records = {"42": record}
        self.window._refresh_memory_viewer_list()
        self.application.processEvents()
        item = self.window.memory_viewer_list.item(0)

        record.user_name = "RenamedViewer"
        for _attempt in range(10):
            self.window._refresh_memory_viewer_list()
        self.application.processEvents()

        self.assertIs(self.window.memory_viewer_list.item(0), item)
        self.assertEqual(item.text(), "RenamedViewer")
        self.window._refresh_memory_viewer_list()
        self.assertTrue(self.window._memory_viewer_refresh_timer.isActive())
        self.window._shutting_down = True
        self.window._memory_viewer_refresh_timer.stop()
        self.chatter_history_store.records = {}
        self.application.processEvents()
        self.assertEqual(self.window.memory_viewer_list.count(), 1)

    def test_channel_workspace_keeps_stream_sessions_inside_analytics(self) -> None:
        channel_tab_names = [
            self.window.channel_tabs.tabText(index)
            for index in range(self.window.channel_tabs.count())
        ]
        self.assertEqual(
            channel_tab_names,
            [
                "Account",
                "Raid",
                "Engagement",
                "Channel Points",
                "Channel Information",
                "Users",
                "Analytics",
            ],
        )
        self.assertEqual(
            self.window.analytics_labels["sessions"].text(),
            "0",
        )
        self.assertEqual(self.window.analytics_range_combo.count(), 4)
        self.assertTrue(self.window.ui.twitchDetailTabs.tabBar().isHidden())
        self.assertTrue(self.window.ui.twitchChatCountLabel.isHidden())

    def test_every_alpha_primary_page_is_constructed_without_ai_workspace(self) -> None:
        pages = (
            self.window.ui.dashboardPage,
            self.window.ui.twitchPage,
            self.window.automation_page,
            self.window.module_pages["obs.workspace"],
            self.window.timers_page,
            self.window.connections_page,
            self.window.ui.logsPage,
            self.window.settings_container,
        )
        self.assertTrue(all(page is not None for page in pages))
        self.assertEqual(
            self.window.dashboard_page.page_header.title_label.text(),
            "Dashboard",
        )
        self.assertEqual(
            self.window.twitch_page_header.title_label.text(),
            "Twitch",
        )
        self.assertEqual(
            self.window.automation_page.page_header.title_label.text(),
            "Automation",
        )
        self.assertEqual(self.window.timers_page.header.title_label.text(), "Timers")
        self.assertEqual(
            self.window.connections_page_header.title_label.text(),
            "Connections",
        )
        self.assertEqual(self.window.logs_page_header.title_label.text(), "Logs")
        self.assertEqual(
            self.window.settings_page_header.title_label.text(), "Settings"
        )
        self.assertIs(
            self.window.automation_page.new_routine_button.parentWidget(),
            self.window.automation_page.new_group_button.parentWidget(),
        )
        self.assertIsNot(
            self.window.automation_page.new_routine_button.parentWidget(),
            self.window.automation_page.page_header.action_widget,
        )
        self.assertEqual(
            [
                button.text()
                for button in self.window.automation_page.findChildren(QPushButton)
                if button.text() == "+ New Routine"
            ],
            ["+ New Routine"],
        )
        self.assertIs(
            self.window.ui.saveSettingsButton.parentWidget(),
            self.window.settings_page_header.action_widget,
        )
        self.assertFalse(hasattr(self.window, "ai_button"))
        self.assertEqual(self.window.ui.mainStack.indexOf(self.window.ai_page), -1)
        self.assertTrue(self.window.ai_page.isHidden())
        self.assertEqual(
            [
                button.text()
                for button in self.window.navigation_group.buttons()
                if not button.isHidden()
            ],
            [
                "Dashboard",
                "Live",
                "Automation",
                "Twitch",
                "OBS",
                "Wiki",
                "Settings",
            ],
        )
        self.assertEqual(self.window.channel_tabs.count(), 7)
        self.assertNotIn(
            "Soundboard",
            [
                self.window.channel_tabs.tabText(index)
                for index in range(self.window.channel_tabs.count())
            ],
        )
        self.assertFalse(hasattr(self.window, "soundboard_page"))
        self.assertIsNotNone(self.window.soundboard_store)
        self.assertIsNotNone(self.window.soundboard_server)
        self.assertIsNotNone(self.window.soundboard_relay_client)
        self.assertEqual(
            [
                self.window.automation_page.tabs.tabText(index)
                for index in range(self.window.automation_page.tabs.count())
            ],
            [
                "Routines",
                "Queues",
                "Variables",
                "Counters",
                "Commands",
                "Run History",
                "Timers",
            ],
        )

        self.assertFalse(self.window.channel_points_page.create_button.isEnabled())
        self.assertEqual(
            [
                self.window.logs_tabs.tabText(index)
                for index in range(self.window.logs_tabs.count())
            ],
            ["Application", "Twitch Events"],
        )
        self.assertEqual(
            self.window.logs_tabs.indexOf(self.window.ui.twitchEventsTab),
            1,
        )
        self.assertTrue(self.window.create_backup_button.isEnabled())
        self.assertTrue(self.window.create_support_bundle_button.isEnabled())
        self.assertTrue(self.window.copy_diagnostic_summary_button.isEnabled())
        self.diagnostics_service.set_state_provider.assert_called_once()
        diagnostic_state = self.diagnostics_service.set_state_provider.call_args.args[0]()
        self.assertIn("displays", diagnostic_state)
        self.assertIn("twitch", diagnostic_state)
        self.assertIn("streamhouse.obs", diagnostic_state["modules"])
        self.assertIn("automation", diagnostic_state)
        self.assertIn("storage_schemas", diagnostic_state)

    def test_raid_tab_activates_runtime_loader_when_selected(self) -> None:
        self.window.twitch_auth.token = TwitchToken(
            "access",
            "refresh",
            9999999999,
            ["user:read:follows", "channel:manage:raids"],
            user_id="channel-1",
        )
        self.window.twitch_service.broadcaster_user_id = "channel-1"
        self.window.raid_page.load_pool.start = Mock()

        self.window.channel_tabs.setCurrentWidget(self.window.raid_page)

        self.window.raid_page.load_pool.start.assert_called_once()
        self.assertEqual(
            self.window.channel_tabs.tabText(
                self.window.channel_tabs.indexOf(self.window.raid_page)
            ),
            "Raid",
        )

    def test_returning_to_twitch_refreshes_selected_raid_tab(self) -> None:
        self.window.twitch_auth.token = TwitchToken(
            "access",
            "refresh",
            9999999999,
            ["user:read:follows", "channel:manage:raids"],
            user_id="channel-1",
        )
        self.window.twitch_service.broadcaster_user_id = "channel-1"
        self.window.raid_page.load_pool.start = Mock()
        self.window.show_twitch()

        self.window.channel_tabs.setCurrentWidget(self.window.raid_page)
        first_worker = self.window.raid_page.load_pool.start.call_args.args[0]
        self.window.raid_page._load_completed(
            first_worker,
            self.window.raid_page._generation,
            [],
        )
        self.window.show_dashboard()

        self.window.show_twitch()

        self.assertEqual(self.window.raid_page.load_pool.start.call_count, 2)

    def test_support_actions_share_diagnostics_service_and_existing_tracker(self) -> None:
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.No,
        ):
            self.window.create_support_bundle_button.click()
        self.diagnostics_service.create_support_bundle.assert_called_once_with()

        self.window.copy_diagnostic_summary_button.click()
        self.assertEqual(
            QApplication.clipboard().text(),
            "Streamhouse Hub Support Diagnostics\nSession: test-session",
        )
        with patch("products.hub.ui.main_window.QDesktopServices.openUrl") as open_url:
            self.window.report_bug_button.click()
        opened = open_url.call_args.args[0].toString()
        self.assertIn("github.com/itsjusty0gurt/StreamHouse/issues/new", opened)

    def test_dashboard_alpha_notes_view_wiki_uses_main_navigation(self) -> None:
        self.window.show_dashboard()

        self.window.dashboard_page.alpha_wiki_button.click()

        self.assertIs(
            self.window.ui.mainStack.currentWidget(),
            self.window.wiki_page,
        )
        self.assertTrue(self.window.wiki_button.isChecked())

    def test_wiki_navigation_search_and_selection_stress_keeps_one_page(self) -> None:
        page = self.window.wiki_page
        for iteration in range(30):
            self.window.show_dashboard()
            self.window.show_wiki()
            page.search_edit.setText("command.data" if iteration % 2 else "raid")
            self.assertTrue(page.select_entry("variable:command.data"))
            self.window.show_automation()
            self.window.show_wiki()
            self.assertIs(self.window.wiki_page, page)
            self.application.processEvents()

        self.assertIs(self.window.ui.mainStack.currentWidget(), page)
        self.assertTrue(self.window.wiki_button.isChecked())

    def test_wiki_replaces_task_library_and_searches_reference_content(self) -> None:
        page = self.window.wiki_page
        self.assertEqual(
            {
                metadata.task_type
                for metadata in self.window.task_registry.visible_metadata()
            },
            {
                entry.entry_id.removeprefix("task:")
                for entry in page.entries
                if entry.category == "Tasks"
            },
        )

        self.assertNotIn(
            "Task Library",
            [
                self.window.automation_page.tabs.tabText(index)
                for index in range(self.window.automation_page.tabs.count())
            ],
        )
        self.window.show_wiki()
        self.assertIs(self.window.ui.mainStack.currentWidget(), page)
        self.assertTrue(self.window.wiki_button.isChecked())

        page.search_edit.setText("configured chat account")
        self.application.processEvents()
        result_ids = {
            page.entry_list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(page.entry_list.count())
        }
        self.assertIn("task:twitch.send_chat_message", result_ids)
        self.assertNotIn("task:counter.increase", result_ids)

        page.search_edit.setText("DeTeRmInIsTiC")
        self.application.processEvents()
        result_ids = {
            page.entry_list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(page.entry_list.count())
        }
        self.assertIn("task:obs.set_scene_item_enabled", result_ids)

    def test_wiki_renders_task_metadata_outputs_and_contextual_variables(self) -> None:
        page = self.window.wiki_page
        page.search_edit.clear()
        self.assertTrue(page.select_entry("task:core.wait"))
        self.application.processEvents()
        wait_help = page.browser.toPlainText()
        for heading in (
            "What it does",
            "Inputs",
            "Variable placeholders",
            "Notes / Limitations",
            "Examples",
        ):
            self.assertIn(heading, wait_help)
        self.assertIn("Duration", wait_help)
        self.assertIn("Supports canonical Variable placeholders", wait_help)
        self.assertNotIn("Outputs", wait_help)
        self.assertNotIn("None", wait_help)

        self.assertTrue(page.select_entry("task:twitch.get_stream_information"))
        self.application.processEvents()
        output_help = page.browser.toPlainText()
        self.assertIn("Outputs", output_help)
        self.assertIn("{automation.stream_title}", output_help)
        self.assertNotIn("{automation.random_line}", output_help)
        self.assertIn("Requires Twitch broadcaster authorization", output_help)

        self.assertTrue(page.select_entry("task:obs.raw_request"))
        self.application.processEvents()
        raw_help = page.browser.toPlainText()
        self.assertIn("Request type", raw_help)
        self.assertIn("JSON object", raw_help)
        self.assertIn("active OBS connection", raw_help)

        self.assertTrue(page.select_entry("variable:command.data"))
        self.application.processEvents()
        self.assertIn("Chat Command routine", page.browser.toPlainText())
        self.assertFalse(page.copy_button.isHidden())
        page.copy_button.click()
        self.assertEqual(QApplication.clipboard().text(), "{command.data}")

    def test_custom_twitch_command_sends_as_bot_and_skips_ai_reasoning(self) -> None:
        command = self.twitch_command_trigger_store.add(
            "hello",
            "Hello {user.display_name}! Welcome to {stream.channel}.",
            aliases=["hi"],
            global_cooldown_seconds=0,
            user_cooldown_seconds=0,
        )
        self.window.twitch_service.channel = "streamhousechannel"
        self._mock_automation_chat_send()
        self.window._queue_response_decision = Mock()

        self.window.handle_twitch_message(
            TwitchMessage(
                username="Viewer",
                text="!hi",
                received_at=datetime.now(timezone.utc),
                user_id="viewer-1",
                user_login="viewer",
                broadcaster_user_id="broadcaster-1",
            )
        )

        self.window.twitch_service.send_message.assert_called_once_with(
            "Hello Viewer! Welcome to streamhousechannel.",
            as_bot=True,
        )
        self.assertEqual(command.uses, 1)
        self.window._queue_response_decision.assert_not_called()

    def test_twitch_command_task_resolves_live_obs_and_twitch_variables(self) -> None:
        self.twitch_command_trigger_store.add(
            "status",
            "Scene is {obs.current_scene}; playing {stream.category}.",
            global_cooldown_seconds=0,
            user_cooldown_seconds=0,
        )
        self.window.last_channel_snapshot = ChannelSnapshotResult(
            request_id=1,
            snapshot={
                "stream": None,
                "channel": {"game_name": "Science & Technology"},
            },
        )
        obs_service = self.window.automation_page.obs_service
        obs_service._current_program_scene = "Gameplay"
        obs_service.state = ObsConnectionState.CONNECTED
        obs_service._identified = True
        self._mock_automation_chat_send()

        self.window.handle_twitch_message(
            TwitchMessage(
                username="Viewer",
                text="!status",
                received_at=datetime.now(timezone.utc),
                user_id="viewer-1",
                user_login="viewer",
                broadcaster_user_id="broadcaster-1",
            )
        )

        self.window.twitch_service.send_message.assert_called_once_with(
            "Scene is Gameplay; playing Science & Technology.",
            as_bot=True,
        )

    def test_twitch_command_actions_require_a_selected_command(self) -> None:
        self.window._refresh_twitch_commands()

        self.assertTrue(self.window.add_twitch_command_button.isEnabled())
        self.assertFalse(self.window.edit_twitch_command_button.isEnabled())
        self.assertFalse(self.window.toggle_twitch_command_button.isEnabled())
        self.assertFalse(self.window.delete_twitch_command_button.isEnabled())
        self.assertFalse(self.window.reset_twitch_command_button.isEnabled())

    def test_command_creation_action_lives_in_management_controls(self) -> None:
        command_buttons = [
            button
            for button in self.window.automation_page.findChildren(QPushButton)
            if button.text() == "+ Command"
        ]

        self.assertEqual(command_buttons, [self.window.add_twitch_command_button])
        self.assertIs(
            self.window.add_twitch_command_button.parentWidget(),
            self.window.twitch_command_management_actions,
        )
        self.assertTrue(self.window.twitch_commands_header.action_widget.isHidden())
        self.assertEqual(
            self.window.twitch_commands_header.action_widget.findChildren(
                QPushButton
            ),
            [],
        )

        with patch(
            "products.hub.ui.main_window.TwitchCommandDialog"
        ) as dialog_type:
            dialog_type.return_value.exec.return_value = QDialog.DialogCode.Rejected
            self.window.add_twitch_command_button.click()
        dialog_type.assert_called_once_with(self.window)

    def test_moved_command_remains_managed_by_stable_routine_id_in_ui(self) -> None:
        command = self.twitch_command_trigger_store.add("hello", "Hello chat")
        routine_store = self.twitch_command_trigger_store.routine_store
        original = routine_store.get(command.routine_id)
        self.assertEqual(
            routine_store.get_group(original.group_id).name,
            "Commands",
        )
        destination = routine_store.add_group("Community")
        self.window.automation_page._move_routine_to_group(
            command.routine_id,
            destination.group_id,
        )

        self.window._refresh_twitch_commands(command.trigger_id)
        selected = self.window._selected_twitch_command()
        moved = routine_store.get(command.routine_id)

        self.assertIsNotNone(selected)
        self.assertEqual(selected.trigger_id, command.trigger_id)
        self.assertEqual(selected.routine_id, command.routine_id)
        self.assertEqual(moved.group_id, destination.group_id)
        self.assertEqual(len(self.twitch_command_trigger_store.triggers), 7)
        self.assertEqual(len(routine_store.routines), 7)

        reloaded = TwitchCommandTriggerStore(
            self.twitch_command_trigger_store.path,
            RoutineStore(routine_store.path),
        )
        reloaded.load()
        reloaded_command = reloaded.get(command.trigger_id)
        reloaded_routine = reloaded.routine_store.get(command.routine_id)
        self.assertEqual(reloaded_command.routine_id, command.routine_id)
        self.assertEqual(reloaded_routine.group_id, destination.group_id)

    def test_self_contained_default_is_ready_then_supports_reset(self) -> None:
        self.window._refresh_twitch_commands()
        self.assertEqual(
            len(self.twitch_command_trigger_store.routine_store.routines), 6
        )
        self.assertEqual(
            self.twitch_command_trigger_store.routine_store.groups[0].name,
            "Commands",
        )
        row = next(
            row
            for row in range(self.window.twitch_commands_table.rowCount())
            if self.window.twitch_commands_table.item(row, 1).text() == "!uptime"
        )
        self.window.twitch_commands_table.selectRow(row)
        self.assertEqual(
            self.window.twitch_commands_table.item(row, 0).text(),
            "Enabled",
        )
        self.assertEqual(
            self.window.twitch_commands_table.item(row, 7).text(),
            "Default",
        )
        self.assertEqual(self.window.edit_twitch_command_button.text(), "Edit Selected")

        command = self.twitch_command_trigger_store.default("uptime")
        self.assertIsNotNone(command)
        command_group = next(
            self.window.automation_page.routine_tree.topLevelItem(index)
            for index in range(
                self.window.automation_page.routine_tree.topLevelItemCount()
            )
            if self.window.automation_page.routine_tree.topLevelItem(index)
            .text(0)
            .startswith("Commands")
        )
        self.assertEqual(command_group.childCount(), 6)
        self.assertIn(
            command.routine_id,
            {
                command_group.child(index).data(0, Qt.ItemDataRole.UserRole)
                for index in range(command_group.childCount())
            },
        )
        self.assertTrue(self.window.reset_twitch_command_button.isEnabled())

        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ), patch.object(
            self.twitch_command_trigger_store,
            "reset_default",
            wraps=self.twitch_command_trigger_store.reset_default,
        ) as reset:
            self.window.reset_twitch_command_button.click()
        reset.assert_called_once_with(command.default_id)

    def test_twitch_command_double_click_uses_edit_selected_path(self) -> None:
        table = self.window.twitch_commands_table
        row = next(
            row
            for row in range(table.rowCount())
            if table.item(row, 1).text() == "!uptime"
        )

        with patch.object(self.window, "_edit_twitch_command") as edit:
            table.selectRow(row)
            edit.assert_not_called()
            table.itemDoubleClicked.emit(table.item(row, 1))
            edit.assert_called_once_with()

            self.window.edit_twitch_command_button.setEnabled(False)
            table.itemDoubleClicked.emit(table.item(row, 1))
            edit.assert_called_once_with()

    def test_configured_defaults_render_first_and_open_channel_information(self) -> None:
        self.twitch_command_trigger_store.add("alpha", "Hello")
        self.twitch_command_trigger_store.configure_default("discord")
        self.window._refresh_twitch_commands()

        names = [
            self.window.twitch_commands_table.item(row, 1).text()
            for row in range(self.window.twitch_commands_table.rowCount())
        ]
        self.assertEqual(
            names[:12],
            [
                "!uptime", "!followage", "!accountage", "!title", "!game", "!commands",
                "!discord", "!socials", "!youtube", "!schedule", "!rules", "!server",
            ],
        )
        self.assertEqual(names[12:], ["!alpha"])
        discord_row = names.index("!discord")
        self.assertEqual(
            self.window.twitch_commands_table.item(discord_row, 0).text(),
            "Setup Required",
        )
        self.assertEqual(
            self.window.twitch_commands_table.item(discord_row, 7).text(),
            "Default",
        )
        self.window.twitch_commands_table.selectRow(discord_row)
        self.window.configure_channel_information_button.click()
        self.assertIs(
            self.window.channel_tabs.currentWidget(),
            self.window.channel_information_page,
        )
        self.assertTrue(
            self.window.channel_information_page.enable_after_saving_check.isHidden()
        )

    def test_social_update_refreshes_commands_routines_and_variables_together(self) -> None:
        page = self.window.channel_information_page
        include, edit, update, _error = page.social_rows["discord"]
        include.setChecked(True)
        edit.setText("discord.gg/example")
        self.assertIsNone(self.twitch_command_trigger_store.default("discord"))
        with patch.object(self.window.automation_page, "refresh",
                          wraps=self.window.automation_page.refresh) as refresh:
            update.click()
            refresh.assert_called_once()
        table = self.window.twitch_commands_table
        states = {table.item(row, 1).text(): table.item(row, 0).text()
                  for row in range(table.rowCount())}
        self.assertEqual(states["!discord"], "Enabled")
        self.assertEqual(states["!socials"], "Enabled")
        command = self.twitch_command_trigger_store.default("discord")
        routine = self.twitch_command_trigger_store.routine_store.get(command.routine_id)
        self.assertEqual(self.twitch_command_trigger_store.routine_store.get_group(routine.group_id).name,
                         "Commands")
        self.assertEqual(self.window.variable_registry.resolve("socials.discord").value,
                         "https://discord.gg/example")

    def test_external_command_dialog_uses_an_example_without_prefilling(self) -> None:
        added = ExternalCommandDialog(self.window)
        self.assertEqual(added.name_edit.placeholderText(), "!example")
        self.assertEqual(added.values()["name"], "")
        command = self.twitch_command_trigger_store.save_external_command("fish")
        edited = ExternalCommandDialog(self.window, command)
        self.assertEqual(edited.values()["name"], "!fish")

    def test_command_context_menu_mirrors_toolbar_for_each_source(self) -> None:
        window = self.window
        store = self.twitch_command_trigger_store
        store.add("managed")
        external = store.save_external_command("listed")
        table = window.twitch_commands_table
        table.resize(800, 360)

        def menu_for(search, key):
            window.twitch_command_search_edit.setText(search)
            row = next(
                row for row in range(table.rowCount())
                if table.item(row, 0).data(Qt.ItemDataRole.UserRole) == key
            )
            item = table.item(row, 1)
            table.scrollToItem(item)
            menu = window._build_twitch_command_context_menu(
                table.visualItemRect(item).center()
            )
            self.assertIsNotNone(menu)
            self.addCleanup(menu.deleteLater)
            self.assertEqual(window._selected_twitch_command_key(), key)
            return {action.text(): action for action in menu.actions() if not action.isSeparator()}

        self.assertEqual(
            set(menu_for("socials", "template:socials")),
            {"Configure Command", "Configure Channel Information"},
        )
        configured = store.configure_default("socials")
        self.assertEqual(
            set(menu_for("default", configured.trigger_id)),
            {"Edit Command", "Enable Command", "Open Routine", "Delete Command",
             "Reset to Default", "Configure Channel Information"},
        )
        managed = next(command for command in store.triggers if command.name == "managed")
        self.assertEqual(
            set(menu_for("managed", managed.trigger_id)),
            {"Edit Command", "Disable Command", "Open Routine", "Delete Command"},
        )
        # Leave a different row selected before opening the external menu.
        window.twitch_command_search_edit.clear()

        def external_menu():
            return menu_for("", f"external:{external.command_id}")

        actions = external_menu()
        self.assertEqual(set(actions), {"Edit Command", "Disable Command", "Delete Command"})
        actions["Disable Command"].trigger()
        self.assertFalse(store.external_command(external.command_id).enabled)
        self.assertTrue(store.get(managed.trigger_id).enabled)
        self.assertIn("Enable Command", external_menu())
        window.toggle_twitch_command_button.click()
        self.assertTrue(store.external_command(external.command_id).enabled)

        window.twitch_command_search_edit.setText("listed")
        self.assertEqual(table.rowCount(), 1)
        empty = QPoint(5, table.rowHeight(0) + 10)
        self.assertTrue(table.viewport().rect().contains(empty))
        with patch.object(QMenu, "exec") as execute:
            table.customContextMenuRequested.emit(empty)
        execute.assert_not_called()

    def test_external_commands_share_management_without_opening_routines(self) -> None:
        store = self.twitch_command_trigger_store
        store.add("managed", aliases=["alternative"])
        store.save_external_command("zebra")
        before = {routine.routine_id for routine in store.routine_store.routines}
        dialog_path = "products.hub.ui.main_window.ExternalCommandDialog"
        with patch(dialog_path) as dialog:
            dialog.return_value.exec.return_value = QDialog.DialogCode.Accepted
            dialog.return_value.values.return_value = {
                "name": "!Fish", "description": "Try fishing", "enabled": True,
            }
            self.window.add_external_command_button.click()
            external = self.window._selected_external_command()
            self.assertEqual(external.name, "fish")
            self.assertFalse(self.window.open_twitch_command_routine_button.isEnabled())
            table = self.window.twitch_commands_table
            row = table.currentRow()
            self.assertEqual(table.item(row, 7).text(), "External")
            self.assertEqual(table.item(row, 1).toolTip(), "Try fishing")
            self.assertEqual([table.item(row, column).text() for column in range(2, 7)], ["—"] * 5)
            self.assertEqual(
                [(table.item(index, 1).text(), table.item(index, 7).text())
                 for index in range(table.rowCount() - 3, table.rowCount())],
                [("!managed", "Custom"), ("!fish", "External"), ("!zebra", "External")],
            )

            dialog.return_value.values.return_value = {
                "name": "!alternative", "description": "", "enabled": True,
            }
            self.window.edit_twitch_command_button.click()
            self.assertIn("already used", self.window.twitch_command_status_label.text())
            self.assertEqual(store.external_command(external.command_id), external)
            dialog.return_value.values.return_value = {
                "name": "angling", "description": "Updated description", "enabled": False,
            }
            self.window.edit_twitch_command_button.click()
            updated = self.window._selected_external_command()
            self.assertEqual((updated.command_id, updated.name, updated.description, updated.enabled),
                             (external.command_id, "angling", "Updated description", False))

        self.assertEqual(self.window.toggle_twitch_command_button.text(), "Enable Selected")
        self.window.toggle_twitch_command_button.click()
        self.assertTrue(self.window._selected_external_command().enabled)
        self.window.toggle_twitch_command_button.click()
        self.assertFalse(self.window._selected_external_command().enabled)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.window.delete_twitch_command_button.click()
        self.assertIsNone(store.external_command(external.command_id))
        self.assertEqual({routine.routine_id for routine in store.routine_store.routines}, before)

    def test_command_filter_keeps_matching_defaults_before_customs(self) -> None:
        self.twitch_command_trigger_store.add("socialparty", "Party")
        self.window.twitch_command_search_edit.setText("social")

        names = [
            self.window.twitch_commands_table.item(row, 1).text()
            for row in range(self.window.twitch_commands_table.rowCount())
        ]
        self.assertEqual(names, ["!socials", "!socialparty"])

    def test_external_invocation_does_not_create_or_suppress_automation(self) -> None:
        store = self.twitch_command_trigger_store
        store.save_external_command("fish")
        self.window.settings.ai_response_decisions_enabled = False
        self.window.automation_service.publish_trigger = Mock(
            return_value=Mock(succeeded=True, handled=True)
        )
        self.window.automation_page.record_execution = Mock()

        def receive(message_id):
            self.window.handle_twitch_message(TwitchMessage(
                username="Viewer",
                text="!fish",
                received_at=datetime.now(timezone.utc),
                message_id=message_id,
                user_id="viewer-1",
                user_login="viewer",
            ))

        receive("no-keyword")
        self.window.automation_service.publish_trigger.assert_not_called()
        routine = store.routine_store.add("Independent keyword")
        self.twitch_event_trigger_store.add_keyword_phrase(routine.routine_id, "fish")
        receive("with-keyword")
        self.window.automation_service.publish_trigger.assert_called_once()
        event = self.window.automation_service.publish_trigger.call_args.args[0]
        self.assertEqual(event.trigger_type, "keyword_phrase")

    def test_network_backed_command_runs_off_the_qt_thread(self) -> None:
        self.twitch_command_trigger_store.configure_default("uptime")
        started = Event()
        release = Event()
        lookup_on_gui_thread = []

        def slow_stream_lookup():
            lookup_on_gui_thread.append(QThread.isMainThread())
            started.set()
            release.wait(2)
            return None

        self.window.twitch_service.prepare_stream_information = lambda: (slow_stream_lookup, lambda: True)
        self._mock_automation_chat_send()
        incoming = TwitchMessage(
            username="Viewer",
            text="!uptime",
            received_at=datetime.now(timezone.utc),
            user_id="42",
            user_login="viewer",
            broadcaster_user_id="1",
        )

        # The uptime routine uses its own task outputs. Unrelated live
        # providers snapshot disk-backed state before it reaches the lookup.
        with patch.object(self.window.command_automation_service, "variable_registry", VariableRegistry()):
            try:
                before = monotonic()
                self.assertTrue(self.window._handle_twitch_custom_command(incoming, False))
                self.assertLess(monotonic() - before, 0.5)
                self.assertTrue(started.wait(1))
                self.assertEqual(lookup_on_gui_thread, [False])
            finally:
                release.set()
                drained = self.window.twitch_module.wait_for_commands(2_000)
            self.assertTrue(drained)
        self.application.processEvents()

        self.window.twitch_service.send_message.assert_called_once_with(
            "The channel is currently offline.",
            as_bot=True,
        )

    def test_settings_groups_are_separated_into_top_tabs(self) -> None:
        self.assertEqual(
            [
                self.window.settings_tabs.tabText(index)
                for index in range(self.window.settings_tabs.count())
            ],
            ["Application", "Backup & Restore", "Chat", "Developer"],
        )
        self.assertIsNotNone(self.window.ui.generalSettingsGroup.parentWidget())
        self.assertTrue(self.window.automatic_backups_check.isChecked())
        self.assertEqual(self.window.restore_backup_button.text(), "Restore Backup")
        self.assertEqual(
            self.window.open_backup_folder_button.text(), "Open Backup Folder"
        )
        self.assertEqual(
            self.window.open_user_data_folder_button.text(),
            "Open User Data Folder",
        )
        self.assertIs(
            self.window.open_user_data_folder_button.parentWidget(),
            self.window.settings_page_header.action_widget,
        )
        self.assertTrue(self.window.local_ai_settings_group.isHidden())

    def test_open_user_data_folder_creates_and_opens_active_root(self) -> None:
        data_root = Path(self.twitch_command_directory.name) / "missing-data-root"
        self.window.data_root = data_root

        with patch(
            "products.hub.ui.main_window.QDesktopServices.openUrl",
            return_value=True,
        ) as open_url:
            self.window.open_user_data_folder_button.click()

        self.assertTrue(data_root.is_dir())
        opened_url = open_url.call_args.args[0]
        self.assertTrue(opened_url.isLocalFile())
        self.assertEqual(Path(opened_url.toLocalFile()), data_root.resolve())
        self.assertEqual(
            self.window.statusBar().currentMessage(),
            "Opened User Data Folder.",
        )

    def test_open_user_data_folder_failure_is_reported_without_crashing(self) -> None:
        with (
            patch(
                "products.hub.ui.main_window.QDesktopServices.openUrl",
                return_value=False,
            ),
            patch.object(QMessageBox, "warning") as warning,
        ):
            self.window.open_user_data_folder_button.click()

        warning.assert_called_once_with(
            self.window,
            "User Data Folder",
            "Streamhouse Hub could not open its User Data Folder.",
        )

    def test_restore_passes_confirmed_active_twitch_stream_to_planner(self) -> None:
        inspection = Mock()
        inspection.archive = Path("selected.streamhousebackup")
        dialog = Mock()
        dialog.exec.return_value = QDialog.DialogCode.Accepted
        dialog.selected_components.return_value = (
            BackupComponent.COUNTER_VALUES,
        )
        self.window.stream_is_live = True
        self.window.current_memory_stream_id = "stream-456"

        with (
            patch("products.hub.ui.main_window.bound_inventory_for", return_value=object()),
            patch(
                "products.hub.ui.main_window.RestoreSelectionDialog",
                return_value=dialog,
            ),
            patch.object(
                QMessageBox,
                "question",
                return_value=QMessageBox.StandardButton.Yes,
            ),
            patch.object(self.window, "close") as close,
        ):
            self.window._restore_inspected(inspection)
        close.assert_called_once_with()
        self.assertEqual(self.window.restore_on_exit.active_stream_id, "stream-456")
        self.assertEqual(self.window.restore_on_exit.components, (BackupComponent.COUNTER_VALUES,))

    def test_bound_restore_requests_close_before_worker_or_live_reload(self) -> None:
        inspection = Mock(archive=Path("selected.streamhousebackup"))
        dialog = Mock()
        dialog.exec.return_value = QDialog.DialogCode.Accepted
        dialog.selected_components.return_value = (BackupComponent.HUB_SETTINGS,)
        with (
            patch("products.hub.ui.main_window.bound_inventory_for", return_value=object()),
            patch("products.hub.ui.main_window.RestoreSelectionDialog", return_value=dialog),
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
            patch.object(self.window, "close") as close,
            patch.object(self.window, "_start_backup_job") as start,
        ):
            self.window._restore_inspected(inspection)
        close.assert_called_once_with()
        start.assert_not_called()
        self.assertEqual(self.window.restore_on_exit.archive, inspection.archive)
        self.assertEqual(self.window.restore_on_exit.components, (BackupComponent.HUB_SETTINGS,))

    def test_bound_viewer_merge_hands_the_worker_result_to_the_live_models(self) -> None:
        source = QListWidgetItem("Source")
        source.setData(Qt.ItemDataRole.UserRole, "101")
        self.window.memory_viewer_list.addItem(source)
        self.window.memory_viewer_list.setCurrentItem(source)
        self.chatter_history_store.records = {
            "101": Mock(user_id="101", user_name="Source"),
            "202": Mock(user_id="202", user_name="Target"),
        }
        prepared = Mock()
        with (
            patch("products.hub.ui.main_window.bound_inventory_for", return_value=object()),
            patch("products.hub.ui.main_window.ViewerMerge.capture", return_value=prepared) as capture,
            patch("products.hub.ui.main_window.QInputDialog.getItem", return_value=("Target (202)", True)),
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
            patch.object(self.window.profile_publication, "start", return_value=True) as start,
            patch.object(self.window, "_select_merged_viewer") as select,
        ):
            self.window._merge_viewer_record()
            operation, completed, _failed = start.call_args.args
            self.assertEqual(operation, prepared.publish)
            result = object()
            start.call_args.kwargs["adopt"](result)
            completed(None)
        capture.assert_called_once_with(self.chatter_history_store, self.window.user_groups, "101", "202")
        prepared.adopt.assert_called_once_with(self.chatter_history_store, self.window.user_groups, result)
        self.chatter_history_store.merge_records.assert_not_called()
        select.assert_called_once_with("202")

    def test_memory_buttons_follow_viewer_and_memory_selection(self) -> None:
        buttons = (
            self.window.add_memory_button,
            self.window.edit_memory_button,
            self.window.pin_memory_button,
            self.window.archive_memory_button,
            self.window.delete_memory_button,
            self.window.export_memory_button,
            self.window.erase_memories_button,
            self.window.approve_memory_button,
            self.window.reject_memory_button,
        )
        self.assertTrue(all(not button.isEnabled() for button in buttons))

        memory = {
            "id": "memory-1",
            "text": "Likes puzzle games",
            "category": "Preference",
            "status": "pending",
            "confidence": 0.8,
            "pinned": False,
            "archived": False,
            "created_at": "2026-07-18T00:00:00+00:00",
            "last_confirmed_at": "2026-07-18T00:00:00+00:00",
            "evidence": [],
        }
        record = ChatterRecord(
            user_id="viewer-1",
            user_name="Viewer",
            first_seen="2026-07-01T00:00:00+00:00",
            last_seen="2026-07-18T00:00:00+00:00",
            memory_consent="opted_in",
            memory_enabled=True,
            memory_stream_ids=["1", "2", "3", "4", "5"],
            memories=[memory],
        )
        self.chatter_history_store.records = {"viewer-1": record}
        self.chatter_history_store.has_memory_consent.return_value = True
        self.chatter_history_store.can_create_keynotes.return_value = True
        self.chatter_history_store.get_memory.return_value = memory
        self.window.settings.ai_viewer_memory_enabled = True

        self.window._refresh_memory_viewer_list()
        self.application.processEvents()
        self.window.memory_viewer_list.setCurrentRow(0)

        self.assertTrue(self.window.add_memory_button.isEnabled())
        self.assertTrue(self.window.export_memory_button.isEnabled())
        self.assertFalse(self.window.edit_memory_button.isEnabled())
        self.window.memory_ai_list.setCurrentRow(0)
        self.assertTrue(self.window.edit_memory_button.isEnabled())
        self.assertTrue(self.window.approve_memory_button.isEnabled())
        self.assertTrue(self.window.reject_memory_button.isEnabled())

    def test_window_geometry_is_restored_and_saved(self) -> None:
        self.window_state_store.restore.assert_called_once_with(self.window)

        self.window.close()

        self.window_state_store.save.assert_called_once_with(self.window)

    def test_window_screen_fit_is_attached_without_replacing_native_frame(self) -> None:
        import sys

        self.window.show()
        self.application.processEvents()
        self.assertIs(self.window.window_geometry._handle, self.window.windowHandle())
        if sys.platform == "win32":
            self.assertFalse(self.window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        self.assertTrue(self.window.screen().availableGeometry().contains(
            self.window.frameGeometry()))

    def test_native_drag_notifications_only_defer_geometry_correction(self) -> None:
        import ctypes
        import sys
        from ctypes import wintypes
        from shiboken6 import VoidPtr

        if sys.platform != "win32":
            self.skipTest("Windows native move loop")
        message = wintypes.MSG()
        message.message = 0x0231  # WM_ENTERSIZEMOVE
        pointer = VoidPtr(ctypes.addressof(message))
        self.window.nativeEvent(b"windows_generic_MSG", pointer)
        self.assertTrue(self.window.window_geometry._interactive_move)
        self.window.window_geometry.request_fit()
        self.assertFalse(self.window.window_geometry._fit_timer.isActive())
        message.message = 0x0232  # WM_EXITSIZEMOVE
        self.window.nativeEvent(b"windows_generic_MSG", pointer)
        self.assertFalse(self.window.window_geometry._interactive_move)
        self.assertTrue(self.window.window_geometry._fit_timer.isActive())

    def test_navigation_buttons_are_square_edged_and_flush(self) -> None:
        style = self.window.ui.navigationFrame.styleSheet()

        self.assertIn("border-radius: 0px", style)
        self.assertIn("padding: 0px", style)
        self.assertEqual(self.window.ui.verticalLayout.spacing(), 0)
        margins = self.window.ui.verticalLayout.contentsMargins()
        self.assertEqual(
            (margins.left(), margins.top(), margins.right(), margins.bottom()),
            (0, 0, 0, 0),
        )

    def test_page_titles_are_hidden_and_channel_workspace_uses_compact_layout(self) -> None:
        for title in (
            self.window.ui.dashboardTitleLabel,
            self.window.ui.twitchTitleLabel,
            self.window.ui.logsTitleLabel,
            self.window.ui.settingsTitleLabel,
        ):
            self.assertTrue(title.isHidden())

        overview = self.window.stream_overview_group
        self.assertLessEqual(overview.maximumHeight(), 118)
        self.assertIsNot(overview, self.window.ad_manager_group)
        self.assertEqual(
            len(overview.findChildren(type(self.window.stream_status_card))),
            5,
        )
        self.assertIs(
            self.window.chatter_list.parentWidget().parentWidget(),
            self.window.live_workspace.docks["twitch.chatters"],
        )
        self.assertIs(
            self.window.activity_panel.parentWidget(),
            self.window.live_workspace.docks["twitch.activity"],
        )
        self.assertLessEqual(
            self.window.activity_feed_list.parentWidget().minimumWidth(),
            140,
        )

    def test_window_can_shrink_to_small_screen_size(self) -> None:
        self.assertLessEqual(self.window.minimumWidth(), 520)
        self.assertLessEqual(self.window.minimumHeight(), 360)
        self.assertEqual(self.window.ui.mainStack.minimumSizeHint().width(), 0)
        self.window.resize(600, 400)
        self.assertEqual((self.window.width(), self.window.height()), (600, 400))
        self.assertTrue(self.window.settings_container.widgetResizable())

    def test_twitch_activity_feed_formats_bus_events(self) -> None:
        event = TwitchEvent(
            subscription_type="channel.raid",
            version="1",
            received_at=datetime.now(timezone.utc),
            message_id="raid-1",
            broadcaster_user_id="42",
            broadcaster_user_login="channel",
            broadcaster_user_name="Channel",
            transport=TwitchEventTransport.WEBSOCKET,
            payload={
                "event": {
                    "from_broadcaster_user_name": "Raider",
                    "viewers": 25,
                }
            },
        )

        self.window.handle_twitch_activity(event)

        self.assertEqual(self.window.activity_feed_list.count(), 1)
        self.assertIn(
            "Raider raided with 25 viewers",
            self.window.activity_feed_list.item(0).text(),
        )
        card = self.window.activity_feed_list.itemWidget(
            self.window.activity_feed_list.item(0)
        )
        self.assertIsNotNone(card)
        self.assertEqual(card.objectName(), "activityFeedCard")
        self.assertEqual(
            card.findChild(QLabel, "activityFeedCategory").text(),
            "RAIDS",
        )
        self.assertEqual(
            card.findChild(QLabel, "activityFeedBody").text(),
            "Raider raided with 25 viewers",
        )
        self.assertEqual(
            card.findChild(QLabel, "activityFeedAge").text(),
            "just now",
        )

    def test_engagement_feed_filters_lifecycle_and_does_not_feed_page_simulations(self) -> None:
        for phase in ("begin", "progress", "end", "end"):
            self.window.handle_twitch_activity(TwitchEvent(
                subscription_type=f"channel.poll.{phase}", version="1",
                received_at=datetime.now(timezone.utc), message_id=f"poll-{phase}",
                broadcaster_user_id="42", broadcaster_user_login="channel",
                broadcaster_user_name="Channel", transport=TwitchEventTransport.SIMULATOR,
                payload={"event": {
                    "id": "engagement-poll", "title": "Best map?", "status": "completed",
                    "broadcaster_user_id": "42",
                }},
            ))
        self.assertEqual([entry.text for entry in self.window.activity_entries], [
            "Poll completed: Best map?", "Poll created: Best map?",
        ])
        self.window.activity_filter_combo.setCurrentText("Predictions")
        self.assertEqual(self.window.activity_feed_list.count(), 0)
        self.window.activity_filter_combo.setCurrentText("Polls")
        self.assertEqual(self.window.activity_feed_list.count(), 2)
        self.assertFalse(self.window.engagement_page.sections["poll"].buttons["create"].isEnabled())

    def test_activity_age_refresh_keeps_card_identity(self) -> None:
        occurred_at = datetime(2026, 9, 27, 12, 0, tzinfo=timezone.utc)
        entry = PersistedActivity(
            category="Follows",
            text="Viewer followed",
            color="#bf94ff",
            occurred_at=occurred_at.isoformat(),
            user_id="viewer-1",
        )
        self.window.activity_entries[:] = [entry]
        self.window._sync_activity_feed()
        original_item = self.window.activity_feed_list.item(0)
        original_card = self.window.activity_feed_list.itemWidget(original_item)

        with patch.object(self.window, "_sync_activity_feed") as structural_sync:
            self.window._refresh_activity_ages(
                occurred_at + timedelta(minutes=5)
            )

        structural_sync.assert_not_called()
        self.assertIs(self.window.activity_feed_list.item(0), original_item)
        self.assertIs(
            self.window.activity_feed_list.itemWidget(original_item),
            original_card,
        )
        self.assertEqual(original_card.age_label.text(), "5m ago")
        self.assertIn("5m ago", original_item.text())

    def test_activity_age_refresh_stress_retains_100_cards(self) -> None:
        occurred_at = datetime(2026, 9, 27, 12, 0, tzinfo=timezone.utc)
        self.window.activity_entries[:] = [
            PersistedActivity(
                category="Follows",
                text=f"Viewer {index} followed",
                color="#bf94ff",
                occurred_at=(occurred_at - timedelta(minutes=index)).isoformat(),
                user_id=f"viewer-{index}",
            )
            for index in range(100)
        ]
        self.window._sync_activity_feed()
        original_cards = tuple(
            self.window.activity_feed_list.itemWidget(
                self.window.activity_feed_list.item(index)
            )
            for index in range(100)
        )

        for tick in range(2_000):
            self.window._refresh_activity_ages(
                occurred_at + timedelta(minutes=tick + 1)
            )

        self.assertEqual(self.window.activity_feed_list.count(), 100)
        self.assertEqual(len(self.window._activity_rows), 100)
        self.assertEqual(
            tuple(
                self.window.activity_feed_list.itemWidget(
                    self.window.activity_feed_list.item(index)
                )
                for index in range(100)
            ),
            original_cards,
        )

    def test_activity_structural_sync_controls_card_churn(self) -> None:
        occurred_at = datetime(2026, 9, 27, 12, 0, tzinfo=timezone.utc)
        self.window.activity_entries[:] = [
            PersistedActivity(
                category="Follows",
                text=f"Viewer {index} followed",
                color="#bf94ff",
                occurred_at=occurred_at.isoformat(),
                user_id=f"viewer-{index}",
            )
            for index in range(75)
        ]
        self.window._sync_activity_feed()
        retained_entry = self.window.activity_entries[25]
        retained_card = self.window._activity_rows[id(retained_entry)][2]

        for index in range(250):
            self.window.activity_entries.insert(
                0,
                PersistedActivity(
                    category="Raids",
                    text=f"Raider {index} raided",
                    color="#ff75e6",
                    occurred_at=occurred_at.isoformat(),
                    user_id=f"raider-{index}",
                ),
            )
            self.window.activity_entries.pop()
            self.window._sync_activity_feed()
            self.window._refresh_activity_ages(
                occurred_at + timedelta(minutes=index + 1)
            )
            if index % 25 == 0:
                self.application.processEvents()

        self.assertEqual(self.window.activity_feed_list.count(), 75)
        self.assertEqual(len(self.window._activity_rows), 75)
        self.assertNotIn(id(retained_entry), self.window._activity_rows)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual(self.window.activity_feed_list.count(), 75)
        self.assertFalse(isValid(retained_card))

    def test_activity_filter_sync_retains_cards_that_remain_visible(self) -> None:
        occurred_at = datetime(2026, 9, 27, 12, 0, tzinfo=timezone.utc)
        followed = PersistedActivity(
            "Follows", "Viewer followed", "#bf94ff", occurred_at.isoformat()
        )
        raided = PersistedActivity(
            "Raids", "Raider raided", "#ff75e6", occurred_at.isoformat()
        )
        self.window.activity_entries[:] = [followed, raided]
        self.window._sync_activity_feed()
        raid_card = self.window._activity_rows[id(raided)][2]

        self.window.activity_filter_combo.setCurrentText("Raids")

        self.assertEqual(self.window.activity_feed_list.count(), 1)
        self.assertNotIn(id(followed), self.window._activity_rows)
        self.assertIs(self.window._activity_rows[id(raided)][2], raid_card)

        self.window.activity_filter_combo.setCurrentText("All activity")

        self.assertEqual(self.window.activity_feed_list.count(), 2)
        self.assertIs(self.window._activity_rows[id(raided)][2], raid_card)

    def test_activity_age_timer_stops_before_window_teardown(self) -> None:
        self.window.activity_age_timer.start(1)
        self.assertTrue(self.window.activity_age_timer.isActive())

        self.window.close()
        self.application.processEvents()

        self.assertTrue(self.window._shutting_down)
        self.assertFalse(self.window.activity_age_timer.isActive())
        self.assertEqual(self.window._activity_rows, {})

    def test_subscription_chat_notice_enriches_without_duplicate_automation(self) -> None:
        direct = TwitchEvent(
            subscription_type="channel.subscription.message",
            version="1",
            received_at=datetime.now(timezone.utc),
            message_id="resub-1",
            broadcaster_user_id="42",
            broadcaster_user_login="channel",
            broadcaster_user_name="Channel",
            transport=TwitchEventTransport.WEBSOCKET,
            payload={
                "event": {
                    "broadcaster_user_id": "42",
                    "user_id": "viewer-1",
                    "user_login": "viewer",
                    "user_name": "Viewer",
                    "tier": "1000",
                    "message": {"text": "17 months", "emotes": []},
                    "cumulative_months": 17,
                    "duration_months": 1,
                }
            },
        )
        notice = TwitchEvent(
            subscription_type="channel.chat.notification",
            version="1",
            received_at=datetime.now(timezone.utc),
            message_id="notice-1",
            broadcaster_user_id="42",
            broadcaster_user_login="channel",
            broadcaster_user_name="Channel",
            transport=TwitchEventTransport.WEBSOCKET,
            payload={
                "event": {
                    "notice_type": "resub",
                    "broadcaster_user_id": "42",
                    "chatter_user_id": "viewer-1",
                    "chatter_user_login": "viewer",
                    "message": {"text": "17 months", "fragments": []},
                    "resub": {
                        "sub_tier": "1000",
                        "is_prime": True,
                        "is_gift": False,
                        "cumulative_months": 17,
                        "duration_months": 1,
                    },
                }
            },
        )
        handled: list[TwitchEvent] = []
        self.window.twitch_module._publish_event = handled.append

        self.window.handle_twitch_activity(direct)
        self.assertEqual(handled, [])
        self.window.handle_twitch_activity(notice)

        self.assertEqual(len(handled), 1)
        self.assertEqual(
            handled[0].subscription_type,
            "channel.subscription.message",
        )
        self.assertIs(handled[0].payload["event"]["is_prime"], True)

    def test_gift_recipient_updates_internal_state_without_subscribe_automation(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Direct subscriptions"
        )
        self.twitch_event_trigger_store.add(
            routine.routine_id,
            "channel.subscribe",
        )
        self.window.twitch_module._subscription_correlator = (
            TwitchSubscriptionEventCorrelator(wait_seconds=0)
        )
        self.window.automation_service.publish_trigger = Mock()
        self.activity_history_store.add.reset_mock()
        self.chatter_history_store.record_event.reset_mock()
        event = TwitchEvent(
            subscription_type="channel.subscribe",
            version="1",
            received_at=datetime.now(timezone.utc),
            message_id="gift-recipient-1",
            broadcaster_user_id="42",
            broadcaster_user_login="channel",
            broadcaster_user_name="Channel",
            transport=TwitchEventTransport.WEBSOCKET,
            payload={
                "event": {
                    "broadcaster_user_id": "42",
                    "user_id": "recipient-1",
                    "user_login": "recipient",
                    "user_name": "Recipient",
                    "tier": "1000",
                    "is_gift": True,
                }
            },
        )

        self.window.handle_twitch_activity(event)
        self.window._flush_twitch_subscription_automation()

        self.window.automation_service.publish_trigger.assert_not_called()
        self.activity_history_store.add.assert_called_once()
        self.chatter_history_store.record_event.assert_called_once()

    def test_twitch_event_trigger_executes_connected_routine(self) -> None:
        routine_store = self.twitch_command_trigger_store.routine_store
        routine = routine_store.add("Thank follower")
        routine_store.add_task(
            routine.routine_id,
            task_type="twitch.send_chat_message",
            name="Thank them",
            config={"message": "Thanks for following, {user.display_name}!", "as_bot": True},
        )
        self.twitch_event_trigger_store.add(
            routine.routine_id, "channel.follow"
        )
        self._mock_automation_chat_send()
        event = TwitchEvent(
            subscription_type="channel.follow",
            version="2",
            received_at=datetime.now(timezone.utc),
            message_id="follow-automation",
            broadcaster_user_id="42",
            broadcaster_user_login="channel",
            broadcaster_user_name="Channel",
            transport=TwitchEventTransport.SIMULATOR,
            payload={
                "event": {
                    "user_id": "viewer-1",
                    "user_login": "viewer",
                    "user_name": "TestViewer",
                    "broadcaster_user_name": "Channel",
                }
            },
        )

        self.window.handle_twitch_activity(event)

        self.window.twitch_service.send_message.assert_called_once_with(
            "Thanks for following, TestViewer!", as_bot=True
        )
        self.assertEqual(self.window.automation_page.history[0]["result"], "Completed")

    def test_twitch_moderation_trigger_executes_with_canonical_context(self) -> None:
        routine_store = self.twitch_command_trigger_store.routine_store
        routine = routine_store.add("Report permanent ban")
        routine_store.add_task(
            routine.routine_id,
            task_type="twitch.send_chat_message",
            name="Report moderation",
            config={
                "message": (
                    "{user.display_name} was banned by "
                    "{moderator.display_name}: {event.reason}"
                ),
                "as_bot": True,
            },
        )
        self.twitch_event_trigger_store.add(
            routine.routine_id,
            "channel.ban.permanent",
        )
        self._mock_automation_chat_send()
        event = TwitchEvent(
            subscription_type="channel.ban",
            version="1",
            received_at=datetime.now(timezone.utc),
            message_id="ban-automation",
            broadcaster_user_id="42",
            broadcaster_user_login="channel",
            broadcaster_user_name="Channel",
            transport=TwitchEventTransport.SIMULATOR,
            payload={
                "event": {
                    "user_id": "viewer-1",
                    "user_login": "viewer",
                    "user_name": "TestViewer",
                    "moderator_user_id": "mod-1",
                    "moderator_user_login": "channelmod",
                    "moderator_user_name": "ChannelMod",
                    "reason": "Repeated spam",
                    "banned_at": "2026-10-21T12:00:00Z",
                    "ends_at": "",
                    "is_permanent": True,
                }
            },
        )

        self.window.handle_twitch_activity(event)

        self.window.twitch_service.send_message.assert_called_once_with(
            "TestViewer was banned by ChannelMod: Repeated spam",
            as_bot=True,
        )
        self.assertEqual(
            self.window.automation_page.history[0]["result"],
            "Completed",
        )

    def test_obs_trigger_uses_mute_alias_and_twitch_channel_context(self) -> None:
        routine_store = self.twitch_command_trigger_store.routine_store
        routine = routine_store.add("Report mute state")
        routine_store.add_task(
            routine.routine_id,
            task_type="twitch.send_chat_message",
            name="Report status",
            config={
                "message": "Mic muted: {obs.muted} while playing {stream.category}",
                "as_bot": True,
            },
        )
        self.window.automation_page.obs_trigger_store.add(
            routine.routine_id,
            "InputMuteStateChanged",
        )
        self.window.last_channel_snapshot = ChannelSnapshotResult(
            request_id=1,
            snapshot={
                "stream": None,
                "channel": {
                    "game_name": "Science & Technology",
                    "title": "Building Streamhouse",
                },
            },
        )
        self._mock_automation_chat_send()

        self.window.module_pages["obs.workspace"].module._handle_event(
            ObsEvent(
                "InputMuteStateChanged",
                {"inputName": "Mic/Aux", "inputMuted": True},
            )
        )
        self.application.processEvents()

        self.window.twitch_service.send_message.assert_called_once_with(
            "Mic muted: true while playing Science & Technology",
            as_bot=True,
        )

    def test_stream_online_event_posts_training_notice_once(self) -> None:
        self.window.settings.ai_training_capture_enabled = True
        self.window.settings.ai_training_notice_enabled = True
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        self.window.twitch_service.send_pinned_message = Mock(
            return_value=(True, True)
        )
        self.window.settings_store.save = Mock()
        self.window.refresh_channel_snapshot = Mock()
        event = TwitchEvent(
            subscription_type="stream.online",
            version="1",
            received_at=datetime.now(timezone.utc),
            message_id="online-1",
            broadcaster_user_id="42",
            broadcaster_user_login="channel",
            broadcaster_user_name="Channel",
            transport=TwitchEventTransport.WEBSOCKET,
            payload={
                "event": {
                    "id": "stream-42",
                    "started_at": datetime.now(timezone.utc).isoformat(),
                }
            },
        )

        self.window.handle_twitch_activity(event)
        self.window.handle_twitch_activity(event)

        self.window.twitch_service.send_pinned_message.assert_called_once()
        self.assertEqual(self.window.current_memory_stream_id, "stream-42")
        self.assertEqual(
            self.window.settings.ai_training_notice_stream_id,
            "stream-42",
        )
        self.assertEqual(self.window.refresh_channel_snapshot.call_count, 2)

    def test_log_buttons_feed_the_ui(self) -> None:
        self.window.ui.testInfoButton.click()
        self.window.ui.testWarningButton.click()
        self.window.ui.testErrorButton.click()
        self.application.processEvents()

        output = self.window.ui.logOutput.toPlainText()
        self.assertIn("Developer test information message.", output)
        self.assertIn("Developer test warning message.", output)
        self.assertIn("Developer test error message.", output)

    def test_settings_are_applied_to_controls(self) -> None:
        settings = AppSettings(
            startup_page="Logs",
            log_level="WARNING",
            ui_log_limit=500,
            show_developer_tools=False,
            twitch_chat_show_timestamps=False,
            twitch_chat_font_family="Consolas",
            twitch_chat_font_size=14,
            twitch_last_ad_duration=120,
            local_ai_endpoint="http://localhost:11434",
            local_ai_model="qwen3:14b",
        )

        self.window._settings_to_controls(settings)
        self.window._apply_settings(settings)

        self.assertEqual(self.window.ui.startupPageCombo.currentText(), "Logs")
        self.assertEqual(self.window.ui.logLevelCombo.currentText(), "WARNING")
        self.assertEqual(self.window.ui.logOutput.maximumBlockCount(), 500)
        self.assertFalse(
            self.window.ui.toggleDeveloperToolsButton.isEnabled()
        )
        self.assertTrue(self.window.developer_dock.isHidden())
        self.assertFalse(self.window.ui.twitchChatTimestampCheck.isChecked())
        self.assertEqual(
            self.window.local_ai_endpoint_edit.text(),
            "http://localhost:11434",
        )
        self.assertEqual(self.window.local_ai_model_edit.text(), "qwen3:14b")
        self.assertFalse(self.window.ai_viewer_memory_check.isChecked())
        self.assertFalse(self.window.ai_memory_reasoning_check.isEnabled())
        self.assertTrue(self.window.ai_memory_reasoning_check.isChecked())
        self.assertEqual(self.window.ai_memory_threshold_spin.value(), 10)
        self.assertTrue(self.window.ai_response_decisions_check.isChecked())
        self.assertFalse(hasattr(self.window, "ai_auto_send_replies_check"))
        self.assertEqual(self.window.ai_response_max_age_spin.value(), 15)
        self.assertEqual(self.window.ai_response_interval_spin.value(), 8)
        self.assertEqual(self.window.ai_conversation_followup_spin.value(), 180)
        self.assertFalse(self.window.ai_interjections_check.isChecked())
        self.assertEqual(self.window.ai_interjection_interval_spin.value(), 300)
        self.assertEqual(self.window.ai_interjection_min_messages_spin.value(), 6)
        self.assertFalse(self.window.ai_training_capture_check.isChecked())
        self.assertTrue(self.window.ai_training_notice_check.isChecked())
        self.assertFalse(self.window.ai_training_notice_check.isEnabled())
        self.assertIn(
            "Participation is optional",
            self.window.ai_training_notice_edit.text(),
        )
        self.assertIn("quick-witted", self.window.ai_personality_edit.toPlainText())
        self.assertFalse(
            self.window.ai_allow_mild_profanity_check.isChecked()
        )
        self.assertFalse(
            self.window.ai_allow_strong_profanity_check.isChecked()
        )
        self.assertEqual(self.window.ui.twitchChatFontSizeSpin.value(), 14)
        self.assertEqual(self.window.ad_length_combo.currentData(), 120)
        self.assertEqual(
            self.window.ui.twitchChatOutput.document()
            .defaultFont()
            .pointSize(),
            14,
        )

    def test_developer_tools_toggle_opens_right_dock(self) -> None:
        self.window.show()
        self.application.processEvents()

        self.assertTrue(self.window.developer_dock.isHidden())
        self.window.ui.toggleDeveloperToolsButton.click()
        self.application.processEvents()

        self.assertTrue(self.window.developer_dock.isVisible())
        self.assertEqual(
            self.window.dockWidgetArea(self.window.developer_dock),
            Qt.DockWidgetArea.RightDockWidgetArea,
        )
        self.assertEqual(
            self.window.ui.toggleDeveloperToolsButton.text(),
            "Close Developer Tools",
        )
        self.assertEqual(self.window.ui.twitchDetailTabs.count(), 0)
        self.assertEqual(self.window.developer_dock.widget().count(), 3)

        self.window.ui.showDeveloperToolsCheck.setChecked(False)
        self.application.processEvents()
        self.assertTrue(self.window.developer_dock.isHidden())
        self.assertFalse(
            self.window.ui.toggleDeveloperToolsButton.isEnabled()
        )

    def test_twitch_simulation_updates_page_and_dashboard(self) -> None:
        self.window.ui.twitchChannelEdit.setText("TestChannel")
        self.window.ui.twitchConnectButton.click()
        self.application.processEvents()

        self.assertEqual(
            self.window.ui.twitchConnectionStatusLabel.text(),
            "Connected to #testchannel",
        )
        self.assertEqual(
            self.window.ui.twitchStatusLabel.text(),
            "Connected (#testchannel)",
        )
        self.assertTrue(
            self.window.ui.simulateTwitchMessageButton.isEnabled()
        )

        self.assertTrue(
            self.window.ui.twitchListenerUrlLabel.text().startswith(
                "http://127.0.0.1:"
            )
        )

        self.window.ui.simulationUsernameEdit.setText("viewer")
        self.window.ui.simulationMessageEdit.setText("Hello Sally!")
        self.window.ui.simulateTwitchMessageButton.click()
        self.application.processEvents()

        self.assertIn(
            "viewer: Hello Sally!",
            self.window.ui.twitchChatOutput.toPlainText().replace("\n", " "),
        )
        chat_lines = [
            line
            for line in self.window.ui.twitchChatOutput.toPlainText().splitlines()
            if line
        ]
        self.assertEqual(len(chat_lines), 1)
        self.assertTrue(chat_lines[0].endswith("viewer: Hello Sally!"))
        self.assertEqual(
            self.window.ui.twitchChatCountLabel.text(),
            "Chat",
        )
        self.assertEqual(self.window.ui.simulationMessageEdit.text(), "")

        self.window.ui.clearTwitchChatButton.click()
        self.assertIn(
            "Welcome to your channel's chat.",
            self.window.ui.twitchChatOutput.toPlainText(),
        )
        self.assertEqual(
            self.window.ui.twitchChatCountLabel.text(),
            "Chat",
        )

        self.window.ui.twitchDisconnectButton.click()
        self.application.processEvents()
        self.assertEqual(
            self.window.ui.twitchStatusLabel.text(),
            "Disconnected",
        )
        self.assertEqual(
            self.window.ui.twitchListenerUrlLabel.text(),
            "Stopped",
        )

    def test_twitch_auth_state_updates_account_row(self) -> None:
        self.assertEqual(self.window.ui.twitchChannelLabel.text(), "Your channel")

        self.window.handle_twitch_auth_changed(
            TwitchAuthState.WAITING,
            "Enter ABCDEFGH at twitch.tv/activate",
        )
        self.assertIn("ABCDEFGH", self.window.ui.twitchAccountStatusLabel.text())
        self.assertFalse(self.window.ui.twitchSignInButton.isEnabled())
        self.assertTrue(self.window.ui.twitchSignOutButton.isEnabled())

    def test_twitch_chat_empty_state_tracks_auth_and_connection(self) -> None:
        view = self.window.ui.twitchChatOutput
        self.assertEqual(
            view.toPlainText(),
            "Twitch isn't connected. Sign in to use chat.",
        )

        self.window.handle_twitch_auth_changed(
            TwitchAuthState.WAITING,
            "Enter ABCDEFGH at twitch.tv/activate",
        )
        self.assertEqual(
            view.toPlainText(),
            "Finish signing in to Twitch to use chat.",
        )

        with patch.object(self.window.twitch_service, "disconnect"):
            self.window.handle_twitch_auth_changed(
                TwitchAuthState.ERROR,
                "Twitch session expired",
            )
        self.assertEqual(
            view.toPlainText(),
            "Twitch authentication expired. Reconnect Twitch to use chat.",
        )

        self.window._last_twitch_auth_state = TwitchAuthState.SIGNED_IN
        cases = (
            (
                TwitchConnectionState.CONNECTED,
                "Welcome to your channel's chat.",
            ),
            (
                TwitchConnectionState.CONNECTING,
                "Connecting to your channel's chat…",
            ),
            (
                TwitchConnectionState.RECONNECTING,
                "Reconnecting to your channel's chat…",
            ),
            (
                TwitchConnectionState.DISCONNECTED,
                "Chat connection lost — reconnecting…",
            ),
            (
                TwitchConnectionState.ERROR,
                "Chat is temporarily unavailable. Check your Twitch connection.",
            ),
        )
        visible_states = []
        for state, expected in cases:
            with self.subTest(state=state):
                self.window.handle_twitch_status_changed(state, "channel")
                visible_states.append(view.toPlainText())
                self.assertEqual(view.toPlainText(), expected)

        self.assertFalse(
            any("connect and simulate" in text.casefold() for text in visible_states)
        )

    def test_twitch_transport_error_does_not_append_raw_detail_to_chat(self) -> None:
        view = self.window.ui.twitchChatOutput
        view.clear()
        view.append_message(
            TwitchMessage(
                username="Viewer",
                text="Keep chat clean",
                received_at=datetime.now(timezone.utc),
                message_id="message-1",
                user_id="viewer-1",
            )
        )
        self.window.twitch_chat_has_content = True
        chat_before = view.toPlainText()

        self.window.handle_twitch_error(
            "Twitch WebSocket error: TLS handshake failed"
        )

        self.assertEqual(view.toPlainText(), chat_before)
        self.assertIn("TLS handshake failed", self.window.ui.twitchErrorLabel.text())

    def test_twitch_reconnect_preserves_pending_event_correlation(self) -> None:
        self.window.twitch_module.clear_subscription_events = Mock()

        with patch.object(
            type(self.window.twitch_service.local_listener),
            "url",
            new_callable=PropertyMock,
            return_value="http://127.0.0.1:1234/eventsub",
        ):
            self.window.handle_twitch_status_changed(
                TwitchConnectionState.RECONNECTING,
                "channel",
            )

        self.window.twitch_module.clear_subscription_events.assert_not_called()
        self.assertEqual(
            self.window.ui.twitchListenerUrlLabel.text(),
            "http://127.0.0.1:1234/eventsub",
        )
        self.assertEqual(self.window.twitch_health.eventsub_state, "Reconnecting")

    def test_twitch_status_change_does_not_replace_existing_chat(self) -> None:
        view = self.window.ui.twitchChatOutput
        view.clear()
        view.append_message(
            TwitchMessage(
                username="Viewer",
                text="Keep this message",
                received_at=datetime.now(timezone.utc),
                message_id="message-1",
                user_id="viewer-1",
            )
        )
        self.window.twitch_chat_has_content = True
        self.window._last_twitch_auth_state = TwitchAuthState.SIGNED_IN

        self.window.handle_twitch_status_changed(
            TwitchConnectionState.CONNECTING,
            "channel",
        )

        self.assertIn("Keep this message", view.toPlainText())
        self.assertNotIn("reconnecting", view.toPlainText().casefold())

    def test_bot_auth_has_independent_connection_controls(self) -> None:
        self.window.twitch_bot_auth.token = Mock(
            scopes=["user:read:chat", "user:write:chat", "user:bot"],
            user_id="bot-1",
            login="testbot",
        )

        self.window.handle_twitch_bot_auth_changed(
            TwitchAuthState.SIGNED_IN,
            "testbot",
        )

        self.assertEqual(
            self.window.twitch_account_page.bot_card.status_label.text(),
            "Connected",
        )
        self.assertEqual(
            self.window.twitch_account_page.bot_card.login_label.text(),
            "@testbot",
        )
        self.assertFalse(
            self.window.twitch_account_page.bot_card.connect_button.isEnabled()
        )
        self.assertTrue(
            self.window.twitch_account_page.bot_card.disconnect_button.isEnabled()
        )

        self.window.response_decision_thread_pool.start = Mock()
        self.window.handle_twitch_message(
            TwitchMessage(
                username="testbot",
                text="A message the bot just sent",
                received_at=datetime.now(timezone.utc),
                message_id="bot-message-1",
                user_id="bot-1",
            )
        )
        self.window.response_decision_thread_pool.start.assert_not_called()

    def test_personality_language_permissions_are_saved(self) -> None:
        self.window.settings_store.save = Mock()
        self.window.ai_personality_edit.setPlainText(
            "Dry, playful, and very concise."
        )
        self.window.ai_allow_strong_profanity_check.setChecked(True)

        self.window._save_personality()

        saved = self.window.settings_store.save.call_args.args[0]
        self.assertEqual(saved.ai_personality, "Dry, playful, and very concise.")
        self.assertTrue(saved.ai_allow_mild_profanity)
        self.assertTrue(saved.ai_allow_strong_profanity)
        self.assertEqual(
            self.window.ai_personality_status_label.text(),
            "Saved locally; Streamhouse AI is currently unavailable.",
        )

    def test_signed_in_user_can_update_missing_permissions_without_sign_out(self) -> None:
        self.window.auto_upgrade_permissions = True
        self.window.twitch_auth.token = Mock(
            scopes=["user:read:chat"],
            user_id="42",
        )
        self.window.twitch_service.connect = Mock(return_value=True)
        self.window.refresh_channel_snapshot = Mock()
        self.window.twitch_auth.sign_in = Mock()

        self.window.handle_twitch_auth_changed(
            TwitchAuthState.SIGNED_IN,
            "testbot",
        )
        QTest.qWait(150)

        self.assertTrue(self.window.ui.twitchSignInButton.isEnabled())
        self.assertEqual(
            self.window.ui.twitchSignInButton.text(),
            "Update Permissions",
        )
        self.assertFalse(
            self.window.update_channel_permissions_button.isHidden()
        )
        self.window.twitch_auth.sign_in.assert_called_once_with()

        self.window.handle_twitch_auth_changed(
            TwitchAuthState.SIGNED_IN,
            "testbot",
        )
        self.application.processEvents()
        self.window.twitch_auth.sign_in.assert_called_once_with()

    def test_twitch_send_controls_follow_connection_and_clear_on_success(self) -> None:
        service, broadcaster = self._mock_manual_chat()
        self.window.handle_twitch_status_changed(
            TwitchConnectionState.CONNECTED,
            "channel",
        )
        self.window.ui.twitchSendEdit.setText("Hello Twitch")

        self.window.ui.twitchSendButton.click()
        self._wait_for_manual_chat()

        service.helix.send_chat_message.assert_called_once_with(
            "42", "42", "Hello Twitch", broadcaster,
        )
        self.assertEqual(self.window.ui.twitchSendEdit.text(), "")
        self.assertEqual(
            tuple(self.window.twitch_chat_input.history),
            ("Hello Twitch",),
        )

    def test_twitch_chat_uses_shared_variable_picker_beside_input(self) -> None:
        picker = self.window.twitch_chat_variable_picker

        self.assertIsInstance(picker, VariablePickerButton)
        self.assertIs(picker.target, self.window.ui.twitchSendEdit)
        composer = self.window.ui.twitchSendLayout.itemAt(0).widget()
        self.assertIs(picker.parentWidget(), composer)
        self.assertIs(self.window.ui.twitchSendEdit.parentWidget(), composer)
        self.assertIs(self.window.ui.twitchSendButton.parentWidget(), composer)

    def test_twitch_chat_command_suggestions_follow_registry_without_sending(self) -> None:
        store = self.twitch_command_trigger_store
        store.add("hydrate", aliases=["water"])
        external = store.save_external_command("fish", "Third-party fishing")
        store.save_external_command("hidden", enabled=False)
        service, broadcaster = self._mock_manual_chat()
        self.window.automation_service.publish_trigger = Mock()
        self.window.show_live()
        self.window.show()
        self.window.activateWindow()
        edit = self.window.ui.twitchSendEdit
        edit.setEnabled(True)  # This fixture does not connect to Twitch.
        edit.setFocus()
        self.application.processEvents()
        completer = self.window.twitch_chat_variable_picker.autocomplete
        self.assertIs(self.window.twitch_chat_input.autocomplete, completer)

        def suggestions():
            edit.clear()
            QTest.keyClicks(edit, "!")
            popup = completer.popup
            return {
                popup.item(index).text()
                for index in range(popup.count())
            }

        self.assertTrue({
            "!commands — Default", "!hydrate — Custom",
            "!water — Custom", "!fish — External",
        } <= suggestions())
        self.assertNotIn("!hidden — External", suggestions())
        store.save_external_command("fish", external.description, False, command_id=external.command_id)
        self.assertNotIn("!fish — External", suggestions())
        store.save_external_command("fish", external.description, True, command_id=external.command_id)

        edit.clear()
        QTest.keyClicks(edit, "!FI")
        self.assertEqual(completer.popup.currentItem().toolTip(), "Third-party fishing")
        QTest.keyClick(edit, Qt.Key.Key_Return)
        self.assertEqual(edit.text(), "!fish ")
        self.assertFalse(self.window.twitch_manual_chat.busy)
        service.helix.send_chat_message.assert_not_called()
        self.window.automation_service.publish_trigger.assert_not_called()
        QTest.keyClick(edit, Qt.Key.Key_Return)
        self._wait_for_manual_chat()
        service.helix.send_chat_message.assert_called_once_with("42", "42", "!fish", broadcaster)
        self.window.automation_service.publish_trigger.assert_not_called()

        self.window.chatter_history.records["viewer-1"] = ChatterRecord(
            "viewer-1", "DisplayName", "", "", user_login="actual_login",
        )
        edit.setText("Hi , welcome")
        edit.setCursorPosition(3)
        QTest.keyClicks(edit, "@DISP")
        self.assertTrue(self.window.twitch_chat_input.helper_visible)
        self.assertEqual(completer.popup.currentItem().text(), "@actual_login — DisplayName")
        QTest.keyClick(edit, Qt.Key.Key_Tab)
        self.assertEqual(edit.text(), "Hi @actual_login, welcome")
        self.assertFalse(self.window.twitch_manual_chat.busy)
        service.helix.send_chat_message.assert_called_once()

    def test_twitch_chat_highlights_broadcaster_mentions_only_when_enabled(self) -> None:
        window = self.window
        window.twitch_auth.token = TwitchToken("access", "refresh", 999, [], "channel", "streamer")
        window.settings.ai_response_decisions_enabled = False
        self.assertTrue(window.highlight_broadcaster_mentions_check.isChecked())

        def receive(text, message_id, broadcaster="channel"):
            window.handle_twitch_message(TwitchMessage(
                "Viewer", text, datetime.now(timezone.utc),
                message_id=message_id,
                broadcaster_user_id=broadcaster,
                broadcaster_user_name="DisplayName",
                color="#123456",
            ))

        receive("Hi @DISPLAYNAME! https://example.test/link", "highlighted")
        receive("Hi @streamer2", "similar")
        receive("Hi @streamer", "wrong-channel", "another")
        window.highlight_broadcaster_mentions_check.setChecked(False)
        window.settings = window._settings_from_controls()
        self.assertFalse(window.settings.twitch_chat_highlight_broadcaster_mentions)
        receive("Hi @streamer", "disabled")
        html = window.ui.twitchChatOutput.toHtml()
        self.assertEqual(html.count("chat-message broadcaster-mention"), 1)
        self.assertIn("broadcaster-mention' data-entry-id='message-highlighted'", html)
        self.assertIn("color:#123456", html)
        self.assertIn("href='https://example.test/link'", html)

    def _mock_manual_chat(self):
        service = self.window.twitch_service
        service.auth = self.window.twitch_auth
        broadcaster = TwitchToken("fixture", "fixture-refresh", 9999999999, [], "42")
        service.auth.token = broadcaster
        service.bot_auth.token = TwitchToken("bot", "bot-refresh", 9999999999, [], "43")
        service.broadcaster_user_id = "42"
        service.channel = "channel"
        service.state = TwitchConnectionState.CONNECTED
        service.helix.send_chat_message = Mock(return_value="sent-message")
        return service, broadcaster

    def _wait_for_manual_chat(self) -> None:
        deadline = monotonic() + 3
        while self.window.twitch_manual_chat.busy and monotonic() < deadline:
            QTest.qWait(10)
        self.assertFalse(self.window.twitch_manual_chat.busy)

    def test_manual_chat_helix_wait_does_not_block_qt(self) -> None:
        service, _token = self._mock_manual_chat()
        entered, release, finished = Event(), Event(), Event()
        gui_marker = []

        def held_helix(*_args):
            entered.set()
            try:
                if not release.wait(3):
                    raise TimeoutError("test gate elapsed")
                return "sent-message"
            finally:
                finished.set()

        service.helix.send_chat_message.side_effect = held_helix
        self.window.ui.twitchSendEdit.setText("Slow message")
        try:
            QTimer.singleShot(0, lambda: gui_marker.append(not finished.is_set()))
            self.window.send_twitch_message()
            self.assertTrue(entered.wait(0.5))
            self.application.processEvents()
            self.assertEqual(gui_marker, [True])
            self.assertFalse(finished.is_set())
        finally:
            release.set()
        self._wait_for_manual_chat()

    def test_twitch_chat_renders_variables_only_for_outbound_message(self) -> None:
        service, broadcaster = self._mock_manual_chat()
        self.window.variable_registry.render = Mock(
            return_value="Live for 01:23:45"
        )
        authored = "Live for {hub.uptime}"
        self.window.ui.twitchSendEdit.setText(authored)

        self.window.send_twitch_message()
        self._wait_for_manual_chat()

        self.window.variable_registry.render.assert_called_once_with(authored, {})
        service.helix.send_chat_message.assert_called_once_with(
            "42", "42", "Live for 01:23:45", broadcaster,
        )
        self.assertEqual(tuple(self.window.twitch_chat_input.history), (authored,))
        self.assertEqual(self.window.ui.twitchSendEdit.text(), "")

    def test_twitch_chat_send_failure_preserves_authored_variable_text(self) -> None:
        service, _token = self._mock_manual_chat()
        service.helix.send_chat_message.side_effect = TimeoutError("mocked timeout")
        self.window.variable_registry.render = Mock(return_value="Live for now")
        authored = "Live for {hub.uptime}"
        self.window.ui.twitchSendEdit.setText(authored)

        self.window.send_twitch_message()
        self._wait_for_manual_chat()

        self.assertEqual(self.window.ui.twitchSendEdit.text(), authored)
        self.assertEqual(tuple(self.window.twitch_chat_input.history), ())
        self.assertIn("Could not send Twitch message: mocked timeout", self.window.ui.twitchErrorLabel.text())
        self.assertEqual(service.helix.send_chat_message.call_count, 1)

    def test_twitch_chat_me_and_bang_messages_keep_normal_send_path(self) -> None:
        service, broadcaster = self._mock_manual_chat()
        self.window.variable_registry.render = Mock(
            side_effect=("/me live for 01:23:45", "!uptime 01:23:45")
        )
        self.window._start_twitch_slash_action = Mock(return_value=True)

        self.window.ui.twitchSendEdit.setText("/me live for {hub.uptime}")
        self.window.send_twitch_message()
        self._wait_for_manual_chat()
        self.window.ui.twitchSendEdit.setText("!uptime {hub.uptime}")
        self.window.send_twitch_message()
        self._wait_for_manual_chat()

        self.assertEqual(
            service.helix.send_chat_message.call_args_list,
            [
                unittest.mock.call("42", "42", "/me live for 01:23:45", broadcaster),
                unittest.mock.call("42", "42", "!uptime 01:23:45", broadcaster),
            ],
        )
        self.window._start_twitch_slash_action.assert_not_called()

    def test_manual_chat_rapid_activation_does_not_duplicate_or_clear_newer_draft(self) -> None:
        service, _token = self._mock_manual_chat()
        self.window.handle_twitch_status_changed(TwitchConnectionState.CONNECTED, "channel")
        entered, release = Event(), Event()

        def held_first(_channel, _sender, text, _token):
            if text == "first":
                entered.set()
                if not release.wait(3):
                    raise TimeoutError("test gate elapsed")
            return "sent"

        service.helix.send_chat_message.side_effect = held_first
        edit = self.window.ui.twitchSendEdit
        edit.setText("first")
        try:
            self.window.send_twitch_message()
            self.assertTrue(entered.wait(1))
            self.assertFalse(self.window.ui.twitchSendButton.isEnabled())
            self.assertTrue(edit.isEnabled())
            edit.returnPressed.emit()
            edit.setText("second")
            edit.returnPressed.emit()
            self.assertEqual(service.helix.send_chat_message.call_count, 1)
        finally:
            release.set()
        self._wait_for_manual_chat()
        self.assertEqual(edit.text(), "second")
        self.assertTrue(self.window.ui.twitchSendButton.isEnabled())
        self.window.send_twitch_message()
        self._wait_for_manual_chat()
        self.assertEqual([call.args[2] for call in service.helix.send_chat_message.call_args_list], ["first", "second"])
        self.assertEqual(tuple(self.window.twitch_chat_input.history), ("first", "second"))

    def test_manual_chat_follows_earlier_slash_action(self) -> None:
        service, _token = self._mock_manual_chat()
        self.window.slash_action_thread_pool.start = Mock()
        edit = self.window.ui.twitchSendEdit
        edit.setText("/clear")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.window.send_twitch_message()
        slash = self.window.slash_action_thread_pool.start.call_args.args[0]
        edit.setText("after slash")
        self.window.send_twitch_message()
        service.helix.send_chat_message.assert_not_called()
        self.assertTrue(self.window.twitch_manual_chat.busy)

        self.window._finish_twitch_slash_action(slash, slash.request, True, "", "")
        self._wait_for_manual_chat()
        self.assertEqual(service.helix.send_chat_message.call_args.args[2], "after slash")
        self.assertEqual(tuple(self.window.twitch_chat_input.history), ("/clear", "after slash"))

    def test_manual_chat_ignores_late_results_after_account_change_or_reconnect(self) -> None:
        for transition in ("account", "reconnect"):
            with self.subTest(transition=transition):
                service, _token = self._mock_manual_chat()
                entered, release = Event(), Event()

                def held_send(*_args):
                    entered.set()
                    if not release.wait(3):
                        raise TimeoutError("test gate elapsed")
                    if transition == "account":
                        raise ValueError("stale error")
                    return "sent"

                service.helix.send_chat_message.side_effect = held_send
                edit = self.window.ui.twitchSendEdit
                edit.setText("old draft")
                try:
                    self.window.send_twitch_message()
                    self.assertTrue(entered.wait(1))
                    if transition == "account":
                        service.auth.token = TwitchToken("new", "new-refresh", 9999999999, [], "99")
                    else:
                        service._set_state(TwitchConnectionState.DISCONNECTED)
                        service._set_state(TwitchConnectionState.CONNECTED)
                    edit.setText("new draft")
                    self.window.ui.twitchErrorLabel.setText("current status")
                finally:
                    release.set()
                self._wait_for_manual_chat()
                self.assertEqual(edit.text(), "new draft")
                self.assertEqual(self.window.ui.twitchErrorLabel.text(), "current status")
                self.assertEqual(tuple(self.window.twitch_chat_input.history), ())
                self.assertEqual(service.helix.send_chat_message.call_count, 1)

    def test_manual_chat_cannot_start_deferred_send_after_disconnect(self) -> None:
        service, _token = self._mock_manual_chat()
        pending_slash = Mock()
        self.window._slash_action_workers.add(pending_slash)
        edit = self.window.ui.twitchSendEdit
        edit.setText("unsent")
        self.window.send_twitch_message()
        service._set_state(TwitchConnectionState.DISCONNECTED)
        self.window._slash_action_workers.clear()
        self.window.twitch_manual_chat.start_pending()
        self._wait_for_manual_chat()
        service.helix.send_chat_message.assert_not_called()
        self.assertEqual(edit.text(), "unsent")

    def test_deferred_manual_chat_uses_renewed_token_for_same_sender(self) -> None:
        service, _token = self._mock_manual_chat()
        pending_slash = Mock()
        self.window._slash_action_workers.add(pending_slash)
        self.window.ui.twitchSendEdit.setText("same sender")
        self.window.send_twitch_message()
        renewed = TwitchToken("renewed", "rotated", 9999999999, [], "42")
        service.auth.token = renewed
        self.window._slash_action_workers.clear()
        self.window.twitch_manual_chat.start_pending()
        self._wait_for_manual_chat()
        service.helix.send_chat_message.assert_called_once_with("42", "42", "same sender", renewed)

    def test_manual_chat_shutdown_cancels_send_deferred_behind_slash(self) -> None:
        service, _token = self._mock_manual_chat()
        self.window._slash_action_workers.add(Mock())
        edit = self.window.ui.twitchSendEdit
        edit.setText("not started")
        self.window.send_twitch_message()
        sender = self.window.twitch_manual_chat
        self.assertTrue(sender.busy)
        self.window.close()
        sender.start_pending()
        self.assertFalse(sender.busy)
        service.helix.send_chat_message.assert_not_called()

    def test_manual_chat_shutdown_does_not_wait_for_helix_or_deliver_to_destroyed_composer(self) -> None:
        service, _token = self._mock_manual_chat()
        entered, release, returned = Event(), Event(), Event()

        def held_send(*_args):
            entered.set()
            try:
                if not release.wait(5):
                    raise TimeoutError("test gate elapsed")
                return "sent"
            finally:
                returned.set()

        service.helix.send_chat_message.side_effect = held_send
        sender = self.window.twitch_manual_chat
        self.window.ui.twitchSendEdit.setText("pending")
        try:
            self.window.send_twitch_message()
            self.assertTrue(entered.wait(1))
            self._dispose_window(self.window)
            self.assertFalse(returned.is_set())
            self.assertFalse(isValid(sender))
        finally:
            release.set()
        self.assertTrue(returned.wait(1))
        self.application.processEvents()
        self.assertEqual(service.helix.send_chat_message.call_count, 1)

    def test_twitch_slash_action_receives_rendered_variables(self) -> None:
        self.window.variable_registry.render = Mock(
            return_value="/ban viewer spam"
        )
        self.window._start_twitch_slash_action = Mock(return_value=True)
        authored = "/ban {custom.target} spam"
        self.window.ui.twitchSendEdit.setText(authored)

        self.window.send_twitch_message()

        self.window._start_twitch_slash_action.assert_called_once_with(
            "/ban viewer spam"
        )
        self.assertEqual(tuple(self.window.twitch_chat_input.history), (authored,))
        self.assertEqual(self.window.ui.twitchSendEdit.text(), "")

    def test_unknown_slash_command_is_not_sent_as_raw_chat(self) -> None:
        service, _token = self._mock_manual_chat()
        self.window.ui.twitchSendEdit.setText("/unsupported viewer")

        self.window.send_twitch_message()

        self.assertFalse(self.window.twitch_manual_chat.busy)
        service.helix.send_chat_message.assert_not_called()
        self.assertIn(
            "Unsupported Twitch slash command",
            self.window.ui.twitchErrorLabel.text(),
        )
        self.assertEqual(
            self.window.ui.twitchSendEdit.text(),
            "/unsupported viewer",
        )

    def test_accepted_slash_action_clears_input_without_sending_raw_chat(self) -> None:
        service, _token = self._mock_manual_chat()
        self.window._start_twitch_slash_action = Mock(return_value=True)
        self.window.ui.twitchSendEdit.setText("/ban viewer spam")

        self.window.send_twitch_message()

        self.window._start_twitch_slash_action.assert_called_once_with(
            "/ban viewer spam"
        )
        self.assertFalse(self.window.twitch_manual_chat.busy)
        service.helix.send_chat_message.assert_not_called()
        self.assertEqual(self.window.ui.twitchSendEdit.text(), "")

    def test_slash_action_requires_confirmation_and_starts_worker(self) -> None:
        self.window.slash_action_thread_pool.start = Mock()
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            accepted = self.window._start_twitch_slash_action(
                "/timeout viewer 30 spam"
            )

        self.assertTrue(accepted)
        worker = self.window.slash_action_thread_pool.start.call_args.args[0]
        self.assertIn(worker, self.window._slash_action_workers)
        self.assertEqual(worker.request.action, "timeout")
        self.assertEqual(worker.request.user_reference, "viewer")
        self.assertEqual(worker.request.duration, 30)

    def test_harmless_slash_action_starts_worker_without_confirmation(self) -> None:
        self.window.slash_action_thread_pool.start = Mock()
        with patch.object(QMessageBox, "question") as question:
            accepted = self.window._start_twitch_slash_action("/slow 15")

        self.assertTrue(accepted)
        question.assert_not_called()
        worker = self.window.slash_action_thread_pool.start.call_args.args[0]
        self.assertEqual(worker.request.action, "slow")
        self.assertEqual(worker.request.duration, 15)

    def test_chatter_role_menu_uses_shared_async_action_with_stable_id(self) -> None:
        self.window.twitch_auth.token = TwitchToken(
            "access",
            "refresh",
            999,
            ["channel:manage:moderators", "channel:manage:vips"],
            user_id="channel-1",
        )
        self.window.twitch_service.broadcaster_user_id = "channel-1"
        self.window.slash_action_thread_pool.start = Mock()

        menu = self.window._build_chatter_context_menu(
            "viewer-1", "Viewer", ""
        )
        self.assertIsNotNone(menu)
        role_menu = next(
            action.menu()
            for action in menu.actions()  # type: ignore[union-attr]
            if action.text() == "Channel role"
        )
        vip_action = next(
            action for action in role_menu.actions() if action.text() == "Add VIP"
        )
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            vip_action.trigger()

        worker = self.window.slash_action_thread_pool.start.call_args.args[0]
        self.assertEqual(worker.request.action, "vip")
        self.assertEqual(worker.request.user_id, "viewer-1")
        self.assertEqual(worker.request.user_reference, "Viewer")

    def test_twitch_status_is_shown_in_bottom_status_bar(self) -> None:
        self.window.handle_twitch_status_changed(
            TwitchConnectionState.CONNECTED,
            "mychannel",
        )

        self.assertEqual(
            self.window.twitch_status_bar_label.text(),
            "Twitch: Connected to #mychannel",
        )

    def test_twitch_account_setup_is_module_owned_not_on_connections(self) -> None:
        self.window.show_connections()

        self.assertIs(
            self.window.ui.mainStack.currentWidget(),
            self.window.connections_page,
        )
        self.assertTrue(self.window.twitch_connections_group.isHidden())
        self.assertFalse(
            self.window.connections_content_layout.indexOf(
                self.window.twitch_connections_group
            )
            >= 0
        )
        self.window.show_twitch()
        self.assertIs(
            self.window.channel_tabs.currentWidget(),
            self.window.twitch_account_page,
        )
        self.assertIs(
            self.window.live_workspace.docks["twitch.chatters"].widget(),
            self.window.chatter_list.parentWidget(),
        )
        self.assertIs(
            self.window.live_workspace.docks["twitch.activity"].widget(),
            self.window.activity_panel,
        )

    def test_twitch_account_page_shows_accounts_without_secrets(self) -> None:
        secret = "token-that-must-not-appear"
        self.window.twitch_auth.token = Mock(
            scopes=list(TWITCH_SCOPES),
            user_id="broadcaster-1",
            login="streamer",
            expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).timestamp(),
            access_token=secret,
        )
        self.window.twitch_bot_auth.token = Mock(
            scopes=list(TWITCH_BOT_SCOPES),
            user_id="bot-1",
            login="helperbot",
            access_token=secret,
        )
        self.window._last_twitch_auth_state = TwitchAuthState.SIGNED_IN
        self.window._last_twitch_bot_auth_state = TwitchAuthState.SIGNED_IN
        self.window.handle_twitch_auth_changed(
            TwitchAuthState.SIGNED_IN,
            "streamer",
        )
        self.window.handle_twitch_bot_auth_changed(
            TwitchAuthState.SIGNED_IN,
            "helperbot",
        )
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        self.window.handle_twitch_status_changed(
            TwitchConnectionState.CONNECTED,
            "streamer",
        )
        self.window.handle_twitch_transport_health_changed(
            TwitchTransportHealth(
                chat=TwitchConnectionState.CONNECTED,
                eventsub=TwitchConnectionState.CONNECTED,
                chat_accounts=frozenset({"main", "bot"}),
            )
        )

        self.assertEqual(
            self.window.twitch_account_page.main_card.status_label.text(),
            "Connected",
        )
        self.assertEqual(
            self.window.twitch_account_page.bot_card.status_label.text(),
            "Connected",
        )
        self.assertEqual(
            self.window.twitch_account_page.main_card.connection_health.status(
                "EventSub"
            ),
            "Connected",
        )
        self.assertEqual(
            self.window.twitch_account_page.bot_card.connection_health.status("Chat"),
            "Connected",
        )
        self.assertEqual(
            self.window.twitch_account_page.main_card.connection_health.status("Chat"),
            "Connected",
        )
        visible_text = " ".join(
            child.text()
            for child in self.window.twitch_account_page.findChildren(QLabel)
        )
        self.assertNotIn(secret, visible_text)
        self.assertTrue(
            self.window.twitch_account_page.main_card.disconnect_button.isEnabled()
        )
        self.assertTrue(
            self.window.twitch_account_page.bot_card.disconnect_button.isEnabled()
        )

    def test_twitch_health_distinguishes_missing_scopes_and_disconnected_service(self) -> None:
        self.window.twitch_auth.token = Mock(
            scopes=[],
            user_id="broadcaster-1",
            login="streamer",
            expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).timestamp(),
        )
        self.window._last_twitch_auth_state = TwitchAuthState.SIGNED_IN
        self.window.handle_twitch_auth_changed(
            TwitchAuthState.SIGNED_IN,
            "streamer",
        )

        self.assertEqual(
            self.window.ui.twitchAccountStatusLabel.text(),
            "@streamer — Needs authorization",
        )
        self.assertEqual(self.window.health_auth_label.text(), "Needs Authorization")
        self.assertTrue(
            self.window.health_permissions_label.text().startswith("Missing Scope")
        )
        self.assertIn(
            "Broadcaster:",
            self.window.health_permissions_label.toolTip(),
        )

        self.window.twitch_auth.token.scopes = list(TWITCH_SCOPES)
        self.window.twitch_service.state = TwitchConnectionState.DISCONNECTED
        self.window._refresh_twitch_health()
        self.assertEqual(self.window.health_chat_label.text(), "Disconnected")
        self.assertEqual(self.window.health_eventsub_label.text(), "Disconnected")

    def test_channel_points_and_commands_columns_are_user_resizable(self) -> None:
        for table in (
            self.window.channel_points_page.table,
            self.window.twitch_commands_table,
        ):
            header = table.horizontalHeader()
            for column in range(table.columnCount()):
                self.assertEqual(
                    header.sectionResizeMode(column),
                    QHeaderView.ResizeMode.Interactive,
                )

    def test_history_and_analytics_tables_prioritize_identifying_text(self) -> None:
        history_header = self.window.automation_page.history_table.horizontalHeader()
        self.assertEqual(
            history_header.sectionResizeMode(1),
            QHeaderView.ResizeMode.Stretch,
        )
        self.assertEqual(
            history_header.sectionResizeMode(2),
            QHeaderView.ResizeMode.Stretch,
        )
        for column in (0, 3, 4):
            self.assertEqual(
                history_header.sectionResizeMode(column),
                QHeaderView.ResizeMode.ResizeToContents,
            )

        viewers_header = self.window.analytics_viewers_table.horizontalHeader()
        self.assertEqual(
            viewers_header.sectionResizeMode(0),
            QHeaderView.ResizeMode.Stretch,
        )
        for column in (1, 2, 3, 4):
            self.assertEqual(
                viewers_header.sectionResizeMode(column),
                QHeaderView.ResizeMode.ResizeToContents,
            )

    def test_obs_connection_is_module_owned_and_saves_automatically(self) -> None:
        page = self.window.module_pages["obs.workspace"]
        self.assertFalse(hasattr(self.window, "obs_connection_group"))
        page.module.save_connection = Mock()
        page._save_timer.setInterval(0)
        page.host_edit.setText("192.168.1.50")
        self.application.processEvents()
        page.module.save_connection.assert_called_once()
        config, _password = page.module.save_connection.call_args.args
        self.assertEqual(config.host, "192.168.1.50")

    def test_obs_catalog_precedes_enabled_main_window_ui(self) -> None:
        provider = self.window.trigger_provider_registry.get("obs.automation")

        self.assertIsNotNone(provider)
        self.assertIs(self.window.automation_page.obs_provider, provider)
        self.assertEqual(
            self.window.module_registry.status(OBS_MODULE_ID).lifecycle,
            ModuleLifecycle.STARTED,
        )
        self.assertIn("obs.workspace", self.window.module_pages)
        self.assertEqual(
            [
                item.provider_id
                for item in self.window.trigger_provider_registry.contributions()
            ],
            ["obs.automation", "twitch.automation"],
        )
        self.assertIn("twitch.workspace", self.window.module_pages)
        self.assertEqual(
            self.window.module_navigation_buttons["twitch.workspace"].text(),
            "Twitch",
        )
        self.assertIs(
            self.window.module_pages["twitch.workspace"],
            self.window.ui.twitchPage,
        )
        self.assertIn(
            "twitch.commands",
            self.window.automation_page.contributed_pages,
        )

    def test_disabled_obs_catalog_precedes_main_window_ui_without_runtime(self) -> None:
        provider = self.window.trigger_provider_registry.get("obs.automation")

        self.assertIsNotNone(provider)
        self.assertIs(self.window.automation_page.obs_provider, provider)
        self.assertEqual(
            self.window.module_registry.status(OBS_MODULE_ID).lifecycle,
            ModuleLifecycle.DISABLED,
        )
        self.assertFalse(self.obs_module._runtime_available)
        self.assertNotIn("obs.workspace", self.window.module_pages)
        self.assertIn(
            "obs.set_program_scene",
            self.window.task_registry.registered_types(),
        )
        self.assertFalse(provider.current_availability().available)

    def test_disabled_twitch_catalog_precedes_main_window_ui_without_runtime(self) -> None:
        provider = self.window.trigger_provider_registry.get("twitch.automation")

        self.assertIsNotNone(provider)
        self.assertIs(provider.store, self.window.twitch_event_trigger_store)
        self.assertEqual(
            self.window.module_registry.status(TWITCH_MODULE_ID).lifecycle,
            ModuleLifecycle.DISABLED,
        )
        self.assertFalse(provider.current_availability().available)
        self.assertIsNotNone(
            self.window.task_registry.metadata("twitch.send_chat_message")
        )
        self.assertEqual(
            self.window.task_registry.availability("twitch.send_chat_message"),
            (False, "The Twitch module is disabled or unavailable."),
        )
        variable = self.window.variable_registry.resolve(
            "user.display_name",
            {"user.display_name": "TestViewer"},
        )
        self.assertIsNotNone(variable)
        self.assertFalse(variable.available)
        self.assertFalse(self.window.auth_maintenance_timer.isActive())
        self.assertFalse(self.window.channel_snapshot_timer.isActive())
        self.assertFalse(self.window.stream_overview_timer.isActive())
        self.assertFalse(self.window.twitch_subscription_correlation_timer.isActive())
        self.assertNotIn("twitch.workspace", self.window.module_pages)
        self.assertIn(
            "twitch.commands",
            self.window.automation_page.contributed_pages,
        )
        commands_page = self.window.automation_page.contributed_pages[
            "twitch.commands"
        ]
        self.assertFalse(commands_page.property("provider_available"))
        self.assertIn(
            "disabled",
            self.window.twitch_commands_availability_label.text().casefold(),
        )
        self.assertEqual(
            self.window.automation_page.tabs.tabText(
                self.window.automation_page.tabs.indexOf(self.window.counters_page)
            ),
            "Counters",
        )
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Disabled Twitch provider"
        )
        task = self.twitch_command_trigger_store.routine_store.add_task(
            routine.routine_id,
            task_type="twitch.send_chat_message",
            name="Send message",
            config={"message": "Hello", "as_bot": True},
        )
        trigger = self.window.twitch_event_trigger_store.add(
            routine.routine_id,
            "channel.follow",
        )
        card = self.window.automation_page._task_card_content(task)
        self.assertTrue(any("unavailable" in issue for issue in card.issues))
        self.assertIsNotNone(
            self.window.twitch_event_trigger_store.get(trigger.trigger_id)
        )
        self.assertIn("channel.follow", provider.event_types)

    def test_automation_page_still_rejects_missing_obs_catalog(self) -> None:
        with self.assertRaisesRegex(ValueError, "OBS trigger provider catalog"):
            AutomationPage(
                self.twitch_command_trigger_store.routine_store,
                self.twitch_command_trigger_store,
                self.twitch_event_trigger_store,
                self.window.core_trigger_store,
                self.window.music_trigger_store,
                self.window.task_registry,
                self.window.automation_service,
                trigger_provider_registry=TriggerProviderRegistry(),
            )

    def test_disabled_obs_provider_preserves_cards_as_unavailable(self) -> None:
        routine_store = self.twitch_command_trigger_store.routine_store
        routine = routine_store.add("Disabled OBS provider")
        task = routine_store.add_task(
            routine.routine_id,
            task_type="obs.set_program_scene",
            name="Change scene",
            config={"scene": "Gameplay"},
        )
        trigger = self.window.automation_page.obs_trigger_store.add(
            routine.routine_id,
            "CurrentProgramSceneChanged",
        )
        module = self.window.module_pages["obs.workspace"].module

        module._runtime_available = False
        task_content = self.window.automation_page._task_card_content(task)
        trigger_content = self.window.automation_page._obs_trigger_card_content(trigger)
        self.assertTrue(any("unavailable" in issue for issue in task_content.issues))
        self.assertTrue(any("unavailable" in issue for issue in trigger_content.issues))
        self.assertIsNotNone(routine_store.get(routine.routine_id))
        self.assertIsNotNone(
            self.window.automation_page.obs_trigger_store.get(trigger.trigger_id)
        )

        module._runtime_available = True
        self.assertEqual(
            self.window.automation_page._task_card_content(task).issues,
            (),
        )
        self.assertEqual(
            self.window.automation_page._obs_trigger_card_content(trigger).issues,
            (),
        )

    def test_optional_music_player_connection_is_discovered_and_user_controlled(self) -> None:
        layout = self.window.connections_content_layout
        self.assertGreaterEqual(layout.indexOf(self.window.music_player_connection_group), 0)
        self.assertFalse(hasattr(self.window, "music_player_port_spin"))
        self.assertFalse(hasattr(self.window, "music_player_token_edit"))
        self.assertEqual(
            self.window.music_player_endpoint_label.text(),
            "Not discovered",
        )
        self.window.music_player_config_store.save = Mock()
        self.window.music_player_service.configure = Mock()
        self.window.music_player_service.connect_to_player = Mock(return_value=True)
        self.window.music_player_auto_connect_check.setChecked(True)
        self.window.music_player_config_store.save.reset_mock()
        self.window.music_player_service.configure.reset_mock()
        self.window.music_player_service.connect_to_player.reset_mock()

        self.window._refresh_and_connect_music_player()

        (config,) = self.window.music_player_config_store.save.call_args.args
        self.assertTrue(config.auto_connect)
        self.window.music_player_service.configure.assert_called_once_with(config)
        self.window.music_player_service.connect_to_player.assert_called_once_with()

        self.window.music_player_service._connection_info = Mock(
            endpoint="127.0.0.1:54321"
        )
        self.window._handle_music_player_status_changed(
            MusicConnectionState.CONNECTED,
            "Connected",
        )
        self.assertEqual(self.window.music_player_status_label.text(), "Connected")
        self.assertEqual(
            self.window.music_player_endpoint_label.text(),
            "127.0.0.1:54321",
        )
        self.assertFalse(self.window.music_player_connect_button.isEnabled())
        self.assertTrue(self.window.music_player_disconnect_button.isEnabled())

    def test_variables_page_refreshes_when_music_state_changes(self) -> None:
        page = self.window.automation_page.variables_page
        page.refresh = Mock()
        page.refresh_values = Mock()

        self.window.music_player_service.playback_state_changed.emit(object())

        page.refresh_values.assert_called_once_with()
        page.refresh.assert_not_called()

    def test_automation_page_refresh_uses_incremental_variable_refresh(self) -> None:
        variables_page = self.window.automation_page.variables_page
        variables_page.refresh = Mock()
        variables_page.refresh_values = Mock()

        self.window.automation_page.refresh()

        variables_page.refresh_values.assert_called_once_with()
        variables_page.refresh.assert_not_called()

    def test_music_service_event_reaches_normal_automation_dispatch(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Now playing"
        )
        trigger = self.window.music_trigger_store.add(
            routine.routine_id,
            MUSIC_EVENT_TRACK_CHANGED,
        )
        execution = Mock(succeeded=True, handled=True)
        self.window.automation_service.publish_trigger = Mock(
            return_value=execution
        )
        self.window.automation_page.record_execution = Mock()

        self.window.music_player_service.automation_event.emit(
            MusicPlayerEvent(
                MUSIC_EVENT_TRACK_CHANGED,
                {
                    "__music_event_snapshot__": "true",
                    "music.title": "Signal Song",
                    "music.artist": "Signal Artist",
                },
            )
        )

        self.window.automation_service.publish_trigger.assert_called_once()
        published = self.window.automation_service.publish_trigger.call_args.args[0]
        self.assertEqual(published.trigger_id, trigger.trigger_id)
        self.assertEqual(published.context["music.title"], "Signal Song")

    def test_music_task_failure_logs_safe_execution_identifiers_and_detail(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Update OBS"
        )
        trigger = self.window.music_trigger_store.add(
            routine.routine_id,
            MUSIC_EVENT_TRACK_CHANGED,
        )
        execution = AutomationExecutionResult(
            event_id="music-event",
            trigger_id=trigger.trigger_id,
            routine_results=(
                RoutineExecutionResult(
                    routine_id=routine.routine_id,
                    succeeded=False,
                    task_results=(
                        TaskExecutionResult(
                            task_id="obs-task",
                            task_type="obs.set_text_source",
                            succeeded=False,
                            detail="OBS is not connected. token=unsafe-value",
                        ),
                    ),
                    detail="Routine stopped after a failed task.",
                    queue_id=DEFAULT_AUTOMATION_QUEUE_ID,
                ),
            ),
        )
        self.window.automation_service.publish_trigger = Mock(return_value=execution)
        self.window.automation_page.record_execution = Mock()

        with patch.object(Logger, "warning") as warning:
            self.window.music_player_service.automation_event.emit(
                MusicPlayerEvent(
                    MUSIC_EVENT_TRACK_CHANGED,
                    {
                        "__music_event_snapshot__": "true",
                        "music.title": "Signal Song",
                    },
                )
            )

        message = warning.call_args.args[0]
        self.assertIn(f'trigger_id="{trigger.trigger_id}"', message)
        self.assertIn(f'routine_id="{routine.routine_id}"', message)
        self.assertIn(f'queue_id="{DEFAULT_AUTOMATION_QUEUE_ID}"', message)
        self.assertIn('task_id="obs-task"', message)
        self.assertIn('task_type="obs.set_text_source"', message)
        self.assertIn("OBS is not connected.", message)
        self.assertIn("<REDACTED>", message)
        self.assertNotIn("unsafe-value", message)
        self.assertNotIn("Signal Song", message)

    def test_connections_body_scrolls_when_its_visible_content_does_not_fit(self) -> None:
        scroll = self.window.connections_scroll_area
        content = self.window.connections_content
        page_layout = self.window.connections_page.layout()

        self.assertIs(
            page_layout.itemAt(0).widget(),
            self.window.connections_page_header,
        )
        self.assertIs(page_layout.itemAt(1).widget(), scroll)
        self.assertTrue(scroll.widgetResizable())
        self.assertIs(scroll.widget(), content)
        self.assertEqual(
            scroll.horizontalScrollBarPolicy(),
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
        )
        self.assertEqual(
            content.sizePolicy().horizontalPolicy(),
            QSizePolicy.Policy.Ignored,
        )
        self.assertEqual(
            content.sizePolicy().verticalPolicy(),
            QSizePolicy.Policy.Minimum,
        )

        self.window.show_connections()
        self.window.show()
        self.window.resize(1000, 800)
        self.application.processEvents()

        music = self.window.music_player_connection_group
        self.assertTrue(music.isVisible())
        self.assertTrue(self.window.twitch_connections_group.isHidden())
        # Constrain the viewport below the visible Music Player group's minimum.
        # Resizing the top-level window alone need not cause this small page to overflow.
        maximum_height = scroll.maximumHeight()
        scroll.setMaximumHeight(music.minimumSizeHint().height() // 2)
        self.application.processEvents()
        self.assertLess(scroll.viewport().height(), content.minimumSizeHint().height())
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        self.assertGreaterEqual(music.height(), music.minimumSizeHint().height())

        scroll.setMaximumHeight(maximum_height)
        self.application.processEvents()
        self.assertEqual(scroll.verticalScrollBar().maximum(), 0)

    def test_connections_body_scrolls_instead_of_compressing_health_rows(self) -> None:
        # Twitch health is owned by Twitch > Account, not by the Connections shell.
        self.window.show_twitch()
        self.window.show()
        self.application.processEvents()
        page = self.window.twitch_account_page
        self.assertIs(self.window.channel_tabs.currentWidget(), page)
        scroll = page.findChild(QScrollArea)
        self.assertIsNotNone(scroll)
        health_panels = (page.main_card.connection_health, page.bot_card.connection_health)
        statuses = [
            tuple(panel.status(row) for row in panel.rows) for panel in health_panels
        ]

        for height, should_scroll in ((960, False), (400, True)) * 2 + ((960, False),):
            with self.subTest(height=height, should_scroll=should_scroll):
                self.window.resize(1000, height)
                self.application.processEvents()
                bar = scroll.verticalScrollBar()
                self.assertEqual(
                    bar.maximum() > 0,
                    should_scroll,
                    f"window={self.window.size()}, viewport={scroll.viewport().size()}, "
                    f"content={scroll.widget().size()}, vertical maximum={bar.maximum()}",
                )
                self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                for panel, expected in zip(health_panels, statuses):
                    self.assertTrue(panel.isVisible())
                    self.assertGreaterEqual(panel.height(), panel.minimumSizeHint().height())
                    self.assertEqual(tuple(panel.status(row) for row in panel.rows), expected)
                    for label in panel.findChildren(QLabel):
                        self.assertGreaterEqual(label.height(), label.minimumSizeHint().height())
                        self.assertTrue(panel.rect().contains(label.geometry()))
                    scroll.ensureWidgetVisible(panel, 0, 0)
                    viewport = scroll.viewport()
                    panel_rect = QRect(panel.mapTo(viewport, QPoint()), panel.size())
                    self.assertTrue(viewport.rect().contains(panel_rect))
                if not should_scroll:
                    self.assertEqual(bar.value(), 0)

    def test_connections_body_does_not_scroll_when_all_content_fits(self) -> None:
        scroll = self.window.connections_scroll_area
        self.window.show_connections()
        self.window.show()
        self.window.resize(1000, 800)
        self.application.processEvents()

        self.assertGreaterEqual(
            scroll.viewport().height(), scroll.widget().minimumSizeHint().height()
        )
        self.assertEqual(scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)

    def test_obs_default_audio_input_saves_and_resolves_muted_variable(self) -> None:
        page = self.window.module_pages["obs.workspace"]
        page.module.save_connection = Mock()
        page._save_timer.setInterval(0)
        page.default_audio_input_edit.setText("Mic/Aux")
        self.application.processEvents()
        config, _password = page.module.save_connection.call_args.args
        self.assertEqual(config.default_mute_input, "Mic/Aux")

        obs_service = self.window.automation_page.obs_service
        obs_service.current_mute_state = Mock(
            return_value=("Mic/Aux", True)
        )

        resolved = self.window._resolve_task_variables("Mic is {obs.muted}", {})
        obs_service.current_mute_state.assert_not_called()
        self.assertEqual(resolved, {})

    def test_channel_snapshot_updates_stream_stats_and_chatters(self) -> None:
        token = Mock(
            user_id="42",
            scopes=[
                "moderator:read:chatters",
                "moderation:read",
                "channel:read:vips",
                "channel:read:subscriptions",
            ],
        )
        self.window.twitch_auth.token = token
        self.window.twitch_service.broadcaster_user_id = "42"
        self.window.twitch_service.helix.get_channel_snapshot = Mock(
            return_value={"stream": None, "followers": 123, "subscribers": 7}
        )
        self.window.twitch_service.helix.get_chatters = Mock(
            return_value=[
                {"user_id": "1", "user_name": "ModOne"},
                {"user_id": "2", "user_name": "VipOne"},
                {"user_id": "3", "user_name": "SubOne"},
                {"user_id": "4", "user_name": "ViewerOne"},
                {"user_id": "5", "user_name": "BotMod"},
                {"user_id": "42", "user_name": "Streamer"},
            ]
        )
        self.window.twitch_service.helix.get_chat_roles = Mock(
            return_value=({"1", "5"}, {"2"}, {"3"})
        )
        self.window.user_groups.assign_member(SYSTEM_BOTS_GROUP_ID, "5")
        self.window.channel_snapshot_thread_pool.start = Mock(
            side_effect=lambda worker: worker.run()
        )

        self.window.refresh_channel_snapshot()
        self.application.processEvents()

        self.assertEqual(self.window.stream_live_label.text(), "OFFLINE")
        self.assertEqual(self.window.stream_followers_label.text(), "123")
        self.assertEqual(self.window.stream_subscribers_label.text(), "7")
        self.assertEqual(self.window.chatter_title_label.text(), "Chatters (5)")
        expected_groups = (
            ("Moderators (1)", "ModOne"),
            ("VIPs (1)", "VipOne"),
            ("Subscribers (1)", "SubOne"),
            ("Bots (1)", "BotMod"),
            ("Regulars (0)", None),
            ("Viewers (1)", "ViewerOne"),
        )
        for index, (group_text, child_text) in enumerate(expected_groups):
            group = self.window.chatter_list.topLevelItem(index)
            self.assertEqual(group.text(0), group_text)
            if child_text is not None:
                self.assertEqual(group.child(0).text(0), child_text)

        viewer = self.window.chatter_list.topLevelItem(5).child(0)
        details = viewer.data(0, Qt.ItemDataRole.UserRole)
        self.assertEqual(details["user_id"], "4")
        self.chatter_history_store.records["4"] = ChatterRecord(
            user_id="4",
            user_name="ViewerOne",
            first_seen="2026-07-12T00:00:00+00:00",
            last_seen="2026-07-12T00:00:00+00:00",
        )
        self.window.user_groups.sync_system_membership(
            SYSTEM_REGULARS_GROUP_ID, "4", True
        )
        self.window.user_groups.save_synced_memberships()
        self.window._apply_chatter_groups(self.window.last_channel_snapshot)
        self.assertEqual(
            self.window.chatter_list.topLevelItem(4).child(0).text(0),
            "ViewerOne",
        )
        self.window.handle_twitch_auth_changed(
            TwitchAuthState.SIGNED_IN,
            "testbot",
        )
        self.assertEqual(
            self.window.ui.twitchAccountStatusLabel.text(),
            "@testbot — Needs authorization",
        )
        self.assertTrue(self.window.ui.twitchSignOutButton.isEnabled())

    def test_local_bot_classification_drives_chat_and_counter_filters(self) -> None:
        self.chatter_history_store.records["bot-1"] = ChatterRecord(
            user_id="bot-1",
            user_name="HelperBot",
            first_seen="2026-08-22T00:00:00+00:00",
            last_seen="2026-08-22T00:00:00+00:00",
        )
        self.window.user_groups.assign_member(SYSTEM_BOTS_GROUP_ID, "bot-1")
        self.window._handle_twitch_first_message = Mock()
        self.window._handle_twitch_keyword_phrase = Mock()

        self.assertTrue(self.window.counter_service.bot_checker("bot-1"))
        self.window.handle_twitch_message(
            TwitchMessage(
                username="HelperBot",
                text="hello chat",
                received_at=datetime.now(timezone.utc),
                message_id="bot-message",
                user_id="bot-1",
            )
        )

        self.window._handle_twitch_first_message.assert_not_called()
        self.window._handle_twitch_keyword_phrase.assert_called_once()
        self.assertTrue(
            self.window._handle_twitch_keyword_phrase.call_args.kwargs["is_bot"]
        )

    def test_keyword_trigger_dialog_defaults_to_ignoring_bots(self) -> None:
        dialog = KeywordPhraseTriggerDialog(self.window)
        try:
            self.assertTrue(dialog.ignore_bots_check.isChecked())
            dialog.phrase_edit.setText("catch it using")
            dialog.ignore_bots_check.setChecked(False)
            self.assertFalse(dialog.values()["ignore_bots"])
        finally:
            dialog.close()

        routine = self.twitch_command_trigger_store.routine_store.add(
            "Bot-enabled keyword"
        )
        trigger = self.twitch_event_trigger_store.add_keyword_phrase(
            routine.routine_id,
            "catch it using",
            ignore_bots=False,
        )
        edit_dialog = KeywordPhraseTriggerDialog(self.window, trigger)
        try:
            self.assertFalse(edit_dialog.ignore_bots_check.isChecked())
        finally:
            edit_dialog.close()

    def test_stream_uptime_variable_uses_current_stream_and_not_hub_clock(self) -> None:
        now = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
        registry = self.window.variable_registry
        # Use exact binary fractions for both readings. Adding 42 to the
        # real startup reading can round below the whole-second boundary.
        hub_start = 1_000.25
        with (
            patch("products.hub.ui.main_window.datetime", wraps=datetime) as clock,
            patch.object(self.window, "_hub_started_monotonic", hub_start),
            patch(
                "products.hub.ui.main_window.monotonic",
                return_value=hub_start + 42,
            ) as hub_clock,
        ):
            clock.now.return_value = now
            for elapsed, expected in (
                (12, "00:00:12"),
                (330, "00:05:30"),
                (8100, "02:15:00"),
                (97200, "27:00:00"),
                (-12, "00:00:00"),
            ):
                with self.subTest(elapsed=elapsed):
                    stream = {"started_at": (now - timedelta(seconds=elapsed)).isoformat()}
                    self.window._apply_stream_live_state(stream)
                    self.assertEqual(
                        registry.render("{stream.uptime} / {hub.uptime}"),
                        f"{expected} / 00:00:42",
                    )

            stream = {"started_at": now.isoformat()}
            self.window._apply_stream_live_state(stream)
            clock.now.return_value = now + timedelta(seconds=12)
            self.assertEqual(registry.render("{stream.uptime}"), "00:00:12")
            # A refreshed snapshot for the same stream reports its original start.
            self.window._apply_stream_live_state(stream)
            clock.now.return_value = now + timedelta(seconds=13)
            self.assertEqual(registry.render("{stream.uptime}"), "00:00:13")

            for stream in (None, {}, {"started_at": "invalid"}):
                with self.subTest(stream=stream):
                    self.window._apply_stream_live_state(stream)
                    self.assertEqual(registry.render("{stream.uptime}"), "00:00:00")

            hub_clock.return_value = hub_start + 41.875
            self.assertEqual(registry.render("{hub.uptime}"), "00:00:41")

    def test_live_overview_cards_and_ad_manager_show_schedule(self) -> None:
        now = datetime.now(timezone.utc)
        self.window.twitch_auth.token = Mock(
            scopes=[
                "channel:read:ads",
                "channel:manage:ads",
                "channel:edit:commercial",
            ]
        )
        self.window._apply_channel_snapshot(
            ChannelSnapshotResult(
                request_id=self.window.channel_snapshot_request_id,
                snapshot={
                    "stream": {
                        "id": "stream-1",
                        "viewer_count": 42,
                        "started_at": (now - timedelta(seconds=3661)).isoformat(),
                    },
                    "followers": 445,
                    "subscribers": 12,
                    "ad_schedule": {
                        "next_ad_at": (now + timedelta(minutes=10)).isoformat(),
                        "last_ad_at": (now - timedelta(minutes=20)).isoformat(),
                        "duration": 90,
                        "preroll_free_time": 300,
                        "snooze_count": 2,
                        "snooze_refresh_at": (
                            now + timedelta(minutes=30)
                        ).isoformat(),
                    },
                },
            )
        )

        self.assertEqual(self.window.stream_live_label.text(), "LIVE")
        self.assertEqual(self.window.stream_viewers_label.text(), "42")
        self.assertEqual(self.window.stream_followers_label.text(), "445")
        self.assertEqual(self.window.stream_subscribers_label.text(), "12")
        self.assertTrue(self.window.stream_time_label.text().startswith("01:01:"))
        self.assertIn("#ff4f64", self.window.stream_status_card.styleSheet())
        self.assertIn("Next ads in -", self.window.ad_next_label.text())
        self.assertEqual(self.window.ad_detail_label.text(), "Next break: 90 sec")
        self.assertIn("Snoozes: 2", self.window.ad_snooze_status_label.text())
        self.assertFalse(hasattr(self.window, "ad_schedule_progress"))
        self.assertTrue(self.window.run_ad_button.isEnabled())
        self.assertTrue(self.window.snooze_ad_button.isEnabled())

    def test_counters_page_refreshes_for_stream_and_counter_changes(self) -> None:
        page = self.window.counters_page
        counter_id = f"refresh_{uuid4().hex}"
        self.window.counter_service.create_counter(
            CounterDefinition(counter_id, "Coffee", "ml", "ml")
        )
        # The Counter lives under this test's temporary data root, which
        # tearDown removes. unittest cleanups run after tearDown, so registering
        # delete_counter here would incorrectly operate on an already-removed
        # store and mask the behavior this test is exercising.
        page._select_counter(counter_id)
        selected_item = page.list.currentItem()
        resets = QSignalSpy(page.list.model().modelReset)
        self.assertIn("Stream offline", selected_item.text())
        self.assertFalse(page.set_stream.isEnabled())

        now = datetime.now(timezone.utc)
        self.window._apply_channel_snapshot(
            ChannelSnapshotResult(
                request_id=self.window.channel_snapshot_request_id,
                snapshot={
                    "stream": {
                        "id": "coffee-stream",
                        "viewer_count": 4,
                        "started_at": now.isoformat(),
                    }
                },
            )
        )

        self.assertEqual(self.window.current_memory_stream_id, "coffee-stream")
        self.assertIn("Current Twitch stream: 0 ml", page.summary.text())
        self.assertTrue(page.set_stream.isEnabled())

        for _ in range(12):
            self.window._apply_channel_snapshot(
                ChannelSnapshotResult(
                    request_id=self.window.channel_snapshot_request_id,
                    snapshot={"stream": {"id": "coffee-stream", "viewer_count": 6, "started_at": now.isoformat()}},
                )
            )
        self.assertIs(page.list.currentItem(), selected_item)

        refresh_threads = []
        refresh = page.refresh

        def track_refresh():
            refresh_threads.append(QThread.currentThread())
            refresh()

        worker = Thread(
            target=self.window.counter_service.update_values,
            args=(counter_id, 25, ("channel_total", "stream_total")),
            kwargs={"stream_id": "coffee-stream"},
        )
        with patch.object(page, "refresh", side_effect=track_refresh):
            worker.start()
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive())
            self.assertEqual(refresh_threads, [])
            self.application.processEvents()
            self.assertEqual(refresh_threads, [page.thread()])
        self.assertIn("25 ml", page.list.currentItem().text())
        self.assertIn("Current Twitch stream: 25 ml", page.summary.text())

        self.window.counter_service.set_value(counter_id, "channel_total", 50)
        self.assertIn("Coffee    50 ml", page.list.currentItem().text())
        self.assertIn("Current Twitch stream: 25 ml", page.summary.text())

        self.window._apply_channel_snapshot(
            ChannelSnapshotResult(
                request_id=self.window.channel_snapshot_request_id,
                snapshot={"stream": None},
            )
        )
        self.assertEqual(self.window.current_memory_stream_id, "")
        self.assertIn("Stream offline", page.list.currentItem().text())
        self.assertIn("Channel lifetime: 50 ml", page.summary.text())
        self.assertFalse(page.set_stream.isEnabled())
        self.assertIs(page.list.currentItem(), selected_item)
        self.assertEqual(resets.count(), 0)

    def test_shutdown_ignores_pending_worker_counter_refresh(self) -> None:
        page = self.window.counters_page
        with patch.object(page, "refresh", wraps=page.refresh) as refresh:
            worker = Thread(target=self.window.counter_refresh_requested.emit)
            worker.start()
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive())
            refresh.assert_not_called()
            self.window.close()
            self.application.processEvents()
            self.assertTrue(self.window._shutting_down)
            refresh.assert_not_called()

    def test_ads_live_snapshot_from_real_worker_enables_controls(self) -> None:
        now = datetime.now(timezone.utc)
        self.window.twitch_auth.token = Mock(user_id="42", scopes=[
            "channel:read:ads", "channel:manage:ads", "channel:edit:commercial",
        ])
        self.window.twitch_service.broadcaster_user_id = "42"
        helix = Mock()
        helix.get_channel_snapshot.return_value = {
            "stream": {"id": "test-stream", "started_at": now.isoformat(), "viewer_count": 7},
            "ad_schedule": {
                "next_ad_at": int((now + timedelta(minutes=10)).timestamp()),
                "last_ad_at": 0,
                "snooze_refresh_at": int((now + timedelta(minutes=20)).timestamp()),
                "snooze_count": 2, "duration": 180, "preroll_free_time": 300,
            },
        }
        self.window.twitch_service.helix = helix
        self.window.refresh_channel_snapshot()
        deadline = monotonic() + 3
        while self.window.channel_snapshot_in_flight and monotonic() < deadline:
            QTest.qWait(10)
        self.assertFalse(self.window.channel_snapshot_in_flight)
        self.assertTrue(self.window.stream_is_live)
        self.assertEqual(self.window.stream_viewers_label.text(), "7")
        self.assertIn("Next ads in -", self.window.ad_next_label.text())
        self.assertIn("Next in", self.window.ad_snooze_status_label.text())
        self.assertNotIn("—", self.window.ad_preroll_label.text())
        self.assertIn(self.window.ad_preroll_label.text(), (
            "Preroll-free: 05:00", "Preroll-free: 04:59", "Preroll-free: 04:58",
        ))
        self.assertTrue(self.window.run_ad_button.isEnabled())
        self.assertTrue(self.window.snooze_ad_button.isEnabled())

    def test_stream_events_update_ads_without_waiting_for_old_refresh(self) -> None:
        self.window.twitch_auth.token = Mock(scopes=[
            "channel:read:ads", "channel:manage:ads", "channel:edit:commercial",
        ])
        self.window.refresh_channel_snapshot = Mock()
        for event_type, is_live in (("stream.online", True), ("stream.offline", False)):
            with self.subTest(event_type=event_type):
                old_request = self.window.channel_snapshot_request_id
                self.window.channel_snapshot_in_flight = True
                event = TwitchEvent(
                    subscription_type=event_type, version="1",
                    received_at=datetime.now(timezone.utc), message_id=event_type,
                    broadcaster_user_id="42", broadcaster_user_login="test",
                    broadcaster_user_name="Test", transport=TwitchEventTransport.WEBSOCKET,
                    payload={"event": {"id": "stream", "started_at": datetime.now(timezone.utc).isoformat()}},
                )
                self.window.handle_twitch_activity(event)
                self.assertEqual(self.window.stream_is_live, is_live)
                self.assertEqual(self.window.run_ad_button.isEnabled(), is_live)
                self.assertFalse(self.window.snooze_ad_button.isEnabled())
                self.window._apply_channel_snapshot(ChannelSnapshotResult(
                    request_id=old_request,
                    snapshot={"stream": None if is_live else {"id": "old-stream"}},
                ))
                self.assertEqual(self.window.stream_is_live, is_live)
                self.assertEqual(self.window.run_ad_button.isEnabled(), is_live)
                if not is_live:
                    self.assertEqual(self.window.ad_preroll_label.text(), "Preroll-free: —")

    def test_late_eventsub_stream_notifications_cannot_change_ad_broadcaster_stream(self) -> None:
        window = self.window
        window.ads_service.select_broadcaster("42")
        window.twitch_auth.token = Mock(user_id="42", scopes=["channel:read:ads"])
        window._apply_stream_live_state({"id": "current-live"})
        window.refresh_channel_snapshot = Mock()
        for kind in ("stream.online", "stream.offline"):
            with self.subTest(kind=kind):
                window.handle_twitch_activity(TwitchEvent(
                    subscription_type=kind, version="1", received_at=datetime.now(timezone.utc),
                    message_id=kind, broadcaster_user_id="43", broadcaster_user_login="other",
                    broadcaster_user_name="Other", transport=TwitchEventTransport.WEBSOCKET,
                    payload={"event": {"id": "previous-broadcaster-live"}},
                ))
                self.assertTrue(window.stream_is_live)
                self.assertEqual(window.ads_service.state.stream_session, "current-live")
        window.refresh_channel_snapshot.assert_not_called()

    def test_stream_session_duration_uses_hours_and_minutes(self) -> None:
        self.session_store.sessions = [
            StreamSession(
                started_at="2026-07-20T08:00:00+00:00",
                ended_at="2026-07-20T10:07:59+00:00",
            )
        ]

        self.window._refresh_session_history()

        self.assertEqual(self.window.session_table.item(0, 1).text(), "2h:07m")

    def test_running_ad_remembers_duration_and_applies_retry_cooldown(self) -> None:
        self.window.ads_service.select_broadcaster("42")
        self.window._apply_stream_live_state({"id": "live-stream"})
        self.window.twitch_auth.token = Mock(user_id="42", scopes=["channel:edit:commercial"])
        self.window.twitch_service.auth = self.window.twitch_auth
        self.window.twitch_service.broadcaster_user_id = "42"
        self.window.twitch_service.helix.start_commercial = Mock(
            return_value={"message": "Commercial started", "retry_after": 480}
        )
        self.window.settings_store.save = Mock()
        self.window.ad_length_combo.setCurrentIndex(
            self.window.ad_length_combo.findData(90)
        )

        with patch("products.hub.ui.main_window.QTimer.singleShot"):
            self.window.run_commercial()
            self.window.ads_thread_pool.waitForDone(2_000)
            self.application.processEvents()

        self.assertEqual(self.window.settings.twitch_last_ad_duration, 90)
        self.window.settings_store.save.assert_called_once_with(
            self.window.settings
        )
        self.window.twitch_service.helix.start_commercial.assert_called_once_with(
            "42", 90, self.window.twitch_auth.token
        )
        self.assertFalse(self.window.run_ad_button.isEnabled())

    def test_ads_permissions_are_actionable_inside_ad_manager(self) -> None:
        self.window._last_twitch_auth_state = TwitchAuthState.SIGNED_IN
        self.window.twitch_auth.token = Mock(scopes=["channel:read:ads"])

        self.window.handle_twitch_auth_changed(
            TwitchAuthState.SIGNED_IN, "streamer"
        )
        self.window.stream_is_live = True
        self.window._update_ad_control_state()

        self.assertFalse(
            self.window.update_channel_permissions_button.isHidden()
        )
        self.assertEqual(
            self.window.update_channel_permissions_button.text(), "Enable Ads"
        )
        self.assertIn(
            "channel:edit:commercial", self.window.run_ad_button.toolTip()
        )
        self.assertIn(
            "channel:manage:ads", self.window.snooze_ad_button.toolTip()
        )

    def test_broadcaster_reauthorization_reopens_eventsub_connection(self) -> None:
        self.window._last_twitch_auth_state = TwitchAuthState.WAITING
        self.window.twitch_auth.token = Mock(
            scopes=[
                "channel:read:ads",
                "channel:manage:ads",
                "channel:edit:commercial",
            ]
        )
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        self.window.twitch_service.channel = "streamer"
        self.window.twitch_service.disconnect = Mock()
        self.window.twitch_service.connect = Mock(return_value=True)
        self.window.refresh_channel_snapshot = Mock()

        self.window.handle_twitch_auth_changed(
            TwitchAuthState.SIGNED_IN, "streamer"
        )

        self.window.twitch_service.disconnect.assert_called_once_with()
        self.window.twitch_service.connect.assert_called_once_with("streamer")
        self.window.refresh_channel_snapshot.assert_called_once_with()

    def test_ad_schedule_api_failure_has_compact_visible_status(self) -> None:
        self.window.stream_is_live = True
        self.window.twitch_auth.token = Mock(scopes=["channel:read:ads"])

        self.window._apply_channel_snapshot(
            ChannelSnapshotResult(
                request_id=self.window.channel_snapshot_request_id,
                snapshot={"stream": {"id": "stream-1"}, "ad_schedule": None},
                warnings=("ad schedule: HTTP Error 403: Forbidden",),
            )
        )

        self.assertEqual(self.window.ad_next_label.text(), "Ad schedule error")
        self.assertIn("see Logs", self.window.ad_detail_label.text())

    def test_ad_worker_failure_is_visible_from_chat_workspace(self) -> None:
        self.window.twitch_auth.token = Mock(scopes=["channel:edit:commercial"])
        self.window._apply_stream_live_state({"id": "test"})
        with patch.object(self.window.twitch_service, "run_commercial", side_effect=AdWriteRejected(
            "HTTP 400: channel offline", status=400,
        )):
            self.window.run_commercial()
            self.assertTrue(self.window.ads_thread_pool.waitForDone(2_000))
            self.application.processEvents()

        self.assertIn(
            "Could not start commercial", self.window.ad_detail_label.text()
        )
        self.assertIn("channel offline", self.window.ad_detail_label.text())
        self.assertFalse(self.window.run_ad_button.isEnabled())

    def test_snooze_blocks_double_activation_and_old_snapshot(self) -> None:
        window = self.window
        now = datetime.now(timezone.utc)
        old_time = now + timedelta(minutes=5)
        new_time = now + timedelta(minutes=10)
        window.twitch_auth.token = Mock(scopes=["channel:read:ads", "channel:manage:ads"])
        window._apply_stream_live_state({"id": "test"})
        old_schedule = {"next_ad_at": old_time.isoformat(), "snooze_count": 2}
        window._apply_ad_schedule(old_schedule)
        window._update_ad_control_state()
        window.twitch_service.snooze_next_ad = Mock(
            return_value={"next_ad_at": new_time.isoformat(), "snooze_count": 1}
        )
        old_id = window.channel_snapshot_request_id
        window.channel_snapshot_in_flight = True
        old_result = ChannelSnapshotResult(
            request_id=old_id, snapshot={"stream": {"id": "test"}, "ad_schedule": old_schedule}
        )
        with patch.object(window.ads_thread_pool, "start") as start, patch.object(
            window, "refresh_channel_snapshot"
        ) as refresh:
            window.snooze_ad_button.click()
            self.assertFalse(window.snooze_ad_button.isEnabled())
            window.snooze_next_ad()
            start.assert_called_once()
            worker = start.call_args.args[0]
            window._apply_channel_snapshot(old_result)
            worker.run()
            window._apply_channel_snapshot(old_result)
            refresh.assert_called_once_with()
        window.twitch_service.snooze_next_ad.assert_called_once_with(expected_broadcaster_id="")
        self.assertEqual(window.ads_service.state.next_at, new_time)
        self.assertEqual(window.ads_service.state.snooze_count, 1)
        self.assertTrue(window.snooze_ad_button.isEnabled())

    def test_run_ads_timeout_requires_a_fresh_authoritative_schedule(self) -> None:
        window = self.window
        window.twitch_auth.token = Mock(
            user_id="42", scopes=["channel:read:ads", "channel:manage:ads", "channel:edit:commercial"]
        )
        window.twitch_service.broadcaster_user_id = "42"
        stream = {"id": "test"}
        window._apply_stream_live_state(stream)
        next_ad = int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())
        schedule = {"next_ad_at": next_ad, "snooze_count": 2, "last_ad_at": 0}

        with (
            patch.object(window.ads_thread_pool, "start") as write,
            patch.object(window.channel_snapshot_thread_pool, "start") as read,
            patch.object(window.twitch_service, "run_commercial", side_effect=TimeoutError()) as post,
        ):
            for response in ("failed", "empty", "valid", "late", "no concurrent refresh"):
                with self.subTest(response=response):
                    window._apply_ad_schedule(schedule)
                    window._update_stream_overview_clock()
                    self.assertTrue(window.run_ad_button.isEnabled())
                    self.assertTrue(window.snooze_ad_button.isEnabled())
                    window.refresh_channel_snapshot()
                    if response == "no concurrent refresh":
                        window._apply_channel_snapshot(ChannelSnapshotResult(
                            window.channel_snapshot_request_id, {"stream": stream, "ad_schedule": schedule}
                        ))
                    old_id = window.channel_snapshot_request_id
                    window.run_ad_button.click()
                    self.assertFalse(window.run_ad_button.isEnabled())
                    self.assertFalse(window.snooze_ad_button.isEnabled())
                    reads, writes, posts = read.call_count, write.call_count, post.call_count
                    if response == "failed":
                        window._channel_snapshot_failed(old_id, "read timed out")
                    elif response in {"empty", "valid"}:
                        window._apply_channel_snapshot(ChannelSnapshotResult(
                            old_id, {"stream": stream, "ad_schedule": schedule if response == "valid" else None}
                        ))
                    write.call_args.args[0].run()
                    if response == "late":
                        window._channel_snapshot_failed(old_id, "read timed out")
                    window._update_stream_overview_clock()
                    self.assertFalse(window.run_ad_button.isEnabled())
                    self.assertFalse(window.snooze_ad_button.isEnabled())
                    self.assertNotIn("Next ads in", window.ad_next_label.text())
                    self.assertIn("unknown", window.ad_detail_label.text().lower())
                    self.assertEqual(read.call_count, reads + 1)
                    window._apply_channel_snapshot(ChannelSnapshotResult(
                        old_id, {"stream": stream, "ad_schedule": schedule}
                    ))
                    window.snooze_next_ad()
                    window.run_commercial()
                    self.assertEqual(write.call_count, writes)
                    self.assertEqual(post.call_count, posts + 1)
                    window._apply_channel_snapshot(ChannelSnapshotResult(
                        window.channel_snapshot_request_id, {"stream": stream, "ad_schedule": schedule}
                    ))
                    self.assertFalse(window.run_ad_button.isEnabled())
                    self.assertTrue(window.snooze_ad_button.isEnabled())
                    self.assertIn("cooldown is unknown", window.run_ad_button.toolTip())
                    stream = {"id": f"new-{response}"}
                    window._apply_stream_live_state(stream)
                    window.refresh_channel_snapshot()
                    window._apply_channel_snapshot(ChannelSnapshotResult(
                        window.channel_snapshot_request_id, {"stream": stream, "ad_schedule": schedule}
                    ))
                    self.assertTrue(window.run_ad_button.isEnabled())

    def test_confirmed_commercial_discards_older_schedule_and_keeps_cooldown(self) -> None:
        window = self.window
        window.twitch_auth.token = Mock(
            user_id="42", scopes=["channel:read:ads", "channel:manage:ads", "channel:edit:commercial"]
        )
        window.twitch_service.broadcaster_user_id = "42"
        stream = {"id": "test"}
        window._apply_stream_live_state(stream)
        next_ad = int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())
        schedule = {"next_ad_at": next_ad, "snooze_count": 2, "last_ad_at": 0}
        window._apply_ad_schedule(schedule)
        with (
            patch.object(window.ads_thread_pool, "start") as writes,
            patch.object(window.channel_snapshot_thread_pool, "start"),
            patch("products.hub.ui.main_window.QTimer.singleShot"),
            patch.object(window.twitch_service, "run_commercial", return_value={"retry_after": 45}) as post,
        ):
            window.refresh_channel_snapshot()
            old = ChannelSnapshotResult(
                window.channel_snapshot_request_id, {"stream": stream, "ad_schedule": schedule},
            )
            window.run_commercial()
            writes.call_args.args[0].run()
            deadline = window.ads_service.state.manual_retry_until
            self.assertEqual(window.statusBar().currentMessage(), "Commercial started.")
            window._apply_channel_snapshot(old)
            self.assertFalse(window.snooze_ad_button.isEnabled())
            self.assertFalse(window.ads_service.state.schedule_available)
            window.refresh_channel_snapshot()
            window._apply_channel_snapshot(ChannelSnapshotResult(
                window.channel_snapshot_request_id, {"stream": stream, "ad_schedule": schedule},
            ))
            self.assertEqual(window.ads_service.state.manual_retry_until, deadline)
            self.assertFalse(window.run_ad_button.isEnabled())
            self.assertTrue(window.snooze_ad_button.isEnabled())
            post.assert_called_once()

    def test_ad_writes_before_worker_start_require_current_authentication(self) -> None:
        window = self.window
        scopes = ["channel:read:ads", "channel:manage:ads", "channel:edit:commercial"]
        next_ad = int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())
        for button in (window.run_ad_button, window.snooze_ad_button):
            with (
                self.subTest(button=button.text()),
                patch.object(window.ads_thread_pool, "start") as start,
                patch.object(window.twitch_service, "run_commercial") as commercial,
                patch.object(window.twitch_service, "snooze_next_ad") as snooze,
            ):
                window.twitch_auth.token = Mock(user_id="42", scopes=scopes)
                window._apply_stream_live_state({"id": "test"})
                window._apply_ad_schedule({"next_ad_at": next_ad, "snooze_count": 2})
                window._update_ad_control_state()
                button.click()
                window.run_commercial()
                window.snooze_next_ad()
                start.assert_called_once()
                window.twitch_auth.token = Mock(user_id="42", scopes=scopes)
                start.call_args.args[0].run()
                self.assertIn("authentication changed", window.statusBar().currentMessage())
                commercial.assert_not_called()
                snooze.assert_not_called()

    def test_queued_commercial_cannot_send_after_shutdown_starts(self) -> None:
        window = self.window
        window.twitch_auth.token = Mock(user_id="42", scopes=["channel:edit:commercial"])
        window._apply_stream_live_state({"id": "test"})
        with (
            patch.object(window.ads_thread_pool, "start") as start,
            patch.object(window.twitch_service, "run_commercial") as post,
            patch.object(window, "refresh_channel_snapshot") as refresh,
        ):
            window.run_commercial()
            start.assert_called_once()
            window.close()
            start.call_args.args[0].run()
            post.assert_not_called()
            refresh.assert_not_called()
            self.assertFalse(window.ads_action_in_flight)

    def test_run_ads_cannot_repeat_an_uncertain_write_after_returning_to_broadcaster(self) -> None:
        window = self.window
        window.twitch_service.auth = window.twitch_auth
        scopes = ["channel:read:ads", "channel:manage:ads", "channel:edit:commercial"]
        schedule = {
            "next_ad_at": int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp()),
            "snooze_count": 2, "last_ad_at": 0,
        }

        def deliver_schedule(account: str) -> None:
            window._apply_channel_snapshot(ChannelSnapshotResult(
                window.channel_snapshot_request_id,
                {"stream": {"id": f"same-live-{account}"}, "ad_schedule": schedule},
            ))

        def select(account: str) -> None:
            window.twitch_auth.token = Mock(user_id=account, scopes=scopes)
            window.twitch_service.broadcaster_user_id = account
            window.handle_twitch_auth_changed(TwitchAuthState.SIGNED_IN, account)
            window.refresh_channel_snapshot()
            deliver_schedule(account)

        with (
            patch.object(window.ads_thread_pool, "start") as work,
            patch.object(window.channel_snapshot_thread_pool, "start"),
            patch.object(window.twitch_module, "reconcile_broadcaster_auth", return_value=False),
            patch.object(window.twitch_service.helix, "start_commercial", side_effect=TimeoutError()) as post,
        ):
            select("42")
            window.run_ad_button.click()
            work.call_args.args[0].run()
            deliver_schedule("42")
            self.assertFalse(window.run_ad_button.isEnabled())
            for route in (("43", "42"), ("43", "44", "43", "42")):
                with self.subTest(route=route):
                    for account in route:
                        select(account)
                        self.assertEqual(window.run_ad_button.isEnabled(), account != "42")
                    self.assertEqual(window.ads_service.state.stream_session, "same-live-42")
                    window.show_dashboard()
                    window.show_live()
                    window.show_twitch()
                    window.show_live()
                    self.assertFalse(window.run_ad_button.isEnabled())
                    window.run_commercial()
                    with self.assertRaisesRegex(ValueError, "cooldown is unknown"):
                        window.ads_service.run_commercial(60)
                    work.assert_called_once()
                    post.assert_called_once()

    def test_ad_writes_keep_uncertainty_across_disconnect_and_same_account_sign_in(self) -> None:
        window = self.window
        scopes = ["channel:read:ads", "channel:manage:ads", "channel:edit:commercial"]
        next_ad = int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())
        stream = {"id": "test"}
        window.twitch_service.broadcaster_user_id = "42"
        for action in ("snooze_next_ad", "run_commercial"):
            with (
                self.subTest(action=action),
                patch.object(window.ads_thread_pool, "start") as start,
                patch.object(window.channel_snapshot_thread_pool, "start"),
                patch.object(window.twitch_module, "reconcile_broadcaster_auth", return_value=False),
                patch.object(window.twitch_service, action) as post,
            ):
                window.twitch_auth.token = Mock(user_id="42", scopes=scopes)
                window.handle_twitch_auth_changed(TwitchAuthState.SIGNED_IN, "test")
                window._apply_stream_live_state(stream)
                schedule = {"next_ad_at": next_ad, "snooze_count": 2, "last_ad_at": 0}
                window._apply_ad_schedule(schedule)

                def disconnect_during_write(*_args, **_kwargs):
                    window.handle_twitch_status_changed(TwitchConnectionState.DISCONNECTED, "test")
                    raise TimeoutError()

                post.side_effect = disconnect_during_write
                getattr(window, action)()
                start.call_args.args[0].run()
                issue = window.ads_service.state.write_failure
                self.assertTrue(issue.unknown)
                window.twitch_auth.token = None
                window.handle_twitch_auth_changed(TwitchAuthState.SIGNED_OUT, "")
                window.twitch_auth.token = Mock(user_id="42", scopes=scopes)
                window.handle_twitch_auth_changed(TwitchAuthState.SIGNED_IN, "test")
                self.assertIs(window.ads_service.state.write_failure, issue)
                self.assertFalse(window.run_ad_button.isEnabled())
                self.assertFalse(window.snooze_ad_button.isEnabled())
                window._apply_channel_snapshot(ChannelSnapshotResult(
                    window.channel_snapshot_request_id, {"stream": stream, "ad_schedule": schedule}
                ))
                self.assertEqual(window.run_ad_button.isEnabled(), action == "snooze_next_ad")
                self.assertTrue(window.snooze_ad_button.isEnabled())
                post.assert_called_once()

    def test_snooze_timeout_requires_a_fresh_authoritative_schedule(self) -> None:
        window = self.window
        window.twitch_auth.token = Mock(
            user_id="42", scopes=["channel:read:ads", "channel:manage:ads"]
        )
        window.twitch_service.broadcaster_user_id = "42"
        stream = {"id": "test"}
        window._apply_stream_live_state(stream)
        old_time = datetime.now(timezone.utc) + timedelta(minutes=5)
        old_schedule = {"next_ad_at": old_time.isoformat(), "snooze_count": 2}
        new_time = old_time + timedelta(minutes=5)
        new_schedule = {"next_ad_at": new_time.isoformat(), "snooze_count": 1}

        with (
            patch.object(window.ads_thread_pool, "start") as start_write,
            patch.object(window.channel_snapshot_thread_pool, "start") as start_read,
            patch.object(window.twitch_service, "snooze_next_ad", side_effect=TimeoutError()) as post,
        ):
            for invalid_refresh in ("failed", "empty", "arrives after timeout"):
                with self.subTest(invalid_refresh=invalid_refresh):
                    window._apply_ad_schedule(old_schedule)
                    window._update_stream_overview_clock()
                    self.assertTrue(window.snooze_ad_button.isEnabled())
                    window.refresh_channel_snapshot()
                    old_id = window.channel_snapshot_request_id
                    window.snooze_ad_button.click()
                    self.assertFalse(window.snooze_ad_button.isEnabled())
                    reads_before_timeout = start_read.call_count
                    writes_before_timeout = start_write.call_count
                    posts_before_timeout = post.call_count
                    worker = start_write.call_args.args[0]

                    if invalid_refresh == "failed":
                        window._channel_snapshot_failed(old_id, "read timed out")
                    elif invalid_refresh == "empty":
                        window._apply_channel_snapshot(ChannelSnapshotResult(
                            old_id, {"stream": stream, "ad_schedule": None}
                        ))

                    worker.run()
                    if invalid_refresh == "arrives after timeout":
                        window._channel_snapshot_failed(old_id, "read timed out")
                    window._update_stream_overview_clock()
                    self.assertFalse(window.snooze_ad_button.isEnabled())
                    self.assertNotIn("Next ads in", window.ad_next_label.text())
                    self.assertIn("unknown", window.ad_detail_label.text().lower())
                    self.assertEqual(post.call_count, posts_before_timeout + 1)
                    self.assertEqual(start_read.call_count, reads_before_timeout + 1)

                    window._apply_channel_snapshot(ChannelSnapshotResult(
                        old_id, {"stream": stream, "ad_schedule": old_schedule}
                    ))
                    window.snooze_next_ad()
                    self.assertFalse(window.snooze_ad_button.isEnabled())
                    self.assertEqual(start_write.call_count, writes_before_timeout)

                    fresh_id = window.channel_snapshot_request_id
                    self.assertNotEqual(fresh_id, old_id)
                    window._apply_channel_snapshot(ChannelSnapshotResult(
                        fresh_id, {"stream": stream, "ad_schedule": new_schedule}
                    ))
                    self.assertTrue(window.snooze_ad_button.isEnabled())
                    self.assertIn("Next ads in", window.ad_next_label.text())
                    self.assertIn("Snoozes: 1", window.ad_snooze_status_label.text())
                    self.assertEqual(window.ads_service.state.next_at, new_time)

    def test_snooze_reconciliation_rejects_bad_reads_and_prior_authentication(self) -> None:
        window = self.window
        scopes = ["channel:read:ads", "channel:manage:ads", "channel:edit:commercial"]
        window.twitch_auth.token = Mock(user_id="42", scopes=scopes)
        window.twitch_service.broadcaster_user_id = "42"
        stream = {"id": "test"}
        upcoming = int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())
        schedule = {"next_ad_at": upcoming, "snooze_count": 2}
        window._apply_stream_live_state(stream)
        window._apply_ad_schedule(schedule)
        with (
            patch.object(window.ads_thread_pool, "start") as start,
            patch.object(window.channel_snapshot_thread_pool, "start") as read,
            patch.object(window.twitch_service, "snooze_next_ad", side_effect=TimeoutError()) as post,
        ):
            window.snooze_next_ad()
            start.call_args.args[0].run()
            old_id = window.channel_snapshot_request_id
            window.handle_twitch_status_changed(TwitchConnectionState.RECONNECTING, "test")
            window.twitch_auth.token = Mock(user_id="42", scopes=scopes)
            window.handle_twitch_status_changed(TwitchConnectionState.CONNECTED, "test")
            window._apply_channel_snapshot(ChannelSnapshotResult(
                old_id, {"stream": {"id": "late-token-stream"}, "ad_schedule": schedule}
            ))
            self.assertEqual(window.ads_service.state.stream_session, "test")
            self.assertTrue(window.ads_service.state.write_failure.unknown)

            for invalid, warning in (
                (None, ()), ({}, ()), ({"next_ad_at": "invalid", "snooze_count": 2}, ()),
                ({"next_ad_at": upcoming, "snooze_count": True}, ()),
                ({"next_ad_at": upcoming}, ()), (schedule, ("ad schedule: HTTP 401",)),
            ):
                with self.subTest(invalid=invalid, warning=warning):
                    with patch.object(window.twitch_auth, "recover_unauthorized", return_value=False):
                        window.refresh_channel_snapshot()
                        window._apply_channel_snapshot(ChannelSnapshotResult(
                            window.channel_snapshot_request_id,
                            {"stream": stream, "ad_schedule": invalid}, warnings=warning,
                        ))
                    self.assertFalse(window.snooze_ad_button.isEnabled())
                    self.assertFalse(window.run_ad_button.isEnabled())
                    self.assertIn("unknown", window.ad_detail_label.text().lower())

            window.refresh_channel_snapshot()
            self.assertIs(read.call_args.args[0].token, window.twitch_auth.token)
            window._apply_channel_snapshot(ChannelSnapshotResult(
                window.channel_snapshot_request_id,
                {"stream": stream, "ad_schedule": {**schedule, "snooze_count": 0}},
            ))
            self.assertIsNone(window.ads_service.state.write_failure)
            self.assertTrue(window.run_ad_button.isEnabled())
            self.assertFalse(window.snooze_ad_button.isEnabled())
            self.assertIn("No snoozes remaining", window.snooze_ad_button.toolTip())
            self.assertIn("Snoozes: 0", window.ad_snooze_status_label.text())
            post.assert_called_once()

    def test_snooze_reconciliation_from_replaced_broadcaster_is_ignored(self) -> None:
        window = self.window
        scopes = ["channel:read:ads", "channel:manage:ads"]
        stream = {"id": "test"}
        next_ad = int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())
        schedule = {"next_ad_at": next_ad, "snooze_count": 2}
        with (
            patch.object(window.ads_thread_pool, "start") as start,
            patch.object(window.channel_snapshot_thread_pool, "start"),
            patch.object(window.twitch_module, "reconcile_broadcaster_auth", return_value=False),
            patch.object(window.twitch_service, "snooze_next_ad", side_effect=TimeoutError()) as post,
        ):
            old_result = None
            for account in ("42", "43"):
                with self.subTest(account=account):
                    window.twitch_auth.token = Mock(user_id=account, scopes=scopes)
                    window.twitch_service.broadcaster_user_id = account
                    window.handle_twitch_auth_changed(TwitchAuthState.SIGNED_IN, account)
                    window.refresh_channel_snapshot()
                    window._apply_channel_snapshot(ChannelSnapshotResult(
                        window.channel_snapshot_request_id, {"stream": stream, "ad_schedule": schedule}
                    ))
                    self.assertTrue(window.snooze_ad_button.isEnabled())
                    window.snooze_next_ad()
                    start.call_args.args[0].run()
                    self.assertTrue(window.ads_service.state.write_failure.unknown)
                    if old_result is None:
                        old_result = ChannelSnapshotResult(
                            window.channel_snapshot_request_id,
                            {"stream": stream, "ad_schedule": schedule},
                        )
                    else:
                        window._apply_channel_snapshot(old_result)
                        self.assertTrue(window.ads_service.state.write_failure.unknown)
                        self.assertFalse(window.snooze_ad_button.isEnabled())
            self.assertEqual(post.call_count, 2)

    def test_snooze_failure_and_success_after_an_unavailable_schedule(self) -> None:
        window = self.window
        window.twitch_auth.token = Mock(
            user_id="42", scopes=["channel:read:ads", "channel:manage:ads"]
        )
        window.twitch_service.broadcaster_user_id = "42"
        stream = {"id": "test"}
        window._apply_stream_live_state(stream)
        upcoming = int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())
        old_schedule = {"next_ad_at": upcoming, "snooze_count": 2}
        window._apply_ad_schedule(old_schedule)
        new_schedule = {"next_ad_at": upcoming + 300, "snooze_count": 1}

        with (
            patch.object(window.ads_thread_pool, "start") as start,
            patch.object(window.channel_snapshot_thread_pool, "start"),
            patch.object(window.twitch_service, "snooze_next_ad") as post,
        ):
            post.side_effect = [AdWriteRejected("No snoozes left (HTTP 429)", status=429), new_schedule]
            for rejected in (True, False):
                with self.subTest(rejected=rejected):
                    window.refresh_channel_snapshot()
                    old_id = window.channel_snapshot_request_id
                    window.snooze_next_ad()
                    self.assertFalse(window.snooze_ad_button.isEnabled())
                    window._channel_snapshot_failed(old_id, "read failed")
                    start.call_args.args[0].run()
                    if rejected:
                        self.assertIn("HTTP 429", window.statusBar().currentMessage())
                        self.assertNotIn("unknown", window.statusBar().currentMessage().lower())
                        self.assertFalse(window.snooze_ad_button.isEnabled())
                        self.assertFalse(window.ads_service.state.schedule_available)
                        window._apply_channel_snapshot(ChannelSnapshotResult(
                            window.channel_snapshot_request_id,
                            {"stream": stream, "ad_schedule": old_schedule},
                        ))
                        self.assertTrue(window.snooze_ad_button.isEnabled())
                    else:
                        self.assertEqual(window.statusBar().currentMessage(), "Next ad snoozed.")
                        self.assertEqual(window.ads_service.state.next_at.timestamp(), upcoming + 300)
                        self.assertIn("Snoozes: 1", window.ad_snooze_status_label.text())
            self.assertEqual(post.call_count, 2)

    def test_snooze_completion_cannot_apply_to_replaced_broadcaster_or_closed_window(self) -> None:
        window = self.window
        refresh = Mock()
        window.refresh_channel_snapshot = refresh
        for transition in ("account reset", "shutdown"):
            with self.subTest(transition=transition):
                def finish_during_transition():
                    if transition == "shutdown":
                        window.close()
                    else:
                        window.ads_service.select_broadcaster("new-broadcaster")
                    return {"next_ad_at": 1796000000}

                with patch.object(window.ads_thread_pool, "start") as start:
                    window._start_ads_action("snooze", finish_during_transition)
                    start.call_args.args[0].run()
                self.assertFalse(window.ads_action_in_flight)
                self.assertNotEqual(window.statusBar().currentMessage(), "Next ad snoozed.")
        refresh.assert_not_called()

    def test_twitch_event_viewer_filters_details_and_clears(self) -> None:
        self.window.ui.twitchChannelEdit.setText("channel")
        self.window.ui.twitchConnectButton.click()
        self.window.twitch_service.simulate_message("viewer", "hello")
        self.application.processEvents()

        self.assertEqual(self.window.ui.twitchEventTable.rowCount(), 1)
        self.assertEqual(
            self.window.ui.twitchEventTable.item(0, 3).text(),
            "Processed",
        )
        details = self.window.ui.twitchEventDetails.toPlainText()
        self.assertIn('"subscription_type": "channel.chat.message"', details)
        self.assertNotIn("message-signature", details)

        self.window.ui.copyTwitchEventButton.click()
        self.assertEqual(QApplication.clipboard().text(), details)

        self.window.ui.twitchEventResultCombo.setCurrentText("Rejected")
        self.assertEqual(self.window.ui.twitchEventTable.rowCount(), 0)
        self.window.ui.twitchEventResultCombo.setCurrentText("All results")
        self.window.ui.twitchEventSearchEdit.setText("viewer")
        self.assertEqual(self.window.ui.twitchEventTable.rowCount(), 1)
        self.window.ui.twitchEventSearchEdit.setText("does-not-exist")
        self.assertEqual(self.window.ui.twitchEventTable.rowCount(), 0)

        self.window.ui.clearTwitchEventsButton.click()
        self.assertEqual(self.window.twitch_event_diagnostics, [])
        self.assertEqual(self.window.ui.twitchEventDetails.toPlainText(), "")

    def test_twitch_event_pause_preserves_selected_event(self) -> None:
        self.window.ui.twitchChannelEdit.setText("channel")
        self.window.ui.twitchConnectButton.click()
        self.window.twitch_service.simulate_message("first", "one")
        self.application.processEvents()

        first_id = self.window.twitch_event_diagnostics[0].message_id
        self.window.ui.twitchEventTable.selectRow(0)
        self.window.ui.pauseTwitchEventsCheck.setChecked(True)
        self.window.twitch_service.simulate_message("second", "two")
        self.application.processEvents()

        selected_item = self.window.ui.twitchEventTable.item(
            self.window.ui.twitchEventTable.currentRow(),
            0,
        )
        selected_diagnostic = selected_item.data(Qt.ItemDataRole.UserRole)
        self.assertEqual(selected_diagnostic.message_id, first_id)

    def test_official_event_simulator_sends_editable_follow_payload(self) -> None:
        self.assertGreaterEqual(self.window.ui.twitchEventTypeCombo.count(), 80)
        follow_index = self.window.ui.twitchEventTypeCombo.findText(
            "channel.follow (v2)"
        )
        self.assertGreaterEqual(follow_index, 0)
        self.window.ui.twitchEventTypeCombo.setCurrentIndex(follow_index)
        self.assertIn(
            '"followed_at"',
            self.window.ui.twitchEventPayloadEdit.toPlainText(),
        )

        self.window.ui.twitchChannelEdit.setText("channel")
        self.window.ui.twitchConnectButton.click()
        self.window.ui.sendTwitchEventButton.click()
        self.application.processEvents()

        self.assertEqual(self.window.ui.twitchEventTable.rowCount(), 1)
        self.assertIn(
            "channel.follow",
            self.window.ui.twitchEventDetails.toPlainText(),
        )

    def test_event_simulator_reports_invalid_json(self) -> None:
        self.window.ui.twitchEventPayloadEdit.setPlainText("not-json")
        self.window.ui.sendTwitchEventButton.setEnabled(True)
        self.window.ui.sendTwitchEventButton.click()

        self.assertIn("Invalid event JSON", self.window.ui.twitchErrorLabel.text())

    def test_twitch_validation_error_is_visible(self) -> None:
        self.window.ui.twitchConnectButton.click()
        self.application.processEvents()

        self.assertEqual(
            self.window.ui.twitchErrorLabel.text(),
            "A Twitch channel is required.",
        )

    def test_twitch_chat_escapes_viewer_markup(self) -> None:
        self.window.ui.twitchChannelEdit.setText("channel")
        self.window.ui.twitchConnectButton.click()
        self.window.twitch_service.simulate_message(
            "<b>viewer</b>",
            "<script>not markup</script>",
        )
        self.application.processEvents()

        plain_text = self.window.ui.twitchChatOutput.toPlainText()
        rendered_html = self.window.ui.twitchChatOutput.toHtml()
        self.assertIn("<b>viewer</b>", plain_text)
        self.assertIn("<script>not markup</script>", plain_text)
        self.assertNotIn("<script>not markup</script>", rendered_html)

    def test_twitch_chat_context_menu_uses_qcontextmenu_position(self) -> None:
        event = QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse,
            QPoint(4, 4),
            QPoint(4, 4),
        )

        self.window.ui.twitchChatOutput.contextMenuEvent(event)

        self.assertTrue(event.isAccepted())

    def test_twitch_emote_is_rendered_as_cached_cdn_image(self) -> None:
        message = TwitchMessage(
            username="viewer",
            text="Kappa",
            received_at=datetime.now(timezone.utc),
            message_id="message-1",
            user_id="viewer-1",
            fragments=(
                TwitchMessageFragment(
                    type=TwitchFragmentType.EMOTE,
                    text="Kappa",
                    emote=TwitchEmote("25", "0", "0", ("static",)),
                ),
            ),
        )

        self.window.handle_twitch_message(message)

        rendered_html = self.window.ui.twitchChatOutput.toHtml()
        self.assertIn("/emoticons/v2/25/static/dark/1.0", rendered_html)
        self.assertIn("width='20'", rendered_html)
        self.assertIn("data-user-id='viewer-1'", rendered_html)
        self.assertIn("data-message-id='message-1'", rendered_html)

    def test_twitch_cheermote_uses_structured_fragment_and_cached_asset(self) -> None:
        self.window.twitch_service.cheermote_assets = {
            ("cheer", 100): (
                "https://cdn.example/cheer100.gif",
                "#9c3ee8",
            )
        }
        message = TwitchMessage(
            username="viewer",
            text="Amazing Cheer100!",
            received_at=datetime.now(timezone.utc),
            message_id="cheer-message",
            user_id="viewer-1",
            bits=100,
            fragments=(
                TwitchMessageFragment(TwitchFragmentType.TEXT, "Amazing "),
                TwitchMessageFragment(
                    TwitchFragmentType.CHEERMOTE,
                    "Cheer100",
                    cheermote=TwitchCheermote("Cheer", 100, 100),
                ),
                TwitchMessageFragment(TwitchFragmentType.TEXT, "!"),
            ),
        )

        self.window.handle_twitch_message(message)

        rendered_html = self.window.ui.twitchChatOutput.toHtml()
        self.assertIn("Amazing ", rendered_html)
        self.assertIn("https://cdn.example/cheer100.gif", rendered_html)
        self.assertIn("class='chat-cheermote'", rendered_html)
        self.assertEqual(rendered_html.count("class='chat-cheermote'"), 1)

    def test_first_message_stream_trigger_runs_once_per_viewer(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Welcome viewers"
        )
        self.twitch_event_trigger_store.add(
            routine.routine_id,
            "channel.chat.first_message",
        )
        started = datetime.now(timezone.utc)
        self.twitch_event_trigger_store.observe_stream(
            {"id": "stream-1"},
            started,
        )
        self.window.stream_is_live = True
        execution = Mock(succeeded=True, handled=True)
        self.window.automation_service.publish_trigger = Mock(
            return_value=execution
        )
        self.window.automation_page.record_execution = Mock()
        self.window.settings.ai_response_decisions_enabled = False
        message = TwitchMessage(
            username="Viewer",
            text="hello",
            received_at=started,
            message_id="message-1",
            user_id="viewer-1",
            broadcaster_user_id="streamer-1",
            broadcaster_user_name="Streamer",
        )

        self.window.handle_twitch_message(message)
        self.window.handle_twitch_message(message)

        self.window.automation_service.publish_trigger.assert_called_once()
        trigger = (
            self.window.automation_service.publish_trigger.call_args.args[0]
        )
        self.assertEqual(trigger.trigger_type, "first_message")
        self.assertEqual(trigger.context["user"], "Viewer")

    def test_dev_tools_simulation_distinguishes_first_message_viewers(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Welcome simulated viewers"
        )
        self.twitch_event_trigger_store.add(
            routine.routine_id,
            "channel.chat.first_message",
        )
        started = datetime.now(timezone.utc)
        self.twitch_event_trigger_store.observe_stream({"id": "stream-1"}, started)
        self.window.stream_is_live = True
        execution = Mock(succeeded=True, handled=True)
        self.window.automation_service.publish_trigger = Mock(
            return_value=execution
        )
        self.window.automation_page.record_execution = Mock()
        self.window.settings.ai_response_decisions_enabled = False
        self.window.ui.twitchChannelEdit.setText("channel")
        self.window.ui.twitchConnectButton.click()

        self.assertTrue(self.window.twitch_service.simulate_message("first", "one"))
        self.assertTrue(self.window.twitch_service.simulate_message("second", "two"))
        self.assertTrue(self.window.twitch_service.simulate_message("first", "again"))
        self.application.processEvents()

        first_message_events = [
            call.args[0]
            for call in self.window.automation_service.publish_trigger.call_args_list
            if call.args[0].trigger_type == "first_message"
        ]
        self.assertEqual(len(first_message_events), 2)
        self.assertEqual(
            {event.context["user"] for event in first_message_events},
            {"first", "second"},
        )

    def test_first_message_editor_shows_shared_raid_suppression_settings(self) -> None:
        dialog = TwitchEventTriggerDialog(
            self.window,
            raid_suppression_enabled=False,
            raid_suppression_minutes=5,
        )
        dialog.event_type_combo.setCurrentIndex(
            dialog.event_type_combo.findData("channel.chat.first_message")
        )
        dialog.show()
        QApplication.processEvents()

        self.assertTrue(dialog.raid_suppression_check.isVisible())
        self.assertFalse(dialog.raid_suppression_check.isChecked())
        self.assertFalse(dialog.raid_suppression_spin.isVisible())
        dialog.raid_suppression_check.setChecked(True)
        self.assertTrue(dialog.raid_suppression_spin.isVisible())
        self.assertEqual(dialog.values()["raid_suppression_minutes"], 5)

        dialog.close()

    def test_raid_suppression_keeps_command_and_keyword_automation_active(self) -> None:
        welcome = self.twitch_command_trigger_store.routine_store.add("Welcome")
        first = self.twitch_event_trigger_store.add(
            welcome.routine_id,
            "channel.chat.first_message",
        )
        keyword = self.twitch_command_trigger_store.routine_store.add("Coffee")
        self.twitch_event_trigger_store.add_keyword_phrase(
            keyword.routine_id,
            "coffee",
        )
        self.twitch_command_trigger_store.add("hello", "Hello!")
        started = datetime.now(timezone.utc)
        self.twitch_event_trigger_store.observe_stream({"id": "stream-1"}, started)
        self.twitch_event_trigger_store.evaluate(
            TwitchEvent(
                subscription_type="channel.raid",
                version="1",
                received_at=started,
                message_id="raid-1",
                broadcaster_user_id="streamer-1",
                broadcaster_user_login="streamer",
                broadcaster_user_name="Streamer",
                transport=TwitchEventTransport.WEBSOCKET,
                payload={
                    "subscription": {
                        "condition": {"to_broadcaster_user_id": "streamer-1"}
                    },
                    "event": {
                        "from_broadcaster_user_id": "raider-1",
                        "to_broadcaster_user_id": "streamer-1",
                        "viewers": 80,
                    },
                },
            )
        )
        self.window.stream_is_live = True
        self.window.settings.ai_response_decisions_enabled = False
        execution = Mock(succeeded=True, handled=True)
        self.window.automation_service.publish_trigger = Mock(return_value=execution)
        self.window.automation_page.record_execution = Mock()
        message = TwitchMessage(
            username="Raider",
            user_id="viewer-raid",
            user_login="raider",
            text="!hello coffee",
            message_id="message-raid",
            received_at=started + timedelta(seconds=1),
            broadcaster_user_id="streamer-1",
        )

        self.window.handle_twitch_message(message)

        trigger_types = [
            call.args[0].trigger_type
            for call in self.window.automation_service.publish_trigger.call_args_list
        ]
        self.assertCountEqual(trigger_types, ["keyword_phrase", "command"])
        self.assertIn(
            "id:viewer-raid",
            self.twitch_event_trigger_store._first_message_seen[first.trigger_id],
        )

    def test_keyword_phrase_chat_trigger_publishes_accurate_context(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Coffee response"
        )
        self.twitch_event_trigger_store.add_keyword_phrase(
            routine.routine_id, "coffee"
        )
        execution = Mock(succeeded=True, handled=True)
        self.window.automation_service.publish_trigger = Mock(
            return_value=execution
        )
        self.window.automation_page.record_execution = Mock()
        self.window.settings.ai_response_decisions_enabled = False

        self.window.handle_twitch_message(
            TwitchMessage(
                username="Viewer",
                text="I think coffee is better than tea",
                received_at=datetime.now(timezone.utc),
                message_id="message-1",
                user_id="viewer-1",
                user_login="viewer",
            )
        )

        trigger = self.window.automation_service.publish_trigger.call_args.args[0]
        self.assertEqual(trigger.trigger_type, "keyword_phrase")
        self.assertEqual(trigger.context["keyword.match"], "coffee")
        self.assertEqual(trigger.context["keyword.before"], "I think")
        self.assertEqual(trigger.context["keyword.after"], "is better than tea")
        self.assertNotIn("command_data", trigger.context)

    def test_bot_enabled_keyword_does_not_enable_bot_chat_commands(self) -> None:
        keyword_routine = self.twitch_command_trigger_store.routine_store.add(
            "Pokemon catch sound"
        )
        self.twitch_event_trigger_store.add_keyword_phrase(
            keyword_routine.routine_id,
            "catch it using",
            ignore_bots=False,
        )
        self.twitch_command_trigger_store.add(
            "catch",
            "Command response",
            global_cooldown_seconds=0,
        )
        self.window.user_groups.assign_member(
            SYSTEM_BOTS_GROUP_ID,
            "pokemon-community-game",
        )
        execution = Mock(succeeded=True, handled=True)
        self.window.automation_service.publish_trigger = Mock(
            return_value=execution
        )
        self.window.automation_page.record_execution = Mock()
        self.window.settings.ai_response_decisions_enabled = False

        self.window.handle_twitch_message(
            TwitchMessage(
                username="PokemonCommunityGame",
                text="!catch it using a pokeball",
                received_at=datetime.now(timezone.utc),
                message_id="bot-message-1",
                user_id="pokemon-community-game",
                user_login="pokemoncommunitygame",
            )
        )

        published = [
            call.args[0]
            for call in self.window.automation_service.publish_trigger.call_args_list
        ]
        self.assertEqual(
            [event.trigger_type for event in published],
            ["keyword_phrase"],
        )
        self.assertEqual(
            published[0].context["keyword.match"],
            "catch it using",
        )

    def test_action_message_publishes_keyword_once_without_command(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Coffee response"
        )
        self.twitch_event_trigger_store.add_keyword_phrase(
            routine.routine_id, "coffee"
        )
        self.twitch_command_trigger_store.add(
            "coffee", "Command response", global_cooldown_seconds=0
        )
        execution = Mock(succeeded=True, handled=True)
        self.window.automation_service.publish_trigger = Mock(
            return_value=execution
        )
        self.window.automation_page.record_execution = Mock()
        self.window.settings.ai_response_decisions_enabled = False
        message = TwitchMessageParser.parse(
            create_chat_notification(
                "channel", "Viewer", "\x01ACTION !coffee today\x01"
            )["event"],
            datetime.now(timezone.utc),
        )

        self.window.handle_twitch_message(message)

        published = [
            call.args[0]
            for call in self.window.automation_service.publish_trigger.call_args_list
        ]
        self.assertEqual(
            [event.trigger_type for event in published],
            ["keyword_phrase"],
        )
        self.assertEqual(published[0].context["keyword.message"], "!coffee today")
        self.assertTrue(message.is_action)

    def test_ad_break_event_updates_ui_and_started_then_calculated_end_triggers(self) -> None:
        routines = self.twitch_command_trigger_store.routine_store
        started_routine = routines.add("Ads started")
        ended_routine = routines.add("Ads ended")
        self.twitch_event_trigger_store.add(started_routine.routine_id, "ads.started")
        self.twitch_event_trigger_store.add(ended_routine.routine_id, "ads.ended")
        execution = Mock(succeeded=True, handled=True)
        self.window.automation_service.publish_trigger = Mock(return_value=execution)
        self.window.automation_page.record_execution = Mock()
        now = datetime.now(timezone.utc)
        self.window.stream_is_live = True
        self.window.twitch_auth.token = Mock(scopes=["channel:read:ads"])
        event = TwitchEvent(
            subscription_type="channel.ad_break.begin",
            version="1",
            received_at=now,
            message_id="ad-1",
            broadcaster_user_id="streamer-1",
            broadcaster_user_login="streamer",
            broadcaster_user_name="Streamer",
            transport=TwitchEventTransport.SIMULATOR,
            payload={
                "event": {
                    "started_at": now.isoformat(),
                    "duration_seconds": 60,
                    "is_automatic": True,
                }
            },
        )

        self.window.handle_twitch_activity(event)
        self.window._update_stream_overview_clock()

        self.assertTrue(self.window.ads_service.state.in_progress)
        self.assertIn("Ads Running -", self.window.ad_next_label.text())
        started_trigger = self.window.automation_service.publish_trigger.call_args_list[0].args[0]
        self.assertEqual(started_trigger.context["ads.is_automatic"], "true")
        self.assertEqual(self.window.automation_service.publish_trigger.call_args.kwargs, {"defer": True})

        ended = self.window.ads_service.tick(now + timedelta(seconds=60))[0]
        with patch("products.hub.ui.main_window.QTimer.singleShot"):
            self.window._publish_ads_event(ended)

        self.assertFalse(self.window.ads_service.state.in_progress)
        self.assertEqual(self.window.automation_service.publish_trigger.call_args.kwargs, {"defer": True})
        self.assertEqual(
            self.window.automation_service.publish_trigger.call_args_list[-1].args[0].trigger_id,
            self.twitch_event_trigger_store.for_routine(ended_routine.routine_id)[0].trigger_id,
        )

    def test_raid_out_started_publishes_canonical_context(self) -> None:
        routine = self.twitch_command_trigger_store.routine_store.add(
            "Raid started"
        )
        configured = self.twitch_event_trigger_store.add(
            routine.routine_id,
            OUTGOING_RAID_STARTED_EVENT_TYPE,
        )
        execution = Mock(succeeded=True, handled=True)
        self.window.automation_service.publish_trigger = Mock(
            return_value=execution
        )
        self.window.automation_page.record_execution = Mock()
        started = OutgoingRaidStartedEvent(
            started_at=datetime(2026, 10, 25, 18, 30, tzinfo=timezone.utc),
            countdown_seconds=RAID_COUNTDOWN_SECONDS,
            source_id="source-1",
            source_login="streamer",
            source_name="Streamer",
            target_id="target-1",
            target_login="friend",
            target_name="Friend",
            viewers=42,
        )

        self.window._handle_outgoing_raid_started(started)

        published = self.window.automation_service.publish_trigger.call_args.args[0]
        self.assertEqual(published.trigger_id, configured.trigger_id)
        self.assertEqual(published.trigger_type, "raid_out_started")
        self.assertEqual(published.context["raid.direction"], "outgoing")
        self.assertEqual(published.context["raid.source.id"], "source-1")
        self.assertEqual(published.context["raid.target.id"], "target-1")
        self.assertEqual(published.context["raid.target.login"], "friend")
        self.assertEqual(published.context["raid.target.name"], "Friend")
        self.assertEqual(published.context["raid.viewers"], "42")
        self.assertEqual(
            published.context["event_type"],
            OUTGOING_RAID_STARTED_EVENT_TYPE,
        )
        self.window.automation_page.record_execution.assert_called_once_with(
            execution,
            "Twitch — Raid Out Started",
        )

    def test_live_chat_starts_local_memory_reasoning_at_threshold(self) -> None:
        self.window.settings.ai_viewer_memory_enabled = True
        self.window.settings.ai_memory_message_threshold = 5
        self.window.settings.ai_response_decisions_enabled = False
        self.chatter_history_store.records["viewer-1"] = ChatterRecord(
            user_id="viewer-1",
            user_name="Viewer",
            first_seen="2026-07-13T00:00:00+00:00",
            last_seen="2026-07-13T00:00:00+00:00",
        )
        self.window.memory_reasoning_thread_pool.start = Mock()
        self.chatter_history_store.has_memory_consent.return_value = True
        self.chatter_history_store.can_create_keynotes.return_value = True

        for index in range(5):
            self.window.handle_twitch_message(
                TwitchMessage(
                    username="Viewer",
                    text=f"I keep working on my puzzle game, update {index}.",
                    received_at=datetime.now(timezone.utc),
                    message_id=f"message-{index}",
                    user_id="viewer-1",
                )
            )

        self.window.memory_reasoning_thread_pool.start.assert_called_once()
        self.assertIn("viewer-1", self.window.memory_extraction_in_flight)
        self.assertEqual(
            len(self.window.memory_message_buffers["viewer-1"]),
            5,
        )

    def test_memory_reasoning_skips_broadcaster_and_bots(self) -> None:
        self.window.settings.ai_viewer_memory_enabled = True
        self.window.twitch_service.broadcaster_user_id = "streamer-1"
        for user_id in ("streamer-1", "bot-1"):
            self.chatter_history_store.records[user_id] = ChatterRecord(
                user_id=user_id,
                user_name=user_id,
                first_seen="2026-07-13T00:00:00+00:00",
                last_seen="2026-07-13T00:00:00+00:00",
                is_bot=user_id == "bot-1",
            )
        self.window.user_groups.assign_member(SYSTEM_BOTS_GROUP_ID, "bot-1")
        for user_id in ("streamer-1", "bot-1"):
            self.window.handle_twitch_message(
                TwitchMessage(
                    username=user_id,
                    text="I like puzzle games.",
                    received_at=datetime.now(timezone.utc),
                    message_id=f"message-{user_id}",
                    user_id=user_id,
                )
            )

        self.assertNotIn("streamer-1", self.window.memory_message_buffers)
        self.assertNotIn("bot-1", self.window.memory_message_buffers)

    def test_memory_reasoning_creates_pending_review_proposal(self) -> None:
        self.window.settings.ai_viewer_memory_enabled = True
        store = ChatterHistoryStore(Path("unused.json"))
        store.observe_message("viewer-1", "Viewer")
        store.opt_in_memory("viewer-1", "Viewer")
        for index in range(store.MEMORY_REGULAR_STREAMS):
            store.record_memory_stream("viewer-1", f"stream-{index}")
        self.window.chatter_history = store
        self.window._save_chatter_history = Mock()
        result = MemoryExtractionResult(
            user_id="viewer-1",
            user_name="Viewer",
            buffer_ids=("one",),
            proposals=(
                ExtractedMemory(
                    text="Viewer is building a puzzle game",
                    category="Project",
                    key="current-project",
                    confidence=0.9,
                    evidence=(
                        {
                            "text": "I am building a puzzle game.",
                            "timestamp": "2026-07-13T00:00:00+00:00",
                            "message_id": "message-1",
                        },
                    ),
                ),
            ),
            generation=self.window.ai_connection_generation,
        )

        self.window._apply_memory_extraction(result)

        memory = store.records["viewer-1"].memories[0]
        self.assertEqual(memory["status"], "pending")
        self.assertEqual(memory["source"], "local-ai:qwen3:14b")
        self.assertEqual(memory["evidence"][0]["message_id"], "message-1")

    def test_live_chat_starts_local_reply_decision(self) -> None:
        store = ChatterHistoryStore(Path("unused.json"))
        store.observe_message("viewer-1", "Viewer")
        self.window.chatter_history = store
        self.window._save_chatter_history = Mock()
        self.window.response_decision_thread_pool.start = Mock()

        self.window.handle_twitch_message(
            TwitchMessage(
                username="Viewer",
                text="Sally, what game should we play next?",
                received_at=datetime.now(timezone.utc),
                message_id="message-reply-1",
                user_id="viewer-1",
            )
        )

        self.window.response_decision_thread_pool.start.assert_called_once()
        self.assertTrue(self.window.response_decision_in_flight)
        self.assertEqual(len(self.window.recent_ai_chat), 1)
        self.assertEqual(self.window.recent_ai_chat.maxlen, 100)

    def test_broadcaster_messages_are_evaluated_for_cohost_reasoning(self) -> None:
        store = ChatterHistoryStore(Path("unused.json"))
        store.observe_message("streamer-1", "Streamer")
        self.window.chatter_history = store
        self.window._save_chatter_history = Mock()
        self.window.twitch_service.broadcaster_user_id = "streamer-1"
        self.window.response_decision_thread_pool.start = Mock()

        for message_id, text in (
            ("ordinary", "That was a fun match."),
            ("trigger", "hey sally, say hello to chat"),
        ):
            self.window.handle_twitch_message(
                TwitchMessage(
                    username="Streamer",
                    text=text,
                    received_at=datetime.now(timezone.utc),
                    message_id=message_id,
                    user_id="streamer-1",
                )
            )

        self.window.response_decision_thread_pool.start.assert_called_once()
        worker = self.window.response_decision_thread_pool.start.call_args.args[0]
        self.assertEqual(worker.messages[0].message_id, "ordinary")
        self.assertEqual(
            [message.message_id for message in self.window.response_decision_queue],
            ["trigger"],
        )

    def test_sally_name_and_twitch_reply_are_direct_address_signals(self) -> None:
        self.window.twitch_bot_auth.token = Mock(
            user_id="bot-1", login="sally_b0t"
        )
        named = TwitchMessage(
            username="Viewer",
            text="what do you think, Sally?",
            received_at=datetime.now(timezone.utc),
            user_id="viewer-1",
        )
        replied = TwitchMessage(
            username="Viewer",
            text="that makes sense",
            received_at=datetime.now(timezone.utc),
            user_id="viewer-1",
            reply=TwitchReply(
                parent_message_id="one",
                parent_message_body="Sally said something",
                parent_user_id="bot-1",
                parent_user_name="Sally",
                parent_user_login="sally_b0t",
                thread_message_id="one",
                thread_user_id="bot-1",
                thread_user_name="Sally",
                thread_user_login="sally_b0t",
            ),
        )

        self.assertEqual(
            self.window._sally_address_signals(named, named.text),
            (True, False),
        )
        self.assertEqual(
            self.window._sally_address_signals(replied, replied.text),
            (True, True),
        )
        third_person = TwitchMessage(
            username="Viewer",
            text="I think Sally has been funny tonight",
            received_at=datetime.now(timezone.utc),
            user_id="viewer-1",
        )
        self.assertEqual(
            self.window._sally_address_signals(third_person, third_person.text),
            (False, False),
        )

        for text in (
            "Say hello sally",
            "Are you sassy Sally?",
            "Ok thanks Sally, bye!",
        ):
            natural = TwitchMessage(
                username="Viewer",
                text=text,
                received_at=datetime.now(timezone.utc),
                user_id="viewer-1",
            )
            self.assertEqual(
                self.window._sally_address_signals(natural, natural.text),
                (True, False),
                text,
            )

    def test_unknown_other_viewer_wording_ends_sally_turn(self) -> None:
        self.window.response_decision_thread_pool.start = Mock()
        self.window.recent_ai_chat.append(
            {
                "speaker": "sally",
                "viewer": "Sally",
                "message": "What about you?",
                "user_id": "streamer-1",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )

        self.window.handle_twitch_message(
            TwitchMessage(
                username="itsjusty0gurt",
                text="Shes pretty quick eh, jimbob?",
                received_at=datetime.now(timezone.utc),
                message_id="unknown-other-viewer",
                user_id="streamer-1",
            )
        )

        worker = self.window.response_decision_thread_pool.start.call_args.args[0]
        message = worker.messages[0]
        self.assertTrue(message.third_person_reference)
        self.assertTrue(message.addressed_to_other)
        self.assertFalse(message.conversation_continuation)
        self.assertFalse(message.response_expected)

    def test_broadcaster_can_continue_recent_sally_conversation(self) -> None:
        self.window.twitch_service.broadcaster_user_id = "streamer-1"
        self.window.response_decision_thread_pool.start = Mock()
        self.window.recent_ai_chat.append(
            {
                "speaker": "sally",
                "viewer": "Sally",
                "message": "I'm doing great. How about you?",
                "user_id": "streamer-1",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )

        self.window.handle_twitch_message(
            TwitchMessage(
                username="Streamer",
                text="i am good",
                received_at=datetime.now(timezone.utc),
                message_id="followup",
                user_id="streamer-1",
            )
        )

        self.window.response_decision_thread_pool.start.assert_called_once()
        worker = self.window.response_decision_thread_pool.start.call_args.args[0]
        message = worker.messages[0]
        self.assertTrue(message.conversation_continuation)
        self.assertTrue(message.response_expected)
        self.assertIn("How about you?", message.previous_ai_reply)

    def test_conversation_context_expires_after_configured_window(self) -> None:
        now = datetime.now(timezone.utc)
        self.window.settings.ai_conversation_followup_seconds = 60
        self.window.recent_ai_chat.append(
            {
                "speaker": "sally",
                "viewer": "Sally",
                "message": "How about you?",
                "user_id": "viewer-1",
                "timestamp": (now - timedelta(seconds=61)).isoformat(),
            }
        )

        context = self.window._conversation_context(
            "viewer-1", "i am good", now
        )

        self.assertEqual(context, (False, "", False))

    def test_model_ending_closes_recent_conversation(self) -> None:
        now = datetime.now(timezone.utc)
        self.window.recent_ai_chat.append(
            {
                "speaker": "sally",
                "viewer": "Sally",
                "message": "Anything else?",
                "user_id": "viewer-1",
                "timestamp": now.isoformat(),
            }
        )
        decision = ResponseDecision(
            request_id="end",
            message_id="end-message",
            user_id="viewer-1",
            user_name="Viewer",
            source_text="no thanks, bye",
            received_at=now.isoformat(),
            decision="ignore",
            reply="",
            reason="Conversation ended.",
            confidence=0.95,
            conversation_state="end",
        )

        self.window._update_conversation_state(decision)

        self.assertEqual(
            self.window._conversation_context(
                "viewer-1", "talking to someone else", datetime.now(timezone.utc)
            ),
            (False, "", False),
        )

    def test_third_person_message_to_another_viewer_ends_sally_turn(self) -> None:
        store = ChatterHistoryStore(Path("unused.json"))
        store.observe_message("streamer-1", "itsjusty0gurt")
        store.observe_message("viewer-2", "Tarumes")
        self.window.chatter_history = store
        self.window._save_chatter_history = Mock()
        self.window.response_decision_thread_pool.start = Mock()
        self.window.recent_ai_chat.append(
            {
                "speaker": "sally",
                "viewer": "Sally",
                "message": "What about you?",
                "user_id": "streamer-1",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )

        self.window.handle_twitch_message(
            TwitchMessage(
                username="itsjusty0gurt",
                text="she's pretty quick still eh tarumes?",
                received_at=datetime.now(timezone.utc),
                message_id="third-person",
                user_id="streamer-1",
            )
        )

        worker = self.window.response_decision_thread_pool.start.call_args.args[0]
        message = worker.messages[0]
        self.assertTrue(message.third_person_reference)
        self.assertTrue(message.addressed_to_other)
        self.assertFalse(message.conversation_continuation)
        self.assertFalse(message.response_expected)

    def test_reasoning_approved_reply_is_sent_and_added_to_review(self) -> None:
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        self.window.twitch_service.send_message = Mock(return_value=True)
        decision = ResponseDecision(
            request_id="request-1",
            message_id="message-1",
            user_id="viewer-1",
            user_name="Viewer",
            source_text="Sally, hello!",
            received_at=datetime.now(timezone.utc).isoformat(),
            decision="reply",
            reply="Hey Viewer!",
            reason="Sally was directly addressed.",
            confidence=0.9,
            solicited=True,
        )

        self.window._apply_response_batch(
            ResponseBatchResult((decision,), self.window.ai_connection_generation)
        )

        self.window.twitch_service.send_message.assert_called_once_with(
            "Hey Viewer!"
        )
        self.assertEqual(self.window.reply_review_table.rowCount(), 1)
        self.assertEqual(
            self.window.reply_review_table.item(0, 4).text(),
            "Hey Viewer!",
        )
        diagnostic = self.test_report_store.record.call_args.kwargs
        self.assertEqual(diagnostic["outcome"], "sent")
        self.assertEqual(diagnostic["reason"], "sent")
        self.assertTrue(diagnostic["response_expected"])
        self.assertNotIn("source_text", diagnostic)
        self.assertNotIn("user_id", diagnostic)

    def test_required_model_ignore_is_reported_as_missed_anonymously(self) -> None:
        decision = ResponseDecision(
            request_id="request-missed",
            message_id="message-missed",
            user_id="viewer-secret",
            user_name="SecretViewer",
            source_text="Hey Sally, are you there?",
            received_at=datetime.now(timezone.utc).isoformat(),
            decision="ignore",
            reply="",
            reason="Model omitted this required response.",
            confidence=0.1,
            solicited=True,
        )

        self.window._add_reply_decision(decision)

        diagnostic = self.test_report_store.record.call_args.kwargs
        self.assertEqual(diagnostic["outcome"], "missed")
        self.assertEqual(diagnostic["reason"], "model_omitted_message")
        self.assertNotIn("source_text", diagnostic)
        self.assertNotIn("user_name", diagnostic)

    def test_approved_reply_sends_automatically_and_rejects_stale_reply(self) -> None:
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        self.window.twitch_service.send_message = Mock(return_value=True)
        fresh = ResponseDecision(
            request_id="request-1",
            message_id="message-1",
            user_id="viewer-1",
            user_name="Viewer",
            source_text="Sally?",
            received_at=datetime.now(timezone.utc).isoformat(),
            decision="reply",
            reply="I'm here!",
            reason="Directly addressed.",
            confidence=0.9,
            solicited=True,
        )

        self.assertTrue(self.window._maybe_auto_send_reply(fresh))
        self.assertEqual(self.window.recent_ai_chat[-1]["speaker"], "sally")
        self.assertEqual(self.window.recent_ai_chat[-1]["viewer"], "Sally")
        self.assertEqual(self.window.recent_ai_chat[-1]["message"], "I'm here!")
        self.assertEqual(self.window.recent_ai_chat[-1]["user_id"], "viewer-1")
        self.assertIn("timestamp", self.window.recent_ai_chat[-1])

        stale = ResponseDecision(
            request_id="request-2",
            message_id="message-2",
            user_id="viewer-1",
            user_name="Viewer",
            source_text="Old question",
            received_at="2026-01-01T00:00:00+00:00",
            decision="reply",
            reply="Late answer",
            reason="Question.",
            confidence=0.9,
        )
        self.window.last_auto_reply_at = 0.0
        self.assertFalse(self.window._maybe_auto_send_reply(stale))
        self.assertEqual(
            self.window.twitch_service.send_message.call_args_list,
            [unittest.mock.call("I'm here!")],
        )

    def test_hey_sally_bypasses_confidence_and_normal_reply_gap(self) -> None:
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        self.window.twitch_service.send_message = Mock(return_value=True)
        self.window.last_auto_reply_at = 100.0
        decision = ResponseDecision(
            request_id="request-direct",
            message_id="message-direct",
            user_id="viewer-1",
            user_name="Viewer",
            source_text="hey sally, are you there?",
            received_at=(
                datetime.now(timezone.utc) - timedelta(seconds=30)
            ).isoformat(),
            decision="reply",
            reply="I'm here!",
            reason="Direct invocation.",
            confidence=0.1,
        )

        with patch("products.hub.ui.main_window.monotonic", return_value=100.0):
            self.assertTrue(self.window._maybe_auto_send_reply(decision))

    def test_expected_followup_bypasses_confidence_and_normal_reply_gap(self) -> None:
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        self.window.twitch_service.send_message = Mock(return_value=True)
        self.window.last_auto_reply_at = 100.0
        decision = ResponseDecision(
            request_id="request-followup",
            message_id="message-followup",
            user_id="viewer-1",
            user_name="Viewer",
            source_text="i am good",
            received_at=(
                datetime.now(timezone.utc) - timedelta(seconds=30)
            ).isoformat(),
            decision="reply",
            reply="Glad to hear it!",
            reason="Expected conversation follow-up.",
            confidence=0.1,
            response_expected=True,
        )

        with patch("products.hub.ui.main_window.monotonic", return_value=100.0):
            self.assertTrue(self.window._maybe_auto_send_reply(decision))

    def test_interjection_requires_high_confidence_and_separate_cooldown(self) -> None:
        self.window.settings.ai_interjections_enabled = True
        self.window.settings.ai_interjection_min_interval_seconds = 180
        self.window.settings.ai_interjection_min_messages = 6
        self.window.viewer_messages_since_ai_reply = 6
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        self.window.twitch_service.send_message = Mock(return_value=True)
        decision = ResponseDecision(
            request_id="interjection",
            message_id="message-interjection",
            user_id="viewer-1",
            user_name="Viewer",
            source_text="This boss has way too much health.",
            received_at=datetime.now(timezone.utc).isoformat(),
            decision="reply",
            reply="That health bar has its own health bar.",
            reason="Relevant co-host joke.",
            confidence=0.9,
            engagement_type="interjection",
        )

        with patch("products.hub.ui.main_window.monotonic", return_value=200.0):
            self.assertTrue(self.window._maybe_auto_send_reply(decision))
        with patch("products.hub.ui.main_window.monotonic", return_value=201.0):
            self.assertFalse(self.window._maybe_auto_send_reply(decision))

    def test_model_direct_label_cannot_bypass_unsolicited_guards(self) -> None:
        self.window.settings.ai_interjections_enabled = False
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        self.window.twitch_service.send_message = Mock(return_value=True)
        decision = ResponseDecision(
            request_id="model-guessed-direct",
            message_id="message-guessed-direct",
            user_id="viewer-1",
            user_name="Viewer",
            source_text="she still talks too much though",
            received_at=datetime.now(timezone.utc).isoformat(),
            decision="reply",
            reply="I do not talk too much!",
            reason="Model inferred direct address.",
            confidence=0.99,
            engagement_type="direct",
            solicited=False,
        )

        self.assertFalse(self.window._maybe_auto_send_reply(decision))
        self.window.twitch_service.send_message.assert_not_called()

    def test_failed_model_does_not_reply_to_hey_sally(self) -> None:
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        self.window.twitch_service.send_message = Mock(return_value=True)
        message = ResponseMessage(
            request_id="request-failed",
            message_id="message-failed",
            user_id="viewer-1",
            user_name="Viewer",
            text="hey sally, can you hear me?",
            received_at=datetime.now(timezone.utc).isoformat(),
        )

        self.window._response_batch_failed(
            ((message,), self.window.ai_connection_generation),
            ValueError("model offline"),
        )

        self.window.twitch_service.send_message.assert_not_called()
        self.assertEqual(self.window.reply_review_table.rowCount(), 0)

    def test_sent_invocation_discards_queued_duplicate_retries(self) -> None:
        duplicate = ResponseMessage(
            request_id="queued-duplicate",
            message_id="queued-message",
            user_id="viewer-1",
            user_name="Viewer",
            text="hey sally, not much and you?",
            received_at=datetime.now(timezone.utc).isoformat(),
        )
        different = ResponseMessage(
            request_id="queued-different",
            message_id="other-message",
            user_id="viewer-1",
            user_name="Viewer",
            text="hey sally, what game is next?",
            received_at=datetime.now(timezone.utc).isoformat(),
        )
        self.window.response_decision_queue.extend((duplicate, different))
        sent = ResponseDecision(
            request_id="sent",
            message_id="sent-message",
            user_id="viewer-1",
            user_name="Viewer",
            source_text="hey sally, not much and you?",
            received_at=datetime.now(timezone.utc).isoformat(),
            decision="reply",
            reply="Doing great!",
            reason="Direct invocation.",
            confidence=0.9,
        )

        self.window._drop_duplicate_queued_invocations(sent)

        self.assertEqual(
            [item.request_id for item in self.window.response_decision_queue],
            ["queued-different"],
        )

    def test_sent_natural_address_discards_queued_duplicate_retries(self) -> None:
        self.window.response_decision_queue.append(
            ResponseMessage(
                request_id="queued-natural",
                message_id="queued-message",
                user_id="viewer-1",
                user_name="Viewer",
                text="say hello sally",
                received_at=datetime.now(timezone.utc).isoformat(),
                directed_at_ai=True,
            )
        )
        sent = ResponseDecision(
            request_id="sent-natural",
            message_id="sent-message",
            user_id="viewer-1",
            user_name="Viewer",
            source_text="say hello sally",
            received_at=datetime.now(timezone.utc).isoformat(),
            decision="reply",
            reply="Hello!",
            reason="Natural direct address.",
            confidence=0.9,
            solicited=True,
        )

        self.window._drop_duplicate_queued_invocations(sent)

        self.assertEqual(list(self.window.response_decision_queue), [])

    def test_sally_memory_commands_opt_in_report_and_delete(self) -> None:
        self.window.settings.ai_viewer_memory_enabled = True
        store = ChatterHistoryStore(Path("unused.json"))
        self.window.chatter_history = store
        self.window._save_chatter_history = Mock()
        self.window.twitch_service.send_message = Mock(return_value=True)
        self.window.current_memory_stream_id = "stream-1"

        def command(text: str) -> None:
            self.window.handle_twitch_message(
                TwitchMessage(
                    username="Viewer",
                    text=text,
                    received_at=datetime.now(timezone.utc),
                    message_id=text,
                    user_id="viewer-1",
                )
            )

        command("!sallymemory on")
        record = store.records["viewer-1"]
        self.assertEqual(record.memory_consent, "opted_in")
        self.assertEqual(record.memory_stream_ids, ["stream-1"])

        command("!sallymemory status")
        self.assertIn("1/5", self.window.twitch_service.send_message.call_args.args[0])

        command("!sallymemory delete")
        self.assertIn("viewer-1", self.window.pending_memory_deletions)
        command("!sallymemory confirmdelete")
        self.assertNotIn("viewer-1", store.records)
        self.assertIn(
            "all of your locally stored Sally data was deleted",
            self.window.twitch_service.send_message.call_args.args[0],
        )

    def test_master_memory_switch_blocks_collection_but_not_cohost_chat(self) -> None:
        store = ChatterHistoryStore(Path("unused.json"))
        self.window.chatter_history = store
        self.window._save_chatter_history = Mock()
        self.window.twitch_service.send_message = Mock(return_value=True)
        self.window.response_decision_thread_pool.start = Mock()
        self.window.settings.ai_viewer_memory_enabled = False

        self.window.handle_twitch_message(
            TwitchMessage(
                username="Viewer",
                text="!sallymemory on",
                received_at=datetime.now(timezone.utc),
                message_id="memory-command",
                user_id="viewer-1",
            )
        )
        self.assertFalse(store.has_memory_consent("viewer-1"))
        self.assertIn(
            "disabled by the streamer",
            self.window.twitch_service.send_message.call_args.args[0],
        )

        self.window.handle_twitch_message(
            TwitchMessage(
                username="Viewer",
                text="Sally, are you ready for tomorrow?",
                received_at=datetime.now(timezone.utc),
                message_id="cohost-message",
                user_id="viewer-1",
            )
        )

        self.window.response_decision_thread_pool.start.assert_called_once()
        self.assertNotIn("viewer-1", self.window.memory_message_buffers)
        self.assertEqual(store.records["viewer-1"].daily_memory, [])

    def test_training_capture_requires_runtime_viewer_opt_in(self) -> None:
        self.window.settings.ai_training_capture_enabled = True
        self.window.twitch_service.send_message = Mock(return_value=True)
        self.window.training_store.capture = Mock(return_value="example-1")

        self.window.handle_twitch_message(
            TwitchMessage(
                username="Viewer",
                text="!sallytrain on",
                received_at=datetime.now(timezone.utc),
                message_id="training-on",
                user_id="viewer-1",
            )
        )
        self.assertIn("viewer-1", self.window.training_opted_in_users)
        decision = ResponseDecision(
            request_id="training",
            message_id="message-1",
            user_id="viewer-1",
            user_name="Viewer",
            source_text="What do you think, Sally?",
            received_at=datetime.now(timezone.utc).isoformat(),
            decision="reply",
            reply="I think it is a good idea.",
            reason="Direct question.",
            confidence=0.9,
            engagement_type="direct",
            conversation_state="start",
        )

        self.window._capture_training_decision(decision)

        self.window.training_store.capture.assert_called_once_with(
            "viewer-1", decision
        )

    def test_training_delete_command_removes_participant_samples(self) -> None:
        self.window.settings.ai_training_capture_enabled = True
        self.window.training_opted_in_users.add("viewer-1")
        self.window.training_store.delete_participant.return_value = 3
        self.window.twitch_service.send_message = Mock(return_value=True)

        self.window.handle_twitch_message(
            TwitchMessage(
                username="Viewer",
                text="!sallytrain delete",
                received_at=datetime.now(timezone.utc),
                message_id="training-delete",
                user_id="viewer-1",
            )
        )

        self.window.training_store.delete_participant.assert_called_once_with(
            "viewer-1"
        )
        self.assertNotIn("viewer-1", self.window.training_opted_in_users)
        self.assertIn(
            "3 saved training sample(s) were deleted",
            self.window.twitch_service.send_message.call_args.args[0],
        )

    def test_training_disclosure_is_sent_only_once_per_stream(self) -> None:
        self.window.settings.ai_training_capture_enabled = True
        self.window.settings.ai_training_notice_enabled = True
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        self.window.twitch_service.send_pinned_message = Mock(
            return_value=(True, True)
        )
        self.window.settings_store.save = Mock()
        self.window.current_memory_stream_id = "stream-1"

        self.window._maybe_announce_training_capture()
        self.window._maybe_announce_training_capture()

        self.window.twitch_service.send_pinned_message.assert_called_once()
        self.assertIn(
            "Participation is optional",
            self.window.twitch_service.send_pinned_message.call_args.args[0],
        )
        self.assertEqual(
            self.window.settings.ai_training_notice_stream_id,
            "stream-1",
        )
        self.window.settings_store.save.assert_called_once_with(
            self.window.settings
        )

    def test_training_disclosure_is_not_triggered_by_first_chat_message(self) -> None:
        self.window.settings.ai_training_capture_enabled = True
        self.window.settings.ai_training_notice_enabled = True
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        self.window.twitch_service.send_pinned_message = Mock(
            return_value=(True, True)
        )
        self.window.current_memory_stream_id = "stream-1"
        self.window.response_decision_thread_pool.start = Mock()

        self.window.handle_twitch_message(
            TwitchMessage(
                username="Viewer",
                text="hello chat",
                received_at=datetime.now(timezone.utc),
                message_id="ordinary-chat",
                user_id="viewer-1",
            )
        )

        self.window.twitch_service.send_pinned_message.assert_not_called()

    def test_twitch_chat_turns_urls_into_links(self) -> None:
        self.window.ui.twitchChannelEdit.setText("channel")
        self.window.twitch_service.connect("channel")
        self.window.twitch_service.simulate_message(
            "viewer",
            "See https://example.com/test",
        )
        self.application.processEvents()

        self.assertIn(
            "<a href='https://example.com/test'>",
            self.window.ui.twitchChatOutput.toHtml(),
        )

    def test_twitch_moderation_notice_is_shown_in_chat(self) -> None:
        notice = TwitchChatNotice(
            kind="delete",
            text="A message from viewer was deleted.",
            received_at=datetime.now(timezone.utc),
            target_message_id="message-1",
        )

        self.window.handle_twitch_notice(notice)

        self.assertIn(
            "A message from viewer was deleted.",
            self.window.ui.twitchChatOutput.toPlainText(),
        )

    def test_twitch_moderation_events_remove_only_authoritative_live_entries(self) -> None:
        view = self.window.ui.twitchChatOutput
        view.clear()
        for message_id, user_id, text in (
            ("message-1", "viewer-1", "spam one"),
            ("message-2", "viewer-2", "same display name remains"),
            ("message-3", "viewer-1", "spam two"),
        ):
            view.append_message(
                TwitchMessage(
                    username="Viewer",
                    text=text,
                    received_at=datetime.now(timezone.utc),
                    message_id=message_id,
                    user_id=user_id,
                )
            )
        self.window.twitch_chat_has_content = True
        self.window.twitch_message_count = 3

        self.window.handle_twitch_notice(
            TwitchChatNotice(
                kind="delete",
                text="A message was deleted.",
                received_at=datetime.now(timezone.utc),
                target_message_id="message-1",
                target_user_id="viewer-1",
            )
        )
        self.window.handle_twitch_notice(
            TwitchChatNotice(
                kind="clear_user",
                text="Messages from Viewer were cleared.",
                received_at=datetime.now(timezone.utc),
                target_user_id="viewer-1",
                target_user_login="Viewer",
            )
        )

        self.assertNotIn("spam one", view.toPlainText())
        self.assertNotIn("spam two", view.toPlainText())
        self.assertIn("same display name remains", view.toPlainText())
        self.assertEqual(self.window.twitch_message_count, 1)
        self.chatter_history_store.delete.assert_not_called()

    def test_twitch_full_chat_clear_leaves_sane_empty_live_state(self) -> None:
        view = self.window.ui.twitchChatOutput
        self.window._last_twitch_auth_state = TwitchAuthState.SIGNED_IN
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        view.clear()
        view.append_message(
            TwitchMessage(
                username="Viewer",
                text="hello",
                received_at=datetime.now(timezone.utc),
                message_id="message-1",
                user_id="viewer-1",
            )
        )
        self.window.twitch_chat_has_content = True
        self.window.twitch_message_count = 1

        self.window.handle_twitch_notice(
            TwitchChatNotice(
                kind="clear",
                text="Chat was cleared by a moderator.",
                received_at=datetime.now(timezone.utc),
            )
        )

        self.assertEqual(view.history.entries, ())
        self.assertFalse(self.window.twitch_chat_has_content)
        self.assertEqual(self.window.twitch_message_count, 0)
        self.assertIn("Welcome to your channel's chat.", view.toPlainText())
        self.assertNotIn("Chat was cleared", view.toPlainText())

    def test_worker_originating_moderation_notice_crosses_qt_bridge(self) -> None:
        view = self.window.ui.twitchChatOutput
        view.clear()
        view.append_message(
            TwitchMessage(
                username="Viewer",
                text="worker spam",
                received_at=datetime.now(timezone.utc),
                message_id="message-1",
                user_id="viewer-1",
            )
        )
        self.window.twitch_chat_has_content = True
        notice = TwitchChatNotice(
            kind="delete",
            text="A message was deleted.",
            received_at=datetime.now(timezone.utc),
            target_message_id="message-1",
            target_user_id="viewer-1",
        )

        worker = Thread(
            target=self.window.twitch_bridge.handle_notice_received,
            args=(notice,),
        )
        worker.start()
        worker.join()

        self.assertIsNotNone(view.history.get("message-message-1"))
        self.assertIn("worker spam", view.toPlainText())
        self.application.processEvents()
        self.assertIsNone(view.history.get("message-message-1"))
        self.assertNotIn("worker spam", view.toPlainText())

    def test_twitch_timestamp_can_be_hidden(self) -> None:
        self.window.settings = AppSettings(
            twitch_chat_show_timestamps=False
        )
        self.window._apply_settings(self.window.settings)
        self.window.ui.twitchChannelEdit.setText("channel")
        self.window.ui.twitchConnectButton.click()
        self.window.twitch_service.simulate_message("viewer", "hello")
        self.application.processEvents()

        self.assertEqual(
            self.window.ui.twitchChatOutput.toPlainText().strip(),
            "viewer: hello",
        )


    def test_disconnected_chat_never_launches_ai_or_generates_replies(self) -> None:
        self.window.ai_lifecycle.disconnect()
        self.window.response_decision_thread_pool.start = Mock()
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        self.window.twitch_service.send_message = Mock(return_value=True)

        self.window.handle_twitch_message(
            TwitchMessage(
                username="Viewer",
                text="ordinary chat",
                received_at=datetime.now(timezone.utc),
                message_id="ordinary",
                user_id="viewer-1",
            )
        )
        self.window.handle_twitch_message(
            TwitchMessage(
                username="Viewer",
                text="sally what was y0gurt working on?",
                received_at=datetime.now(timezone.utc),
                message_id="direct",
                user_id="viewer-1",
            )
        )

        self.window.response_decision_thread_pool.start.assert_not_called()
        self.window.twitch_service.send_message.assert_not_called()
        self.assertIn("sally what was y0gurt working on?", self.window.ui.twitchChatOutput.toPlainText())
        self.test_report_store.record.assert_not_called()

    def test_external_ai_request_error_does_not_generate_a_local_reply(self) -> None:
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        self.window.twitch_service.send_message = Mock(return_value=True)
        message = ResponseMessage(
            request_id="failed-request",
            message_id="failed-message",
            user_id="viewer-1",
            user_name="Viewer",
            text="hey sally, are you there?",
            received_at=datetime.now(timezone.utc).isoformat(),
            directed_at_ai=True,
        )
        self.window._response_batch_failed(
            ((message,), self.window.ai_connection_generation),
            ValueError("External AI rejected the request"),
        )
        self.window.twitch_service.send_message.assert_not_called()
        self.assertFalse(self.window.response_decision_in_flight)

    def test_repeated_signed_in_events_do_not_restart_twitch(self) -> None:
        self.window.twitch_auth.token = Mock(scopes=[], user_id="channel-1")
        self.window.twitch_service.state = TwitchConnectionState.CONNECTED
        self.window.twitch_service.channel = "channel"
        self.window.twitch_service.connect = Mock()
        self.window.twitch_service.disconnect = Mock()
        self.window._last_twitch_auth_state = TwitchAuthState.SIGNED_IN
        self.window._last_twitch_bot_auth_state = TwitchAuthState.SIGNED_IN

        self.window.handle_twitch_auth_changed(TwitchAuthState.SIGNED_IN, "channel")
        self.window.handle_twitch_bot_auth_changed(
            TwitchAuthState.SIGNED_IN, "testbot"
        )

        self.window.twitch_service.disconnect.assert_not_called()
        self.window.twitch_service.connect.assert_not_called()

    def test_initial_signed_in_transition_connects_when_disconnected(self) -> None:
        self.window.twitch_auth.token = Mock(scopes=[], user_id="channel-1")
        self.window.twitch_service.state = TwitchConnectionState.DISCONNECTED
        self.window.twitch_service.connect = Mock(return_value=True)
        self.window._last_twitch_auth_state = TwitchAuthState.SIGNED_OUT

        self.window.handle_twitch_auth_changed(TwitchAuthState.SIGNED_IN, "channel")

        self.window.twitch_service.connect.assert_called_once()

    def test_transport_failure_disconnects_clears_queue_and_blocks_stale_result(self) -> None:
        generation = self.window.ai_connection_generation
        message = ResponseMessage(
            request_id="request",
            message_id="message",
            user_id="viewer-1",
            user_name="Viewer",
            text="ordinary chat",
            received_at=datetime.now(timezone.utc).isoformat(),
        )
        self.window.response_decision_queue.append(message)
        self.window._response_batch_failed(
            ((message,), generation), ConnectionRefusedError("refused")
        )

        self.assertIs(
            self.window.ai_connection_state, AIConnectionState.DISCONNECTED
        )
        self.assertEqual(list(self.window.response_decision_queue), [])
        self.window.twitch_service.send_message = Mock(return_value=True)
        stale = ResponseDecision(
            request_id="request",
            message_id="message",
            user_id="viewer-1",
            user_name="Viewer",
            source_text="hey sally",
            received_at=datetime.now(timezone.utc).isoformat(),
            decision="reply",
            reply="stale reply",
            reason="direct",
            confidence=1.0,
        )
        self.window._apply_response_batch(ResponseBatchResult((stale,), generation))
        self.window.twitch_service.send_message.assert_not_called()

    def test_ai_reopens_only_after_new_presence_and_successful_health(self) -> None:
        self.window.ai_lifecycle.disconnect()
        self.window.response_decision_thread_pool.start = Mock()
        self.window.response_decision_queue.append(
            ResponseMessage(
                request_id="request",
                message_id="message",
                user_id="viewer-1",
                user_name="Viewer",
                text="hello",
                received_at=datetime.now(timezone.utc).isoformat(),
            )
        )
        self.window._start_next_response_batch()
        self.window.response_decision_thread_pool.start.assert_not_called()

        with patch.object(self.window, "_check_streamhouse_ai"):
            self.window._handle_streamhouse_ai_presence(PROTOCOL_VERSION, 9123)
        generation = self.window.ai_connection_generation
        self.window._apply_streamhouse_ai_health(
            StreamhouseAIHealthResult(
                StreamhouseAIStatus(True, PROTOCOL_VERSION), {}, generation
            )
        )
        self.window.response_decision_queue.append(
            ResponseMessage(
                request_id="request-2",
                message_id="message-2",
                user_id="viewer-1",
                user_name="Viewer",
                text="hello again",
                received_at=datetime.now(timezone.utc).isoformat(),
            )
        )
        self.window._start_next_response_batch()
        self.window.response_decision_thread_pool.start.assert_called_once()

    def test_shutdown_persistence_attempts_both_dirty_stores_after_failure(self) -> None:
        self.window.chatter_history.save = Mock(side_effect=OSError("disk full"))
        self.window.session_store.save = Mock()

        self.assertFalse(self.window._save_chatter_history())

        self.window.chatter_history.save.assert_called_once_with()
        self.window.session_store.save.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
