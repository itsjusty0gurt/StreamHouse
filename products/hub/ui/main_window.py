import json
import csv
import logging
import re
import sys
from collections import deque
from collections.abc import Iterator
from time import monotonic
from uuid import uuid4
from dataclasses import asdict, replace
from datetime import datetime, time, timedelta, timezone
from html import escape
from pathlib import Path

from PySide6.QtCore import (
    QPoint,
    QSignalBlocker,
    QThread,
    QThreadPool,
    QTime,
    QTimer,
    Qt,
    Signal,
    Slot,
    QUrl,
)
from PySide6.QtGui import QCloseEvent, QColor, QCursor, QDesktopServices, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QBoxLayout,
    QButtonGroup,
    QComboBox,
    QCheckBox,
    QDialog,
    QDockWidget,
    QFormLayout,
    QFileDialog,
    QFrame,
    QGroupBox,
    QGridLayout,
    QHeaderView,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QScrollArea,
    QSplitter,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QTimeEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from products.hub.core.events import Events
from products.hub.core.diagnostics import DiagnosticsService
from products.hub.config.product import ISSUE_TRACKER_URL
from shared.streamhouse_runtime.logger import Logger
from shared.streamhouse_runtime.redaction import redact_secret_text
from products.hub.core.preferences import GuardedHubPreferences
from shared.streamhouse_ui import install_window_chrome
from products.hub.core.settings import AppSettings, SettingsStore
from products.hub.integrations.local_api import HubIntegrationController
from products.hub.integrations.music_player import (
    MUSIC_PROTOCOL_VERSION,
    MusicConnectionState,
    MusicPlayerConfig,
    MusicPlayerConfigStore,
    MusicPlayerService,
    MusicPlayerEvent,
    MusicVariableProvider,
)
from products.hub.integrations.music_triggers import MUSIC_TRIGGER_TYPES, MusicTriggerStore
from products.hub.automation.service import AutomationService
from products.hub.automation.routines import RoutineStore
from products.hub.automation.quick_actions import QuickActionStore
from products.hub.automation.models import AutomationExecutionResult, TriggerEvent
from products.hub.automation.custom_variables import CustomVariableStore
from products.hub.automation.variable_providers import (
    AdsVariableProvider,
    ChannelInformationVariableProvider,
    CounterVariableProvider,
    CustomVariableProvider,
    core_context_provider,
    obs_context_provider,
    runtime_provider,
)
from products.hub.automation.variable_registry import VariableRegistry
from products.hub.automation.core_triggers import CORE_TRIGGER_TYPES, CoreTriggerStore
from products.hub.automation.condition_trigger_runtime import CoreIfTriggerRuntime
from products.hub.automation.system_trigger_runtime import SystemTriggerRuntime
from products.hub.automation.windows_system_triggers import WindowsHotkeys
from products.hub.automation.timer_scheduler import AutomationTimerScheduler
from products.hub.ui.timers_page import TimersPage
from products.hub.automation.core_tasks import (
    CloseApplicationTask,
    CommentTask,
    DesktopNotificationTask,
    LaunchApplicationTask,
    OpenTargetTask,
    PlayAudioTask,
    StopAudioTask,
    PythonScriptTask,
    RandomDelayTask,
    WaitTask,
    WaitForServiceTask,
)
from products.hub.automation.tasks import TaskRegistry
from products.hub.automation.task_catalog import CORE_TASK_METADATA
from products.hub.automation.variable_tasks import RunRoutineTask, register_variable_tasks
from products.hub.automation.async_tasks import TaskDispatcher
from products.hub.automation.control_tasks import register_control_tasks
from products.hub.automation.custom_event_tasks import (
    CustomEventDispatcher, LogMessageTask, SendCustomEventTask,
)
from products.hub.automation.http_request_task import HttpRequestTask
from products.hub.automation.keyboard_press_task import KeyboardPressTask
from products.hub.automation.trigger_state import SetTriggerStateTask, TriggerState
from products.hub.automation.logic_tasks import register_logic_tasks
from products.hub.automation.music_tasks import register_music_tasks
from products.hub.automation.file_tasks import register_file_tasks
from products.hub.automation.value_tasks import register_value_tasks
from products.hub.automation.queues import AutomationQueueManager, AutomationQueueStore
from products.hub.counters.service import CounterService
from products.hub.counters.store import CounterStore
from products.hub.counters.tasks import register_counter_tasks
from shared.streamhouse_shared.models import (
    BufferedChatMessage,
    ResponseDecision,
    ResponseMessage,
)
from shared.streamhouse_shared.response_policy import ResponsePolicy
from shared.streamhouse_shared.viewer_context import build_viewer_context
from shared.streamhouse_shared.presence_protocol import STREAMHOUSE_AI_PRESENCE_MESSAGE
from products.hub.streamhouse_hub.ai_remote_stores import (
    StreamhouseAITestReportStore as AITestReportStore,
    StreamhouseAITrainingStore as TrainingStore,
)
from products.hub.streamhouse_hub.ai_client import StreamhouseAIClient
from products.hub.streamhouse_hub.ai_lifecycle import (
    AIConnectionLifecycle,
    AIConnectionState,
)
from shared.streamhouse_shared.protocol import PROTOCOL_VERSION
from products.hub.core.window_state import WindowStateStore
from products.hub.core.window_geometry import WindowGeometryController
from products.hub.config.twitch import (
    TWITCH_AD_SCOPES,
    TWITCH_BOT_SCOPES,
    TWITCH_CHANNEL_SNAPSHOT_SCOPES,
    TWITCH_SCOPES,
)
from products.hub.twitch.catalog import EVENTSUB_SUBSCRIPTIONS, EventSubSubscription
from products.hub.twitch.auth import TwitchAuthState
from products.hub.twitch.activity import ENGAGEMENT_ACTIVITY_CATEGORIES
from products.hub.twitch.activity_history import (
    ActivityHistoryStore,
    PersistedActivity,
)
from products.hub.twitch.chatter_history import ChatterHistoryStore
from products.hub.twitch.user_groups import (
    UserGroupService,
    UserGroupStore,
)
from products.hub.twitch.commands import (
    ExternalCommand,
    TwitchCommandPermission,
    TwitchCommandSetupState,
    TwitchCommandTrigger,
    TwitchCommandTriggerOutcome,
    TwitchCommandTriggerStore,
)
from products.hub.twitch.default_commands import (
    DefaultCommandDefinition,
    default_command_definitions,
)
from products.hub.twitch.channel_information import ChannelInformationStore
from products.hub.twitch.tasks import SendTwitchChatMessageTask
from products.hub.modules import (
    ActionRegistry,
    AutomationSubpageRegistry,
    BackupContributorRegistry,
    ModuleContext,
    ModuleDockRegistry,
    ModuleRegistry,
    ModuleTabRegistry,
    TriggerProviderRegistry,
)
from products.hub.modules.bootstrap import create_bundled_module_registry
from products.hub.modules.bundled.twitch import TWITCH_MODULE_ID, TwitchModule
from products.hub.version import HUB_VERSION
from products.hub.twitch.ads import AdsDomainEvent, COMMERCIAL_COOLDOWN_UNKNOWN
from products.hub.twitch.automation_triggers import TwitchEventTriggerStore
from products.hub.twitch.models import (
    TwitchChatNotice,
    TwitchEvent,
    TwitchEventDiagnostic,
    TwitchMessage,
)
from products.hub.twitch.service import TwitchConnectionState
from products.hub.twitch.session_history import StreamSessionStore, StreamSessionTracker
from products.hub.twitch.health import TwitchHealth
from products.hub.twitch.analytics import AnalyticsSnapshot, build_analytics
from products.hub.twitch.simulator import create_eventsub_notification
from products.hub.ui.generated.ui_mainwindow import Ui_MainWindow
from products.hub.ui.dashboard_page import DashboardPage
from products.hub.ui.page_header import PageHeader
from products.hub.ui.profile_publication import ProfilePublication
from products.hub.twitch.viewer_merge import ViewerMerge
from products.hub.automation.transfer import publish_automation_edit, reserve_provider_edit
from shared.streamhouse_runtime.store_presence import bound_inventory_for
from products.hub.ui.backup_dialogs import (
    BackupJob,
    BackupSelectionDialog,
    RestoreSelectionDialog,
)
from products.hub.ui.users_page import UsersPage
from products.hub.ui.counters_page import CountersPage
from products.hub.ui.raid_page import RaidPage
from products.hub.ui.log_handler import QtLogHandler
from products.hub.ui.twitch_bridge import TwitchEventBridge
from products.hub.twitch.chat_entries import TwitchChatEntry
from products.hub.twitch.chat_helper import (
    TwitchUserSuggestion, mentions_authenticated_broadcaster,
)
from products.hub.ui.structured_twitch_chat_view import TwitchChatView
from products.hub.ui.twitch_chat_input import (
    TwitchChatComposer,
    TwitchChatInputController,
    TwitchManualChatSender,
    TwitchSlashActionWorker,
    install_chat_variable_picker,
    is_twitch_action_message,
    render_chat_message,
)
from products.hub.twitch.slash_commands import (
    TwitchSlashRequest,
    parse_twitch_slash_request,
    slash_command,
)
from products.hub.ui.twitch_command_dialog import ExternalCommandDialog, TwitchCommandDialog
from products.hub.ui.channel_snapshot_worker import (
    ChannelSnapshotResult,
    ChannelSnapshotWorker,
)
from products.hub.ui.ads_worker import AdsActionWorker
from products.hub.ui.controllers.release_controller import ReleaseController, RestoreOnExit
from products.hub.ui.memory_worker import MemoryExtractionResult, MemoryExtractionWorker
from products.hub.ui.response_worker import ResponseBatchResult, ResponseDecisionWorker
from products.hub.ui.streamhouse_ai_worker import StreamhouseAIHealthResult, StreamhouseAIHealthWorker
from products.hub.ui.automation_page import AutomationPage
from products.hub.ui.wiki_page import WikiPage
from products.hub.ui.channel_points_page import ChannelPointsPage
from products.hub.ui.channel_information_page import ChannelInformationPage
from products.hub.ui.twitch_chat_workspace import TwitchChatWorkspaceLayout
from products.hub.ui.table_sizing import configure_semantic_columns
from products.hub.ui.live_workspace import LiveWorkspace, QuickActionsPanel
from shared.streamhouse_shared.responsive import (
    LAYOUT_MODE_AUTOMATIC,
    LAYOUT_MODE_LANDSCAPE,
    LAYOUT_MODE_PORTRAIT,
    normalize_layout_mode,
    resolve_orientation,
)
from products.hub.soundboard.server import SoundboardLocalServer
from products.hub.soundboard.store import SoundboardStore
from products.hub.soundboard.relay import (
    SoundboardRelayClient,
    SoundboardRelayConfig,
    SoundboardRelayConfigStore,
)

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _STREAMHOUSE_AI_PRESENCE_MESSAGE_ID = int(
        ctypes.windll.user32.RegisterWindowMessageW(
            STREAMHOUSE_AI_PRESENCE_MESSAGE
        )
    )
else:
    _STREAMHOUSE_AI_PRESENCE_MESSAGE_ID = 0


class StreamMetricCard(QFrame):
    """A compact, high-contrast metric inside Stream Overview."""

    def __init__(
        self,
        title: str,
        value: str,
        accent: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("streamMetricCard")
        self.setMinimumWidth(76)
        self._accent = accent
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 8)
        layout.setSpacing(2)
        self.title_label = QLabel(title.upper(), self)
        self.title_label.setObjectName("streamMetricTitle")
        self.title_label.setStyleSheet(
            "color:#9b9ba6; font-size:9px; font-weight:600; "
            "letter-spacing:0.5px; border:none; background:transparent;"
        )
        self.value_label = QLabel(value, self)
        self.value_label.setObjectName("streamMetricValue")
        layout.addWidget(self.title_label)
        layout.addWidget(self.value_label)
        self.set_accent(accent)

    def set_accent(self, color: str) -> None:
        accent = QColor(color)
        if not accent.isValid():
            accent = QColor("#bf94ff")
        self._accent = accent.name()
        self.setStyleSheet(
            "QFrame#streamMetricCard {"
            "background-color:#242427;"
            "border:1px solid #3c3c42;"
            f"border-top:3px solid {self._accent};"
            "border-radius:6px;"
            "}"
            "QLabel#streamMetricValue {"
            f"color:{self._accent}; font-size:17px; font-weight:700;"
            "border:none; background:transparent;"
            "}"
        )


class ActivityFeedCard(QFrame):
    """Compact, readable presentation for one persisted Twitch event."""

    def __init__(self, entry: PersistedActivity, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.entry = entry
        self.setObjectName("activityFeedCard")
        self.setAccessibleName(f"{entry.category}: {entry.display_text()}")

        accent = QColor(entry.color)
        if not accent.isValid():
            accent = QColor("#bf94ff")
        accent_color = accent.name()

        self.setStyleSheet(
            "QFrame#activityFeedCard {"
            "background-color: #242427;"
            "border: 1px solid #3c3c42;"
            "border-radius: 6px;"
            "}"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        accent_bar = QFrame(self)
        accent_bar.setObjectName("activityFeedAccent")
        accent_bar.setFixedWidth(4)
        accent_bar.setStyleSheet(
            f"background-color: {accent_color};"
            "border: none;"
            "border-top-left-radius: 5px;"
            "border-bottom-left-radius: 5px;"
        )
        layout.addWidget(accent_bar)

        content = QWidget(self)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(10, 7, 10, 8)
        content_layout.setSpacing(3)

        heading = QHBoxLayout()
        heading.setSpacing(8)
        category_label = QLabel(entry.category.upper(), content)
        category_label.setObjectName("activityFeedCategory")
        category_label.setStyleSheet(
            f"color: {accent_color}; font-size: 10px; font-weight: 700;"
            "letter-spacing: 0.5px; border: none; background: transparent;"
        )
        self.age_label = QLabel(entry.age_text(), content)
        self.age_label.setObjectName("activityFeedAge")
        self.age_label.setStyleSheet(
            "color: #9b9ba6; font-size: 10px; border: none; background: transparent;"
        )
        heading.addWidget(category_label)
        heading.addStretch()
        heading.addWidget(self.age_label)
        content_layout.addLayout(heading)

        body_label = QLabel(entry.text, content)
        body_label.setObjectName("activityFeedBody")
        body_label.setTextFormat(Qt.TextFormat.PlainText)
        body_label.setWordWrap(True)
        body_label.setStyleSheet(
            "color: #efeff1; border: none; background: transparent;"
        )
        body_label.setToolTip(f"<qt>{escape(entry.text)}</qt>")
        content_layout.addWidget(body_label)
        layout.addWidget(content, 1)

    def update_age(self, now: datetime | None = None) -> None:
        """Refresh only the transient age presentation for this card."""
        self.age_label.setText(self.entry.age_text(now))
        self.setAccessibleName(
            f"{self.entry.category}: {self.entry.display_text(now)}"
        )


class MainWindow(QMainWindow):
    counter_refresh_requested = Signal()
    trigger_state_refresh_requested = Signal()
    memory_viewer_refresh_requested = Signal(str)

    def __init__(
        self,
        window_state_store: WindowStateStore | None = None,
        chatter_history_store: ChatterHistoryStore | None = None,
        user_group_store: UserGroupStore | None = None,
        activity_history_store: ActivityHistoryStore | None = None,
        session_store: StreamSessionStore | None = None,
        release_controller: ReleaseController | None = None,
        training_store: TrainingStore | None = None,
        test_report_store: AITestReportStore | None = None,
        twitch_command_trigger_store: TwitchCommandTriggerStore | None = None,
        channel_information_store: ChannelInformationStore | None = None,
        twitch_event_trigger_store: TwitchEventTriggerStore | None = None,
        core_trigger_store: CoreTriggerStore | None = None,
        module_registry: ModuleRegistry | None = None,
        music_trigger_store: MusicTriggerStore | None = None,
        soundboard_store: SoundboardStore | None = None,
        soundboard_server: SoundboardLocalServer | None = None,
        soundboard_relay_config_store: SoundboardRelayConfigStore | None = None,
        soundboard_relay_client: SoundboardRelayClient | None = None,
        diagnostics_service: DiagnosticsService | None = None,
        data_root: Path | None = None,
        auto_upgrade_permissions: bool = True,
        development_version_label: str | None = None,
    ) -> None:
        super().__init__()
        self._hub_started_monotonic = monotonic()
        self.profile_publication = ProfilePublication(self.close, self)

        self.ai_lifecycle = AIConnectionLifecycle(
            self._handle_ai_lifecycle_disconnect
        )

        self.module_registry = module_registry or create_bundled_module_registry()
        twitch_module = self.module_registry.module(TWITCH_MODULE_ID)
        if not isinstance(twitch_module, TwitchModule):
            raise RuntimeError("The bundled Twitch module is unavailable.")
        self.twitch_module = twitch_module
        self.twitch_service = twitch_module.service
        self.ads_service = twitch_module.ads_service
        self.twitch_auth = twitch_module.auth
        self.twitch_bot_auth = twitch_module.bot_auth
        self.twitch_module.bind_ui_factories(
            workspace=self._create_twitch_workspace,
            commands=self._build_twitch_commands_tab,
            live_panels={
                "twitch.chat": self._create_twitch_chat_live_panel,
                "twitch.activity": self._create_twitch_activity_live_panel,
                "twitch.chatters": self._create_twitch_chatters_live_panel,
                "twitch.stream-tools": self._create_twitch_stream_tools_live_panel,
            },
        )
        self._last_twitch_auth_state = self.twitch_auth.state
        self._last_twitch_bot_auth_state = self.twitch_bot_auth.state
        self.window_state_store = window_state_store or WindowStateStore()
        self.chatter_history = (
            chatter_history_store or ChatterHistoryStore()
        )
        self.activity_history = (
            activity_history_store or ActivityHistoryStore()
        )
        self.session_store = session_store or StreamSessionStore()
        self.session_tracker = StreamSessionTracker(self.session_store)
        self.activity_history.defer_save = self.session_store.defer_save = lambda: self.profile_publication.busy
        self.twitch_health = TwitchHealth()
        self.release_controller = release_controller or ReleaseController()
        self.diagnostics_service = diagnostics_service
        self.training_store = training_store or TrainingStore()
        self.test_report_store = test_report_store or AITestReportStore()
        for remote_store in (self.training_store, self.test_report_store):
            set_lifecycle = getattr(remote_store, "set_lifecycle", None)
            if callable(set_lifecycle):
                set_lifecycle(self.ai_lifecycle)
        routine_store = (
            twitch_command_trigger_store.routine_store
            if twitch_command_trigger_store is not None
            else RoutineStore()
        )
        data_root = (
            Path(data_root).expanduser().resolve()
            if data_root is not None
            else routine_store.path.parent.parent.expanduser().resolve()
        )
        self.data_root = data_root
        # Core owns routine links. Load them before queues or any module
        # validates its trigger catalog, regardless of registration order.
        routine_store.load()
        if twitch_command_trigger_store is not None:
            self.twitch_module.bind_command_store(twitch_command_trigger_store)
        if channel_information_store is not None:
            self.twitch_module.bind_channel_information_store(
                channel_information_store
            )
        self.twitch_module.ensure_data_stores(data_root, routine_store)
        self.twitch_command_trigger_store = self.twitch_module.command_store
        self.channel_information_store = self.twitch_module.channel_information_store
        self.twitch_command_trigger_dispatcher = self.twitch_module.command_dispatcher
        if (
            self.twitch_command_trigger_store is None
            or self.channel_information_store is None
            or self.twitch_command_trigger_dispatcher is None
        ):
            raise RuntimeError("The Twitch module data stores are unavailable.")
        self.core_trigger_store = core_trigger_store or CoreTriggerStore(
            path=routine_store.path.with_name("core_triggers.json"),
            routine_store=routine_store,
        )
        if twitch_event_trigger_store is not None:
            self.twitch_module.bind_trigger_store(twitch_event_trigger_store)
        elif self.twitch_module.trigger_store is None:
            self.twitch_module.bind_trigger_store(
                TwitchEventTriggerStore(
                    data_root / "twitch" / "event_triggers.json",
                    routine_store,
                )
            )
        self.twitch_event_trigger_store = self.twitch_module.trigger_store
        if self.twitch_event_trigger_store is None:
            raise RuntimeError("The Twitch trigger store is unavailable.")
        self.user_group_store = user_group_store or UserGroupStore(
            data_root / "memory" / "user_groups.json"
        )
        self.user_groups = UserGroupService(self.user_group_store)
        try:
            self.user_group_store.load()
        except (OSError, ValueError, json.JSONDecodeError) as error:
            Logger.warning(
                f"Could not load user groups: {error}",
                source="DATA",
            )
        prefs = self.window_state_store.settings
        self.music_player_config_store = MusicPlayerConfigStore(
            settings=prefs if isinstance(prefs, GuardedHubPreferences) else None,
        )
        try:
            self.music_player_config = self.music_player_config_store.load()
        except (TypeError, ValueError) as error:
            self.music_player_config = MusicPlayerConfig()
            Logger.warning(
                f"Could not load local Music Player settings: {error}",
                source="APP",
            )
        self.music_player_service = MusicPlayerService(parent=self)
        self.music_player_service.configure(self.music_player_config)
        self.music_trigger_store = music_trigger_store or MusicTriggerStore(
            routine_store.path.with_name("music_triggers.json"),
            routine_store,
        )
        self.soundboard_store = soundboard_store or SoundboardStore(
            data_root / "twitch" / "soundboard.json"
        )
        try:
            self.soundboard_store.load()
        except (OSError, ValueError, json.JSONDecodeError) as error:
            self.soundboard_store.pages = []
            Logger.warning(
                f"Could not load the viewer soundboard: {error}",
                source="TWITCH",
            )
        self.soundboard_relay_config_store = (
            soundboard_relay_config_store
            or SoundboardRelayConfigStore(
                data_root / "twitch" / "soundboard-relay.json"
            )
        )
        try:
            self.soundboard_relay_config, self.soundboard_relay_key = (
                self.soundboard_relay_config_store.load()
            )
        except (OSError, ValueError, json.JSONDecodeError) as error:
            self.soundboard_relay_config = SoundboardRelayConfig()
            self.soundboard_relay_key = ""
            Logger.warning(
                f"Could not load soundboard relay settings: {error}",
                source="TWITCH",
            )
        self.custom_variable_store = CustomVariableStore(
            routine_store.path.with_name("variables.json")
        )
        self.custom_variable_store.load_for_startup()
        self.automation_queue_store = AutomationQueueStore(
            routine_store.path.with_name("queues.json")
        )
        self.automation_queue_store.load(
            required_queue_ids=(routine.queue_id for routine in routine_store.routines),
        )
        self.automation_queue_manager = AutomationQueueManager(
            self.automation_queue_store
        )
        twitch_module_status = self.module_registry.status("streamhouse.twitch")
        self.twitch_runtime_enabled = (
            twitch_module_status is None or twitch_module_status.enabled
        )
        self.action_registry = ActionRegistry()
        self.module_tab_registry = ModuleTabRegistry()
        self.module_dock_registry = ModuleDockRegistry()
        self.automation_subpage_registry = AutomationSubpageRegistry()
        self.trigger_provider_registry = TriggerProviderRegistry()
        self.backup_contributor_registry = BackupContributorRegistry()
        self.counter_store = CounterStore(data_root / "counters")
        self.counter_service = CounterService(
            self.counter_store,
            bot_checker=self.user_groups.is_bot,
        )
        self._counter_change_callback = self._handle_counter_service_change
        self.counter_service.subscribe_changes(self._counter_change_callback)
        self.counter_refresh_requested.connect(self._refresh_counters_page)
        self.variable_registry = VariableRegistry()
        self.variable_registry.register(core_context_provider())
        self.variable_registry.register(obs_context_provider())
        self.variable_registry.register(
            runtime_provider(
                self._variable_twitch_values,
                hub_uptime=self._hub_uptime_text,
                stream_uptime=self._stream_uptime_text,
            )
        )
        self.variable_registry.register(
            AdsVariableProvider(lambda: self.ads_service.state.values())
        )
        self.variable_registry.register(
            ChannelInformationVariableProvider(self.channel_information_store)
        )
        self.variable_registry.register(
            CustomVariableProvider(self.custom_variable_store)
        )
        self._custom_variable_change_callback = (
            lambda name: self.variable_registry.notify_changed((f"custom.{name}",))
        )
        self.custom_variable_store.subscribe_changes(
            self._custom_variable_change_callback
        )
        self.variable_registry.register(
            CounterVariableProvider(
                self.counter_service,
                lambda: (
                    getattr(self, "current_memory_stream_id", "")
                    if getattr(self, "stream_is_live", False)
                    else ""
                ),
            )
        )
        self.variable_registry.register(MusicVariableProvider(self.music_player_service))
        self.twitch_command_trigger_store.variable_registry = self.variable_registry
        self.task_registry = TaskRegistry(CORE_TASK_METADATA)
        self.task_registry.register(CommentTask())
        self.task_registry.register(LaunchApplicationTask())
        self.task_registry.register(CloseApplicationTask())
        self.wait_task = WaitTask()
        self.task_registry.register(self.wait_task)
        self.task_registry.register(RandomDelayTask())
        self.task_registry.register(OpenTargetTask())
        self.task_registry.register(DesktopNotificationTask())
        self.play_audio_task = PlayAudioTask()
        self.task_registry.register(self.play_audio_task)
        self.task_registry.register(StopAudioTask(self.play_audio_task))
        self.task_registry.register(HttpRequestTask(self.variable_registry))
        self.task_registry.register(KeyboardPressTask())
        self.task_registry.register(PythonScriptTask(self.variable_registry))
        register_variable_tasks(self.task_registry, self.custom_variable_store)
        register_control_tasks(
            self.task_registry,
            self.twitch_command_trigger_store.routine_store,
            self.automation_queue_store,
            self.automation_queue_manager,
        )
        register_file_tasks(self.task_registry)
        register_value_tasks(self.task_registry)
        register_counter_tasks(
            self.task_registry,
            self.counter_service,
            lambda: (
                getattr(self, "current_memory_stream_id", "")
                if getattr(self, "stream_is_live", False)
                else ""
            ),
        )
        self.task_registry.register(
            WaitForServiceTask(
                self._service_connected
            )
        )
        register_music_tasks(
            self.task_registry,
            self.music_player_service,
            self.variable_registry,
        )
        self.automation_task_dispatcher = TaskDispatcher(
            self, defer_delivery=lambda: self.profile_publication.busy,
        )
        self.automation_service = AutomationService(
            self.twitch_command_trigger_store.routine_store,
            self.task_registry,
            self.custom_variable_store,
            self.automation_queue_manager,
            self.variable_registry,
            task_dispatcher=self.automation_task_dispatcher,
            defer_profile_reads=lambda: self.profile_publication.busy,
        )
        self.command_automation_service = AutomationService(
            self.twitch_command_trigger_store.routine_store,
            self.task_registry,
            self.custom_variable_store,
            self.automation_queue_manager,
            variable_registry=self.variable_registry,
            defer_profile_reads=lambda: self.profile_publication.busy,
        )
        self._initialize_modules(data_root, routine_store)
        self.custom_event_dispatcher = CustomEventDispatcher(
            self.core_trigger_store, self.automation_service,
            lambda execution, label: self.automation_page.record_execution(execution, label),
            parent=self,
        )
        self.trigger_state = TriggerState(
            routine_store, self.trigger_provider_registry,
            (
                ("Core", self.core_trigger_store, CORE_TRIGGER_TYPES),
                ("Music", self.music_trigger_store, MUSIC_TRIGGER_TYPES),
                ("Twitch", self.twitch_command_trigger_store, {}),
            ),
            self.trigger_state_refresh_requested.emit,
            local_available=lambda provider: provider != "Twitch" or self.twitch_runtime_enabled,
        )
        self.task_registry.register(SendCustomEventTask(self.variable_registry, self.custom_event_dispatcher))
        self.task_registry.register(SetTriggerStateTask(self.trigger_state))
        self.task_registry.register(LogMessageTask(self.variable_registry))
        self.release_controller.backups.contributors = self.backup_contributor_registry
        self.local_integration = HubIntegrationController(
            self.automation_service,
            parent=self,
        )
        self.soundboard_server = soundboard_server or SoundboardLocalServer(
            self.soundboard_store,
            self,
        )
        self.soundboard_server.trigger_requested.connect(
            self._handle_soundboard_trigger
        )
        self.soundboard_relay_client = (
            soundboard_relay_client
            or SoundboardRelayClient(self.soundboard_store, self)
        )
        self.soundboard_relay_client.trigger_received.connect(
            self._handle_soundboard_relay_trigger
        )
        self.task_registry.register(
            RunRoutineTask(
                self.automation_service.run_nested_resumable,
                self.automation_service.routine_name,
            )
        )
        register_logic_tasks(
            self.task_registry, self.automation_service, self.user_groups
        )
        self.training_opted_in_users: set[str] = set()
        self.training_notice_attempt_context = ""
        try:
            self.training_store.load()
        except (OSError, ValueError, json.JSONDecodeError) as error:
            Logger.warning(
                f"Could not load local training examples: {error}",
                source="AI",
            )
        try:
            self.test_report_store.load()
        except (OSError, ValueError, json.JSONDecodeError) as error:
            Logger.warning(
                f"Could not load anonymous AI test diagnostics: {error}",
                source="AI",
            )
        self.core_trigger_store.load()
        self.music_trigger_store.load()
        self.automation_queue_store.require_assignments(
            routine.queue_id for routine in routine_store.routines
        )
        self.automation_timer_scheduler = AutomationTimerScheduler(
            self.core_trigger_store,
            self._handle_timer_automation_event,
            parent=self,
        )
        self.core_if_trigger_runtime = CoreIfTriggerRuntime(
            self.core_trigger_store,
            self.variable_registry,
            self._handle_if_automation_event,
            parent=self,
            defer_profile_reads=lambda: self.profile_publication.busy,
        )
        self.music_player_service.automation_event.connect(
            self._handle_music_automation_event
        )
        self.music_player_service.playback_state_changed.connect(
            self._refresh_music_variable_values
        )
        try:
            self.chatter_history.load()
        except (OSError, ValueError, json.JSONDecodeError) as error:
            Logger.warning(
                f"Could not load Twitch chatter history: {error}",
                source="TWITCH",
            )
        else:
            self._migrate_and_sync_user_groups()
        try:
            self.session_store.load()
        except (OSError, ValueError, json.JSONDecodeError) as error:
            Logger.warning(
                f"Could not load stream sessions: {error}",
                source="TWITCH",
            )
        try:
            self.activity_history.load()
        except (OSError, ValueError, json.JSONDecodeError) as error:
            self.activity_history.entries = []
            Logger.warning(
                f"Could not load Twitch activity history: {error}",
                source="TWITCH",
            )
        self.auto_upgrade_permissions = auto_upgrade_permissions
        self.permission_upgrade_started = False
        self.channel_snapshot_thread_pool = QThreadPool(self)
        self.backup_thread_pool = QThreadPool(self)
        self.backup_thread_pool.setMaxThreadCount(1)
        self._backup_workers: set[BackupJob] = set()
        self._counter_refresh_deferred = False
        self._group_save_deferred = False
        self.twitch_event_trigger_store.defer_first_message_save = lambda: self.profile_publication.busy
        self.profile_publication.busy_changed.connect(self._profile_publication_busy)
        self.profile_publication.worker_failed.connect(self._profile_publication_failed)
        self.channel_snapshot_thread_pool.setMaxThreadCount(1)
        self.slash_action_thread_pool = QThreadPool(self)
        self.slash_action_thread_pool.setMaxThreadCount(1)
        self._slash_action_workers: set[TwitchSlashActionWorker] = set()
        self.ads_thread_pool = QThreadPool(self)
        self.ads_thread_pool.setMaxThreadCount(1)
        self._ads_workers: set[AdsActionWorker] = set()
        self.ads_action_in_flight = False
        self._ads_action_state = None
        self.channel_snapshot_request_id = 0
        self._merged_snapshot_viewers: dict[str, tuple[str, int]] = {}
        self._snapshot_ads_revision = self.ads_service.schedule_revision
        self._snapshot_ads_identity = None
        self.channel_snapshot_in_flight = False
        self.channel_snapshot_warning_cache: set[str] = set()
        self.last_channel_snapshot: ChannelSnapshotResult | None = None
        self.memory_reasoning_thread_pool = QThreadPool(self)
        self.memory_reasoning_thread_pool.setMaxThreadCount(1)
        self.memory_message_buffers: dict[
            str, deque[BufferedChatMessage]
        ] = {}
        self.memory_extraction_in_flight: set[str] = set()
        self.memory_extraction_retry_after: dict[str, float] = {}
        self.response_decision_thread_pool = QThreadPool(self)
        self.response_decision_thread_pool.setMaxThreadCount(1)
        self.response_decision_queue: deque[ResponseMessage] = deque(
            maxlen=100
        )
        self.response_decision_in_flight = False
        self.auto_send_diagnostic_reasons: dict[str, str] = {}
        self.ai_test_report_flush_timer = QTimer(self)
        self.ai_test_report_flush_timer.setSingleShot(True)
        self.ai_test_report_flush_timer.setInterval(750)
        self.ai_test_report_flush_timer.timeout.connect(
            self._flush_ai_test_report
        )
        self.recent_ai_chat: deque[dict[str, str]] = deque(maxlen=100)
        self.last_auto_reply_at = 0.0
        self.last_interjection_at = 0.0
        self.viewer_messages_since_ai_reply = 0
        self.closed_ai_conversations: dict[str, datetime] = {}
        self.current_memory_stream_id = ""
        self.memory_promo_message_count = 0
        self.last_memory_promo_at = 0.0
        self.pending_memory_deletions: dict[str, float] = {}
        self.daily_memory_expiry_pending = True
        self._core_started_fired = False
        self._core_closing_fired = False
        self._shutting_down = False
        self._memory_viewer_refreshing = False
        self._memory_viewer_refresh_pending = False
        self.persistence_shutdown_ok = True
        self.restore_on_exit: RestoreOnExit | None = None
        self.followers_backfilled = False
        self.stream_is_live = False
        self.stream_started_at: datetime | None = None
        self.ui = Ui_MainWindow()
        self.ui.setupUi(self)
        self._memory_viewer_refresh_timer = QTimer(self)
        self._memory_viewer_refresh_timer.setSingleShot(True)
        self._memory_viewer_refresh_timer.timeout.connect(
            self._apply_memory_viewer_list_refresh
        )
        self.window_chrome = install_window_chrome(
            self,
            native_windows_frame=True,
        )
        self._responsive_ready = False
        self._active_layout_orientation = ""
        for page_title in (
            self.ui.dashboardTitleLabel,
            self.ui.twitchTitleLabel,
            self.ui.logsTitleLabel,
            self.ui.settingsTitleLabel,
        ):
            page_title.hide()
        for obsolete_dashboard_widget in (
            self.ui.coreNameLabel,
            self.ui.coreStatusLabel,
            self.ui.aiNameLabel,
            self.ui.aiStatusLabel,
            self.ui.twitchNameLabel,
            self.ui.twitchStatusLabel,
            self.ui.obsNameLabel,
            self.ui.obsStatusLabel,
            self.ui.voiceNameLabel,
            self.ui.voiceStatusLabel,
        ):
            obsolete_dashboard_widget.hide()
        while self.ui.dashboardLayout.count():
            self.ui.dashboardLayout.takeAt(0)
        self.dashboard_page = DashboardPage(
            self.ui.dashboardPage,
            development_version_label=development_version_label,
        )
        self.dashboard_page.connections_requested.connect(self.show_connections)
        self.dashboard_page.create_support_requested.connect(
            self._create_support_bundle
        )
        self.dashboard_page.copy_diagnostics_requested.connect(
            self._copy_diagnostic_summary
        )
        self.dashboard_page.wiki_requested.connect(self.show_wiki)
        self.ui.dashboardLayout.addWidget(self.dashboard_page, 1)
        old_chat_output = self.ui.twitchChatOutput
        self.ui.twitchChatOutput = TwitchChatView(self.ui.twitchChatTab)
        self.ui.twitchChatTabLayout.replaceWidget(
            old_chat_output,
            self.ui.twitchChatOutput,
        )
        self.ui.twitchChatTabLayout.setStretchFactor(self.ui.twitchChatOutput, 1)
        self.ui.twitchChatTabLayout.setSpacing(4)
        old_chat_output.deleteLater()
        self.twitch_chat_variable_picker = install_chat_variable_picker(
            self.variable_registry,
            self.ui.twitchSendEdit,
            self.ui.twitchSendLayout,
            self.ui.twitchChatTab,
        )
        chat_controls = (self.twitch_chat_variable_picker, self.ui.twitchSendButton)
        for widget in (self.ui.twitchSendEdit, *chat_controls):
            self.ui.twitchSendLayout.removeWidget(widget)
        self.ui.twitchSendLayout.addWidget(
            TwitchChatComposer(self.ui.twitchSendEdit, chat_controls, self.ui.twitchChatTab)
        )
        self.twitch_chat_input = TwitchChatInputController(
            self.ui.twitchSendEdit,
            self._known_twitch_chat_users,
            command_store=self.twitch_command_trigger_store,
            autocomplete=self.twitch_chat_variable_picker.autocomplete,
        )
        self.twitch_manual_chat = TwitchManualChatSender(
            self.twitch_service, self.ui.twitchSendEdit, self.twitch_chat_input,
        )
        self.twitch_manual_chat.busy_changed.connect(self._update_manual_chat_button)
        self.twitch_manual_chat.failed.connect(self._report_manual_chat_error)
        self.highlight_broadcaster_mentions_check = QCheckBox(
            "Highlight broadcaster mentions"
        )
        self.ui.twitchChatSettingsLayout.addRow(self.highlight_broadcaster_mentions_check)
        self.ui.twitchConnectButton.hide()
        self.ui.twitchDisconnectButton.hide()
        self.ui.twitchChannelEdit.setReadOnly(True)
        self._build_developer_dock()
        self._build_channel_workspace()
        self._build_ai_connection_runtime()
        self._build_ai_page()
        self._detach_twitch_workspace()
        self._build_automation_page()
        self._build_counters_page()
        self._build_live_workspace()
        self._build_module_tabs()
        self._build_timers_page()
        self._build_wiki_page()
        self._arrange_main_navigation()
        self._build_release_tools()
        self._build_ai_settings()
        self._build_responsive_settings()
        self._build_settings_tabs()
        self._install_page_headers()
        self._make_layout_responsive()
        self.twitch_status_bar_label = QLabel("Twitch: Signed out")
        self.statusBar().addPermanentWidget(self.twitch_status_bar_label)

        self.navigation_group = QButtonGroup(self)
        self.navigation_group.setExclusive(True)
        for button in (
            *self.primary_navigation_buttons,
            *self.utility_navigation_buttons,
            self.connections_button,
            self.ui.logsButton,
        ):
            self.navigation_group.addButton(button)

        self.settings_store = SettingsStore()
        self.settings = self._load_settings()
        self.log_handler = QtLogHandler()
        self.log_handler.setLevel(logging.DEBUG)
        self.log_handler.setFormatter(
            logging.Formatter(
                "%(asctime)s  [%(levelname)s]  "
                "[%(source)s]  %(message)s",
                datefmt="%H:%M:%S",
            )
        )
        self.log_handler.emitter.message_ready.connect(
            self.ui.logOutput.appendPlainText
        )
        Logger.add_handler(self.log_handler)

        self.twitch_bridge = TwitchEventBridge(self)
        self.twitch_bridge.status_changed.connect(
            self.handle_twitch_status_changed
        )
        self.twitch_bridge.message_received.connect(
            self.handle_twitch_message
        )
        self.twitch_bridge.error_received.connect(self.handle_twitch_error)
        self.twitch_bridge.diagnostic_received.connect(
            self.handle_twitch_diagnostic
        )
        self.twitch_bridge.auth_changed.connect(self.handle_twitch_auth_changed)
        self.twitch_bridge.bot_auth_changed.connect(
            self.handle_twitch_bot_auth_changed
        )
        self.twitch_bridge.notice_received.connect(self.handle_twitch_notice)
        self.twitch_bridge.activity_received.connect(self.handle_twitch_activity)
        self.twitch_bridge.transport_health_changed.connect(
            self.handle_twitch_transport_health_changed
        )
        Events.subscribe(
            "twitch_status_changed",
            self.twitch_bridge.handle_status_changed,
        )
        Events.subscribe(
            "twitch_message_received",
            self.twitch_bridge.handle_message_received,
        )
        Events.subscribe(
            "twitch_error",
            self.twitch_bridge.handle_error,
        )
        Events.subscribe(
            "twitch_event_received",
            self.twitch_bridge.handle_diagnostic,
        )
        Events.subscribe(
            "twitch_auth_changed",
            self.twitch_bridge.handle_auth_changed,
        )
        Events.subscribe(
            "twitch_bot_auth_changed",
            self.twitch_bridge.handle_bot_auth_changed,
        )
        Events.subscribe(
            "twitch_notice_received",
            self.twitch_bridge.handle_notice_received,
        )
        Events.subscribe(
            "twitch_event",
            self.twitch_bridge.handle_activity_received,
        )
        Events.subscribe(
            "twitch_transport_health_changed",
            self.twitch_bridge.handle_transport_health_changed,
        )
        self.ui.dashboardButton.clicked.connect(self.show_dashboard)
        self.ui.twitchButton.clicked.connect(self.show_twitch)
        self.automation_button.clicked.connect(self.show_automation)
        self.wiki_button.clicked.connect(self.show_wiki)
        self.connections_button.clicked.connect(self.show_connections)
        self.ui.logsButton.clicked.connect(self.show_logs)
        self.ui.settingsButton.clicked.connect(self.show_settings)
        self.ui.mainStack.currentChanged.connect(self._main_workspace_changed)
        self.ui.testInfoButton.clicked.connect(self.test_info_log)
        self.ui.testWarningButton.clicked.connect(self.test_warning_log)
        self.ui.testErrorButton.clicked.connect(self.test_error_log)
        self.ui.saveSettingsButton.clicked.connect(self.save_settings)
        self.ui.resetSettingsButton.clicked.connect(self.reset_settings)
        self.ui.toggleDeveloperToolsButton.clicked.connect(
            self.toggle_developer_tools
        )
        self.ui.showDeveloperToolsCheck.toggled.connect(
            self._developer_enabled_changed
        )
        self.developer_dock.visibilityChanged.connect(
            self._developer_visibility_changed
        )
        self.ui.twitchConnectButton.clicked.connect(self.connect_twitch)
        self.ui.twitchSignInButton.clicked.connect(self.twitch_auth.sign_in)
        self.ui.twitchSignOutButton.clicked.connect(self.twitch_auth.sign_out)
        self.twitch_bot_sign_in_button.clicked.connect(
            self.twitch_bot_auth.sign_in
        )
        self.twitch_bot_sign_out_button.clicked.connect(
            self.twitch_bot_auth.sign_out
        )
        self.ui.twitchDisconnectButton.clicked.connect(
            self.disconnect_twitch
        )
        self.ui.twitchSendButton.clicked.connect(self.send_twitch_message)
        self.ui.twitchSendEdit.returnPressed.connect(self.send_twitch_message)
        self.ui.simulateTwitchMessageButton.clicked.connect(
            self.simulate_twitch_message
        )
        self.ui.clearTwitchChatButton.clicked.connect(self.clear_twitch_chat)
        self.ui.clearTwitchEventsButton.clicked.connect(
            self.clear_twitch_events
        )
        self.ui.copyTwitchEventButton.clicked.connect(
            self.copy_twitch_event_details
        )
        self.ui.twitchEventSearchEdit.textChanged.connect(
            self._rebuild_twitch_event_table
        )
        self.ui.twitchEventResultCombo.currentTextChanged.connect(
            self._rebuild_twitch_event_table
        )
        self.ui.twitchEventTable.itemSelectionChanged.connect(
            self.show_selected_twitch_event
        )
        self.ui.twitchEventTypeCombo.currentIndexChanged.connect(
            self.reset_twitch_event_payload
        )
        self.ui.resetTwitchEventPayloadButton.clicked.connect(
            self.reset_twitch_event_payload
        )
        self.ui.sendTwitchEventButton.clicked.connect(
            self.send_simulated_twitch_event
        )

        self.twitch_message_count = 0
        self.twitch_chat_has_content = False
        self.ui.twitchChatOutput.document().setMaximumBlockCount(1000)
        self.twitch_event_diagnostics: list[TwitchEventDiagnostic] = []
        self.ui.twitchEventResultCombo.addItems(
            (
                "All results",
                "Processed",
                "Accepted",
                "Ignored",
                "Rejected",
                "Error",
            )
        )
        self.ui.twitchEventTable.setColumnCount(4)
        self.ui.twitchEventTable.setHorizontalHeaderLabels(
            ("Time", "Event", "Summary", "Result")
        )
        event_header = self.ui.twitchEventTable.horizontalHeader()
        event_header.setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        event_header.setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        event_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        event_header.setSectionResizeMode(
            3, QHeaderView.ResizeMode.ResizeToContents
        )
        for subscription in EVENTSUB_SUBSCRIPTIONS:
            self.ui.twitchEventTypeCombo.addItem(
                subscription.display_name,
                subscription,
            )
        chat_index = next(
            (
                index
                for index, subscription in enumerate(EVENTSUB_SUBSCRIPTIONS)
                if subscription.type == "channel.chat.message"
            ),
            0,
        )
        self.ui.twitchEventTypeCombo.setCurrentIndex(chat_index)
        self.reset_twitch_event_payload()

        self._populate_settings_controls()
        self._apply_settings(self.settings)
        self._show_empty_twitch_chat()
        self._show_startup_page()
        self.window_state_store.restore(self)
        self._responsive_ready = True
        self._update_responsive_layout(force=True)
        self.window_geometry = WindowGeometryController(self)
        self.twitch_module.bind_runtime_callbacks(
            refresh_channel_snapshot=self.refresh_channel_snapshot,
            update_stream_overview=self._update_stream_overview_clock,
        )
        self.chatter_history_save_timer = QTimer(self)
        self.chatter_history_save_timer.setInterval(10_000)
        self.chatter_history_save_timer.timeout.connect(
            self._save_chatter_history
        )
        self.chatter_history_save_timer.start()
        self.daily_memory_timer = QTimer(self)
        self.daily_memory_timer.setInterval(60_000)
        self.daily_memory_timer.timeout.connect(self._expire_daily_memory)
        self.daily_memory_timer.start()
        self.activity_age_timer = QTimer(self)
        self.activity_age_timer.timeout.connect(self._refresh_activity_ages)
        self._schedule_activity_age_refresh()
        QTimer.singleShot(2_000, self, self._create_automatic_backup)
        if self.diagnostics_service is not None:
            self.diagnostics_service.set_state_provider(self._diagnostic_state)
            self.dashboard_page.show_abnormal_shutdown_notice(
                self.diagnostics_service.previous_shutdown_abnormal
            )
        # Live modules start only after every UI/event bridge is connected.
        self.module_registry.start_enabled()
        self.auth_maintenance_timer = (
            self.twitch_module.maintenance_timer or QTimer(self)
        )
        self.twitch_subscription_correlation_timer = (
            self.twitch_module.correlation_timer or QTimer(self)
        )
        self.channel_snapshot_timer = (
            self.twitch_module.channel_snapshot_timer or QTimer(self)
        )
        self.stream_overview_timer = (
            self.twitch_module.stream_overview_timer or QTimer(self)
        )
        Logger.info("UI log viewer connected.", source="UI")

    def _build_release_tools(self) -> None:
        group = QGroupBox("Selective Backup & Restore")
        self.release_tools_group = group
        layout = QVBoxLayout(group)
        explanation = QLabel(
            "Back up selected Hub configuration and state. Credentials, chat "
            "history, Support Bundles, and Streamhouse AI data are never included."
        )
        explanation.setWordWrap(True)
        actions = QHBoxLayout()
        self.create_backup_button = QPushButton("Create Backup")
        self.restore_backup_button = QPushButton("Restore Backup")
        self.open_backup_folder_button = QPushButton("Open Backup Folder")
        actions.addWidget(self.create_backup_button)
        actions.addWidget(self.restore_backup_button)
        actions.addWidget(self.open_backup_folder_button)
        actions.addStretch()
        self.automatic_backups_check = QCheckBox(
            "Create a daily backup when eligible data changes"
        )
        self.automatic_backups_check.setChecked(True)
        self.release_tools_status = QLabel("")
        self.release_tools_status.setWordWrap(True)
        layout.addWidget(explanation)
        layout.addLayout(actions)
        layout.addWidget(self.automatic_backups_check)
        layout.addWidget(self.release_tools_status)
        self.ui.settingsLayout.insertWidget(
            max(self.ui.settingsLayout.count() - 1, 0),
            group,
        )
        self.create_backup_button.clicked.connect(self._create_manual_backup)
        self.restore_backup_button.clicked.connect(self._choose_restore_backup)
        self.open_backup_folder_button.clicked.connect(self._open_backup_folder)

    def _build_responsive_settings(self) -> None:
        self.responsive_settings_group = QGroupBox("Window Layout")
        layout = QFormLayout(self.responsive_settings_group)
        self.layout_mode_combo = QComboBox()
        self.layout_mode_combo.addItem("Automatic", LAYOUT_MODE_AUTOMATIC)
        self.layout_mode_combo.addItem("Landscape", LAYOUT_MODE_LANDSCAPE)
        self.layout_mode_combo.addItem("Portrait", LAYOUT_MODE_PORTRAIT)
        saved_mode = normalize_layout_mode(
            self.window_state_store.settings.value(
                "window/layout_mode",
                LAYOUT_MODE_AUTOMATIC,
            )
        )
        self.layout_mode_combo.setCurrentIndex(
            max(self.layout_mode_combo.findData(saved_mode), 0)
        )
        self.layout_mode_combo.setToolTip(
            "Automatic changes layout when the window crosses between "
            "landscape and portrait dimensions."
        )
        layout.addRow("Orientation", self.layout_mode_combo)
        self.layout_mode_combo.currentIndexChanged.connect(
            self._layout_mode_changed
        )

    def _build_settings_tabs(self) -> None:
        self.settings_tabs = QTabWidget(self.ui.settingsPage)
        self.settings_tabs.setObjectName("settingsTabs")
        tab_groups = (
            (
                "Application",
                (
                    self.ui.generalSettingsGroup,
                    self.ui.loggingSettingsGroup,
                    self.responsive_settings_group,
                ),
            ),
            ("Backup & Restore", (self.release_tools_group,)),
            ("Chat", (self.ui.twitchChatSettingsGroup,)),
            ("Developer", (self.ui.developerSettingsGroup,)),
        )
        for title, groups in tab_groups:
            page = QWidget(self.settings_tabs)
            page_layout = QVBoxLayout(page)
            for group in groups:
                self.ui.settingsLayout.removeWidget(group)
                page_layout.addWidget(group)
            page_layout.addStretch()
            self.settings_tabs.addTab(page, title)
        self.ui.settingsLayout.insertWidget(1, self.settings_tabs, 1)

    def _install_page_headers(self) -> None:
        """Apply the shared heading pattern to the visible shell workspaces."""
        self.twitch_page_header = PageHeader(
            "Twitch",
            "Chat, channel tools, community activity, and Twitch management.",
            self.ui.twitchPage,
        )
        self.ui.twitchPageLayout.insertWidget(0, self.twitch_page_header)

        self.connections_page_header = PageHeader(
            "Connections",
            "Connect Twitch and OBS, then review their current health.",
            self.connections_page,
        )
        self.connections_page.layout().insertWidget(
            0, self.connections_page_header
        )

        self.logs_page_header = PageHeader(
            "Logs",
            "Review Hub activity and diagnostics.",
            self.ui.logsPage,
        )
        self.create_support_bundle_button = QPushButton("Create Support Bundle")
        self.copy_diagnostic_summary_button = QPushButton("Copy Diagnostic Summary")
        self.report_bug_button = QPushButton("Report a Bug")
        self.open_logs_folder_button = QPushButton("Open Logs Folder")
        for button in (
            self.create_support_bundle_button,
            self.copy_diagnostic_summary_button,
            self.report_bug_button,
            self.open_logs_folder_button,
        ):
            self.logs_page_header.add_action(button)
        self.create_support_bundle_button.clicked.connect(self._create_support_bundle)
        self.copy_diagnostic_summary_button.clicked.connect(
            self._copy_diagnostic_summary
        )
        self.report_bug_button.clicked.connect(self._report_bug)
        self.open_logs_folder_button.clicked.connect(self._open_logs_folder)
        support_available = self.diagnostics_service is not None
        self.create_support_bundle_button.setEnabled(support_available)
        self.copy_diagnostic_summary_button.setEnabled(support_available)
        self.open_logs_folder_button.setEnabled(support_available)
        self.ui.logsLayout.insertWidget(0, self.logs_page_header)

        self.settings_page_header = PageHeader(
            "Settings",
            "Configure Hub behavior, chat appearance, and developer tools.",
            self.ui.settingsPage,
        )
        self.open_user_data_folder_button = QPushButton("Open User Data Folder")
        self.settings_page_header.add_action(self.open_user_data_folder_button)
        self.settings_page_header.add_action(self.ui.resetSettingsButton)
        self.settings_page_header.add_action(self.ui.saveSettingsButton)
        self.open_user_data_folder_button.clicked.connect(
            self._open_user_data_folder
        )
        self.ui.settingsLayout.insertWidget(0, self.settings_page_header)

    def _make_layout_responsive(self) -> None:
        """Keep hidden pages from imposing their full size on the main window."""
        self.setMinimumSize(520, 360)
        ignored = QSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Ignored,
        )
        self.ui.mainStack.setSizePolicy(ignored)
        for index in range(self.ui.mainStack.count()):
            self.ui.mainStack.widget(index).setSizePolicy(ignored)

        settings_index = self.ui.mainStack.indexOf(self.ui.settingsPage)
        self.settings_container = QScrollArea()
        self.settings_container.setObjectName("settingsScrollArea")
        self.settings_container.setWidgetResizable(True)
        self.settings_container.setFrameShape(QFrame.Shape.NoFrame)
        self.settings_container.setSizePolicy(ignored)
        self.ui.mainStack.removeWidget(self.ui.settingsPage)
        self.settings_container.setWidget(self.ui.settingsPage)
        self.ui.mainStack.insertWidget(settings_index, self.settings_container)

    def _layout_mode_changed(self) -> None:
        if not hasattr(self, "layout_mode_combo"):
            return
        mode = normalize_layout_mode(self.layout_mode_combo.currentData())
        self.window_state_store.settings.setValue("window/layout_mode", mode)
        self.window_state_store.settings.sync()
        self._update_responsive_layout(force=True)

    def _update_responsive_layout(self, *, force: bool = False) -> None:
        if not self._responsive_ready:
            return
        orientation = resolve_orientation(
            self.width(),
            self.height(),
            str(self.layout_mode_combo.currentData()),
            self._active_layout_orientation,
        )
        if not force and orientation == self._active_layout_orientation:
            return
        self._active_layout_orientation = orientation
        self._apply_responsive_layout(
            orientation == LAYOUT_MODE_PORTRAIT
        )

    def _apply_responsive_layout(self, portrait: bool) -> None:
        maximum = 16_777_215
        self.ui.horizontalLayout.setDirection(
            QBoxLayout.Direction.TopToBottom
            if portrait
            else QBoxLayout.Direction.LeftToRight
        )
        self.ui.verticalLayout.setDirection(
            QBoxLayout.Direction.LeftToRight
            if portrait
            else QBoxLayout.Direction.TopToBottom
        )
        if portrait:
            self.setMinimumSize(420, 520)
            self.ui.navigationFrame.setMinimumSize(0, 40)
            self.ui.navigationFrame.setMaximumSize(maximum, 52)
            self.ui.verticalSpacer.changeSize(
                0,
                0,
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Minimum,
            )
        else:
            self.setMinimumSize(520, 360)
            self.ui.navigationFrame.setMinimumSize(120, 0)
            self.ui.navigationFrame.setMaximumSize(180, maximum)
            self.ui.verticalSpacer.changeSize(
                20,
                40,
                QSizePolicy.Policy.Minimum,
                QSizePolicy.Policy.Expanding,
            )
        for button in (
            *self.primary_navigation_buttons,
            *self.utility_navigation_buttons,
        ):
            button.setMinimumWidth(0)
            button.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Fixed,
            )

        for card in self.stream_metric_cards:
            self.stream_stats_layout.removeWidget(card)
            card.setMinimumWidth(55 if portrait else 76)
        if portrait:
            positions = (
                (0, 0, 1, 1),
                (0, 1, 1, 1),
                (0, 2, 1, 1),
                (1, 0, 1, 1),
                (1, 1, 1, 2),
            )
            self.stream_overview_group.setMinimumHeight(130)
            self.stream_overview_group.setMaximumHeight(165)
        else:
            positions = tuple(
                (0, column, 1, 1)
                for column in range(len(self.stream_metric_cards))
            )
            self.stream_overview_group.setMinimumHeight(92)
            self.stream_overview_group.setMaximumHeight(118)
        for card, position in zip(self.stream_metric_cards, positions):
            self.stream_stats_layout.addWidget(card, *position)

        self.ad_footer_layout.setDirection(QBoxLayout.Direction.LeftToRight)
        self.ad_manager_group.setMaximumHeight(165 if portrait else 132)
        self.stream_tools_container.setMaximumHeight(175 if portrait else 138)
        self.twitch_chat_workspace_layout.apply_responsive_layout()
        self.automation_page.set_responsive_orientation(portrait)
        self.ui.horizontalLayout.invalidate()
        self.ui.verticalLayout.invalidate()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_responsive_layout()

    def _build_developer_dock(self) -> None:
        self.developer_dock = QDockWidget("Developer Tools", self)
        self.developer_dock.setObjectName("developerToolsDock")
        self.developer_dock.setAllowedAreas(
            Qt.DockWidgetArea.RightDockWidgetArea
        )
        self.developer_dock.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QDockWidget.DockWidgetFeature.DockWidgetFloatable
            | QDockWidget.DockWidgetFeature.DockWidgetMovable
        )

        tabs = QTabWidget(self.developer_dock)
        tabs.setObjectName("developerToolsTabs")

        message_page = QWidget(tabs)
        message_layout = QVBoxLayout(message_page)
        message_layout.addWidget(self.ui.twitchSimulationGroup)
        message_layout.addStretch()
        tabs.addTab(message_page, "Message")

        event_index = self.ui.twitchDetailTabs.indexOf(
            self.ui.twitchEventsTab
        )
        if event_index >= 0:
            self.ui.twitchDetailTabs.removeTab(event_index)
        self.ui.twitchDetailTabs.tabBar().hide()
        self.ui.twitchChatCountLabel.hide()

        self.ui.twitchEventsTabLayout.removeWidget(
            self.ui.twitchEventSimulatorGroup
        )
        self.logs_tabs = QTabWidget(self.ui.logsPage)
        self.logs_tabs.setObjectName("logsTabs")
        application_log_page = QWidget(self.logs_tabs)
        application_log_layout = QVBoxLayout(application_log_page)
        self.ui.logsLayout.removeWidget(self.ui.logOutput)
        application_log_layout.addWidget(self.ui.logOutput)
        self.logs_tabs.addTab(application_log_page, "Application")
        self.logs_tabs.addTab(self.ui.twitchEventsTab, "Twitch Events")
        self.ui.logsLayout.insertWidget(1, self.logs_tabs)

        developer_events_page = QWidget(tabs)
        developer_events_layout = QVBoxLayout(developer_events_page)
        listener_group = QGroupBox("Listener", developer_events_page)
        listener_layout = QFormLayout(listener_group)
        listener_layout.addRow(
            self.ui.twitchListenerNameLabel,
            self.ui.twitchListenerUrlLabel,
        )
        developer_events_layout.addWidget(listener_group)
        developer_events_layout.addWidget(self.ui.twitchEventSimulatorGroup)
        developer_events_layout.addStretch()
        tabs.addTab(developer_events_page, "Events")

        channel_splitter = QSplitter(Qt.Orientation.Horizontal, self.ui.twitchPage)
        channel_splitter.setObjectName("twitchChannelSplitter")
        self.ui.twitchPageLayout.replaceWidget(
            self.ui.twitchDetailTabs,
            channel_splitter,
        )
        channel_splitter.addWidget(self.ui.twitchDetailTabs)
        channel_splitter.setStretchFactor(0, 3)
        channel_splitter.setSizes([1080])
        self.twitch_channel_splitter = channel_splitter

        logs_page = QWidget(tabs)
        logs_layout = QVBoxLayout(logs_page)
        logs_layout.addWidget(QLabel("Generate test entries in the app log:"))
        logs_layout.addWidget(self.ui.testInfoButton)
        logs_layout.addWidget(self.ui.testWarningButton)
        logs_layout.addWidget(self.ui.testErrorButton)
        logs_layout.addStretch()
        tabs.addTab(logs_page, "Logs")

        self.developer_dock.setWidget(tabs)
        self.addDockWidget(
            Qt.DockWidgetArea.RightDockWidgetArea,
            self.developer_dock,
        )
        self.developer_dock.hide()

    def _build_channel_workspace(self) -> None:
        self.connections_button = QPushButton("Connections")
        self.connections_button.setCheckable(True)
        self.ui.verticalLayout.insertWidget(2, self.connections_button)
        self.connections_page = QWidget()
        connections_layout = QVBoxLayout(self.connections_page)
        self.connections_scroll_area = QScrollArea(self.connections_page)
        self.connections_scroll_area.setObjectName("connectionsScrollArea")
        self.connections_scroll_area.setWidgetResizable(True)
        self.connections_scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.connections_scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.connections_scroll_area.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.connections_content = QWidget(self.connections_scroll_area)
        self.connections_content.setObjectName("connectionsContent")
        self.connections_content.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Minimum,
        )
        self.connections_content_layout = QVBoxLayout(self.connections_content)
        self.connections_content_layout.setContentsMargins(0, 0, 0, 0)
        self.connections_scroll_area.setWidget(self.connections_content)
        connections_layout.addWidget(self.connections_scroll_area, 1)
        self.twitch_connections_group = QGroupBox("Twitch")
        self.twitch_connections_group.setObjectName("twitchConnectionsGroup")
        twitch_connections_layout = QVBoxLayout(self.twitch_connections_group)
        twitch_connections_layout.setSpacing(10)
        self.ui.twitchConnectionGroup.setTitle("Main / Broadcaster Account")
        twitch_connections_layout.addWidget(self.ui.twitchConnectionGroup)
        music_group = QGroupBox("Local Music Player")
        self.music_player_connection_group = music_group
        music_form = QFormLayout(music_group)
        music_help = QLabel(
            "Optional. Hub automatically discovers the standalone music app "
            "on this PC. No port or token setup is normally required."
        )
        music_help.setWordWrap(True)
        self.music_player_auto_connect_check = QCheckBox(
            "Connect automatically when Streamhouse Hub opens"
        )
        self.music_player_auto_connect_check.setChecked(
            self.music_player_config.auto_connect
        )
        self.music_player_status_label = QLabel("Disconnected")
        self.music_player_status_label.setWordWrap(True)
        self.music_player_endpoint_label = QLabel("Not discovered")
        self.music_player_endpoint_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.music_player_connect_button = QPushButton("Refresh / Connect")
        self.music_player_disconnect_button = QPushButton("Disconnect")
        self.music_player_disconnect_button.setEnabled(False)
        music_actions = QHBoxLayout()
        music_actions.addWidget(self.music_player_connect_button)
        music_actions.addWidget(self.music_player_disconnect_button)
        music_form.addRow(music_help)
        music_form.addRow("", self.music_player_auto_connect_check)
        music_form.addRow("Status", self.music_player_status_label)
        music_form.addRow("Discovered endpoint", self.music_player_endpoint_label)
        music_form.addRow("", music_actions)
        self.music_player_connect_button.clicked.connect(
            self._refresh_and_connect_music_player
        )
        self.music_player_auto_connect_check.toggled.connect(
            self._save_music_player_preference
        )
        self.music_player_disconnect_button.clicked.connect(
            self.music_player_service.disconnect_from_player
        )
        self.music_player_service.connection_state_changed.connect(
            self._handle_music_player_status_changed
        )
        self._handle_music_player_status_changed(
            self.music_player_service.connection_state,
            self.music_player_service.status_detail,
        )
        bot_account_group = QGroupBox("Bot Account")
        self.twitch_bot_account_group = bot_account_group
        bot_account_layout = QFormLayout(bot_account_group)
        self.twitch_bot_account_status_label = QLabel("Not signed in")
        self.twitch_bot_account_status_label.setWordWrap(True)
        self.twitch_bot_sign_in_button = QPushButton(
            "Sign in with a Bot Account"
        )
        self.twitch_bot_sign_out_button = QPushButton("Sign Out Bot")
        self.twitch_bot_sign_out_button.setEnabled(False)
        bot_actions = QHBoxLayout()
        bot_actions.addWidget(self.twitch_bot_sign_in_button)
        bot_actions.addWidget(self.twitch_bot_sign_out_button)
        bot_account_help = QLabel(
            "Optional. When connected, Hub reads and sends chat as this "
            "separate Twitch account. Channel controls continue using your "
            "broadcaster account. On Twitch's activation page, make sure the "
            "browser is signed into the bot account."
        )
        bot_account_help.setWordWrap(True)
        bot_account_layout.addRow("Bot identity", self.twitch_bot_account_status_label)
        bot_account_layout.addRow("", bot_actions)
        bot_account_layout.addRow("", bot_account_help)
        twitch_connections_layout.addWidget(bot_account_group)
        health_group = QGroupBox("Connection Health")
        self.twitch_health_group = health_group
        health_group.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Minimum,
        )
        health_layout = QFormLayout(health_group)
        health_layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.health_auth_label = QLabel("Signed out")
        self.health_bot_auth_label = QLabel("Signed out")
        self.health_chat_label = QLabel("Disconnected")
        self.health_token_label = QLabel("Not available")
        self.health_eventsub_label = QLabel("Disconnected")
        self.health_channel_snapshot_label = QLabel("Never")
        self.health_permissions_label = QLabel("Unknown")
        self.health_permissions_label.setWordWrap(True)
        self.health_error_label = QLabel("None")
        self.health_error_label.setWordWrap(True)
        self.health_retry_button = QPushButton("Retry Now")
        self.health_retry_button.clicked.connect(self._retry_twitch_health)
        health_layout.addRow("Broadcaster Auth", self.health_auth_label)
        health_layout.addRow("Bot Auth", self.health_bot_auth_label)
        health_layout.addRow("Chat", self.health_chat_label)
        health_layout.addRow("EventSub", self.health_eventsub_label)
        health_layout.addRow("Required Scopes", self.health_permissions_label)
        health_layout.addRow("Token expiry", self.health_token_label)
        health_layout.addRow("Channel refresh", self.health_channel_snapshot_label)
        health_layout.addRow("Last issue", self.health_error_label)
        health_layout.addRow("", self.health_retry_button)
        twitch_connections_layout.addWidget(health_group)
        twitch_connections_layout.addWidget(self.ui.twitchErrorLabel)
        # Twitch account setup is module-owned and presented in Twitch > Account.
        # Keep these diagnostic widgets alive for the existing internal health
        # projection, but do not duplicate Twitch authentication on Connections.
        self.twitch_connections_group.setParent(self.connections_content)
        self.twitch_connections_group.hide()
        self.connections_content_layout.addWidget(music_group)
        self.connections_content_layout.addStretch()
        self.ui.mainStack.addWidget(self.connections_page)

        stats = QGroupBox("Stream Overview", self.ui.twitchPage)
        self.stream_overview_group = stats
        stats.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Fixed,
        )
        stats.setMinimumHeight(92)
        stats.setMaximumHeight(118)
        stats_layout = QGridLayout(stats)
        stats_layout.setSpacing(8)
        self.stream_stats_layout = stats_layout
        self.stream_status_card = StreamMetricCard(
            "Status", "OFFLINE", "#8c8cff", stats
        )
        self.stream_uptime_card = StreamMetricCard(
            "Uptime", "00:00:00", "#5cafff", stats
        )
        self.stream_viewers_card = StreamMetricCard(
            "Live viewers", "0", "#bf94ff", stats
        )
        self.stream_followers_card = StreamMetricCard(
            "Followers", "0", "#00c7ac", stats
        )
        self.stream_subscribers_card = StreamMetricCard(
            "Subscribers", "—", "#ff75e6", stats
        )
        self.stream_live_label = self.stream_status_card.value_label
        self.stream_time_label = self.stream_uptime_card.value_label
        self.stream_viewers_label = self.stream_viewers_card.value_label
        self.stream_followers_label = self.stream_followers_card.value_label
        self.stream_subscribers_label = self.stream_subscribers_card.value_label
        self.stream_metric_cards = (
            self.stream_status_card,
            self.stream_uptime_card,
            self.stream_viewers_card,
            self.stream_followers_card,
            self.stream_subscribers_card,
        )
        for column, card in enumerate(self.stream_metric_cards):
            stats_layout.addWidget(card, 0, column)
        self.ui.twitchPageLayout.insertWidget(1, stats)

        ad_manager = QGroupBox("Ad Manager", self.ui.twitchPage)
        self.ad_manager_group = ad_manager
        ad_manager.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Fixed,
        )
        ad_manager.setMaximumHeight(132)
        ad_layout = QVBoxLayout(ad_manager)
        ad_layout.setSpacing(5)
        ad_header = QHBoxLayout()
        self.ad_next_label = QLabel("Ad schedule unavailable")
        self.ad_next_label.setObjectName("adNextLabel")
        self.ad_next_label.setStyleSheet("font-size:13px; font-weight:700;")
        self.ad_snooze_status_label = QLabel("Snoozes —")
        self.ad_snooze_status_label.setStyleSheet("color:#adadb8;")
        ad_header.addWidget(self.ad_next_label)
        ad_header.addStretch()
        ad_header.addWidget(self.ad_snooze_status_label)
        ad_layout.addLayout(ad_header)
        self.ad_detail_label = QLabel("Waiting for Twitch ad state")
        self.ad_detail_label.setObjectName("adDetailLabel")
        self.ad_detail_label.setWordWrap(True)
        self.ad_detail_label.setStyleSheet("color:#adadb8;")
        ad_details = QHBoxLayout()
        ad_details.addWidget(self.ad_detail_label, 1)
        self.ad_preroll_label = QLabel("Preroll-free: —")
        self.ad_preroll_label.setObjectName("adPrerollLabel")
        self.ad_preroll_label.setToolTip(
            "Twitch's reported remaining time without preroll ads."
        )
        self.ad_preroll_label.setStyleSheet("color:#adadb8;")
        ad_details.addWidget(self.ad_preroll_label)
        ad_layout.addLayout(ad_details)
        ad_footer = QHBoxLayout()
        self.ad_footer_layout = ad_footer
        ad_length_label = QLabel("Ad Length:")
        ad_length_label.setStyleSheet("color:#adadb8;")
        ad_footer.addWidget(ad_length_label)
        self.ad_length_combo = QComboBox()
        for seconds in (30, 60, 90, 120, 150, 180):
            self.ad_length_combo.addItem(f"{seconds} sec", seconds)
        self.run_ad_button = QPushButton("Run Ads")
        self.snooze_ad_button = QPushButton("Snooze")
        self.update_channel_permissions_button = QPushButton(
            "Enable Stream Tools"
        )
        self.update_channel_permissions_button.setToolTip(
            "Adds permissions for stream stats, chatters, roles, and ad schedule monitoring."
        )
        self.update_channel_permissions_button.clicked.connect(
            self.twitch_auth.sign_in
        )
        self.update_channel_permissions_button.hide()
        self.run_ad_button.setEnabled(False)
        self.snooze_ad_button.setEnabled(False)
        self.run_ad_button.setToolTip(
            "Requires channel:edit:commercial and an eligible live channel."
        )
        self.snooze_ad_button.setToolTip(
            "Requires channel:manage:ads and an upcoming scheduled ad."
        )
        self.run_ad_button.clicked.connect(self.run_commercial)
        self.snooze_ad_button.clicked.connect(self.snooze_next_ad)
        self.ad_length_combo.currentIndexChanged.connect(
            self._ad_duration_changed
        )
        ad_footer.addWidget(self.ad_length_combo)
        ad_footer.addWidget(self.run_ad_button)
        ad_footer.addStretch()
        ad_footer.addWidget(self.snooze_ad_button)
        ad_footer.addWidget(self.update_channel_permissions_button)
        ad_layout.addLayout(ad_footer)
        self.ui.twitchPageLayout.insertWidget(2, ad_manager)
        self.ui.twitchPageLayout.removeWidget(stats)
        self.ui.twitchPageLayout.removeWidget(ad_manager)
        self.stream_tools_container = QWidget(self.ui.twitchPage)
        self.stream_tools_layout = QHBoxLayout(self.stream_tools_container)
        self.stream_tools_layout.setContentsMargins(0, 0, 0, 0)
        self.stream_tools_layout.setSpacing(8)
        self.stream_tools_layout.addWidget(stats, 1)
        self.stream_tools_layout.addWidget(ad_manager, 1)
        self.stream_tools_container.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Fixed,
        )
        self.ui.twitchPageLayout.insertWidget(1, self.stream_tools_container)

        chatter_panel = QWidget()
        self.chatter_panel = chatter_panel
        chatter_layout = QVBoxLayout(chatter_panel)
        self.chatter_title_label = QLabel("Chatters (0)")
        self.chatter_title_label.setStyleSheet("font-weight:bold;")
        self.chatter_list = QTreeWidget()
        self.chatter_list.setHeaderHidden(True)
        chatter_layout.addWidget(self.chatter_title_label)
        chatter_layout.addWidget(self.chatter_list)
        activity_panel = QWidget()
        self.activity_panel = activity_panel
        activity_layout = QVBoxLayout(activity_panel)
        activity_header = QHBoxLayout()
        activity_title = QLabel("Activity Feed")
        activity_title.setStyleSheet("font-weight:bold;")
        self.activity_filter_combo = QComboBox()
        self.activity_filter_combo.setObjectName("activityFilterCombo")
        self.activity_filter_combo.addItems(
            ("All activity", "Follows", "Subscriptions", "Raids", "Cheers", "Rewards",
             *ENGAGEMENT_ACTIVITY_CATEGORIES)
        )
        activity_header.addWidget(activity_title)
        activity_header.addStretch()
        activity_header.addWidget(self.activity_filter_combo)
        self.activity_feed_list = QListWidget()
        self.activity_feed_list.setObjectName("activityFeedList")
        self.activity_feed_list.setWordWrap(True)
        self.activity_feed_list.setSpacing(7)
        self.activity_feed_list.setSelectionMode(
            QAbstractItemView.SelectionMode.NoSelection
        )
        self.activity_feed_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.activity_feed_list.setStyleSheet(
            "QListWidget#activityFeedList {"
            "background-color: #18181b;"
            "border: 1px solid #303036;"
            "border-radius: 5px;"
            "padding: 7px;"
            "outline: none;"
            "}"
            "QListWidget#activityFeedList::item {"
            "background: transparent; border: none; padding: 0px;"
            "}"
        )
        activity_layout.addLayout(activity_header)
        activity_layout.addWidget(self.activity_feed_list)
        self.activity_entries = self.activity_history.entries
        self._activity_rows: dict[
            int,
            tuple[PersistedActivity, QListWidgetItem, ActivityFeedCard],
        ] = {}
        self.activity_filter_combo.currentTextChanged.connect(
            self._sync_activity_feed
        )
        self._sync_activity_feed()
        self.channel_side_splitter = QSplitter(
            Qt.Orientation.Vertical,
            self.ui.twitchPage,
        )
        self.channel_side_splitter.setObjectName("channelSideSplitter")
        self.channel_side_splitter.addWidget(chatter_panel)
        self.channel_side_splitter.addWidget(activity_panel)
        self.twitch_channel_splitter.addWidget(self.channel_side_splitter)
        self.twitch_chat_workspace_layout = TwitchChatWorkspaceLayout(
            self.twitch_channel_splitter,
            self.channel_side_splitter,
            self.ui.twitchDetailTabs,
        )

        self.channel_tabs = QTabWidget(self.ui.twitchPage)
        self.channel_tabs.setObjectName("channelTabs")
        self.ui.twitchPageLayout.replaceWidget(
            self.twitch_channel_splitter,
            self.channel_tabs,
        )
        self.channel_tabs.addTab(self.twitch_channel_splitter, "Chat")
        self.twitch_account_page = self.twitch_module.create_account_page(
            self.channel_tabs
        )
        self.channel_tabs.insertTab(0, self.twitch_account_page, "Account")
        self.channel_tabs.setCurrentWidget(self.twitch_account_page)
        self.ui.twitchPageLayout.setStretchFactor(self.channel_tabs, 1)
        self.chatter_list.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.chatter_list.customContextMenuRequested.connect(
            self._show_chatter_tree_context_menu
        )
        self.ui.twitchChatOutput.entry_context_requested.connect(
            self._show_chat_entry_context_menu
        )

    def _build_ai_page(self) -> None:
        # This workspace is intentionally absent from navigation, but its
        # controls still belong to this window and must die with its Qt tree.
        self.ai_page = QWidget(self)
        self.ai_page.hide()
        ai_page_layout = QVBoxLayout(self.ai_page)
        self.ai_tabs = QTabWidget()
        ai_page_layout.addWidget(self.ai_tabs)
        self.memories_page = QWidget()
        page_layout = QHBoxLayout(self.memories_page)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setObjectName("memoriesSplitter")

        browser = QWidget()
        browser_layout = QVBoxLayout(browser)
        self.memory_search_edit = QLineEdit()
        self.memory_search_edit.setPlaceholderText("Search viewers")
        self.memory_viewer_list = QListWidget()
        self.memory_viewer_list.setMinimumWidth(140)
        browser_layout.addWidget(self.memory_search_edit)
        browser_layout.addWidget(self.memory_viewer_list)

        profile = QWidget()
        profile_layout = QVBoxLayout(profile)
        self.memory_name_label = QLabel("Select a viewer")
        self.memory_name_label.setStyleSheet(
            "font-size: 20px; font-weight: 600;"
        )
        self.memory_id_label = QLabel("")
        stats = QGroupBox("Viewer Profile")
        stats_layout = QFormLayout(stats)
        self.memory_groups_label = QLabel("--")
        self.memory_follow_age_label = QLabel("Not available")
        self.memory_first_seen_label = QLabel("--")
        self.memory_last_seen_label = QLabel("--")
        self.memory_active_days_label = QLabel("0")
        self.memory_snapshot_days_label = QLabel("0")
        self.memory_messages_label = QLabel("0")
        self.memory_regular_progress_label = QLabel("--")
        self.memory_sessions_label = QLabel("0")
        self.memory_streak_label = QLabel("0 days")
        stats_layout.addRow("Groups", self.memory_groups_label)
        stats_layout.addRow("Follow age", self.memory_follow_age_label)
        stats_layout.addRow("First seen", self.memory_first_seen_label)
        stats_layout.addRow("Last seen", self.memory_last_seen_label)
        stats_layout.addRow("Active days", self.memory_active_days_label)
        stats_layout.addRow("Days seen in chat", self.memory_snapshot_days_label)
        stats_layout.addRow("Observed messages", self.memory_messages_label)
        stats_layout.addRow(
            "Regular progress",
            self.memory_regular_progress_label,
        )
        stats_layout.addRow("Sessions attended", self.memory_sessions_label)
        stats_layout.addRow("Engagement streak", self.memory_streak_label)

        recent_activity = QGroupBox("Recent Activity")
        recent_activity_layout = QVBoxLayout(recent_activity)
        self.memory_recent_activity_list = QListWidget()
        recent_activity_layout.addWidget(self.memory_recent_activity_list)

        timeline_group = QGroupBox("Viewer Timeline")
        timeline_layout = QVBoxLayout(timeline_group)
        self.memory_timeline_list = QListWidget()
        self.memory_timeline_filter = QComboBox()
        self.memory_timeline_filter.addItems(
            (
                "All events",
                "Follows",
                "Subscriptions",
                "Cheers",
                "Raids",
                "Rewards",
                "Role changes",
            )
        )
        timeline_layout.addWidget(self.memory_timeline_filter)
        timeline_layout.addWidget(self.memory_timeline_list)

        notes_group = QGroupBox("Private Profile")
        notes_layout = QFormLayout(notes_group)
        self.memory_tags_edit = QLineEdit()
        self.memory_tags_edit.setPlaceholderText(
            "friend, collaborator, community member"
        )
        self.memory_private_notes_edit = QTextEdit()
        self.memory_private_notes_edit.setPlaceholderText(
            "Private streamer notes (not generated by AI)"
        )
        self.save_viewer_profile_button = QPushButton("Save Tags & Notes")
        self.merge_viewer_button = QPushButton("Merge Duplicate Viewer")
        self.export_timeline_csv_button = QPushButton("Export Timeline CSV")
        profile_actions = QHBoxLayout()
        profile_actions.addWidget(self.save_viewer_profile_button)
        profile_actions.addWidget(self.merge_viewer_button)
        profile_actions.addWidget(self.export_timeline_csv_button)
        notes_layout.addRow("Tags", self.memory_tags_edit)
        notes_layout.addRow("Notes", self.memory_private_notes_edit)
        notes_layout.addRow("", profile_actions)

        ai_memories = QGroupBox("AI Memories")
        ai_layout = QVBoxLayout(ai_memories)
        self.memory_summary_label = QLabel("Select a viewer to build a summary.")
        self.memory_summary_label.setWordWrap(True)
        self.memory_summary_label.setStyleSheet(
            "background:#18181b; padding:8px; border:1px solid #3a3a3d;"
        )
        ai_layout.addWidget(self.memory_summary_label)
        memory_controls = QHBoxLayout()
        self.memory_enabled_check = QCheckBox("Allow AI memory for this viewer")
        self.memory_status_filter = QComboBox()
        self.memory_status_filter.addItems(("All", "Pending review", "Approved"))
        memory_controls.addWidget(self.memory_enabled_check)
        memory_controls.addStretch()
        memory_controls.addWidget(QLabel("Show"))
        memory_controls.addWidget(self.memory_status_filter)
        ai_layout.addLayout(memory_controls)
        self.memory_ai_list = QListWidget()
        self.memory_reasoning_status_label = QLabel(
            "Local memory reasoning is waiting for enough chat context."
        )
        self.memory_reasoning_status_label.setWordWrap(True)
        ai_layout.addWidget(self.memory_reasoning_status_label)
        ai_layout.addWidget(self.memory_ai_list)
        self.memory_detail_label = QLabel("Select a memory to inspect its evidence.")
        self.memory_detail_label.setWordWrap(True)
        ai_layout.addWidget(self.memory_detail_label)
        memory_actions = QGridLayout()
        self.add_memory_button = QPushButton("Add")
        self.edit_memory_button = QPushButton("Edit")
        self.pin_memory_button = QPushButton("Pin")
        self.archive_memory_button = QPushButton("Archive")
        self.delete_memory_button = QPushButton("Delete")
        self.export_memory_button = QPushButton("Export Viewer")
        self.erase_memories_button = QPushButton("Erase Memories")
        self.approve_memory_button = QPushButton("Approve")
        self.reject_memory_button = QPushButton("Reject")
        self.show_archived_memories_check = QCheckBox("Show archived")
        for index, button in enumerate((
            self.add_memory_button,
            self.edit_memory_button,
            self.pin_memory_button,
            self.archive_memory_button,
            self.delete_memory_button,
            self.export_memory_button,
            self.erase_memories_button,
            self.approve_memory_button,
            self.reject_memory_button,
        )):
            memory_actions.addWidget(button, index // 3, index % 3)
        ai_layout.addLayout(memory_actions)
        ai_layout.addWidget(self.show_archived_memories_check)

        profile_layout.addWidget(self.memory_name_label)
        profile_layout.addWidget(self.memory_id_label)
        self.viewer_profile_tabs = QTabWidget()
        overview_page = QWidget()
        overview_layout = QVBoxLayout(overview_page)
        overview_layout.addWidget(stats)
        overview_layout.addWidget(recent_activity, 1)
        timeline_page = QWidget()
        timeline_page_layout = QVBoxLayout(timeline_page)
        timeline_page_layout.addWidget(timeline_group)
        notes_page = QWidget()
        notes_page_layout = QVBoxLayout(notes_page)
        notes_page_layout.addWidget(notes_group)
        memories_detail_page = QWidget()
        memories_detail_layout = QVBoxLayout(memories_detail_page)
        memories_detail_layout.addWidget(ai_memories)
        viewer_sessions_page = QWidget()
        viewer_sessions_layout = QVBoxLayout(viewer_sessions_page)
        self.memory_sessions_table = QTableWidget(0, 3)
        self.memory_sessions_table.setHorizontalHeaderLabels(
            ("Session", "Observed messages", "Attendance")
        )
        configure_semantic_columns(
            self.memory_sessions_table,
            stretch=(0,),
            compact=(1, 2),
        )
        self.memory_sessions_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        viewer_sessions_layout.addWidget(self.memory_sessions_table)
        self.viewer_profile_tabs.addTab(overview_page, "Overview")
        self.viewer_profile_tabs.addTab(timeline_page, "Timeline")
        self.viewer_profile_tabs.addTab(viewer_sessions_page, "Sessions")
        self.viewer_profile_tabs.addTab(notes_page, "Tags & Notes")
        self.viewer_profile_tabs.addTab(memories_detail_page, "Memories")
        profile_layout.addWidget(self.viewer_profile_tabs, 1)
        splitter.addWidget(browser)
        splitter.addWidget(profile)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        page_layout.addWidget(splitter)
        self.ai_tabs.addTab(self.memories_page, "Memories")
        self._build_reply_review_tab()
        self._build_ai_test_report_tab()
        self._build_training_tab()
        self._build_personality_tab()
        analytics_page = QWidget()
        analytics_layout = QVBoxLayout(analytics_page)
        analytics_header = PageHeader(
            "Analytics",
            "Review stream sessions and community activity retained by Hub.",
            analytics_page,
        )
        analytics_toolbar = QHBoxLayout()
        self.analytics_range_combo = QComboBox()
        self.analytics_range_combo.addItem("All time", None)
        self.analytics_range_combo.addItem("Last 7 days", 7)
        self.analytics_range_combo.addItem("Last 30 days", 30)
        self.analytics_range_combo.addItem("Last 90 days", 90)
        self.analytics_export_csv_button = QPushButton("Export CSV")
        self.analytics_export_json_button = QPushButton("Export JSON")
        analytics_toolbar.addWidget(QLabel("Range"))
        analytics_toolbar.addWidget(self.analytics_range_combo)
        analytics_toolbar.addStretch()
        analytics_header.add_action(self.analytics_export_csv_button)
        analytics_header.add_action(self.analytics_export_json_button)
        analytics_layout.addWidget(analytics_header)
        analytics_layout.addLayout(analytics_toolbar)
        self.session_summary_label = QLabel("No active stream session")
        self.session_summary_label.setWordWrap(True)
        analytics_layout.addWidget(self.session_summary_label)

        analytics_summary = QGroupBox("Overview")
        summary_layout = QGridLayout(analytics_summary)
        self.analytics_labels: dict[str, QLabel] = {}
        summary_fields = (
            ("Sessions", "sessions"),
            ("Stream hours", "hours"),
            ("Average peak", "average_peak"),
            ("Highest peak", "highest_peak"),
            ("Messages", "messages"),
            ("Messages/hour", "messages_hour"),
            ("Follows", "follows"),
            ("Subscriptions", "subscriptions"),
            ("Cheers", "cheers"),
            ("Raids", "raids"),
            ("Known viewers", "known_viewers"),
            ("Returning viewers", "returning_viewers"),
            ("New viewers", "new_viewers"),
            ("Regular viewers", "regular_viewers"),
        )
        for index, (title, key) in enumerate(summary_fields):
            title_label = QLabel(title)
            value_label = QLabel("0")
            value_label.setStyleSheet("font-size: 18px; font-weight: 600;")
            column = (index % 4) * 2
            row = index // 4
            summary_layout.addWidget(title_label, row, column)
            summary_layout.addWidget(value_label, row, column + 1)
            self.analytics_labels[key] = value_label
        analytics_layout.addWidget(analytics_summary)

        analytics_tables = QTabWidget()
        self.analytics_sessions_table = QTableWidget(0, 8)
        self.analytics_sessions_table.setHorizontalHeaderLabels(
            (
                "Started",
                "Duration",
                "Peak",
                "Messages",
                "Follows",
                "Subs",
                "Cheers",
                "Raids",
            )
        )
        self.session_table = self.analytics_sessions_table
        self.analytics_viewers_table = QTableWidget(0, 5)
        self.analytics_viewers_table.setHorizontalHeaderLabels(
            ("Viewer", "Messages", "Active days", "First seen", "Last seen")
        )
        configure_semantic_columns(
            self.analytics_sessions_table,
            stretch=(0,),
            compact=(1, 2, 3, 4, 5, 6, 7),
        )
        configure_semantic_columns(
            self.analytics_viewers_table,
            stretch=(0,),
            compact=(1, 2, 3, 4),
        )
        for table in (
            self.analytics_sessions_table,
            self.analytics_viewers_table,
        ):
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        analytics_tables.addTab(self.analytics_sessions_table, "Sessions")
        analytics_tables.addTab(self.analytics_viewers_table, "Top Viewers")
        analytics_layout.addWidget(analytics_tables, 1)

        retention_layout = QHBoxLayout()
        self.analytics_retention_spin = QSpinBox()
        self.analytics_retention_spin.setRange(30, 3650)
        self.analytics_retention_spin.setSuffix(" days")
        self.analytics_retention_spin.setValue(
            self.session_store.retention_days
        )
        self.analytics_cleanup_button = QPushButton("Apply Retention & Clean Up")
        retention_layout.addWidget(QLabel("Session retention"))
        retention_layout.addWidget(self.analytics_retention_spin)
        retention_layout.addWidget(self.analytics_cleanup_button)
        retention_layout.addStretch()
        analytics_layout.addLayout(retention_layout)
        self.analytics_page = analytics_page
        self.channel_tabs.addTab(analytics_page, "Analytics")
        self._build_raid_tab()
        self.engagement_page = self.twitch_module.create_engagement_page(self.channel_tabs)
        self._build_channel_information_tab()
        self._build_channel_points_tab()
        self.memory_search_edit.textChanged.connect(
            self._refresh_memory_viewer_list
        )
        self.memory_viewer_refresh_requested.connect(
            self._refresh_memory_viewer_list,
            Qt.ConnectionType.QueuedConnection,
        )
        self.memory_viewer_list.currentItemChanged.connect(
            self._show_memory_viewer
        )
        self.memory_ai_list.currentItemChanged.connect(
            self._show_memory_details
        )
        self.add_memory_button.clicked.connect(self._add_viewer_memory)
        self.edit_memory_button.clicked.connect(self._edit_viewer_memory)
        self.pin_memory_button.clicked.connect(self._toggle_viewer_memory_pin)
        self.archive_memory_button.clicked.connect(
            self._archive_viewer_memory
        )
        self.delete_memory_button.clicked.connect(self._delete_viewer_memory)
        self.export_memory_button.clicked.connect(self._export_viewer_memory)
        self.erase_memories_button.clicked.connect(self._erase_viewer_memories)
        self.approve_memory_button.clicked.connect(self._approve_viewer_memory)
        self.reject_memory_button.clicked.connect(self._reject_viewer_memory)
        self.memory_enabled_check.toggled.connect(self._set_viewer_memory_enabled)
        self.memory_status_filter.currentTextChanged.connect(
            lambda _text: self._show_memory_viewer(
                self.memory_viewer_list.currentItem(), None
            )
        )
        self.show_archived_memories_check.toggled.connect(
            lambda _checked: self._show_memory_viewer(
                self.memory_viewer_list.currentItem(),
                None,
            )
        )
        self.memory_timeline_filter.currentTextChanged.connect(
            lambda _text: self._refresh_memory_timeline()
        )
        self.save_viewer_profile_button.clicked.connect(
            self._save_viewer_profile
        )
        self.merge_viewer_button.clicked.connect(self._merge_viewer_record)
        self.export_timeline_csv_button.clicked.connect(
            self._export_viewer_timeline_csv
        )
        self._update_memory_action_states()
        self._refresh_memory_viewer_list()
        self._refresh_session_history()
        self.analytics_range_combo.currentIndexChanged.connect(
            lambda _index: self._refresh_analytics()
        )
        self.analytics_export_csv_button.clicked.connect(
            self._export_analytics_csv
        )
        self.analytics_export_json_button.clicked.connect(
            self._export_analytics_json
        )
        self.analytics_cleanup_button.clicked.connect(
            self._apply_analytics_retention
        )
        self._refresh_analytics()

    def _build_ai_connection_runtime(self) -> None:
        """Create the optional Hub-to-AI health worker without UI ownership."""
        self.ai_health_pool = QThreadPool(self)
        self.ai_health_pool.setMaxThreadCount(1)
        self.ai_health_in_flight = False

    @Slot()
    def _check_streamhouse_ai(self) -> None:
        if (
            self.ai_health_in_flight
            or self.ai_lifecycle.state is not AIConnectionState.VERIFYING
        ):
            return
        endpoint = self.ai_lifecycle.endpoint
        if not endpoint:
            return
        self.ai_health_in_flight = True
        worker = StreamhouseAIHealthWorker(endpoint, self.ai_lifecycle.generation)
        worker.signals.completed.connect(self._apply_streamhouse_ai_health)
        self.ai_health_pool.start(worker)

    @Slot(object)
    def _apply_streamhouse_ai_health(self, result: StreamhouseAIHealthResult) -> None:
        self.ai_health_in_flight = False
        if (
            result.generation != self.ai_lifecycle.generation
            or self.ai_lifecycle.state is not AIConnectionState.VERIFYING
        ):
            return
        status = result.status
        connected = (
            status.available and status.protocol_version == PROTOCOL_VERSION
        )
        if not connected:
            self.ai_lifecycle.disconnect(
                status.error or "Streamhouse AI health check failed."
            )
            return
        if not self.ai_lifecycle.mark_ready(result.generation):
            return
        endpoint = self.ai_lifecycle.endpoint
        for remote_store in (self.training_store, self.test_report_store):
            configure = getattr(remote_store, "configure", None)
            if callable(configure):
                configure(endpoint)
            connect = getattr(remote_store, "connect", None)
            if callable(connect):
                try:
                    connect()
                except OSError as error:
                    self.ai_lifecycle.transport_failed(error)
                    return
        if endpoint and endpoint != self.settings.streamhouse_ai_endpoint:
            self.settings = replace(self.settings, streamhouse_ai_endpoint=endpoint)
            try:
                self.settings_store.save(self.settings)
            except OSError:
                pass
        self._start_next_response_batch()

    def nativeEvent(self, event_type, message):
        if sys.platform == "win32":
            native_message = ctypes.cast(
                int(message),
                ctypes.POINTER(wintypes.MSG),
            ).contents
            system_triggers = getattr(self, "system_trigger_runtime", None)
            if system_triggers is not None and system_triggers.native_message(
                native_message.message, int(native_message.wParam)
            ):
                return True, 0
            geometry = getattr(self, "window_geometry", None)
            if geometry is not None:
                # Observe the native move loop only; Qt/Windows still processes
                # these messages and owns sizing, snapping and DPI changes.
                if native_message.message == 0x0231:  # WM_ENTERSIZEMOVE
                    geometry.begin_interactive_move()
                elif native_message.message == 0x0232:  # WM_EXITSIZEMOVE
                    geometry.end_interactive_move()
            if (
                _STREAMHOUSE_AI_PRESENCE_MESSAGE_ID
                and native_message.message == _STREAMHOUSE_AI_PRESENCE_MESSAGE_ID
            ):
                self._handle_streamhouse_ai_presence(
                    int(native_message.wParam),
                    int(native_message.lParam),
                )
                return True, 0
        return super().nativeEvent(event_type, message)

    def _handle_streamhouse_ai_presence(
        self,
        protocol_version: int,
        port: int,
    ) -> None:
        if port <= 0:
            self.ai_lifecycle.disconnect("Streamhouse AI is not running.")
            return
        if protocol_version != PROTOCOL_VERSION:
            self.ai_lifecycle.disconnect(
                f"Streamhouse AI protocol mismatch: {protocol_version}."
            )
            return
        endpoint = f"http://127.0.0.1:{port}"
        self.ai_lifecycle.begin_verification(endpoint)
        self._check_streamhouse_ai()

    @property
    def ai_connection_state(self) -> AIConnectionState:
        return self.ai_lifecycle.state

    @property
    def ai_connection_generation(self) -> int:
        return self.ai_lifecycle.generation

    def _handle_ai_lifecycle_disconnect(self, reason: str) -> None:
        self.response_decision_queue.clear()
        self.memory_message_buffers.clear()
        self.memory_extraction_retry_after.clear()
        self.response_decision_in_flight = False
        self.memory_extraction_in_flight.clear()
        self.ai_test_report_flush_timer.stop()
        if reason:
            Logger.warning(
                f"Streamhouse AI disconnected: {reason}", source="AI"
            )

    def _build_twitch_commands_tab(self, parent: object | None = None) -> QWidget:
        page = QWidget(parent if isinstance(parent, QWidget) else None)
        layout = QVBoxLayout(page)
        command_header = PageHeader(
            "Commands",
            "Default and custom commands run Hub routines and can optionally send a chat response. "
            "External Commands are listings only: Hub can include them in !commands, but another app runs them.",
            page,
        )
        self.twitch_commands_header = command_header
        layout.addWidget(command_header)
        self.twitch_commands_availability_label = QLabel()
        self.twitch_commands_availability_label.setWordWrap(True)
        self.twitch_commands_availability_label.setObjectName(
            "twitchCommandsAvailability"
        )
        if self.twitch_runtime_enabled:
            self.twitch_commands_availability_label.hide()
        else:
            self.twitch_commands_availability_label.setText(
                "The Twitch module is disabled. Existing commands are preserved, "
                "but chat invocation is unavailable until Twitch is enabled and Hub restarts."
            )
            self.twitch_commands_availability_label.setStyleSheet("color:#f0a34a;")
        layout.addWidget(self.twitch_commands_availability_label)
        section_help = QLabel(
            "DEFAULT COMMANDS appear first in their stable built-in order. "
            "CUSTOM and EXTERNAL commands follow in separate alphabetical groups."
        )
        section_help.setObjectName("twitchCommandSectionHelp")
        section_help.setStyleSheet("font-weight: 600;")
        layout.addWidget(section_help)
        self.twitch_command_search_edit = QLineEdit()
        self.twitch_command_search_edit.setObjectName("twitchCommandSearch")
        self.twitch_command_search_edit.setPlaceholderText("Search commands…")
        self.twitch_command_search_edit.setClearButtonEnabled(True)
        layout.addWidget(self.twitch_command_search_edit)
        self.twitch_commands_table = QTableWidget(0, 8)
        self.twitch_commands_table.setObjectName("twitchCommandsTable")
        self.twitch_commands_table.setHorizontalHeaderLabels(
            (
                "State",
                "Command",
                "Alternate commands",
                "Permission",
                "Global cooldown",
                "Viewer cooldown",
                "Uses",
                "Source",
            )
        )
        self.twitch_commands_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.twitch_commands_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self.twitch_commands_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        header = self.twitch_commands_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column, width in enumerate((75, 150, 220, 110, 125, 125, 70, 90)):
            self.twitch_commands_table.setColumnWidth(column, width)
        layout.addWidget(self.twitch_commands_table, 1)
        management_actions = QWidget(page)
        management_actions.setObjectName("twitchCommandManagementActions")
        self.twitch_command_management_actions = management_actions
        actions = QHBoxLayout(management_actions)
        actions.setContentsMargins(0, 0, 0, 0)
        self.add_twitch_command_button = QPushButton("+ Command")
        self.add_external_command_button = QPushButton("+ External Command")
        self.edit_twitch_command_button = QPushButton("Edit Selected")
        self.toggle_twitch_command_button = QPushButton("Disable Selected")
        self.delete_twitch_command_button = QPushButton("Delete Selected")
        self.open_twitch_command_routine_button = QPushButton("Open Routine")
        self.reset_twitch_command_button = QPushButton("Reset to Default")
        self.configure_channel_information_button = QPushButton(
            "Configure Channel Information"
        )
        actions.addWidget(self.add_twitch_command_button)
        actions.addWidget(self.add_external_command_button)
        actions.addWidget(self.edit_twitch_command_button)
        actions.addWidget(self.toggle_twitch_command_button)
        actions.addWidget(self.delete_twitch_command_button)
        actions.addWidget(self.open_twitch_command_routine_button)
        actions.addWidget(self.reset_twitch_command_button)
        actions.addWidget(self.configure_channel_information_button)
        actions.addStretch()
        layout.addWidget(management_actions)
        preview = QHBoxLayout()
        self.twitch_command_preview_edit = QLineEdit()
        self.twitch_command_preview_edit.setPlaceholderText(
            "Preview a command, for example !discord"
        )
        self.twitch_command_preview_button = QPushButton("Preview")
        preview.addWidget(self.twitch_command_preview_edit, 1)
        preview.addWidget(self.twitch_command_preview_button)
        layout.addLayout(preview)
        self.twitch_command_status_label = QLabel()
        self.twitch_command_status_label.setWordWrap(True)
        layout.addWidget(self.twitch_command_status_label)
        self.add_twitch_command_button.clicked.connect(
            self._add_twitch_command
        )
        self.add_external_command_button.clicked.connect(
            lambda: self._edit_external_command()
        )
        self.edit_twitch_command_button.clicked.connect(
            self._edit_twitch_command
        )
        self.toggle_twitch_command_button.clicked.connect(
            self._toggle_twitch_command
        )
        self.delete_twitch_command_button.clicked.connect(
            self._delete_twitch_command
        )
        self.open_twitch_command_routine_button.clicked.connect(
            self._open_twitch_command_routine
        )
        self.reset_twitch_command_button.clicked.connect(
            self._reset_twitch_command
        )
        self.configure_channel_information_button.clicked.connect(
            self._configure_selected_command
        )
        self.twitch_command_preview_button.clicked.connect(
            self._preview_twitch_command
        )
        self.twitch_command_preview_edit.returnPressed.connect(
            self._preview_twitch_command
        )
        self.twitch_commands_table.itemSelectionChanged.connect(
            self._update_twitch_command_actions
        )
        self.twitch_commands_table.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.twitch_commands_table.customContextMenuRequested.connect(
            self._show_twitch_command_context_menu
        )
        self.twitch_commands_table.itemDoubleClicked.connect(
            lambda _item: self._edit_twitch_command()
            if self.edit_twitch_command_button.isEnabled()
            else None
        )
        self.twitch_command_search_edit.textChanged.connect(
            lambda _text: self._refresh_twitch_commands()
        )
        self._refresh_twitch_commands()
        if not self.twitch_runtime_enabled:
            for widget in (
                self.add_twitch_command_button,
                self.edit_twitch_command_button,
                self.toggle_twitch_command_button,
                self.delete_twitch_command_button,
                self.reset_twitch_command_button,
                self.configure_channel_information_button,
                self.twitch_command_preview_edit,
                self.twitch_command_preview_button,
            ):
                widget.setEnabled(False)
        return page

    def _build_channel_information_tab(self) -> None:
        self.channel_information_page = ChannelInformationPage(
            self.channel_information_store,
            self.twitch_command_trigger_store,
            self.channel_tabs,
            publication=self.profile_publication if bound_inventory_for(self.data_root) else None,
        )
        self.channel_information_page.saved.connect(
            self._channel_information_saved
        )
        self.channel_tabs.addTab(
            self.channel_information_page,
            "Channel Information",
        )

    def _channel_information_saved(self) -> None:
        self.variable_registry.notify_changed(
            definition.name
            for definition in self.variable_registry.definitions()
            if definition.source == "Channel Information"
        )
        self._refresh_twitch_commands()
        self.automation_page.refresh()

    def _build_channel_points_tab(self) -> None:
        self.channel_points_page = ChannelPointsPage(
            self.twitch_service,
            self.twitch_auth,
            self.channel_tabs,
        )
        self.channel_tabs.addTab(self.channel_points_page, "Channel Points")
        self.channel_tabs.currentChanged.connect(
            self._channel_workspace_tab_changed
        )

    def _build_raid_tab(self) -> None:
        self.raid_page = RaidPage(
            self.twitch_service,
            self.twitch_auth,
            self.channel_tabs,
            settings=getattr(self.window_state_store, "settings", None),
        )
        self.raid_page.raid_started.connect(self._handle_outgoing_raid_started)
        self.channel_tabs.addTab(self.raid_page, "Raid")

    def _build_soundboard_tab(self) -> None:
        # Kept as an isolated composition hook so the UI can be re-enabled
        # after Twitch approval without rebuilding the Soundboard subsystem.
        from products.hub.ui.soundboard_page import SoundboardPageWidget

        self.soundboard_page = SoundboardPageWidget(
            self.soundboard_store,
            self.twitch_command_trigger_store.routine_store,
            self.automation_service,
            self.soundboard_server,
            self.soundboard_relay_client,
            self.soundboard_relay_config_store,
            self.soundboard_relay_config,
            self.soundboard_relay_key,
            self.channel_tabs,
            publication=self.profile_publication if bound_inventory_for(self.data_root) else None,
        )
        self.channel_tabs.addTab(self.soundboard_page, "Soundboard")

    @Slot(int)
    def _channel_workspace_tab_changed(self, index: int) -> None:
        page = self.channel_tabs.widget(index)
        self.twitch_account_page.set_active(page is self.twitch_account_page)
        if page is self.channel_points_page:
            self.channel_points_page.activate()
        elif page is self.raid_page:
            self.raid_page.activate()

    @Slot(int)
    def _main_workspace_changed(self, index: int) -> None:
        if (
            self.ui.mainStack.widget(index) is self.ui.twitchPage
            and self.channel_tabs.currentWidget() is self.raid_page
        ):
            self.raid_page.activate()

    @Slot(str, str, dict)
    def _handle_soundboard_trigger(
        self,
        button_id: str,
        routine_id: str,
        context: dict[str, str],
    ) -> None:
        found = self.soundboard_store.get_button(button_id)
        label = found[1].label if found else "Soundboard button"
        try:
            result = self.automation_service.run_routine(routine_id, context)
        except ValueError as error:
            Logger.warning(
                f'Soundboard request for "{label}" failed: {error}',
                source="AUTOMATION",
            )
            self.statusBar().showMessage(str(error), 5000)
            return
        detail = (
            f'Soundboard ran "{label}".'
            if result.succeeded
            else f'Soundboard routine for "{label}" did not complete.'
        )
        Logger.info(detail, source="AUTOMATION")
        self.statusBar().showMessage(detail, 5000)

    @Slot(str, dict)
    def _handle_soundboard_relay_trigger(
        self,
        button_id: str,
        context: dict[str, str],
    ) -> None:
        found = self.soundboard_store.get_button(button_id)
        if found is None:
            Logger.warning(
                "Ignored a Twitch Extension request for an unknown sound.",
                source="AUTOMATION",
            )
            return
        _page, button = found
        if not button.enabled or not button.routine_id:
            Logger.warning(
                f'Ignored unavailable soundboard button "{button.label}".',
                source="AUTOMATION",
            )
            return
        self._handle_soundboard_trigger(
            button.button_id,
            button.routine_id,
            {
                **context,
                "soundboard_button": button.label,
            },
        )

    def auto_connect_soundboard_relay(self) -> None:
        config = self.soundboard_relay_config
        if not config.auto_connect or not config.url or not self.soundboard_relay_key:
            return
        try:
            self.soundboard_relay_client.connect_relay(
                config,
                self.soundboard_relay_key,
            )
        except ValueError as error:
            Logger.warning(
                f"Could not auto-connect the soundboard relay: {error}",
                source="TWITCH",
            )

    def _refresh_twitch_commands(self, selected_trigger_id: str = "") -> None:
        selected_key = selected_trigger_id
        if not selected_key:
            selected_key = self._selected_twitch_command_key()
        table = self.twitch_commands_table
        query = (
            self.twitch_command_search_edit.text().strip().casefold().removeprefix("!")
            if hasattr(self, "twitch_command_search_edit")
            else ""
        )
        configured_defaults = {
            command.default_id: command
            for command in self.twitch_command_trigger_store.triggers
            if command.default_id
        }
        rows: list[
            tuple[TwitchCommandTrigger | None, DefaultCommandDefinition | None]
        ] = []
        for definition in default_command_definitions():
            command = configured_defaults.get(definition.default_id)
            names = (command.name, *command.aliases) if command is not None else (definition.name,)
            if query and query not in {"default", "template"} and not any(
                query in name.casefold() for name in names
            ):
                continue
            rows.append((command, definition))
        rows.extend(
            (command, None)
            for command in self.twitch_command_trigger_store.ordered_triggers(query)
            if not command.is_default
        )
        external_commands = self.twitch_command_trigger_store.external_commands
        external_rows = sorted(
            (
                command for command in external_commands
                if not query or query in command.name or query in command.description.casefold()
                or query == "external"
            ),
            key=lambda command: (command.name, command.command_id),
        )
        table.setRowCount(len(rows) + len(external_rows))
        selected_row = -1
        for row, (command, definition) in enumerate(rows):
            assert command is not None or definition is not None
            default_id = command.default_id if command is not None else definition.default_id
            requirement = self.twitch_command_trigger_store.setup_requirement(default_id)
            if command is None:
                state = "Not Configured"
                row_key = f"template:{default_id}"
                name = definition.name
                aliases: list[str] = []
                permission = TwitchCommandPermission.EVERYONE.value
                global_cooldown = definition.global_cooldown_seconds
                user_cooldown = definition.user_cooldown_seconds
                uses = 0
                source = "Default Template"
            else:
                state = (
                    self.twitch_command_trigger_store.setup_state(
                        command, self.channel_information_store
                    ).value
                    if requirement
                    else "Enabled" if command.enabled else "Disabled"
                )
                row_key = command.trigger_id
                name = command.name
                aliases = command.aliases
                permission = command.permission
                global_cooldown = command.global_cooldown_seconds
                user_cooldown = command.user_cooldown_seconds
                uses = command.uses
                source = "Default" if command.is_default else "Custom"
            values = (
                state,
                f"!{name}",
                ", ".join(f"!{alias}" for alias in aliases),
                permission.title(),
                f"{global_cooldown}s",
                f"{user_cooldown}s",
                str(uses),
                source,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setData(
                        Qt.ItemDataRole.UserRole,
                        row_key,
                    )
                    if state == TwitchCommandSetupState.SETUP_REQUIRED.value:
                        item.setForeground(QColor("#d6a84b"))
                    elif state == TwitchCommandSetupState.CONFIGURATION_ERROR.value:
                        item.setForeground(QColor("#e06c75"))
                table.setItem(row, column, item)
            if row_key == selected_key:
                selected_row = row
        for row, command in enumerate(external_rows, start=len(rows)):
            row_key = f"external:{command.command_id}"
            values = (
                "Enabled" if command.enabled else "Disabled",
                f"!{command.name}", "—", "—", "—", "—", "—", "External",
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, row_key)
                elif column == 1 and command.description:
                    item.setToolTip(command.description)
                table.setItem(row, column, item)
            if row_key == selected_key:
                selected_row = row
        if selected_row >= 0:
            table.selectRow(selected_row)
        configured_default_count = sum(
            command.is_default
            for command in self.twitch_command_trigger_store.triggers
        )
        custom_count = len(self.twitch_command_trigger_store.triggers) - configured_default_count
        template_count = len(default_command_definitions()) - configured_default_count
        status = (
            f"{configured_default_count} configured default, {custom_count} custom, "
            f"{len(external_commands)} external, and {template_count} available templates."
        )
        if self.twitch_command_trigger_store.external_load_error:
            status += " " + self.twitch_command_trigger_store.external_load_error
        self.add_external_command_button.setEnabled(
            not self.twitch_command_trigger_store.external_load_error
        )
        self.twitch_command_status_label.setText(status)
        self._update_twitch_command_actions()

    def _show_twitch_command_context_menu(self, position: QPoint) -> None:
        menu = self._build_twitch_command_context_menu(position)
        if menu is not None:
            try:
                menu.exec(self.twitch_commands_table.viewport().mapToGlobal(position))
            finally:
                menu.deleteLater()

    def _build_twitch_command_context_menu(self, position: QPoint) -> QMenu | None:
        table = self.twitch_commands_table
        index = table.indexAt(position)
        if not index.isValid():
            return None
        table.setCurrentCell(index.row(), index.column())
        key = self._selected_twitch_command_key()
        if not key:
            return None

        menu = QMenu(table)

        def add_action(label: str, button: QPushButton) -> None:
            if button.isEnabled():
                action = menu.addAction(label)
                action.triggered.connect(
                    lambda: button.click()
                    if self._selected_twitch_command_key() == key else None
                )

        add_action(
            "Configure Command" if self._selected_default_template_id() else "Edit Command",
            self.edit_twitch_command_button,
        )
        add_action(
            self.toggle_twitch_command_button.text().replace(" Selected", " Command"),
            self.toggle_twitch_command_button,
        )
        add_action("Open Routine", self.open_twitch_command_routine_button)
        add_action("Reset to Default", self.reset_twitch_command_button)
        add_action("Configure Channel Information", self.configure_channel_information_button)
        if self.delete_twitch_command_button.isEnabled() and not menu.isEmpty():
            menu.addSeparator()
        add_action("Delete Command", self.delete_twitch_command_button)
        if menu.isEmpty():
            menu.deleteLater()
            return None
        return menu

    def _selected_twitch_command_key(self) -> str:
        row = self.twitch_commands_table.currentRow()
        item = self.twitch_commands_table.item(row, 0) if row >= 0 else None
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""

    def _selected_twitch_command(self) -> TwitchCommandTrigger | None:
        trigger_id = self._selected_twitch_command_key()
        return (
            self.twitch_command_trigger_store.get(trigger_id)
            if trigger_id and not trigger_id.startswith(("template:", "external:"))
            else None
        )

    def _selected_external_command(self) -> ExternalCommand | None:
        key = self._selected_twitch_command_key()
        if not key.startswith("external:"):
            return None
        return self.twitch_command_trigger_store.external_command(key.removeprefix("external:"))

    def _selected_default_template_id(self) -> str:
        key = self._selected_twitch_command_key()
        return key.removeprefix("template:") if key.startswith("template:") else ""

    def _update_twitch_command_actions(self) -> None:
        command = self._selected_twitch_command()
        external = self._selected_external_command()
        template_id = self._selected_default_template_id()
        selected = command is not None or external is not None
        self.edit_twitch_command_button.setEnabled(selected or bool(template_id))
        self.edit_twitch_command_button.setText(
            "Configure Selected" if template_id else "Edit Selected"
        )
        self.toggle_twitch_command_button.setEnabled(selected)
        self.delete_twitch_command_button.setEnabled(selected)
        self.open_twitch_command_routine_button.setEnabled(command is not None)
        self.reset_twitch_command_button.setEnabled(
            command is not None and command.is_default
        )
        requirement = (
            self.twitch_command_trigger_store.setup_requirement(command.default_id)
            if command is not None
            else self.twitch_command_trigger_store.setup_requirement(template_id)
        )
        self.configure_channel_information_button.setEnabled(bool(requirement))
        picked = command or external
        self.toggle_twitch_command_button.setText(
            "Disable Selected"
            if picked is None or picked.enabled
            else "Enable Selected"
        )
        if command is not None and requirement:
            state = self.twitch_command_trigger_store.setup_state(
                command, self.channel_information_store
            )
            if state in {
                TwitchCommandSetupState.SETUP_REQUIRED,
                TwitchCommandSetupState.CONFIGURATION_ERROR,
            }:
                missing = self.twitch_command_trigger_store.setup_requirement_label(
                    command.default_id
                )
                self.twitch_command_status_label.setText(
                    f"{state.value}: !{command.name} requires {missing}."
                )

    def _configure_selected_command(self) -> None:
        command = self._selected_twitch_command()
        default_id = (
            command.default_id
            if command is not None
            else self._selected_default_template_id()
        )
        if not default_id:
            return
        requirement = self.twitch_command_trigger_store.setup_requirement(
            default_id
        )
        if not requirement:
            return
        self.show_twitch()
        self.channel_tabs.setCurrentWidget(self.channel_information_page)
        self.channel_information_page.focus_for_command(default_id)

    def _open_twitch_command_routine(self) -> None:
        command = self._selected_twitch_command()
        if command is None:
            return
        self.open_routine(command.routine_id)

    def _reset_twitch_command(self) -> None:
        command = self._selected_twitch_command()
        if command is None or not command.default_id:
            return
        answer = QMessageBox.question(
            self,
            "Reset Default Command",
            f"Reset !{command.name} and its routine to the current Streamhouse default?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self._publish_twitch_command("reset_default", command.default_id):
            return
        try:
            reset = self.twitch_command_trigger_store.reset_default(command.default_id)
        except (OSError, ValueError) as error:
            self.twitch_command_status_label.setText(f"Could not reset command: {error}")
            return
        self._refresh_twitch_commands(reset.trigger_id)
        self.automation_page.refresh()
        self.twitch_command_status_label.setText(f"!{reset.name} reset to default.")

    def _build_automation_page(self) -> None:
        self.automation_button = QPushButton("Automation")
        self.automation_button.setCheckable(True)
        self.ui.verticalLayout.addWidget(self.automation_button)
        self.automation_page = AutomationPage(
            self.twitch_command_trigger_store.routine_store,
            self.twitch_command_trigger_store,
            self.twitch_event_trigger_store,
            self.core_trigger_store,
            self.music_trigger_store,
            self.task_registry,
            self.automation_service,
            trigger_provider_registry=self.trigger_provider_registry,
            trigger_options=self.trigger_state.options,
            automation_subpages=self.automation_subpage_registry,
            twitch_service=self.twitch_service,
            twitch_auth=self.twitch_auth,
            commands_changed=self._refresh_twitch_commands,
            queue_store=self.automation_queue_store,
            queue_manager=self.automation_queue_manager,
            counter_service=self.counter_service,
            variable_registry=self.variable_registry,
            soundboard_store=self.soundboard_store,
            user_groups=self.user_groups,
            publication=self.profile_publication if bound_inventory_for(self.data_root) else None,
        )
        self.ui.mainStack.addWidget(self.automation_page)
        self.trigger_state_refresh_requested.connect(
            self._on_automation_trigger_state_changed, Qt.ConnectionType.QueuedConnection
        )
        self.automation_timer_scheduler.start()
        self.core_if_trigger_runtime.start()
        self.system_trigger_runtime = SystemTriggerRuntime(
            self.core_trigger_store, self._handle_system_trigger,
            WindowsHotkeys(lambda: int(self.winId())), self,
        )
        self.automation_page.hotkey_recording_changed.connect(self.system_trigger_runtime.set_recording)
        self.system_trigger_runtime.start()

    def _handle_system_trigger(self, trigger: TriggerEvent, label: str) -> None:
        execution = self.automation_service.publish_trigger(trigger)
        if execution.handled:
            self.automation_page.record_execution(execution, label)

    @Slot()
    def _on_automation_trigger_state_changed(self) -> None:
        if not self._shutting_down:
            self.automation_page.refresh()
            self._refresh_twitch_commands()

    def _initialize_modules(self, data_root: Path, routine_store) -> None:
        def context_factory(_descriptor) -> ModuleContext:
            return ModuleContext(
                core_version=HUB_VERSION,
                events=Events,
                variables=self.variable_registry,
                tasks=self.task_registry,
                actions=self.action_registry,
                routine_store=routine_store,
                automation=self.automation_service,
                trigger_providers=self.trigger_provider_registry,
                tabs=self.module_tab_registry,
                docks=self.module_dock_registry,
                automation_pages=self.automation_subpage_registry,
                backup=self.backup_contributor_registry,
                data_root=data_root,
                execution_recorder=self._record_module_execution,
                integration_status_changed=self._module_status_changed,
                trigger_context_enricher=self._twitch_command_context,
                variable_resolver=self._resolve_task_variables,
                command_automation=self.command_automation_service,
                commands_changed=self._refresh_twitch_commands,
                profile_publication=self.profile_publication if bound_inventory_for(self.data_root) else None,
            )

        self.module_registry.register_catalogs(context_factory)
        self.module_registry.register_enabled(context_factory)
        self.module_registry.configure_enabled()

    def _build_module_tabs(self) -> None:
        self.module_navigation_buttons: dict[str, QPushButton] = {}
        self.module_pages: dict[str, QWidget] = {}
        for contribution in self.module_tab_registry.contributions():
            page = contribution.factory(self)
            if not isinstance(page, QWidget):
                raise TypeError(
                    f'Module tab "{contribution.tab_id}" did not create a QWidget.'
                )
            button = QPushButton(contribution.label)
            button.setCheckable(True)
            button.clicked.connect(
                lambda _checked=False, target=page: self.ui.mainStack.setCurrentWidget(
                    target
                )
            )
            self.ui.verticalLayout.addWidget(button)
            self.ui.mainStack.addWidget(page)
            self.module_navigation_buttons[contribution.tab_id] = button
            self.module_pages[contribution.tab_id] = page
            if contribution.tab_id == "twitch.workspace":
                self.ui.twitchButton = button

    def _detach_twitch_workspace(self) -> None:
        legacy_button = self.ui.twitchButton
        self.ui.verticalLayout.removeWidget(legacy_button)
        legacy_button.hide()
        legacy_button.setParent(None)
        self.ui.mainStack.removeWidget(self.ui.twitchPage)

    def _create_twitch_workspace(self, parent: object) -> object:
        if isinstance(parent, QWidget):
            self.ui.twitchPage.setParent(parent)
        return self.ui.twitchPage

    def _create_twitch_chat_live_panel(self, parent: object) -> object:
        index = self.ui.twitchDetailTabs.indexOf(self.ui.twitchChatTab)
        if index >= 0:
            self.ui.twitchDetailTabs.removeTab(index)
        if isinstance(parent, QWidget):
            self.ui.twitchChatTab.setParent(parent)
        return self.ui.twitchChatTab

    def _create_twitch_activity_live_panel(self, parent: object) -> object:
        if isinstance(parent, QWidget):
            self.activity_panel.setParent(parent)
        return self.activity_panel

    def _create_twitch_chatters_live_panel(self, parent: object) -> object:
        if isinstance(parent, QWidget):
            self.chatter_panel.setParent(parent)
        return self.chatter_panel

    def _create_twitch_stream_tools_live_panel(self, parent: object) -> object:
        self.ui.twitchPageLayout.removeWidget(self.stream_tools_container)
        if isinstance(parent, QWidget):
            self.stream_tools_container.setParent(parent)
        return self.stream_tools_container

    def _build_live_workspace(self) -> None:
        self.live_button = QPushButton("Live")
        self.live_button.setCheckable(True)
        self.live_button.clicked.connect(self.show_live)
        self.quick_action_store = QuickActionStore(
            self.data_root / "automation" / "quick_actions.json"
        )
        self.quick_actions_panel = QuickActionsPanel(
            self.quick_action_store,
            self.automation_page.routine_store,
            self,
        )
        self.quick_actions_panel.routine_requested.connect(
            self._run_live_quick_action
        )
        self.quick_actions_panel.unavailable_requested.connect(
            self._show_unavailable_quick_action
        )
        self.live_workspace = LiveWorkspace(
            self.module_dock_registry.contributions(),
            self.quick_actions_panel,
            self.window_state_store.settings,
            self,
        )
        chat_index = self.channel_tabs.indexOf(self.twitch_channel_splitter)
        if chat_index >= 0 and "twitch.chat" in self.live_workspace.docks:
            self.channel_tabs.removeTab(chat_index)
            self.twitch_channel_splitter.hide()
        self.ui.verticalLayout.addWidget(self.live_button)
        self.ui.verticalLayout.removeWidget(self.automation_button)
        self.ui.verticalLayout.addWidget(self.automation_button)
        self.ui.mainStack.addWidget(self.live_workspace)

    @Slot(str)
    def _run_live_quick_action(self, routine_id: str) -> None:
        try:
            result = self.automation_service.run_routine(routine_id)
        except (OSError, ValueError) as error:
            self.statusBar().showMessage(f"Quick Action could not run: {error}", 5_000)
            return
        routine = self.automation_page.routine_store.get(routine_id)
        label = routine.name if routine is not None else "Quick Action"
        self.automation_page.record_execution(result, label)
        self.statusBar().showMessage(f"Ran {label}.", 3_000)

    @Slot(str)
    def _show_unavailable_quick_action(self, label: str) -> None:
        self.statusBar().showMessage(
            f'Quick Action "{label}" is unavailable. Right-click it to relink or remove it.',
            5_000,
        )

    def _service_connected(self, service: str) -> bool:
        if service == "obs":
            provider = self.trigger_provider_registry.get("obs.automation")
            integration = provider.editor_service if provider is not None else None
            return bool(integration and getattr(integration, "connected", False))
        return self.twitch_service.state is TwitchConnectionState.CONNECTED

    def _record_module_execution(
        self,
        execution: AutomationExecutionResult,
        label: str,
    ) -> None:
        page = getattr(self, "automation_page", None)
        if page is not None:
            page.record_execution(execution, label)

    def _module_status_changed(self, module: str, state: object) -> None:
        dashboard = getattr(self, "dashboard_page", None)
        if dashboard is not None:
            dashboard.update_integration(module, state)

    def _build_wiki_page(self) -> None:
        self.wiki_button = QPushButton("Wiki")
        self.wiki_button.setCheckable(True)
        self.ui.verticalLayout.addWidget(self.wiki_button)
        self.wiki_page = WikiPage(
            self.task_registry,
            self.variable_registry,
            self,
        )
        self.ui.mainStack.addWidget(self.wiki_page)

    def _arrange_main_navigation(self) -> None:
        """Apply the Core-owned primary and pinned utility navigation policy."""

        module_buttons = tuple(
            self.module_navigation_buttons[contribution.tab_id]
            for contribution in self.module_tab_registry.contributions()
            if contribution.tab_id in self.module_navigation_buttons
        )
        self.primary_navigation_buttons = (
            self.ui.dashboardButton,
            self.live_button,
            self.automation_button,
            *module_buttons,
        )
        self.utility_navigation_buttons = (
            self.wiki_button,
            self.ui.settingsButton,
        )
        hidden_shell_buttons = (
            self.connections_button,
            self.ui.logsButton,
        )
        layout = self.ui.verticalLayout
        for button in (
            *self.primary_navigation_buttons,
            *self.utility_navigation_buttons,
            *hidden_shell_buttons,
        ):
            layout.removeWidget(button)

        for index, button in enumerate(self.primary_navigation_buttons):
            layout.insertWidget(index, button)
            button.show()
        for button in self.utility_navigation_buttons:
            layout.addWidget(button)
            button.show()
        for button in hidden_shell_buttons:
            button.hide()

    def _build_timers_page(self) -> None:
        self.timers_page = TimersPage(
            self.twitch_command_trigger_store.routine_store,
            self.core_trigger_store,
            self.automation_timer_scheduler,
            create_routine=self.automation_page.create_routine,
            parent=self.automation_page.tabs,
        )
        self.timers_page.open_routine_requested.connect(self.open_routine)
        self.timers_page.timers_changed.connect(self.automation_page.refresh)
        self.automation_page.tabs.addTab(self.timers_page, "Timers")

    def _build_counters_page(self) -> None:
        self.counters_page = CountersPage(
            self.counter_service,
            lambda: self.current_memory_stream_id if self.stream_is_live else "",
            self.twitch_command_trigger_store.routine_store,
            self.automation_page.tabs,
            publication=self.profile_publication if bound_inventory_for(self.data_root) else None,
        )
        self.counters_page.counters_changed.connect(self.automation_page.refresh)
        self.automation_page.tabs.insertTab(3, self.counters_page, "Counters")
        self._build_chat_user_page()

    def _handle_counter_service_change(self, counter_id: str) -> None:
        # Counter tasks can finish on an Automation worker thread. Emitting a
        # Qt signal here queues the widget refresh onto MainWindow's thread.
        self.counter_refresh_requested.emit()
        prefix = f"counter.{counter_id}."
        self.variable_registry.notify_changed(
            definition.name
            for definition in self.variable_registry.definitions()
            if definition.name.startswith(prefix)
        )

    @Slot()
    def _refresh_counters_page(self) -> None:
        if self._shutting_down:
            return
        if self.profile_publication.busy:
            self._counter_refresh_deferred = True
            return
        self._counter_refresh_deferred = False
        page = getattr(self, "counters_page", None)
        if page is not None:
            page.refresh()

    def _build_chat_user_page(self) -> None:
        self.chat_user_page = QWidget(self.channel_tabs)
        layout = QVBoxLayout(self.chat_user_page)
        self.chat_user_title = QLabel("Select a chat message to view its user")
        self.chat_user_title.setStyleSheet("font-size: 18px; font-weight: 600;")
        self.chat_user_details = QLabel(
            "Right-click a message and choose View user information."
        )
        self.chat_user_details.setWordWrap(True)
        self.chat_user_recent = QListWidget(self.chat_user_page)
        self.chat_user_recent.setAlternatingRowColors(True)
        actions = QHBoxLayout()
        self.chat_user_reply_button = QPushButton("Reply")
        self.chat_user_timeout_button = QPushButton("Timeout 10 minutes")
        self.chat_user_ban_button = QPushButton("Ban")
        for button in (
            self.chat_user_reply_button,
            self.chat_user_timeout_button,
            self.chat_user_ban_button,
        ):
            button.setEnabled(False)
            actions.addWidget(button)
        actions.addStretch()
        layout.addWidget(self.chat_user_title)
        layout.addWidget(self.chat_user_details)
        layout.addWidget(QLabel("Recent messages in this Hub session"))
        layout.addWidget(self.chat_user_recent, 1)
        layout.addLayout(actions)
        self.chat_user_reply_button.clicked.connect(self._reply_to_selected_chat_user)
        self.chat_user_timeout_button.clicked.connect(
            lambda: self._moderate_selected_chat_user("timeout", duration=600)
        )
        self.chat_user_ban_button.clicked.connect(
            lambda: self._moderate_selected_chat_user("ban")
        )
        self._selected_chat_entry: TwitchChatEntry | None = None
        self._selected_chat_user_id = ""
        self._selected_chat_user_name = ""
        profile = self.chat_user_page
        self.chat_user_title.hide()
        self.chat_user_details.hide()
        self.chat_user_page = UsersPage(
            self.chatter_history, self.counter_service,
            lambda: self.current_memory_stream_id if self.stream_is_live else "",
            profile, self._open_chat_user, self._show_chatter_context_menu,
            self.user_groups,
            self._count_user_group_references,
            self.twitch_event_trigger_store,
            self.automation_page.refresh,
            self.channel_tabs,
        )
        self.channel_tabs.addTab(self.chat_user_page, "Users")
        self._order_twitch_tabs()

    def _order_twitch_tabs(self) -> None:
        tabs = (
            (self.twitch_account_page, "Account"),
            (self.raid_page, "Raid"),
            (self.engagement_page, "Engagement"),
            (self.channel_points_page, "Channel Points"),
            (self.channel_information_page, "Channel Information"),
            (self.chat_user_page, "Users"),
            (self.analytics_page, "Analytics"),
        )
        current = self.channel_tabs.currentWidget()
        for page, _label in tabs:
            index = self.channel_tabs.indexOf(page)
            if index >= 0:
                self.channel_tabs.removeTab(index)
        for page, label in tabs:
            self.channel_tabs.addTab(page, label)
        self.channel_tabs.setCurrentWidget(
            current
            if current in {page for page, _label in tabs}
            else self.twitch_account_page
        )

    @Slot(object)
    def _handle_music_automation_event(self, music_event: MusicPlayerEvent) -> None:
        for trigger in self.music_trigger_store.evaluate(music_event):
            execution = self.automation_service.publish_trigger(trigger)
            label = music_event.event_type.replace(".", " ").title()
            self.automation_page.record_execution(execution, f"Music — {label}")
            if execution.succeeded:
                Logger.info(
                    f'Executed Music automation for "{music_event.event_type}".',
                    source="AUTOMATION",
                )
            elif execution.handled:
                Logger.warning(
                    self._music_automation_failure_message(
                        music_event.event_type,
                        trigger.trigger_id,
                        execution,
                    ),
                    source="AUTOMATION",
                )

    @staticmethod
    def _music_automation_failure_message(
        event_type: str,
        trigger_id: str,
        execution: AutomationExecutionResult,
    ) -> str:
        """Describe returned Music routine failures without logging task inputs."""

        failures: list[str] = []
        for routine_result in execution.routine_results:
            if routine_result.succeeded:
                continue
            base = (
                f'trigger_id="{trigger_id}" '
                f'routine_id="{routine_result.routine_id}" '
                f'queue_id="{routine_result.queue_id or "unknown"}"'
            )
            failed_tasks = tuple(
                result
                for result in routine_result.task_results
                if not result.succeeded
            )
            if not failed_tasks:
                detail = redact_secret_text(
                    routine_result.detail or "Routine failed without a task result."
                )
                failures.append(
                    f'{base} failure_type="RoutineFailure" '
                    f"error={json.dumps(detail)}"
                )
                continue
            for task_result in failed_tasks:
                detail = redact_secret_text(
                    task_result.detail or "Task failed without an error message."
                )
                failures.append(
                    f'{base} task_id="{task_result.task_id}" '
                    f'task_type="{task_result.task_type}" '
                    f'failure_type="TaskFailure" error={json.dumps(detail)}'
                )
        detail = "; ".join(failures) or (
            f'trigger_id="{trigger_id}" failure_type="UnknownFailure" '
            'error="Automation failed without a routine result."'
        )
        return f'Music automation failed for "{event_type}": {detail}'

    @Slot(object)
    def _refresh_music_variable_values(self, _state: object) -> None:
        self.variable_registry.notify_changed(
            definition.name
            for definition in self.variable_registry.definitions()
            if definition.name.startswith("music.")
        )
        variables_page = getattr(self.automation_page, "variables_page", None)
        if variables_page is not None:
            variables_page.refresh_values()

    @Slot()
    def fire_application_started_trigger(self) -> None:
        if self._core_started_fired:
            return
        self._core_started_fired = True
        self._fire_core_automation_event("application.started")

    @Slot()
    def start_local_integration(self) -> None:
        """Start the primary instance's loopback-only integration listener."""
        self.local_integration.start()

    @Slot()
    def start_music_player_integration(self) -> None:
        """Start only the optional configured loopback Music Player client."""
        self.music_player_service.start()

    @Slot()
    def _save_music_player_preference(self) -> bool:
        config = MusicPlayerConfig(
            auto_connect=self.music_player_auto_connect_check.isChecked()
        )
        try:
            self.music_player_config_store.save(config)
        except (OSError, ValueError) as error:
            QMessageBox.warning(
                self,
                "Music Player",
                f"Could not save the Music Player preference: {error}",
            )
            return False
        self.music_player_config = config
        self.music_player_service.configure(config)
        return True

    @Slot()
    def _refresh_and_connect_music_player(self) -> None:
        if not self._save_music_player_preference():
            return
        self.music_player_service.connect_to_player()

    @Slot(object, str)
    def _handle_music_player_status_changed(
        self,
        state: MusicConnectionState,
        detail: str,
    ) -> None:
        if not hasattr(self, "music_player_status_label"):
            return
        labels = {
            MusicConnectionState.DISCONNECTED: detail or "Disconnected",
            MusicConnectionState.CONNECTING: "Connecting…",
            MusicConnectionState.CONNECTED: "Connected",
            MusicConnectionState.NOT_RUNNING: "Not running",
            MusicConnectionState.AUTHENTICATION_UNAVAILABLE: "Authentication unavailable",
            MusicConnectionState.AUTHENTICATION_FAILED: "Authentication failed",
            MusicConnectionState.UNSUPPORTED_PROTOCOL: "Unsupported protocol",
        }
        self.music_player_status_label.setText(labels.get(state, detail))
        endpoint = self.music_player_service.discovered_endpoint
        self.music_player_endpoint_label.setText(endpoint or "Not discovered")
        connected_or_connecting = state in {
            MusicConnectionState.CONNECTING,
            MusicConnectionState.CONNECTED,
        }
        self.music_player_connect_button.setEnabled(not connected_or_connecting)
        self.music_player_disconnect_button.setEnabled(
            connected_or_connecting or self.music_player_service.wants_connection
        )

    def _fire_core_automation_event(self, event_type: str) -> None:
        context = {
            "channel": self.twitch_service.channel or "--",
            "user": (
                self.twitch_auth.token.login
                if self.twitch_auth.token is not None
                else "--"
            ),
            "message": "--",
            "input": "--",
            "amount": "--",
            "bits": "--",
            "viewers": "--",
            "tier": "--",
            "reward": "--",
            "reward_id": "--",
            "reward_cost": "--",
            "title": "--",
            "game": "--",
            "uptime": "--",
            "followers": "--",
            "command": "--",
            "command_data": "--",
            "target": "--",
            "uses": "--",
        }
        for trigger in self.core_trigger_store.evaluate(event_type, context):
            execution = self.automation_service.publish_trigger(trigger)
            label = event_type.replace(".", " ").title()
            self.automation_page.record_execution(execution, label)
            if execution.succeeded:
                Logger.info(
                    f'Executed Core automation for "{event_type}".',
                    source="AUTOMATION",
                )
            elif execution.handled:
                Logger.warning(
                    f'Core automation failed for "{event_type}".',
                    source="AUTOMATION",
                )

    def _handle_timer_automation_event(
        self, trigger: TriggerEvent, description: str
    ) -> None:
        execution = self.automation_service.publish_trigger(trigger)
        self.automation_page.record_execution(execution, f"Timer — {description}")
        if execution.succeeded:
            Logger.info(
                f'Executed Automation timer "{description}".',
                source="AUTOMATION",
            )
        elif execution.handled:
            Logger.warning(
                f'Automation timer failed for "{description}".',
                source="AUTOMATION",
            )

    def _handle_if_automation_event(
        self, trigger: TriggerEvent, description: str
    ) -> None:
        execution = self.automation_service.publish_trigger(trigger)
        self.automation_page.record_execution(execution, f"If — {description}")
        if execution.succeeded:
            Logger.info(
                f'Executed Core If automation for "{description}".',
                source="AUTOMATION",
            )
        elif execution.handled:
            Logger.warning(
                f'Core If automation failed for "{description}".',
                source="AUTOMATION",
            )

    def _add_twitch_command(self) -> None:
        dialog = TwitchCommandDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_twitch_command("add", **dialog.values()):
            return
        try:
            command = self.twitch_command_trigger_store.add(**dialog.values())
        except (OSError, TypeError, ValueError) as error:
            self.twitch_command_status_label.setText(
                f"Could not add command: {error}"
            )
            return
        self._refresh_twitch_commands(command.trigger_id)
        self.twitch_command_status_label.setText(
            f"!{command.name} saved and enabled."
        )

    def _edit_twitch_command(self) -> None:
        external = self._selected_external_command()
        if external is not None:
            self._edit_external_command(external)
            return
        command = self._selected_twitch_command()
        template_id = self._selected_default_template_id()
        if command is None and template_id:
            if self._publish_twitch_command("configure_default", template_id):
                return
            try:
                command = self.twitch_command_trigger_store.configure_default(
                    template_id
                )
            except (OSError, ValueError) as error:
                self.twitch_command_status_label.setText(
                    f"Could not configure command: {error}"
                )
                return
            self._refresh_twitch_commands(command.trigger_id)
            self.automation_page.refresh(command.routine_id)
            self.twitch_command_status_label.setText(
                f"!{command.name} configured. Its Automation routine is ready."
            )
            return
        if command is None:
            return
        dialog = TwitchCommandDialog(
            self,
            command,
            self.twitch_command_trigger_store.response_for(command),
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_twitch_command("update", command.trigger_id, **dialog.values()):
            return
        try:
            updated = self.twitch_command_trigger_store.update(
                command.trigger_id,
                **dialog.values(),
            )
        except (OSError, TypeError, ValueError) as error:
            self.twitch_command_status_label.setText(
                f"Could not update command: {error}"
            )
            return
        self._refresh_twitch_commands(updated.trigger_id)
        self.twitch_command_status_label.setText(f"!{updated.name} updated.")

    def _edit_external_command(self, command: ExternalCommand | None = None) -> None:
        dialog = ExternalCommandDialog(self, command)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            updated = self.twitch_command_trigger_store.save_external_command(
                **dialog.values(), command_id=command.command_id if command else "",
            )
        except (OSError, ValueError) as error:
            self.twitch_command_status_label.setText(f"Could not save External Command: {error}")
            return
        self._refresh_twitch_commands(f"external:{updated.command_id}")
        self.twitch_command_status_label.setText(f"External listing !{updated.name} saved.")

    def _toggle_twitch_command(self) -> None:
        external = self._selected_external_command()
        if external is not None:
            try:
                self.twitch_command_trigger_store.save_external_command(
                    external.name, external.description, not external.enabled,
                    command_id=external.command_id,
                )
            except (OSError, ValueError) as error:
                self.twitch_command_status_label.setText(f"Could not update External Command: {error}")
                return
            self._refresh_twitch_commands(f"external:{external.command_id}")
            return
        command = self._selected_twitch_command()
        if command is None:
            return
        try:
            self.twitch_command_trigger_store.set_enabled(
                command.trigger_id, not command.enabled
            )
        except OSError as error:
            self.twitch_command_status_label.setText(
                f"Could not update command: {error}"
            )
            return
        self._refresh_twitch_commands(command.trigger_id)

    def _delete_twitch_command(self) -> None:
        external = self._selected_external_command()
        if external is not None:
            answer = QMessageBox.question(
                self, "Delete External Command", f"Remove !{external.name} from Hub's listings?",
            )
            if answer == QMessageBox.StandardButton.Yes:
                try:
                    self.twitch_command_trigger_store.delete_external_command(external.command_id)
                except (OSError, ValueError) as error:
                    self.twitch_command_status_label.setText(f"Could not delete External Command: {error}")
                    return
                self._refresh_twitch_commands()
            return
        command = self._selected_twitch_command()
        if command is None:
            return
        answer = QMessageBox.question(
            self,
            "Delete Twitch Command",
            f"Delete !{command.name}?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        routines = self.twitch_command_trigger_store.routine_store
        routine = routines.get(command.routine_id)
        has_other_triggers = bool(routine and set(routine.trigger_ids) - {command.trigger_id})
        if self._publish_twitch_command("delete", command.trigger_id, delete_routine=not has_other_triggers):
            return
        try:
            has_other_triggers = bool(
                self.twitch_event_trigger_store.for_routine(command.routine_id)
            )
            self.twitch_command_trigger_store.delete(
                command.trigger_id,
                delete_routine=not has_other_triggers,
            )
        except (OSError, ValueError) as error:
            self.twitch_command_status_label.setText(
                f"Could not delete command: {error}"
            )
            return
        self._refresh_twitch_commands()
        self.automation_page.refresh()

    def _publish_twitch_command(self, action, *args, **kwargs) -> bool:
        if bound_inventory_for(self.data_root) is None:
            return False
        root = self.data_root
        commands = self.twitch_command_trigger_store
        routines = commands.routine_store
        expected = {store.path.relative_to(root).as_posix(): store._storage.loaded_generation()
                    for store in (commands, routines)}
        definitions = self.variable_registry.definitions()

        def failed(message: str) -> None:
            self.twitch_commands_table.setEnabled(True)
            self.twitch_command_status_label.setText(f"Could not save command: {message}")

        def completed(snapshot) -> None:
            command = snapshot.adopt(routines, command_store=commands)
            self.twitch_commands_table.setEnabled(True)
            self._refresh_twitch_commands(getattr(command, "trigger_id", ""))
            self.automation_page.refresh()
            self.twitch_command_status_label.setText("Command change saved.")

        if self.profile_publication.start(lambda: publish_automation_edit(root, lambda: reserve_provider_edit(
            root, "commands", action, *args, apply_now=True, editor_generations=expected,
            variable_definitions=definitions, **kwargs,
        ), ("command_store",)), completed, failed):
            self.twitch_commands_table.setEnabled(False)
        else:
            failed("Another profile change is still in progress.")
        return True

    def _preview_twitch_command(self) -> None:
        text = self.twitch_command_preview_edit.text().strip()
        if not text:
            return
        user_id = self.twitch_service.broadcaster_user_id or "preview-user"
        result = self.twitch_command_trigger_dispatcher.evaluate(
            TwitchMessage(
                username="PreviewUser",
                text=text,
                received_at=datetime.now(timezone.utc),
                user_id=user_id,
                user_login="previewuser",
                broadcaster_user_id=user_id,
            ),
            self._twitch_command_context(),
        )
        if result.outcome is TwitchCommandTriggerOutcome.READY:
            trigger = self.twitch_command_trigger_store.get(result.trigger_id)
            template = (
                self.twitch_command_trigger_store.response_for(trigger)
                if trigger is not None
                else ""
            )
            status = (
                "Preview: "
                + SendTwitchChatMessageTask.render(template, result.context)
                if template
                else "Preview: command will trigger its automation routine without a chat response."
            )
        elif result.outcome is TwitchCommandTriggerOutcome.NOT_FOUND:
            status = "No custom command matched."
        elif result.outcome is TwitchCommandTriggerOutcome.DISABLED:
            trigger = self.twitch_command_trigger_store.resolve(
                text.removeprefix("!").split(maxsplit=1)[0]
            )
            if (
                trigger is not None
                and self.twitch_command_trigger_store.setup_requirement(
                    trigger.default_id
                )
                and self.twitch_command_trigger_store.setup_state(
                    trigger, self.channel_information_store
                ) is TwitchCommandSetupState.SETUP_REQUIRED
            ):
                status = (
                    "Setup Required: configure "
                    + self.twitch_command_trigger_store.setup_requirement_label(
                        trigger.default_id
                    )
                    + "."
                )
            else:
                status = "That command is disabled."
        else:
            status = result.outcome.value.replace("_", " ").title()
        self.twitch_command_status_label.setText(status)

    def _variable_twitch_values(self) -> dict[str, object]:
        return self.twitch_module.variable_values()

    def _hub_uptime_text(self) -> str:
        seconds = max(0, int(monotonic() - self._hub_started_monotonic))
        hours, remainder = divmod(seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"

    def _twitch_command_context(self) -> dict[str, str]:
        snapshot = (
            self.last_channel_snapshot.snapshot
            if self.last_channel_snapshot is not None
            else {}
        )
        stream = snapshot.get("stream")
        stream = stream if isinstance(stream, dict) else {}
        channel = snapshot.get("channel")
        channel = channel if isinstance(channel, dict) else {}
        return {
            "hub.uptime": self.stream_time_label.text(),
            "stream.category": str(
                stream.get("game_name") or channel.get("game_name") or "--"
            ),
            "stream.title": str(stream.get("title") or channel.get("title") or "--"),
        }

    def _resolve_task_variables(
        self,
        template: str,
        context: dict[str, str],
    ) -> dict[str, str]:
        requested = set(SendTwitchChatMessageTask.TEMPLATE_PATTERN.findall(template))
        resolved: dict[str, str] = {}
        for key in requested:
            if context.get(key, "--") not in {"", "--"}:
                continue
            snapshot = self.variable_registry.resolve(key, context)
            if snapshot is not None:
                if snapshot.available:
                    resolved[key] = snapshot.display_value
        return resolved

    def _build_reply_review_tab(self) -> None:
        page = QWidget(self.ai_tabs)
        layout = QVBoxLayout(page)
        self.reply_decision_status_label = QLabel(
            "Waiting for live Twitch messages. Approved replies send automatically."
        )
        self.reply_decision_status_label.setWordWrap(True)
        self.reply_review_table = QTableWidget(0, 6)
        self.reply_review_table.setHorizontalHeaderLabels(
            ("Age", "Viewer", "Message", "Decision", "Draft reply", "Reason")
        )
        self.reply_review_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.reply_review_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self.reply_review_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        header = self.reply_review_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        actions = QHBoxLayout()
        self.send_reply_draft_button = QPushButton("Send Selected")
        self.edit_send_reply_button = QPushButton("Edit & Send")
        self.dismiss_reply_button = QPushButton("Dismiss")
        self.clear_reply_decisions_button = QPushButton("Clear History")
        actions.addWidget(self.send_reply_draft_button)
        actions.addWidget(self.edit_send_reply_button)
        actions.addWidget(self.dismiss_reply_button)
        actions.addStretch()
        actions.addWidget(self.clear_reply_decisions_button)
        layout.addWidget(self.reply_decision_status_label)
        layout.addWidget(self.reply_review_table, 1)
        layout.addLayout(actions)
        self.ai_tabs.addTab(page, "Reply Review")
        self.send_reply_draft_button.clicked.connect(
            self._send_selected_reply_draft
        )
        self.edit_send_reply_button.clicked.connect(
            self._edit_and_send_reply_draft
        )
        self.dismiss_reply_button.clicked.connect(
            self._dismiss_reply_decision
        )
        self.clear_reply_decisions_button.clicked.connect(
            lambda: self.reply_review_table.setRowCount(0)
        )

    def _build_ai_test_report_tab(self) -> None:
        page = QWidget(self.ai_tabs)
        layout = QVBoxLayout(page)
        privacy = QLabel(
            "Anonymous diagnostics only: no chat text, usernames, Twitch IDs, "
            "or drafted replies are saved in this report."
        )
        privacy.setWordWrap(True)
        layout.addWidget(privacy)

        controls = QHBoxLayout()
        self.ai_test_report_range = QComboBox()
        self.ai_test_report_range.addItems(("Current app run", "All retained"))
        self.ai_test_new_run_button = QPushButton("Start New Test")
        self.ai_test_clear_button = QPushButton("Clear Report")
        controls.addWidget(QLabel("Show"))
        controls.addWidget(self.ai_test_report_range)
        controls.addStretch()
        controls.addWidget(self.ai_test_new_run_button)
        controls.addWidget(self.ai_test_clear_button)
        layout.addLayout(controls)

        summary = QGroupBox("Results")
        summary_layout = QGridLayout(summary)
        self.ai_test_summary_labels: dict[str, QLabel] = {}
        for column, (key, title) in enumerate(
            (
                ("total", "Evaluated"),
                ("sent", "Sent"),
                ("ignored", "Ignored"),
                ("missed", "Missed"),
                ("blocked", "Blocked"),
                ("failed", "Failed"),
                ("average_latency_ms", "Avg latency"),
            )
        ):
            title_label = QLabel(title)
            value_label = QLabel("0")
            value_label.setStyleSheet("font-size: 18px; font-weight: 600;")
            summary_layout.addWidget(title_label, 0, column)
            summary_layout.addWidget(value_label, 1, column)
            self.ai_test_summary_labels[key] = value_label
        layout.addWidget(summary)

        self.ai_test_report_table = QTableWidget(0, 6)
        self.ai_test_report_table.setHorizontalHeaderLabels(
            ("Time", "Outcome", "Expected", "Latency", "Confidence", "Reason")
        )
        self.ai_test_report_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.ai_test_report_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        report_header = self.ai_test_report_table.horizontalHeader()
        for column in range(5):
            report_header.setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        report_header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.ai_test_report_table, 1)
        self.ai_tabs.addTab(page, "Test Report")

        self.ai_test_report_range.currentIndexChanged.connect(
            lambda _index: self._refresh_ai_test_report()
        )
        self.ai_test_new_run_button.clicked.connect(self._start_new_ai_test)
        self.ai_test_clear_button.clicked.connect(self._clear_ai_test_report)
        self._refresh_ai_test_report()

    def _refresh_ai_test_report(self) -> None:
        current_only = self.ai_test_report_range.currentIndex() == 0
        summary = self.test_report_store.summary(current_only)
        for key, label in self.ai_test_summary_labels.items():
            value = summary.get(key, 0)
            label.setText(
                f"{int(value) / 1000:.1f}s"
                if key == "average_latency_ms"
                else str(value)
            )
        events = self.test_report_store.selected_events(current_only)
        self.ai_test_report_table.setRowCount(0)
        for event in reversed(events[-500:]):
            row = self.ai_test_report_table.rowCount()
            self.ai_test_report_table.insertRow(row)
            recorded_at = str(event.get("recorded_at", ""))
            try:
                display_time = datetime.fromisoformat(
                    recorded_at.replace("Z", "+00:00")
                ).astimezone().strftime("%H:%M:%S")
            except ValueError:
                display_time = "--"
            latency_ms = int(event.get("latency_ms", 0))
            values = (
                display_time,
                str(event.get("outcome", "unknown")).replace("_", " ").title(),
                "Yes" if bool(event.get("response_expected")) else "No",
                f"{latency_ms / 1000:.1f}s",
                f"{float(event.get('confidence', 0.0)):.0%}",
                str(event.get("reason", "unknown")).replace("_", " "),
            )
            for column, value in enumerate(values):
                self.ai_test_report_table.setItem(
                    row, column, QTableWidgetItem(value)
                )

    def _start_new_ai_test(self) -> None:
        self.test_report_store.start_new_session()
        self.ai_test_report_range.setCurrentIndex(0)
        self._refresh_ai_test_report()

    def _clear_ai_test_report(self) -> None:
        try:
            self.test_report_store.clear()
        except OSError as error:
            Logger.warning(
                f"Could not clear anonymous AI test diagnostics: {error}",
                source="AI",
            )
        self._refresh_ai_test_report()

    def _build_training_tab(self) -> None:
        page = QWidget(self.ai_tabs)
        layout = QVBoxLayout(page)
        notice = QLabel(
            "Only messages from viewers who type !sallytrain on are captured. "
            "Samples stay local, omit usernames and Twitch IDs, and remain "
            "pending until you review their intent label."
        )
        notice.setWordWrap(True)
        self.training_status_label = QLabel()
        self.training_table = QTableWidget(0, 6)
        self.training_table.setHorizontalHeaderLabels(
            ("Message", "Model label", "Decision", "State", "Label", "Reviewed")
        )
        self.training_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.training_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self.training_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        header = self.training_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, 6):
            header.setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        controls = QHBoxLayout()
        self.training_label_combo = QComboBox()
        self.training_label_combo.addItems(TrainingStore.LABELS)
        self.save_training_label_button = QPushButton("Save Reviewed Label")
        self.delete_training_example_button = QPushButton("Delete Selected")
        self.clear_training_examples_button = QPushButton("Delete All")
        controls.addWidget(QLabel("Correct intent"))
        controls.addWidget(self.training_label_combo)
        controls.addWidget(self.save_training_label_button)
        controls.addWidget(self.delete_training_example_button)
        controls.addStretch()
        controls.addWidget(self.clear_training_examples_button)
        layout.addWidget(notice)
        layout.addWidget(self.training_status_label)
        layout.addWidget(self.training_table, 1)
        layout.addLayout(controls)
        self.ai_tabs.addTab(page, "Training")
        self.save_training_label_button.clicked.connect(
            self._save_training_label
        )
        self.delete_training_example_button.clicked.connect(
            self._delete_training_example
        )
        self.clear_training_examples_button.clicked.connect(
            self._clear_training_examples
        )
        self.training_table.currentCellChanged.connect(
            self._select_training_example
        )
        self._refresh_training_examples()

    def _build_personality_tab(self) -> None:
        page = QWidget(self.ai_tabs)
        layout = QVBoxLayout(page)
        introduction = QLabel(
            "Describe how Sally should sound and behave in chat. These rules "
            "are included in every live reply decision."
        )
        introduction.setWordWrap(True)
        self.ai_personality_edit = QTextEdit()
        self.ai_personality_edit.setPlaceholderText(
            "Example: Playful, confident, concise, and fond of dry humor..."
        )
        self.ai_personality_edit.setMinimumHeight(180)
        language_group = QGroupBox("Language Permissions")
        language_layout = QVBoxLayout(language_group)
        self.ai_allow_mild_profanity_check = QCheckBox(
            "Allow occasional mild profanity"
        )
        self.ai_allow_strong_profanity_check = QCheckBox(
            "Allow strong profanity / foul language"
        )
        warning = QLabel(
            "Slurs, hateful language, harassment, and targeted sexual language "
            "remain prohibited regardless of these choices."
        )
        warning.setWordWrap(True)
        language_layout.addWidget(self.ai_allow_mild_profanity_check)
        language_layout.addWidget(self.ai_allow_strong_profanity_check)
        language_layout.addWidget(warning)
        self.ai_personality_save_button = QPushButton("Save Personality")
        self.ai_personality_status_label = QLabel("")
        layout.addWidget(introduction)
        layout.addWidget(self.ai_personality_edit, 1)
        layout.addWidget(language_group)
        layout.addWidget(self.ai_personality_save_button)
        layout.addWidget(self.ai_personality_status_label)
        self.ai_tabs.addTab(page, "Personality")
        self.ai_personality_page = page
        self.ai_allow_strong_profanity_check.toggled.connect(
            self._strong_profanity_toggled
        )
        self.ai_personality_save_button.clicked.connect(
            self._save_personality
        )

    @Slot(bool)
    def _strong_profanity_toggled(self, enabled: bool) -> None:
        if enabled:
            self.ai_allow_mild_profanity_check.setChecked(True)

    @Slot()
    def _save_personality(self) -> None:
        self.save_settings()
        if self.ui.settingsStatusLabel.text() == "Settings saved.":
            self.ai_personality_status_label.setText(
                "Personality saved to Streamhouse AI."
                if getattr(self, "last_ai_settings_saved", False)
                else "Saved locally; Streamhouse AI is currently unavailable."
            )

    @Slot()
    def toggle_developer_tools(self) -> None:
        self.developer_dock.setVisible(not self.developer_dock.isVisible())

    @Slot(bool)
    def _developer_enabled_changed(self, enabled: bool) -> None:
        self.ui.toggleDeveloperToolsButton.setEnabled(enabled)
        if not enabled:
            self.developer_dock.hide()

    @Slot(bool)
    def _developer_visibility_changed(self, visible: bool) -> None:
        self.ui.toggleDeveloperToolsButton.setText(
            "Close Developer Tools" if visible else "Open Developer Tools"
        )

    @Slot()
    def connect_twitch(self) -> None:
        self.ui.twitchErrorLabel.clear()
        if self.twitch_service.connect(self.ui.twitchChannelEdit.text()):
            self.reset_twitch_event_payload()

    @Slot(object, str)
    def handle_twitch_auth_changed(
        self,
        state: TwitchAuthState,
        detail: str,
    ) -> None:
        previous_auth_state = self._last_twitch_auth_state
        self._last_twitch_auth_state = state
        self.channel_snapshot_request_id += 1
        self.channel_snapshot_in_flight = False
        self._snapshot_ads_identity = None
        signed_in = state is TwitchAuthState.SIGNED_IN
        waiting = state is TwitchAuthState.WAITING
        token_user_id = getattr(self.twitch_auth.token, "user_id", "")
        if state in {
            TwitchAuthState.SIGNED_OUT, TwitchAuthState.ERROR, TwitchAuthState.UNAVAILABLE,
        }:
            # Loss of transport or auth is not evidence that an ad write
            # failed. Keep unresolved writes and cooldown for this broadcaster.
            self._apply_stream_live_state(None)
        elif (
            signed_in and isinstance(token_user_id, str)
            and token_user_id and token_user_id != self.ads_service.state.broadcaster_id
        ):
            self._apply_stream_live_state(None)
            self.ads_service.select_broadcaster(token_user_id)
        missing_scopes = (
            self.twitch_auth.missing_scopes(set(TWITCH_SCOPES))
            if signed_in
            else set()
        )
        missing_channel_snapshot_scopes = (
            self.twitch_auth.missing_scopes(TWITCH_CHANNEL_SNAPSHOT_SCOPES)
            if signed_in
            else set()
        )
        missing_ad_scopes = (
            self.twitch_auth.missing_scopes(TWITCH_AD_SCOPES)
            if signed_in
            else set()
        )
        self.twitch_health.auth_state = state.value
        self.channel_points_page.auth_changed()
        self.twitch_health.missing_scopes = set(missing_scopes)
        self._refresh_twitch_health()
        self.update_channel_permissions_button.setVisible(
            signed_in
            and bool(missing_channel_snapshot_scopes | missing_ad_scopes)
        )
        self.update_channel_permissions_button.setText(
            "Enable Ads"
            if missing_ad_scopes
            else "Enable Stream Tools"
        )
        account_status = detail
        if signed_in:
            account_status = (
                f"@{detail} — Needs authorization"
                if missing_scopes
                else f"@{detail} — Connected"
            )
        self.ui.twitchAccountStatusLabel.setText(account_status)
        self.ui.twitchAccountStatusLabel.setToolTip(
            "Missing broadcaster scopes: " + ", ".join(sorted(missing_scopes))
            if missing_scopes
            else ""
        )
        self.ui.twitchSignInButton.setEnabled(
            (not signed_in or bool(missing_scopes)) and not waiting
        )
        self.ui.twitchSignInButton.setText(
            "Update Permissions"
            if signed_in and missing_scopes
            else "Sign in with Twitch"
        )
        if (
            signed_in
            and missing_scopes
            and self.auto_upgrade_permissions
            and not self.permission_upgrade_started
        ):
            self.permission_upgrade_started = True
            QTimer.singleShot(100, self, self.twitch_auth.sign_in)
        self.ui.twitchSignOutButton.setEnabled(state is not TwitchAuthState.SIGNED_OUT)
        self.twitch_account_page.set_main_auth_state(
            state,
            detail,
            missing_scopes,
            self.twitch_auth.token,
        )
        runtime_connected = self.twitch_module.reconcile_broadcaster_auth(
            state,
            previous_auth_state,
            detail,
        )
        self.engagement_page.session_changed()
        self.twitch_module.update_stream_information_session()
        if state is TwitchAuthState.ERROR:
            self.handle_twitch_error(f"Twitch sign-in failed: {detail}")
        elif state is TwitchAuthState.UNAVAILABLE:
            self.twitch_status_bar_label.setText("Twitch: Temporarily unavailable")
            self._apply_ad_schedule(None)
            self._update_ad_control_state()
            self.ui.twitchSendEdit.setPlaceholderText("Waiting for Twitch to reconnect")
        elif state is TwitchAuthState.SIGNED_OUT:
            self.permission_upgrade_started = False
            self.twitch_status_bar_label.setText("Twitch: Signed out")
            self._apply_ad_schedule(None)
            self._update_ad_control_state()
            self.ui.twitchSendEdit.setPlaceholderText(
                "Sign in with your channel account to send a message"
            )
        elif signed_in:
            self._update_ad_control_state()
            self.ui.twitchChannelEdit.setText(detail)
            self.ui.twitchSendEdit.setPlaceholderText(
                f"Send a message as @{detail}"
            )
            self.twitch_status_bar_label.setText(f"Twitch: @{detail}")
            if previous_auth_state is not TwitchAuthState.SIGNED_IN:
                if runtime_connected:
                    self.reset_twitch_event_payload()
                self.refresh_channel_snapshot()
        self._refresh_twitch_chat_empty_state()

    @Slot(object, str)
    def handle_twitch_bot_auth_changed(
        self,
        state: TwitchAuthState,
        detail: str,
    ) -> None:
        previous_auth_state = self._last_twitch_bot_auth_state
        self._last_twitch_bot_auth_state = state
        signed_in = state is TwitchAuthState.SIGNED_IN
        waiting = state is TwitchAuthState.WAITING
        missing = (
            self.twitch_bot_auth.missing_scopes(set(TWITCH_BOT_SCOPES))
            if signed_in
            else set()
        )
        if signed_in:
            status = f"@{detail} — Connected"
            if missing:
                status = f"@{detail} — Needs authorization"
            broadcaster_token = self.twitch_auth.token
            bot_token = self.twitch_bot_auth.token
            if (
                broadcaster_token is not None
                and bot_token is not None
                and broadcaster_token.user_id == bot_token.user_id
            ):
                status += " — same account as broadcaster"
        else:
            status = detail
        self.twitch_bot_account_status_label.setText(status)
        self.twitch_bot_account_status_label.setToolTip(
            "Missing bot scopes: " + ", ".join(sorted(missing))
            if missing
            else ""
        )
        self.twitch_bot_sign_in_button.setEnabled(
            (not signed_in or bool(missing)) and not waiting
        )
        self.twitch_bot_sign_in_button.setText(
            "Update Bot Permissions"
            if signed_in and missing
            else "Sign in with a Bot Account"
        )
        self.twitch_bot_sign_out_button.setEnabled(signed_in or waiting)
        self.twitch_account_page.set_bot_auth_state(
            state,
            detail,
            missing,
            self.twitch_bot_auth.token,
        )
        if state is TwitchAuthState.ERROR:
            self.handle_twitch_error(f"Bot sign-in failed: {detail}")
        self._refresh_twitch_health()

        # EventSub chat subscriptions are tied to the reading identity. Reopen
        # the socket when that identity changes, while keeping channel controls
        # on the broadcaster token.
        self.twitch_module.reconcile_bot_auth(state, previous_auth_state)

    @Slot()
    def disconnect_twitch(self) -> None:
        self.ui.twitchErrorLabel.clear()
        self.twitch_service.disconnect()

    @Slot()
    def send_twitch_message(self) -> None:
        if self._shutting_down or self.twitch_manual_chat.busy:
            return
        self.ui.twitchErrorLabel.clear()
        authored_text = self.ui.twitchSendEdit.text()
        rendered_text = render_chat_message(
            self.variable_registry,
            authored_text,
        )
        if (
            authored_text.lstrip().startswith("/")
            and not is_twitch_action_message(authored_text)
        ):
            if self._start_twitch_slash_action(rendered_text):
                self.twitch_chat_input.record_sent(authored_text)
                self.ui.twitchSendEdit.clear()
            return
        self.twitch_manual_chat.submit(
            authored_text, rendered_text, defer=bool(self._slash_action_workers),
        )

    @Slot(bool)
    def _update_manual_chat_button(self, busy: bool) -> None:
        self.ui.twitchSendButton.setEnabled(
            not busy and not self._shutting_down
            and self.twitch_service.state is TwitchConnectionState.CONNECTED
        )

    @Slot(str)
    def _report_manual_chat_error(self, message: str) -> None:
        Logger.error(message, source="TWITCH")
        self.handle_twitch_error(message)

    def _known_twitch_chat_users(self) -> Iterator[TwitchUserSuggestion]:
        for record in self.chatter_history.records.values():
            if record.user_login:
                yield TwitchUserSuggestion(
                    login=record.user_login,
                    display_name=record.user_name,
                    user_id=record.user_id,
                    last_seen=record.last_seen,
                )

    def _start_twitch_slash_action(self, text: str) -> bool:
        try:
            request = parse_twitch_slash_request(text)
        except ValueError as error:
            self.handle_twitch_error(str(error))
            return False
        return self._dispatch_twitch_slash_action(request)

    def _dispatch_twitch_slash_action(self, request: TwitchSlashRequest) -> bool:
        command = slash_command(request.action)
        if command.requires_confirmation:
            target = f" @{request.user_reference}" if request.user_reference else ""
            answer = QMessageBox.question(
                self,
                "Confirm Twitch action",
                f"Are you sure you want to {command.description.lower()}{target}?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
        worker = TwitchSlashActionWorker(self.twitch_service, request)
        self._slash_action_workers.add(worker)
        worker.signals.finished.connect(self._finish_twitch_slash_action)
        self.slash_action_thread_pool.start(worker)
        return True

    @Slot(object, object, bool, str, str)
    def _finish_twitch_slash_action(
        self,
        worker: TwitchSlashActionWorker,
        request: TwitchSlashRequest,
        success: bool,
        user_reference: str,
        detail: str,
    ) -> None:
        self._slash_action_workers.discard(worker)
        if self._shutting_down:
            return
        if not self._slash_action_workers:
            self.twitch_manual_chat.start_pending()
        if success:
            target = (
                f" for @{user_reference}"
                if slash_command(request.action).requires_user and user_reference
                else ""
            )
            self.statusBar().showMessage(
                f"Twitch /{request.action} completed{target}.",
                5000,
            )
        elif detail:
            self.handle_twitch_error(f"Twitch /{request.action} failed: {detail}")

    @Slot()
    def simulate_twitch_message(self) -> None:
        self.ui.twitchErrorLabel.clear()
        sent = self.twitch_service.simulate_message(
            self.ui.simulationUsernameEdit.text(),
            self.ui.simulationMessageEdit.text(),
        )
        if sent:
            self.ui.simulationMessageEdit.clear()

    @Slot()
    def reset_twitch_event_payload(self) -> None:
        subscription = self.ui.twitchEventTypeCombo.currentData()
        if not isinstance(subscription, EventSubSubscription):
            return

        self.ui.twitchEventVersionEdit.setText(subscription.version)
        channel = (
            self.ui.twitchChannelEdit.text().strip().lstrip("#").lower()
            or "test_channel"
        )
        payload = create_eventsub_notification(
            subscription.type,
            subscription.version,
            channel,
        )
        self.ui.twitchEventPayloadEdit.setPlainText(
            json.dumps(payload, indent=2, ensure_ascii=False)
        )

    @Slot()
    def send_simulated_twitch_event(self) -> None:
        self.ui.twitchErrorLabel.clear()
        subscription = self.ui.twitchEventTypeCombo.currentData()
        if not isinstance(subscription, EventSubSubscription):
            return

        try:
            payload = json.loads(self.ui.twitchEventPayloadEdit.toPlainText())
        except json.JSONDecodeError as error:
            self.handle_twitch_error(f"Invalid event JSON: {error}")
            return

        if not isinstance(payload, dict):
            self.handle_twitch_error("Event JSON must contain an object.")
            return

        self.twitch_service.simulate_event(
            subscription.type,
            self.ui.twitchEventVersionEdit.text(),
            payload,
        )

    @Slot(object, str)
    def handle_twitch_status_changed(
        self,
        state: TwitchConnectionState,
        channel: str,
    ) -> None:
        connected = state is TwitchConnectionState.CONNECTED
        self.engagement_page.connection_changed(connected)
        self.twitch_module.update_stream_information_session(connected)
        self.variable_registry.notify_changed(("hub.connected_to_twitch",))
        connecting = state in {
            TwitchConnectionState.CONNECTING,
            TwitchConnectionState.RECONNECTING,
        }
        if state in {
            TwitchConnectionState.DISCONNECTED,
            TwitchConnectionState.ERROR,
        }:
            self.twitch_module.clear_subscription_events()
            if self.stream_is_live:
                self.channel_snapshot_request_id += 1
                self.channel_snapshot_in_flight = False
                self._apply_stream_live_state(None)
                self._update_stream_overview_clock()

        page_status = state.value
        dashboard_status = state.value
        if connected and channel:
            page_status = f"Connected to #{channel}"
            dashboard_status = f"Connected (#{channel})"

        self.ui.twitchConnectionStatusLabel.setText(page_status)
        self.twitch_status_bar_label.setText(f"Twitch: {page_status}")
        self.ui.twitchStatusLabel.setText(dashboard_status)
        self.ui.twitchChannelEdit.setEnabled(not connected and not connecting)
        self.ui.twitchConnectButton.setEnabled(not connected and not connecting)
        self.ui.twitchDisconnectButton.setEnabled(connected or connecting)
        self.ui.simulateTwitchMessageButton.setEnabled(connected)
        self.ui.sendTwitchEventButton.setEnabled(connected)
        self.ui.twitchSendEdit.setEnabled(connected)
        self.ui.twitchSendButton.setEnabled(connected and not self.twitch_manual_chat.busy)
        self.ui.twitchListenerUrlLabel.setText(
            self.twitch_service.listener_url
            if state
            in {
                TwitchConnectionState.CONNECTED,
                TwitchConnectionState.RECONNECTING,
            }
            else "Stopped"
        )
        self.twitch_health.connection_state = state.value
        self.twitch_health.eventsub_state = (
            state.value
            if state
            in {
                TwitchConnectionState.CONNECTING,
                TwitchConnectionState.RECONNECTING,
                TwitchConnectionState.CONNECTED,
            }
            else "Stopped"
        )
        self._refresh_twitch_health(connection_state=state)
        self.twitch_account_page.set_connection_state(state)
        self._refresh_twitch_chat_empty_state(connection_state=state)

    @Slot(object)
    def handle_twitch_transport_health_changed(self, health: object) -> None:
        self.twitch_account_page.set_transport_health(health)

    @Slot(object)
    def handle_twitch_message(self, chat_message: TwitchMessage) -> None:
        configured_bot_id = (
            self.twitch_bot_auth.token.user_id
            if self.twitch_bot_auth.token is not None
            else ""
        )
        twitch_identified_bot = any(
            badge.set_id in {"bot", "verified-bot"}
            for badge in chat_message.badges
        ) or (
            bool(configured_bot_id)
            and chat_message.user_id == configured_bot_id
        )
        if chat_message.user_id:
            new_viewer = (
                chat_message.user_id not in self.chatter_history.records
            )
            self.chatter_history.observe_message(
                chat_message.user_id,
                chat_message.username,
                chat_message.received_at,
                is_bot=twitch_identified_bot,
                user_login=chat_message.user_login,
                badges=tuple(badge.set_id for badge in chat_message.badges),
                session_id=(
                    self.session_store.current.started_at
                    if self.session_store.current is not None
                    else ""
                ),
            )
            self._sync_observed_user_groups(
                chat_message.user_id,
                observed_bot=twitch_identified_bot,
            )
            if new_viewer:
                self._refresh_memory_viewer_list()
        is_bot = twitch_identified_bot or self.user_groups.is_bot(chat_message.user_id)
        is_broadcaster = any(
            badge.set_id == "broadcaster"
            for badge in chat_message.badges
        ) or (
            bool(chat_message.broadcaster_user_id)
            and chat_message.user_id == chat_message.broadcaster_user_id
        )
        if not is_bot and not is_broadcaster:
            self._handle_twitch_first_message(chat_message)
        self._handle_twitch_keyword_phrase(chat_message, is_bot=is_bot)
        training_command = self._handle_sally_training_command(
            chat_message, is_bot
        )
        memory_command = self._handle_sally_memory_command(chat_message, is_bot)
        custom_command = (
            self._handle_twitch_custom_command(chat_message, is_bot)
            if not memory_command and not training_command
            else False
        )
        if (
            self.settings.ai_viewer_memory_enabled
            and chat_message.user_id
            and not is_bot
            and not memory_command
            and not training_command
            and not custom_command
        ):
            if self.chatter_history.has_memory_consent(chat_message.user_id):
                self.chatter_history.record_memory_stream(
                    chat_message.user_id,
                    self.current_memory_stream_id,
                )
                self.chatter_history.record_daily_memory(
                    chat_message.user_id,
                    speaker="viewer",
                    viewer=chat_message.username,
                    message=chat_message.text,
                    timestamp=chat_message.received_at,
                    stream_id=self.current_memory_stream_id,
                )
            self._maybe_promote_sally_memory()
        if not memory_command and not training_command and not custom_command:
            if not is_bot:
                self.viewer_messages_since_ai_reply += 1
            self._buffer_message_for_memory_reasoning(chat_message, is_bot)
            self._queue_response_decision(chat_message, is_bot)
        emote_size = max(20, round(self.settings.twitch_chat_font_size * 1.8))
        badge_urls: list[str] = []
        for badge in chat_message.badges:
            url = self.twitch_service.badge_url(badge.set_id, badge.id)
            if url:
                badge_urls.append(url)
        cheermote_assets: dict[tuple[str, int], tuple[str, str]] = {}
        for fragment in chat_message.fragments:
            if fragment.cheermote is None:
                continue
            key = (
                fragment.cheermote.prefix.strip().casefold(),
                fragment.cheermote.tier,
            )
            asset = self.twitch_service.cheermote_asset(*key)
            if asset[0]:
                cheermote_assets[key] = asset

        if not self.twitch_chat_has_content:
            self.ui.twitchChatOutput.clear()
        highlight_mention = (
            self.settings.twitch_chat_highlight_broadcaster_mentions
            and mentions_authenticated_broadcaster(
                chat_message, self.twitch_auth.token,
                self.twitch_service.broadcaster_user_id,
                self.twitch_service.broadcaster_display_name,
            )
        )
        self.ui.twitchChatOutput.append_message(
            chat_message,
            badge_urls=tuple(badge_urls),
            cheermote_assets=cheermote_assets,
            username_color=(
                chat_message.color
                or self._twitch_username_color(chat_message.username)
            ),
            show_timestamp=self.settings.twitch_chat_show_timestamps,
            emote_size=emote_size,
            highlight_mention=highlight_mention,
        )
        self.twitch_message_count += 1
        if self.session_tracker.observe_message():
            self._refresh_session_history()
        self.twitch_chat_has_content = True
        self._update_twitch_chat_count()


    def _handle_twitch_custom_command(
        self,
        chat_message: TwitchMessage,
        is_bot: bool,
    ) -> bool:
        return self.twitch_module.handle_command(
            chat_message,
            is_bot=is_bot,
            command_context=self._twitch_command_context(),
        )

    def _handle_twitch_first_message(
        self,
        chat_message: TwitchMessage,
    ) -> None:
        self.twitch_module.publish_first_message(
            chat_message,
            stream_is_live=self.stream_is_live,
        )

    def _handle_twitch_keyword_phrase(
        self,
        chat_message: TwitchMessage,
        *,
        is_bot: bool = False,
    ) -> None:
        self.twitch_module.publish_keyword_phrase(chat_message, is_bot=is_bot)

    def _handle_sally_memory_command(
        self,
        chat_message: TwitchMessage,
        is_bot: bool,
    ) -> bool:
        text = " ".join(chat_message.text.casefold().strip().split())
        if is_bot or not text.startswith("!sallymemory"):
            return False
        user_id = chat_message.user_id
        if not user_id:
            return True
        command = text.removeprefix("!sallymemory").strip()
        mention = f"@{chat_message.username}"
        if (
            not self.settings.ai_viewer_memory_enabled
            and command not in {"off", "delete", "confirmdelete", "status"}
        ):
            reply = (
                f"{mention} Sally Memory is currently disabled by the streamer. "
                "No viewer memories are being collected."
            )
        elif command in {"", "help", "info"}:
            reply = (
                f"{mention} Sally Memory is optional. I can keep today's chat "
                "context until the daily reset/end of a stream. After 5 opted-in "
                "streams I may propose non-sensitive keynotes for review. Use "
                "!sallymemory on, !sallymemory off, or !sallymemory delete."
            )
        elif command == "on":
            already_enabled = self.chatter_history.has_memory_consent(user_id)
            self.chatter_history.opt_in_memory(
                user_id,
                chat_message.username,
                consented_at=chat_message.received_at,
            )
            count = self.chatter_history.record_memory_stream(
                user_id, self.current_memory_stream_id
            )
            self._save_chatter_history()
            reply = (
                f"{mention} Sally Memory is already on ({count}/5 opted-in streams)."
                if already_enabled
                else f"{mention} Sally Memory is on. Today's context will expire at "
                f"the configured reset, unless this stream is still live. Regular "
                f"keynotes unlock after 5 opted-in streams ({count}/5)."
            )
            self._refresh_memory_viewer_list()
        elif command == "off":
            if user_id in self.chatter_history.records:
                self.chatter_history.opt_out_memory(user_id)
            self._clear_viewer_runtime_memory(user_id)
            self._save_chatter_history()
            reply = (
                f"{mention} Sally Memory is off and your saved conversation and "
                "keynotes were erased. A minimal opt-out preference remains."
            )
        elif command == "delete":
            self.pending_memory_deletions[user_id] = monotonic() + 120
            reply = (
                f"{mention} this erases all Sally data about you, including consent. "
                "Type !sallymemory confirmdelete within 2 minutes to confirm."
            )
        elif command == "confirmdelete":
            if monotonic() > self.pending_memory_deletions.get(user_id, 0.0):
                reply = f"{mention} no active deletion request. Use !sallymemory delete first."
            elif self.profile_publication.busy:
                reply = f"{mention} a profile update is in progress. Please retry !sallymemory confirmdelete shortly."
            else:
                self.pending_memory_deletions.pop(user_id, None)
                try:
                    self.activity_history.delete_user(user_id)
                    self.release_controller.scrub_viewer_data(user_id)
                except OSError as error:
                    Logger.warning(
                        f"Could not erase viewer activity history: {error}",
                        source="DATA",
                    )
                self.chatter_history.delete_viewer_data(user_id)
                self.user_groups.remove_user(user_id)
                self._clear_viewer_runtime_memory(user_id)
                self._save_chatter_history()
                self._refresh_memory_viewer_list()
                reply = f"{mention} all of your locally stored Sally data was deleted."
        elif command == "status":
            record = self.chatter_history.records.get(user_id)
            enabled = self.chatter_history.has_memory_consent(user_id)
            streams = len(record.memory_stream_ids) if record is not None else 0
            notes = len(record.memories) if enabled and record is not None else 0
            reply = (
                f"{mention} Sally Memory is "
                f"{'disabled globally' if not self.settings.ai_viewer_memory_enabled else 'on' if enabled else 'off'}; "
                f"{streams}/5 opted-in streams and {notes} saved keynote(s)."
            )
        else:
            reply = f"{mention} try !sallymemory, on, off, status, or delete."
        self.twitch_service.send_message(reply)
        return True

    def _handle_sally_training_command(
        self,
        chat_message: TwitchMessage,
        is_bot: bool,
    ) -> bool:
        text = " ".join(chat_message.text.casefold().strip().split())
        if is_bot or not text.startswith("!sallytrain"):
            return False
        user_id = chat_message.user_id
        if not user_id:
            return True
        command = text.removeprefix("!sallytrain").strip()
        mention = f"@{chat_message.username}"
        if command == "on":
            if not self.settings.ai_training_capture_enabled:
                reply = (
                    f"{mention} Sally's training capture is currently disabled."
                )
            else:
                self.training_opted_in_users.add(user_id)
                reply = (
                    f"{mention} training capture is on for this session. Your "
                    "messages and Sally's intent decisions may be saved locally "
                    "without your username. Use !sallytrain off or delete anytime."
                )
        elif command == "off":
            self.training_opted_in_users.discard(user_id)
            reply = (
                f"{mention} training capture is off. Existing samples remain; "
                "use !sallytrain delete to erase them."
            )
        elif command == "delete":
            self.training_opted_in_users.discard(user_id)
            try:
                removed = self.training_store.delete_participant(user_id)
            except OSError as error:
                Logger.warning(
                    f"Could not delete local training samples: {error}",
                    source="AI",
                )
                removed = 0
            self._refresh_training_examples()
            reply = (
                f"{mention} training capture is off and {removed} saved "
                "training sample(s) were deleted."
            )
        elif command == "status":
            enabled = (
                self.settings.ai_training_capture_enabled
                and user_id in self.training_opted_in_users
            )
            reply = (
                f"{mention} your training capture is "
                f"{'on' if enabled else 'off'} for this session."
            )
        else:
            reply = (
                f"{mention} Sally training is optional and separate from memory. "
                "Use !sallytrain on, off, status, or delete."
            )
        self.twitch_service.send_message(reply)
        return True

    def _maybe_announce_training_capture(self) -> None:
        if not (
            self.settings.ai_training_capture_enabled
            and self.settings.ai_training_notice_enabled
            and self.twitch_service.state is TwitchConnectionState.CONNECTED
            and self.current_memory_stream_id
        ):
            return
        context = self.current_memory_stream_id
        if (
            self.settings.ai_training_notice_stream_id == context
            or self.training_notice_attempt_context == context
        ):
            return
        self.training_notice_attempt_context = context
        sent, pinned = self.twitch_service.send_pinned_message(
            self.settings.ai_training_notice_message
        )
        if not sent:
            Logger.warning(
                "The once-per-stream training notice could not be sent.",
                source="TWITCH",
            )
            return
        self.settings.ai_training_notice_stream_id = context
        try:
            self.settings_store.save(self.settings)
        except OSError as error:
            Logger.warning(
                f"Could not remember the announced training stream: {error}",
                source="SETTINGS",
            )
        Logger.info(
            "Posted the once-per-stream training notice"
            + (" and pinned it." if pinned else "; pinning was unavailable."),
            source="TWITCH",
        )

    def _clear_viewer_runtime_memory(self, user_id: str) -> None:
        self.memory_message_buffers.pop(user_id, None)
        self.memory_extraction_retry_after.pop(user_id, None)
        self.response_decision_queue = deque(
            (item for item in self.response_decision_queue if item.user_id != user_id),
            maxlen=100,
        )
        self.recent_ai_chat = deque(
            (
                item for item in self.recent_ai_chat
                if str(item.get("user_id", "")) != user_id
            ),
            maxlen=100,
        )

    def _maybe_promote_sally_memory(self) -> None:
        if not (
            self.settings.ai_viewer_memory_enabled
            and self.settings.ai_memory_promo_enabled
            and self.current_memory_stream_id
            and self.twitch_service.state is TwitchConnectionState.CONNECTED
        ):
            return
        self.memory_promo_message_count += 1
        if (
            self.memory_promo_message_count
            < self.settings.ai_memory_promo_interval_messages
            or monotonic() - self.last_memory_promo_at < 3600
        ):
            return
        if self.twitch_service.send_message(
            "Sally can remember today's conversations for viewers who choose to opt in. "
            "Type !sallymemory to learn more or manage your data."
        ):
            self.memory_promo_message_count = 0
            self.last_memory_promo_at = monotonic()

    def _buffer_message_for_memory_reasoning(
        self,
        chat_message: TwitchMessage,
        is_bot: bool,
    ) -> None:
        if not (
            self.ai_lifecycle.state is AIConnectionState.READY
            and self.settings.local_ai_enabled
            and self.settings.ai_viewer_memory_enabled
            and self.settings.ai_memory_reasoning_enabled
        ):
            return
        user_id = chat_message.user_id
        if (
            not user_id
            or user_id == self.twitch_service.broadcaster_user_id
            or is_bot
        ):
            return
        record = self.chatter_history.records.get(user_id)
        if (
            record is None
            or not self.chatter_history.can_create_keynotes(user_id)
            or self.user_groups.is_bot(user_id)
        ):
            return
        text = " ".join(chat_message.text.strip().split())[:500]
        if len(text) < 4 or text.startswith(("/", "!")):
            return
        buffer = self.memory_message_buffers.setdefault(
            user_id,
            deque(maxlen=30),
        )
        timestamp = chat_message.received_at.astimezone(
            timezone.utc
        ).isoformat()
        buffer.append(
            BufferedChatMessage(
                buffer_id=(
                    chat_message.message_id
                    or f"local-{uuid4().hex}"
                ),
                message_id=chat_message.message_id,
                user_id=user_id,
                user_name=chat_message.username,
                text=text,
                timestamp=timestamp,
            )
        )
        self._start_memory_extraction_if_ready(user_id)

    def _start_memory_extraction_if_ready(self, user_id: str) -> None:
        buffer = self.memory_message_buffers.get(user_id)
        if (
            self.ai_lifecycle.state is not AIConnectionState.READY
            or buffer is None
            or len(buffer) < self.settings.ai_memory_message_threshold
            or user_id in self.memory_extraction_in_flight
            or monotonic()
            < self.memory_extraction_retry_after.get(user_id, 0.0)
        ):
            return
        record = self.chatter_history.records.get(user_id)
        if record is None or not self.chatter_history.can_create_keynotes(user_id):
            self.memory_message_buffers.pop(user_id, None)
            return
        messages = tuple(buffer)
        existing = tuple(
            str(memory.get("text", ""))
            for memory in record.memories
            if memory.get("status", "approved") in {"approved", "pending"}
            and not memory.get("archived", False)
        )
        worker = MemoryExtractionWorker(
            user_id,
            record.user_name,
            messages,
            existing,
            self.ai_lifecycle.endpoint,
            self.settings.local_ai_endpoint,
            self.settings.local_ai_model,
            self.ai_lifecycle.generation,
        )
        worker.signals.completed.connect(self._apply_memory_extraction)
        worker.signals.failed.connect(self._memory_extraction_failed)
        self.memory_extraction_in_flight.add(user_id)
        self.memory_reasoning_status_label.setText(
            f"Analyzing recent chat from {record.user_name} with Streamhouse AI…"
        )
        self.memory_reasoning_thread_pool.start(worker)

    @Slot(object)
    def _apply_memory_extraction(
        self,
        result: MemoryExtractionResult,
    ) -> None:
        self.memory_extraction_in_flight.discard(result.user_id)
        if (
            result.generation != self.ai_lifecycle.generation
            or self.ai_lifecycle.state is not AIConnectionState.READY
        ):
            return
        self.memory_extraction_retry_after.pop(result.user_id, None)
        self._remove_analyzed_memory_messages(
            result.user_id,
            result.buffer_ids,
        )
        record = self.chatter_history.records.get(result.user_id)
        if (
            record is None
            or not self.chatter_history.can_create_keynotes(result.user_id)
            or not self.settings.local_ai_enabled
            or not self.settings.ai_viewer_memory_enabled
            or not self.settings.ai_memory_reasoning_enabled
        ):
            return
        added = 0
        for proposal in result.proposals:
            before = len(record.memories)
            self.chatter_history.propose_memory(
                result.user_id,
                proposal.text,
                proposal.category,
                confidence=proposal.confidence,
                evidence=proposal.evidence,
                key=proposal.key,
                source=f"local-ai:{self.settings.local_ai_model}",
            )
            if len(record.memories) > before:
                added += 1
        if result.proposals:
            self._save_chatter_history()
            self._refresh_memory_viewer_list()
            current = self.memory_viewer_list.currentItem()
            if (
                current is not None
                and str(current.data(Qt.ItemDataRole.UserRole))
                == result.user_id
            ):
                self._show_memory_viewer(current, None)
        self.memory_reasoning_status_label.setText(
            f"Analyzed {len(result.buffer_ids)} messages from "
            f"{result.user_name}; found {len(result.proposals)} candidate(s) "
            f"and added {added} pending proposal(s)."
        )
        self._start_memory_extraction_if_ready(result.user_id)

    @Slot(str, object, object)
    def _memory_extraction_failed(
        self,
        user_id: str,
        _buffer_ids: object,
        error: object,
    ) -> None:
        generation = -1
        if isinstance(_buffer_ids, tuple) and len(_buffer_ids) == 2:
            _buffer_ids, generation = _buffer_ids
        self.memory_extraction_in_flight.discard(user_id)
        if (
            generation != self.ai_lifecycle.generation
            or self.ai_lifecycle.state is not AIConnectionState.READY
        ):
            return
        if (
            isinstance(error, BaseException)
            and self.ai_lifecycle.transport_failed(error)
        ):
            return
        self.memory_extraction_retry_after[user_id] = monotonic() + 300
        self.memory_reasoning_status_label.setText(
            "Local memory reasoning could not run; it will retry after more chat."
        )
        Logger.warning(
            f"Local memory extraction failed ({type(error).__name__}).",
            source="AI",
        )

    def _remove_analyzed_memory_messages(
        self,
        user_id: str,
        buffer_ids: tuple[str, ...],
    ) -> None:
        buffer = self.memory_message_buffers.get(user_id)
        if buffer is None:
            return
        analyzed = set(buffer_ids)
        remaining = [
            message for message in buffer
            if message.buffer_id not in analyzed
        ]
        if remaining:
            self.memory_message_buffers[user_id] = deque(
                remaining,
                maxlen=30,
            )
        else:
            self.memory_message_buffers.pop(user_id, None)

    def _queue_response_decision(
        self,
        chat_message: TwitchMessage,
        is_bot: bool,
    ) -> None:
        if not (
            self.settings.local_ai_enabled
            and self.settings.ai_response_decisions_enabled
        ):
            return
        user_id = chat_message.user_id
        text = " ".join(chat_message.text.strip().split())[:500]
        received_at = chat_message.received_at.astimezone(timezone.utc)
        directed_at_ai, reply_to_ai = self._sally_address_signals(
            chat_message, text
        )
        (
            conversation_continuation,
            previous_ai_reply,
            response_expected,
        ) = self._conversation_context(user_id, text, received_at)
        third_person_reference = bool(
            conversation_continuation
            and not directed_at_ai
            and re.search(
                r"\b(?:she(?:['’]?s)?|her|hers)\b",
                text,
                flags=re.IGNORECASE,
            )
        )
        addressed_to_other = self._message_addresses_other(
            chat_message, text, user_id
        )
        if conversation_continuation and (
            third_person_reference or addressed_to_other
        ):
            self.closed_ai_conversations[user_id] = received_at
            conversation_continuation = False
            previous_ai_reply = ""
            response_expected = False
        if (
            not user_id
            or is_bot
        ):
            return
        if not text:
            return
        viewer_context = (
            build_viewer_context(
                self.chatter_history,
                user_id,
                text,
                limit=5,
            )
            if self.settings.ai_viewer_memory_enabled
            else {}
        )
        request = ResponseMessage(
            request_id=uuid4().hex,
            message_id=chat_message.message_id,
            user_id=user_id,
            user_name=chat_message.username,
            text=text,
            received_at=received_at.isoformat(),
            memory_summary=str(viewer_context.get("summary", "")),
            memories=tuple(
                str(memory.get("text", ""))
                for memory in viewer_context.get("memories", [])
                if isinstance(memory, dict)
            ),
            conversation_continuation=conversation_continuation,
            previous_ai_reply=previous_ai_reply,
            response_expected=response_expected,
            directed_at_ai=directed_at_ai,
            reply_to_ai=reply_to_ai,
            third_person_reference=third_person_reference,
            addressed_to_other=addressed_to_other,
        )
        if self.ai_lifecycle.state is not AIConnectionState.READY:
            return
        if len(self.response_decision_queue) == self.response_decision_queue.maxlen:
            dropped = self.response_decision_queue.popleft()
            self._add_reply_decision(
                ResponseDecision(
                    request_id=dropped.request_id,
                    message_id=dropped.message_id,
                    user_id=dropped.user_id,
                    user_name=dropped.user_name,
                    source_text=dropped.text,
                    received_at=dropped.received_at,
                    decision="ignore",
                    reply="",
                    reason="Decision queue reached its safety limit.",
                    confidence=1.0,
                )
            )
        self.response_decision_queue.append(request)
        self.recent_ai_chat.append(
            {
                "speaker": "viewer",
                "viewer": chat_message.username,
                "message": text,
                "user_id": user_id,
                "timestamp": received_at.isoformat(),
            }
        )
        self._start_next_response_batch()

    def _sally_address_signals(
        self,
        chat_message: TwitchMessage,
        text: str,
    ) -> tuple[bool, bool]:
        """Detect explicit names, mentions, and Twitch replies to Sally."""

        bot_token = self.twitch_bot_auth.token
        bot_user_id = str(getattr(bot_token, "user_id", "") or "")
        bot_login = str(getattr(bot_token, "login", "") or "").casefold()
        aliases = {"sally"}
        if bot_login:
            aliases.add(bot_login)
        directed = any(
            self._text_directly_addresses_alias(text, alias)
            for alias in aliases
        )
        directed = directed or any(
            fragment.mention is not None
            and (
                (bot_user_id and fragment.mention.user_id == bot_user_id)
                or fragment.mention.user_login.casefold() in aliases
            )
            for fragment in chat_message.fragments
        )
        reply = chat_message.reply
        reply_to_sally = bool(
            reply is not None
            and (
                (bot_user_id and reply.parent_user_id == bot_user_id)
                or reply.parent_user_login.casefold() in aliases
            )
        )
        return directed or reply_to_sally, reply_to_sally

    @staticmethod
    def _text_directly_addresses_alias(text: str, alias: str) -> bool:
        """Recognize common vocative phrasing without treating mentions as speech."""

        escaped = re.escape(alias)
        patterns = (
            # "Sally ...", "hey Sally", and "what do you think, Sally?"
            rf"^\s*@?{escaped}(?:\b|[,:!?])",
            rf"(?:^|\s)(?:hey|hi|hello|yo|ok|okay)\s+@?{escaped}\b",
            rf"[,;]\s*@?{escaped}[.!?]*\s*$",
            # Natural questions such as "are you sassy Sally?"
            rf"\b(?:you|your|yours|yourself)\b.*\b@?{escaped}[.!?]*\s*$",
            # Direct requests such as "say hello Sally".
            rf"^\s*(?:please\s+)?(?:say|answer|explain|show|give|make|tell)\b"
            rf".*\b@?{escaped}[.!?]*\s*$",
            # Conversational endings such as "thanks Sally, bye".
            rf"\b(?:thanks?|thank\s+you)\s*,?\s+@?{escaped}\b"
            rf"(?:\s*[,;:]\s*(?:bye|goodbye|night|later))?",
        )
        return any(
            re.search(pattern, text, flags=re.IGNORECASE)
            for pattern in patterns
        )

    def _message_addresses_other(
        self,
        chat_message: TwitchMessage,
        text: str,
        user_id: str,
    ) -> bool:
        bot_token = self.twitch_bot_auth.token
        bot_user_id = str(getattr(bot_token, "user_id", "") or "")
        bot_login = str(getattr(bot_token, "login", "") or "").casefold()
        if chat_message.reply is not None:
            parent_id = chat_message.reply.parent_user_id
            parent_login = chat_message.reply.parent_user_login.casefold()
            if (
                parent_id
                and parent_id != user_id
                and parent_id != bot_user_id
                and parent_login not in {"sally", bot_login}
            ):
                return True
        for fragment in chat_message.fragments:
            mention = fragment.mention
            if mention is None:
                continue
            if (
                mention.user_id not in {user_id, bot_user_id}
                and mention.user_login.casefold() not in {"sally", bot_login}
            ):
                return True
        aliases = {"sally", bot_login, chat_message.username.casefold()}
        for match in re.finditer(
            r"\b(?:eh|hey|yo)\s*[,;:]?\s*@?([a-z0-9_]{2,25})\b",
            text,
            flags=re.IGNORECASE,
        ):
            if match.group(1).casefold() not in aliases:
                return True
        for other_id, record in self.chatter_history.records.items():
            if other_id in {user_id, bot_user_id}:
                continue
            other_name = str(getattr(record, "user_name", "") or "").strip()
            if not other_name:
                continue
            if re.search(
                rf"(?:@|\b(?:eh|hey|yo)\s+){re.escape(other_name)}\b",
                text,
                flags=re.IGNORECASE,
            ):
                return True
        return False

    def _conversation_context(
        self,
        user_id: str,
        text: str,
        received_at: datetime,
    ) -> tuple[bool, str, bool]:
        """Return recent same-viewer Sally context for a natural follow-up."""

        if not user_id:
            return False, "", False
        for item in reversed(self.recent_ai_chat):
            if (
                str(item.get("speaker", "")).casefold() != "sally"
                or str(item.get("user_id", "")) != user_id
            ):
                continue
            previous_reply = str(item.get("message", "")).strip()
            try:
                replied_at = datetime.fromisoformat(
                    str(item.get("timestamp", "")).replace("Z", "+00:00")
                )
                if replied_at.tzinfo is None:
                    replied_at = replied_at.replace(tzinfo=timezone.utc)
            except ValueError:
                return False, "", False
            age = (received_at - replied_at.astimezone(timezone.utc)).total_seconds()
            if age < 0 or age > self.settings.ai_conversation_followup_seconds:
                return False, "", False
            closed_at = self.closed_ai_conversations.get(user_id)
            if closed_at is not None and replied_at <= closed_at:
                return False, "", False
            response_expected = "?" in previous_reply or "?" in text
            return True, previous_reply, response_expected
        return False, "", False

    def _start_next_response_batch(self) -> None:
        if (
            self.response_decision_in_flight
            or not self.response_decision_queue
            or not self.settings.local_ai_enabled
            or not self.settings.ai_response_decisions_enabled
            or self.ai_lifecycle.state is not AIConnectionState.READY
        ):
            return
        batch = tuple(
            self.response_decision_queue.popleft()
            for _ in range(min(8, len(self.response_decision_queue)))
        )
        worker = ResponseDecisionWorker(
            batch,
            tuple(self.recent_ai_chat),
            self.ai_lifecycle.endpoint,
            self.settings.local_ai_endpoint,
            self.settings.local_ai_model,
            self.settings.ai_personality,
            self.settings.ai_allow_mild_profanity,
            self.settings.ai_allow_strong_profanity,
            self.ai_lifecycle.generation,
        )
        worker.signals.completed.connect(self._apply_response_batch)
        worker.signals.failed.connect(self._response_batch_failed)
        self.response_decision_in_flight = True
        self.reply_decision_status_label.setText(
            f"Sally is evaluating {len(batch)} live message(s)…"
        )
        self.response_decision_thread_pool.start(worker)

    @Slot(object)
    def _apply_response_batch(self, result: ResponseBatchResult) -> None:
        self.response_decision_in_flight = False
        if (
            result.generation != self.ai_lifecycle.generation
            or self.ai_lifecycle.state is not AIConnectionState.READY
        ):
            return
        reply_count = 0
        sent_count = 0
        for decision in result.decisions:
            if decision.decision == "reply":
                reply_count += 1
            sent = self._maybe_auto_send_reply(decision)
            self._update_conversation_state(decision)
            self._capture_training_decision(decision)
            sent_count += int(sent)
            if sent:
                self._drop_duplicate_queued_invocations(decision)
            self._add_reply_decision(decision, sent=sent)
        self.reply_decision_status_label.setText(
            f"Evaluated {len(result.decisions)} message(s): "
            f"{reply_count} reply draft(s), {sent_count} auto-sent."
        )
        self._start_next_response_batch()

    def _capture_training_decision(self, decision: ResponseDecision) -> None:
        if not (
            self.ai_lifecycle.state is AIConnectionState.READY
            and self.settings.ai_training_capture_enabled
            and decision.user_id in self.training_opted_in_users
        ):
            return
        try:
            self.training_store.capture(decision.user_id, decision)
        except OSError as error:
            Logger.warning(
                f"Could not save a local training example: {error}",
                source="AI",
            )
            return
        self._refresh_training_examples()

    def _update_conversation_state(self, decision: ResponseDecision) -> None:
        if not decision.user_id:
            return
        if decision.conversation_state == "end":
            self.closed_ai_conversations[decision.user_id] = datetime.now(
                timezone.utc
            )
        elif decision.conversation_state in {"start", "continue"}:
            self.closed_ai_conversations.pop(decision.user_id, None)

    def _drop_duplicate_queued_invocations(
        self, decision: ResponseDecision
    ) -> None:
        if not (
            ResponsePolicy.requires_reply(decision.source_text)
            or decision.solicited
        ):
            return
        normalized = " ".join(decision.source_text.casefold().split())
        self.response_decision_queue = deque(
            (
                message
                for message in self.response_decision_queue
                if not (
                    message.user_id == decision.user_id
                    and " ".join(message.text.casefold().split()) == normalized
                )
            ),
            maxlen=100,
        )

    @Slot(object, object)
    def _response_batch_failed(
        self,
        messages: object,
        error: object,
    ) -> None:
        generation = -1
        if isinstance(messages, tuple) and len(messages) == 2:
            messages, generation = messages
        self.response_decision_in_flight = False
        if (
            generation != self.ai_lifecycle.generation
            or self.ai_lifecycle.state is not AIConnectionState.READY
        ):
            return
        if (
            isinstance(error, BaseException)
            and self.ai_lifecycle.transport_failed(error)
        ):
            return
        self.reply_decision_status_label.setText(
            "Streamhouse AI reply evaluation failed; continuing with newer chat."
        )
        Logger.warning(
            f"Streamhouse AI reply decision failed ({type(error).__name__}).",
            source="AI",
        )
        self._start_next_response_batch()

    def _decision_age_seconds(self, decision: ResponseDecision) -> float:
        try:
            received = datetime.fromisoformat(
                decision.received_at.replace("Z", "+00:00")
            )
        except ValueError:
            return float("inf")
        return max(
            (datetime.now(timezone.utc) - received).total_seconds(),
            0.0,
        )

    def _maybe_auto_send_reply(self, decision: ResponseDecision) -> bool:
        required = (
            ResponsePolicy.requires_reply(decision.source_text)
            or decision.response_expected
            or decision.solicited
        )
        interjection = not required
        maximum_age = (
            max(self.settings.ai_response_max_age_seconds, 120)
            if required
            else self.settings.ai_response_max_age_seconds
        )
        minimum_gap = (
            0 if required else self.settings.ai_response_min_interval_seconds
        )
        reason = ""
        if decision.decision != "reply" or not decision.reply:
            reason = "model_ignored"
        elif not required and decision.confidence < 0.65:
            reason = "low_confidence"
        elif interjection and not self.settings.ai_interjections_enabled:
            reason = "interjections_disabled"
        elif interjection and decision.confidence < 0.88:
            reason = "interjection_low_confidence"
        elif (
            interjection
            and self.viewer_messages_since_ai_reply
            < self.settings.ai_interjection_min_messages
        ):
            reason = "interjection_message_threshold"
        elif (
            interjection
            and (
                monotonic() - self.last_interjection_at
                < self.settings.ai_interjection_min_interval_seconds
                or monotonic() - self.last_auto_reply_at
                < self.settings.ai_interjection_min_interval_seconds
            )
        ):
            reason = "interjection_cooldown"
        elif self._decision_age_seconds(decision) > maximum_age:
            reason = "stale"
        elif monotonic() - self.last_auto_reply_at < minimum_gap:
            reason = "reply_cooldown"
        elif self.twitch_service.state is not TwitchConnectionState.CONNECTED:
            reason = "twitch_disconnected"
        if reason:
            self.auto_send_diagnostic_reasons[decision.request_id] = reason
            return False
        if not self.twitch_service.send_message(decision.reply):
            self.auto_send_diagnostic_reasons[decision.request_id] = (
                "twitch_send_failed"
            )
            return False
        self.auto_send_diagnostic_reasons[decision.request_id] = "sent"
        self.last_auto_reply_at = monotonic()
        if interjection:
            self.last_interjection_at = self.last_auto_reply_at
        self._remember_ai_reply(
            decision.reply,
            user_id=decision.user_id,
            user_name=decision.user_name,
        )
        return True

    def _remember_ai_reply(
        self,
        reply: str,
        *,
        user_id: str = "",
        user_name: str = "",
    ) -> None:
        clean = " ".join(reply.strip().split())[:500]
        if not clean:
            return
        self.viewer_messages_since_ai_reply = 0
        bot_name = (
            self.twitch_bot_auth.token.login
            if self.twitch_bot_auth.token is not None
            else "Sally"
        )
        self.recent_ai_chat.append(
            {
                "speaker": "sally",
                "viewer": bot_name or "Sally",
                "message": clean,
                "user_id": user_id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )
        if (
            self.settings.ai_viewer_memory_enabled
            and user_id
            and self.chatter_history.has_memory_consent(user_id)
        ):
            self.chatter_history.record_daily_memory(
                user_id,
                speaker="sally",
                viewer=bot_name or "Sally",
                message=clean,
                stream_id=self.current_memory_stream_id,
            )

    def _add_reply_decision(
        self,
        decision: ResponseDecision,
        *,
        sent: bool = False,
    ) -> None:
        table = self.reply_review_table
        table.insertRow(0)
        age = self._decision_age_seconds(decision)
        stale = age > self.settings.ai_response_max_age_seconds
        decision_text = (
            "SENT"
            if sent
            else "STALE"
            if stale and decision.decision == "reply"
            else f"{decision.decision.upper()} {decision.confidence:.0%}"
        )
        values = (
            f"{int(age)}s" if age != float("inf") else "--",
            decision.user_name,
            decision.source_text,
            decision_text,
            decision.reply,
            decision.reason,
        )
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            if column == 0:
                item.setData(Qt.ItemDataRole.UserRole, decision)
            table.setItem(0, column, item)
        if table.rowCount() > 100:
            table.removeRow(table.rowCount() - 1)
        if decision.decision == "reply" and not sent:
            table.selectRow(0)
        self._record_ai_test_result(decision, sent=sent, latency_seconds=age)

    def _record_ai_test_result(
        self,
        decision: ResponseDecision,
        *,
        sent: bool,
        latency_seconds: float,
    ) -> None:
        if self.ai_lifecycle.state is not AIConnectionState.READY:
            self.auto_send_diagnostic_reasons.pop(decision.request_id, None)
            return
        response_expected = bool(
            ResponsePolicy.requires_reply(decision.source_text)
            or decision.response_expected
            or decision.solicited
        )
        delivery_reason = self.auto_send_diagnostic_reasons.pop(
            decision.request_id, ""
        )
        if sent:
            outcome = "sent"
            reason = delivery_reason or "sent"
        elif decision.decision == "ignore":
            reason = self._normalize_ai_decision_reason(decision.reason)
            outcome = (
                "failed"
                if reason == "local_ai_unavailable"
                else "missed"
                if response_expected
                else "ignored"
            )
        elif delivery_reason == "twitch_send_failed":
            outcome = "failed"
            reason = delivery_reason
        else:
            outcome = "blocked"
            reason = delivery_reason or "draft_not_sent"
        latency_ms = (
            0
            if latency_seconds == float("inf")
            else round(max(latency_seconds, 0.0) * 1000)
        )
        try:
            self.test_report_store.record(
                outcome=outcome,
                reason=reason,
                latency_ms=latency_ms,
                response_expected=response_expected,
                confidence=decision.confidence,
                save=False,
            )
        except OSError as error:
            Logger.warning(
                f"Could not save anonymous AI test diagnostics: {error}",
                source="AI",
            )
            return
        self.ai_test_report_flush_timer.start()

    def _flush_ai_test_report(self) -> None:
        if self.ai_lifecycle.state is not AIConnectionState.READY:
            return
        try:
            self.test_report_store.save()
        except OSError as error:
            Logger.warning(
                f"Could not save anonymous AI test diagnostics: {error}",
                source="AI",
            )
            return
        self._refresh_ai_test_report()

    @staticmethod
    def _normalize_ai_decision_reason(reason: str) -> str:
        normalized = reason.casefold()
        categories = (
            ("queue", "queue_full"),
            ("omitted", "model_omitted_message"),
            ("duplicate", "duplicate_reply"),
            ("unavailable", "local_ai_unavailable"),
            ("required", "model_ignored_required_message"),
            ("address", "not_addressed_to_sally"),
            ("conversation", "conversation_state"),
        )
        for keyword, category in categories:
            if keyword in normalized:
                return category
        return "model_decision"

    def _selected_reply_decision(self) -> ResponseDecision | None:
        row = self.reply_review_table.currentRow()
        item = self.reply_review_table.item(row, 0) if row >= 0 else None
        decision = (
            item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        )
        return decision if isinstance(decision, ResponseDecision) else None

    @Slot()
    def _send_selected_reply_draft(self) -> None:
        decision = self._selected_reply_decision()
        if decision is None or not decision.reply:
            return
        if self.twitch_service.send_message(decision.reply):
            self._remember_ai_reply(
                decision.reply,
                user_id=decision.user_id,
                user_name=decision.user_name,
            )
            row = self.reply_review_table.currentRow()
            self.reply_review_table.item(row, 3).setText("SENT")
            self.reply_decision_status_label.setText(
                f"Sent Sally's reply to {decision.user_name}."
            )

    @Slot()
    def _edit_and_send_reply_draft(self) -> None:
        decision = self._selected_reply_decision()
        if decision is None or not decision.reply:
            return
        reply, accepted = QInputDialog.getMultiLineText(
            self,
            f"Reply to {decision.user_name}",
            "Twitch message:",
            decision.reply,
        )
        clean = " ".join(reply.strip().split())[:400]
        if accepted and clean and self.twitch_service.send_message(clean):
            self._remember_ai_reply(clean)
            row = self.reply_review_table.currentRow()
            self.reply_review_table.item(row, 3).setText("SENT (EDITED)")
            self.reply_review_table.item(row, 4).setText(clean)

    @Slot()
    def _dismiss_reply_decision(self) -> None:
        row = self.reply_review_table.currentRow()
        if row >= 0:
            self.reply_review_table.removeRow(row)

    def _refresh_training_examples(self) -> None:
        table = self.training_table
        table.setRowCount(0)
        for example in reversed(self.training_store.examples):
            row = table.rowCount()
            table.insertRow(row)
            values = (
                str(example.get("message", "")),
                str(example.get("model_label", "")),
                str(example.get("decision", "")),
                str(example.get("conversation_state", "")),
                str(example.get("label", "")) or "Pending",
                "Yes" if bool(example.get("reviewed")) else "No",
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setData(
                        Qt.ItemDataRole.UserRole,
                        str(example.get("id", "")),
                    )
                table.setItem(row, column, item)
        reviewed = sum(
            bool(example.get("reviewed"))
            for example in self.training_store.examples
        )
        self.training_status_label.setText(
            f"{len(self.training_store.examples)} local sample(s); "
            f"{reviewed} reviewed. Pending samples expire after 30 days."
        )

    def _selected_training_example_id(self) -> str:
        row = self.training_table.currentRow()
        item = self.training_table.item(row, 0) if row >= 0 else None
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else ""

    @Slot(int, int, int, int)
    def _select_training_example(
        self,
        current_row: int,
        _current_column: int,
        _previous_row: int,
        _previous_column: int,
    ) -> None:
        item = self.training_table.item(current_row, 0)
        example_id = (
            str(item.data(Qt.ItemDataRole.UserRole)) if item is not None else ""
        )
        example = next(
            (
                value
                for value in self.training_store.examples
                if value.get("id") == example_id
            ),
            None,
        )
        if example is None:
            return
        label = str(example.get("label") or example.get("model_label") or "")
        if label in TrainingStore.LABELS:
            self.training_label_combo.setCurrentText(label)

    @Slot()
    def _save_training_label(self) -> None:
        example_id = self._selected_training_example_id()
        if not example_id:
            return
        try:
            updated = self.training_store.label(
                example_id, self.training_label_combo.currentText()
            )
        except (OSError, ValueError) as error:
            self.training_status_label.setText(
                f"Could not save training label: {error}"
            )
            return
        if updated:
            self._refresh_training_examples()

    @Slot()
    def _delete_training_example(self) -> None:
        example_id = self._selected_training_example_id()
        if not example_id:
            return
        try:
            self.training_store.delete(example_id)
        except OSError as error:
            self.training_status_label.setText(
                f"Could not delete training sample: {error}"
            )
            return
        self._refresh_training_examples()

    @Slot()
    def _clear_training_examples(self) -> None:
        if not self.training_store.examples:
            return
        if QMessageBox.question(
            self,
            "Delete Training Samples",
            "Permanently delete every local Sally training sample?",
        ) is not QMessageBox.StandardButton.Yes:
            return
        try:
            self.training_store.clear()
        except OSError as error:
            self.training_status_label.setText(
                f"Could not delete training samples: {error}"
            )
            return
        self._refresh_training_examples()

    @staticmethod
    def _linkify(text: str) -> str:
        escaped = escape(text).replace("\n", "<br>")
        return re.sub(
            r"(https?://[^\s<]+)",
            r"<a href='\1'>\1</a>",
            escaped,
        )

    @Slot(object)
    def handle_twitch_notice(self, notice: TwitchChatNotice) -> None:
        if notice.kind == "clear":
            self.clear_twitch_chat()
            return
        removed_count = 0
        if notice.kind == "clear_user" and notice.target_user_id:
            removed_count = self.ui.twitchChatOutput.remove_user_messages(
                notice.target_user_id
            )
        elif notice.kind == "delete" and notice.target_message_id:
            removed_count = int(
                self.ui.twitchChatOutput.remove_message(notice.target_message_id)
            )
        if removed_count:
            self.twitch_message_count = max(
                0,
                self.twitch_message_count - removed_count,
            )
            self._update_twitch_chat_count()
        if not self.twitch_chat_has_content:
            self.ui.twitchChatOutput.clear()
        self.ui.twitchChatOutput.append_notice(notice)
        self.twitch_chat_has_content = True

    @Slot(object)
    def handle_twitch_activity(self, twitch_event: TwitchEvent) -> None:
        if self._shutting_down:
            return
        self.engagement_page.observe_event(twitch_event)
        broadcaster_id = self.ads_service.state.broadcaster_id
        current_ads_broadcaster = not broadcaster_id or (
            twitch_event.broadcaster_user_id == broadcaster_id
            and getattr(self.twitch_auth.token, "user_id", None) == broadcaster_id
        )
        if twitch_event.subscription_type == "channel.ad_break.begin":
            event_payload = twitch_event.payload.get("event", {})
            if isinstance(event_payload, dict) and current_ads_broadcaster:
                self._publish_ads_event(
                    self.ads_service.observe_ad_break(
                        event_payload,
                        received_at=twitch_event.received_at,
                    )
                )
        self.twitch_module.observe_activity(twitch_event)
        if current_ads_broadcaster and twitch_event.subscription_type in {
            "stream.online",
            "stream.offline",
        }:
            # EventSub knows the transition now. Do not leave operational
            # controls offline while a channel/community refresh is pending.
            # Results requested before this event must not undo it.
            self.channel_snapshot_request_id += 1
            self.channel_snapshot_in_flight = False
            live_event = twitch_event.payload.get("event", {})
            is_live = twitch_event.subscription_type == "stream.online"
            self._apply_stream_live_state(
                live_event if is_live and isinstance(live_event, dict) else None
            )
            self._apply_ad_schedule(None)
            self._update_stream_overview_clock()
            if self.session_tracker.observe_event(
                twitch_event.subscription_type
            ):
                self._refresh_session_history()
            event = twitch_event.payload.get("event", {})
            if (
                twitch_event.subscription_type == "stream.online"
                and isinstance(event, dict)
            ):
                next_stream_id = str(
                    event.get("id") or event.get("started_at") or ""
                )
                if next_stream_id != self.current_memory_stream_id:
                    self.current_memory_stream_id = next_stream_id
                    self.memory_promo_message_count = 0
                    self.last_memory_promo_at = 0.0
                    self.training_notice_attempt_context = ""
                self._maybe_announce_training_capture()
            else:
                self.current_memory_stream_id = ""
                self.training_notice_attempt_context = ""
            self.counter_refresh_requested.emit()
            self.refresh_channel_snapshot()
            return
        entry = self.twitch_module.format_activity(twitch_event)
        if entry is None:
            return
        if self.session_tracker.observe_event(
            twitch_event.subscription_type
        ):
            self._refresh_session_history()
        if twitch_event.subscription_type == "channel.follow":
            event = twitch_event.payload.get("event", {})
            if isinstance(event, dict):
                self.chatter_history.record_follow(
                    str(event.get("user_id", "")),
                    str(event.get("user_name", "")),
                    str(event.get("followed_at", "")),
                )
                self._refresh_memory_viewer_list()
        event_payload = twitch_event.payload.get("event", {})
        if isinstance(event_payload, dict):
            viewer_id = str(
                event_payload.get("user_id")
                or event_payload.get("from_broadcaster_user_id")
                or ""
            )
            viewer_name = str(
                event_payload.get("user_name")
                or event_payload.get("from_broadcaster_user_name")
                or ""
            )
            if viewer_id:
                self.chatter_history.record_event(
                    viewer_id,
                    viewer_name,
                    twitch_event.subscription_type,
                    entry.text,
                    twitch_event.received_at,
                    (
                        self.session_store.current.started_at
                        if self.session_store.current is not None
                        else ""
                    ),
                )
        persisted = PersistedActivity(
            category=entry.category,
            text=entry.text,
            color=entry.color,
            occurred_at=twitch_event.received_at.isoformat(),
            user_id=viewer_id if isinstance(event_payload, dict) else "",
        )
        try:
            self.activity_history.add(persisted)
        except OSError as error:
            Logger.warning(
                f"Could not save Twitch activity history: {error}",
                source="TWITCH",
            )
        self._sync_activity_feed()

    @Slot()
    def _sync_activity_feed(self, _filter_text: str | None = None) -> None:
        """Synchronize cards after a structural Activity-model change."""
        if self._shutting_down:
            return
        selected = self.activity_filter_combo.currentText()
        desired_entries = [
            entry
            for entry in self.activity_entries
            if selected == "All activity" or selected == entry.category
        ]
        desired_keys = {id(entry) for entry in desired_entries}

        for key in tuple(self._activity_rows):
            if key not in desired_keys:
                self._remove_activity_row(key)

        now = datetime.now(timezone.utc)
        for target_row, entry in enumerate(desired_entries):
            key = id(entry)
            existing = self._activity_rows.get(key)
            if existing is not None:
                _stored_entry, item, card = existing
                if self.activity_feed_list.row(item) == target_row:
                    card.update_age(now)
                    item.setText(entry.display_text(now))
                    continue
                self._remove_activity_row(key)

            item = QListWidgetItem(entry.display_text(now))
            self.activity_feed_list.insertItem(target_row, item)
            card = ActivityFeedCard(entry)
            card.update_age(now)
            item.setSizeHint(card.sizeHint())
            self.activity_feed_list.setItemWidget(item, card)
            self._activity_rows[key] = (entry, item, card)
        self._schedule_activity_age_refresh()

    def _remove_activity_row(self, key: int) -> None:
        """Remove one custom list row without retaining a stale Qt wrapper."""
        existing = self._activity_rows.pop(key, None)
        if existing is None:
            return
        _entry, item, card = existing
        row = self.activity_feed_list.row(item)
        if row >= 0:
            self.activity_feed_list.removeItemWidget(item)
            removed_item = self.activity_feed_list.takeItem(row)
            del removed_item
        card.deleteLater()

    @Slot()
    def _refresh_activity_ages(self, now: datetime | None = None) -> None:
        """Update age labels in place without destroying Activity cards."""
        if self._shutting_down:
            return
        current = now or datetime.now(timezone.utc)
        for entry, item, card in tuple(self._activity_rows.values()):
            card.update_age(current)
            item.setText(entry.display_text(current))
        self._schedule_activity_age_refresh()

    def _handle_twitch_automation_event(self, twitch_event: TwitchEvent) -> None:
        self.twitch_module.observe_activity(twitch_event)

    @Slot(object)
    def _handle_outgoing_raid_started(self, event: object) -> None:
        self.twitch_module.publish_outgoing_raid_started(event)

    @Slot()
    def _flush_twitch_subscription_automation(self) -> None:
        self.twitch_module.flush_subscription_events()

    def _publish_ads_event(self, event: AdsDomainEvent) -> None:
        self.twitch_module.publish_ads_event(event)
        if event.event_type == "ads.ended":
            QTimer.singleShot(1_000, self, self.refresh_channel_snapshot)

    def _schedule_activity_age_refresh(self) -> None:
        timer = getattr(self, "activity_age_timer", None)
        if timer is None:
            return
        interval = self.activity_history.refresh_interval_ms()
        if interval is None:
            timer.stop()
            return
        if timer.interval() != interval or not timer.isActive():
            timer.start(interval)

    @staticmethod
    def _twitch_username_color(username: str) -> str:
        colors = (
            "#bf94ff",
            "#ff75e6",
            "#00c7ac",
            "#ffb31a",
            "#5cafff",
            "#ff8280",
            "#7ee787",
        )
        color_index = sum(ord(character) for character in username) % len(
            colors
        )
        return colors[color_index]

    def _update_twitch_chat_count(self) -> None:
        self.ui.twitchChatCountLabel.setText("Chat")

    def _twitch_chat_empty_state_text(
        self,
        connection_state: TwitchConnectionState | None = None,
    ) -> str:
        auth_state = self._last_twitch_auth_state
        state = connection_state or self.twitch_service.state
        if auth_state is TwitchAuthState.ERROR:
            return (
                "Twitch authentication expired. Reconnect Twitch to use chat."
            )
        if auth_state is TwitchAuthState.UNAVAILABLE:
            return "Twitch sign-in is temporarily unavailable. Hub will retry automatically."
        if state is TwitchConnectionState.CONNECTED:
            return "Welcome to your channel's chat."
        if auth_state is TwitchAuthState.WAITING:
            return "Finish signing in to Twitch to use chat."
        if auth_state is not TwitchAuthState.SIGNED_IN:
            return "Twitch isn't connected. Sign in to use chat."
        if state is TwitchConnectionState.CONNECTING:
            return "Connecting to your channel's chat…"
        if state is TwitchConnectionState.RECONNECTING:
            return "Reconnecting to your channel's chat…"
        if state is TwitchConnectionState.ERROR:
            return "Chat is temporarily unavailable. Check your Twitch connection."
        return "Chat connection lost — reconnecting…"

    def _refresh_twitch_chat_empty_state(
        self,
        *,
        connection_state: TwitchConnectionState | None = None,
    ) -> None:
        if self.twitch_chat_has_content:
            return
        message = self._twitch_chat_empty_state_text(connection_state)
        self.ui.twitchChatOutput.setHtml(
            "<div style='color: #7f7f8b; margin: 8px;'>"
            f"{escape(message)}"
            "</div>"
        )

    def _show_empty_twitch_chat(self) -> None:
        self.twitch_chat_has_content = False
        self._refresh_twitch_chat_empty_state()

    @Slot()
    def clear_twitch_chat(self) -> None:
        self.twitch_message_count = 0
        self._update_twitch_chat_count()
        self._show_empty_twitch_chat()

    @Slot(object)
    def handle_twitch_diagnostic(
        self,
        diagnostic: TwitchEventDiagnostic,
    ) -> None:
        self.twitch_event_diagnostics.append(diagnostic)
        if len(self.twitch_event_diagnostics) > 1000:
            del self.twitch_event_diagnostics[:-1000]
        self._rebuild_twitch_event_table()

    @Slot()
    def _rebuild_twitch_event_table(self) -> None:
        table = self.ui.twitchEventTable
        selected_row = table.currentRow()
        selected_item = table.item(selected_row, 0) if selected_row >= 0 else None
        selected_diagnostic = (
            selected_item.data(Qt.ItemDataRole.UserRole)
            if selected_item is not None
            else None
        )
        result_filter = self.ui.twitchEventResultCombo.currentText()
        search_text = self.ui.twitchEventSearchEdit.text().strip().lower()
        matching_events = []

        for diagnostic in self.twitch_event_diagnostics:
            if (
                result_filter != "All results"
                and diagnostic.result != result_filter
            ):
                continue

            searchable_text = " ".join(
                (
                    diagnostic.message_type,
                    diagnostic.subscription_type,
                    diagnostic.summary,
                    diagnostic.result,
                    diagnostic.message_id,
                )
            ).lower()
            if search_text and search_text not in searchable_text:
                continue
            matching_events.append(diagnostic)

        table.setRowCount(0)
        preserved_row = -1
        for diagnostic in matching_events:
            row = table.rowCount()
            table.insertRow(row)
            time_item = QTableWidgetItem(
                diagnostic.received_at.astimezone().strftime("%H:%M:%S")
            )
            time_item.setData(Qt.ItemDataRole.UserRole, diagnostic)
            table.setItem(row, 0, time_item)
            table.setItem(
                row,
                1,
                QTableWidgetItem(
                    diagnostic.subscription_type
                    if diagnostic.subscription_type != "unknown"
                    else diagnostic.message_type
                ),
            )
            table.setItem(row, 2, QTableWidgetItem(diagnostic.summary))
            table.setItem(row, 3, QTableWidgetItem(diagnostic.result))
            if diagnostic is selected_diagnostic:
                preserved_row = row

        if self.ui.pauseTwitchEventsCheck.isChecked() and preserved_row >= 0:
            table.selectRow(preserved_row)
        elif table.rowCount() and not self.ui.pauseTwitchEventsCheck.isChecked():
            table.selectRow(table.rowCount() - 1)
            table.scrollToBottom()

    @Slot()
    def show_selected_twitch_event(self) -> None:
        row = self.ui.twitchEventTable.currentRow()
        item = self.ui.twitchEventTable.item(row, 0) if row >= 0 else None
        diagnostic = (
            item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        )
        if not isinstance(diagnostic, TwitchEventDiagnostic):
            self.ui.twitchEventDetails.clear()
            self.ui.copyTwitchEventButton.setEnabled(False)
            return

        details = {
            "received_at": diagnostic.received_at.isoformat(),
            "message_id": diagnostic.message_id,
            "message_type": diagnostic.message_type,
            "subscription_type": diagnostic.subscription_type,
            "result": diagnostic.result,
            "summary": diagnostic.summary,
            "status_code": diagnostic.status_code,
            "headers": diagnostic.headers,
            "payload": diagnostic.payload,
        }
        self.ui.twitchEventDetails.setPlainText(
            json.dumps(details, indent=2, ensure_ascii=False)
        )
        self.ui.copyTwitchEventButton.setEnabled(True)

    @Slot()
    def clear_twitch_events(self) -> None:
        self.twitch_event_diagnostics.clear()
        self.ui.twitchEventTable.setRowCount(0)
        self.ui.twitchEventDetails.clear()
        self.ui.copyTwitchEventButton.setEnabled(False)

    @Slot()
    def copy_twitch_event_details(self) -> None:
        details = self.ui.twitchEventDetails.toPlainText()
        if details:
            QApplication.clipboard().setText(details)

    @Slot(str)
    def handle_twitch_error(self, message: str) -> None:
        self.ui.twitchErrorLabel.setText(message)

    def _load_settings(self) -> AppSettings:
        return self.settings_store.load_for_startup()

    def _populate_settings_controls(self) -> None:
        self.ui.startupPageCombo.addItems(AppSettings.STARTUP_PAGES)
        self.ui.logLevelCombo.addItems(AppSettings.LOG_LEVELS)
        self._settings_to_controls(self.settings)

    def _build_ai_settings(self) -> None:
        group = QGroupBox("Streamhouse AI", self.ui.settingsPage)
        self.local_ai_settings_group = group
        group.hide()
        layout = QFormLayout(group)
        self.local_ai_enabled_check = QCheckBox(
            "Use Streamhouse AI when available"
        )
        self.streamhouse_ai_endpoint_edit = QLineEdit()
        self.local_ai_endpoint_edit = QLineEdit()
        self.local_ai_model_edit = QLineEdit()
        self.local_ai_test_button = QPushButton("Test Streamhouse AI")
        self.local_ai_status_label = QLabel("Not tested")
        self.ai_viewer_memory_check = QCheckBox(
            "Enable opt-in viewer memories"
        )
        self.ai_viewer_memory_check.setToolTip(
            "Master switch for memory invitations, collection, restoration, "
            "reasoning, and viewer memory context."
        )
        self.ai_memory_reasoning_check = QCheckBox(
            "Propose viewer memories from live chat"
        )
        self.ai_memory_threshold_spin = QSpinBox()
        self.ai_memory_threshold_spin.setRange(5, 50)
        self.ai_memory_threshold_spin.setSuffix(" messages")
        self.ai_memory_reset_time_edit = QTimeEdit()
        self.ai_memory_reset_time_edit.setDisplayFormat("HH:mm")
        self.ai_memory_promo_check = QCheckBox(
            "Occasionally mention !sallymemory in chat"
        )
        self.ai_memory_promo_interval_spin = QSpinBox()
        self.ai_memory_promo_interval_spin.setRange(25, 1000)
        self.ai_memory_promo_interval_spin.setSuffix(" messages")
        self.ai_response_decisions_check = QCheckBox(
            "Evaluate eligible live chat messages"
        )
        self.ai_response_max_age_spin = QSpinBox()
        self.ai_response_max_age_spin.setRange(5, 60)
        self.ai_response_max_age_spin.setSuffix(" seconds")
        self.ai_response_interval_spin = QSpinBox()
        self.ai_response_interval_spin.setRange(3, 60)
        self.ai_response_interval_spin.setSuffix(" seconds")
        self.ai_conversation_followup_spin = QSpinBox()
        self.ai_conversation_followup_spin.setRange(30, 600)
        self.ai_conversation_followup_spin.setSuffix(" seconds")
        self.ai_conversation_followup_spin.setToolTip(
            "How long a viewer can continue talking with Sally without "
            "repeating 'hey Sally'."
        )
        self.ai_interjections_check = QCheckBox(
            "Let Sally occasionally join relevant chat"
        )
        self.ai_interjections_check.setToolTip(
            "Sally may act as a restrained co-host when she has something "
            "specific and worthwhile to add."
        )
        self.ai_interjection_interval_spin = QSpinBox()
        self.ai_interjection_interval_spin.setRange(60, 1800)
        self.ai_interjection_interval_spin.setSuffix(" seconds")
        self.ai_interjection_min_messages_spin = QSpinBox()
        self.ai_interjection_min_messages_spin.setRange(2, 50)
        self.ai_interjection_min_messages_spin.setSuffix(" messages")
        self.ai_training_capture_check = QCheckBox(
            "Allow opt-in classifier training capture"
        )
        self.ai_training_capture_check.setToolTip(
            "Viewers must separately type !sallytrain on each session. "
            "Captured samples stay local and are pseudonymous."
        )
        self.ai_training_notice_check = QCheckBox(
            "Post and pin once when the stream goes live"
        )
        self.ai_training_notice_check.setToolTip(
            "Sally posts one opt-in disclosure per Twitch stream and the "
            "broadcaster account pins it until the stream ends."
        )
        self.ai_training_notice_edit = QLineEdit()
        self.ai_training_notice_edit.setMaxLength(500)
        layout.addRow("Enabled", self.local_ai_enabled_check)
        layout.addRow("Streamhouse AI", self.streamhouse_ai_endpoint_edit)
        layout.addRow("Ollama", self.local_ai_endpoint_edit)
        layout.addRow("Model", self.local_ai_model_edit)
        layout.addRow("Viewer memory system", self.ai_viewer_memory_check)
        layout.addRow("Memory reasoning", self.ai_memory_reasoning_check)
        layout.addRow("Analyze after", self.ai_memory_threshold_spin)
        layout.addRow("Daily reset", self.ai_memory_reset_time_edit)
        layout.addRow("Memory invitation", self.ai_memory_promo_check)
        layout.addRow("Invitation interval", self.ai_memory_promo_interval_spin)
        layout.addRow("Reply decisions", self.ai_response_decisions_check)
        layout.addRow("Reply freshness", self.ai_response_max_age_spin)
        layout.addRow("Minimum reply gap", self.ai_response_interval_spin)
        layout.addRow("Conversation window", self.ai_conversation_followup_spin)
        layout.addRow("Co-host interjections", self.ai_interjections_check)
        layout.addRow("Interjection cooldown", self.ai_interjection_interval_spin)
        layout.addRow(
            "Chat before interjection", self.ai_interjection_min_messages_spin
        )
        layout.addRow("Training capture", self.ai_training_capture_check)
        layout.addRow("Pinned training notice", self.ai_training_notice_check)
        layout.addRow("Training notice text", self.ai_training_notice_edit)
        layout.addRow("", self.local_ai_test_button)
        layout.addRow("Status", self.local_ai_status_label)
        self.ui.settingsLayout.insertWidget(3, group)
        self.local_ai_test_button.clicked.connect(self._test_local_ai)
        self.ai_viewer_memory_check.toggled.connect(
            self._update_memory_setting_controls
        )
        self.ai_training_capture_check.toggled.connect(
            self._update_training_setting_controls
        )
        self.ai_training_notice_check.toggled.connect(
            self._update_training_setting_controls
        )

    @Slot(bool)
    def _update_memory_setting_controls(self, enabled: bool) -> None:
        for control in (
            self.ai_memory_reasoning_check,
            self.ai_memory_threshold_spin,
            self.ai_memory_reset_time_edit,
            self.ai_memory_promo_check,
            self.ai_memory_promo_interval_spin,
        ):
            control.setEnabled(enabled)

    def _update_training_setting_controls(self, _enabled: bool = False) -> None:
        capture_enabled = self.ai_training_capture_check.isChecked()
        self.ai_training_notice_check.setEnabled(capture_enabled)
        self.ai_training_notice_edit.setEnabled(
            capture_enabled and self.ai_training_notice_check.isChecked()
        )

    @Slot()
    def _test_local_ai(self) -> None:
        if self.ai_lifecycle.state is not AIConnectionState.READY:
            self.local_ai_status_label.setText(
                "Waiting for Streamhouse AI to announce its presence."
            )
            return
        client = StreamhouseAIClient(
            self.ai_lifecycle.endpoint,
            timeout=7.0,
        )
        try:
            client.update_settings(
                {
                    "ollama_endpoint": self.local_ai_endpoint_edit.text().strip(),
                    "model": self.local_ai_model_edit.text().strip(),
                    "personality": self.ai_personality_edit.toPlainText(),
                    "allow_mild_profanity": (
                        self.ai_allow_mild_profanity_check.isChecked()
                    ),
                    "allow_strong_profanity": (
                        self.ai_allow_strong_profanity_check.isChecked()
                    ),
                }
            )
        except OSError as error:
            self.ai_lifecycle.transport_failed(error)
            self.local_ai_status_label.setText(
                f"Streamhouse AI unavailable: {error}"
            )
            return
        status = client.status(
            self.local_ai_endpoint_edit.text().strip(),
            self.local_ai_model_edit.text().strip(),
        )
        if not status.available:
            self.local_ai_status_label.setText(f"Unavailable: {status.error}")
            return
        model = self.local_ai_model_edit.text().strip()
        if model not in status.models:
            self.local_ai_status_label.setText(
                f"Streamhouse AI connected; model {model} is not installed"
            )
            return
        self.local_ai_status_label.setText(
            f"Streamhouse AI ready: {model} ({len(status.models)} local model(s))"
        )
        for remote_store in (self.training_store, self.test_report_store):
            configure = getattr(remote_store, "configure", None)
            connect = getattr(remote_store, "connect", None)
            try:
                if callable(configure):
                    configure(self.streamhouse_ai_endpoint_edit.text().strip())
                if callable(connect):
                    connect()
            except OSError as error:
                Logger.warning(
                    f"Could not refresh Streamhouse AI data: {error}", source="AI"
                )
        self._refresh_training_examples()
        self._refresh_ai_test_report()

    def _settings_to_controls(self, settings: AppSettings) -> None:
        self.ui.startupPageCombo.setCurrentText(settings.startup_page)
        self.ui.logLevelCombo.setCurrentText(settings.log_level)
        self.ui.uiLogLimitSpin.setValue(settings.ui_log_limit)
        self.ui.showDeveloperToolsCheck.setChecked(
            settings.show_developer_tools
        )
        self.ui.twitchChatTimestampCheck.setChecked(
            settings.twitch_chat_show_timestamps
        )
        self.highlight_broadcaster_mentions_check.setChecked(
            settings.twitch_chat_highlight_broadcaster_mentions
        )
        self.ui.twitchChatFontCombo.setCurrentFont(
            QFont(settings.twitch_chat_font_family)
        )
        self.ui.twitchChatFontSizeSpin.setValue(
            settings.twitch_chat_font_size
        )
        self.automatic_backups_check.setChecked(
            settings.automatic_backups_enabled
        )
        self.local_ai_enabled_check.setChecked(settings.local_ai_enabled)
        self.streamhouse_ai_endpoint_edit.setText(settings.streamhouse_ai_endpoint)
        self.local_ai_endpoint_edit.setText(settings.local_ai_endpoint)
        self.local_ai_model_edit.setText(settings.local_ai_model)
        self.ai_viewer_memory_check.setChecked(settings.ai_viewer_memory_enabled)
        self._update_memory_setting_controls(settings.ai_viewer_memory_enabled)
        self.ai_memory_reasoning_check.setChecked(
            settings.ai_memory_reasoning_enabled
        )
        self.ai_memory_threshold_spin.setValue(
            settings.ai_memory_message_threshold
        )
        self.ai_memory_reset_time_edit.setTime(
            QTime(settings.ai_memory_reset_hour, settings.ai_memory_reset_minute)
        )
        self.ai_memory_promo_check.setChecked(settings.ai_memory_promo_enabled)
        self.ai_memory_promo_interval_spin.setValue(
            settings.ai_memory_promo_interval_messages
        )
        self.ai_response_decisions_check.setChecked(
            settings.ai_response_decisions_enabled
        )
        self.ai_response_max_age_spin.setValue(
            settings.ai_response_max_age_seconds
        )
        self.ai_response_interval_spin.setValue(
            settings.ai_response_min_interval_seconds
        )
        self.ai_conversation_followup_spin.setValue(
            settings.ai_conversation_followup_seconds
        )
        self.ai_interjections_check.setChecked(settings.ai_interjections_enabled)
        self.ai_interjection_interval_spin.setValue(
            settings.ai_interjection_min_interval_seconds
        )
        self.ai_interjection_min_messages_spin.setValue(
            settings.ai_interjection_min_messages
        )
        self.ai_training_capture_check.setChecked(
            settings.ai_training_capture_enabled
        )
        self.ai_training_notice_check.setChecked(
            settings.ai_training_notice_enabled
        )
        self.ai_training_notice_edit.setText(
            settings.ai_training_notice_message
        )
        self._update_training_setting_controls()
        self.ai_personality_edit.setPlainText(settings.ai_personality)
        self.ai_allow_mild_profanity_check.setChecked(
            settings.ai_allow_mild_profanity
        )
        self.ai_allow_strong_profanity_check.setChecked(
            settings.ai_allow_strong_profanity
        )

    def _settings_from_controls(self) -> AppSettings:
        return AppSettings(
            startup_page=self.ui.startupPageCombo.currentText(),
            log_level=self.ui.logLevelCombo.currentText(),
            ui_log_limit=self.ui.uiLogLimitSpin.value(),
            show_developer_tools=(
                self.ui.showDeveloperToolsCheck.isChecked()
            ),
            twitch_chat_show_timestamps=(
                self.ui.twitchChatTimestampCheck.isChecked()
            ),
            twitch_chat_highlight_broadcaster_mentions=(
                self.highlight_broadcaster_mentions_check.isChecked()
            ),
            twitch_chat_font_family=(
                self.ui.twitchChatFontCombo.currentFont().family()
            ),
            twitch_chat_font_size=self.ui.twitchChatFontSizeSpin.value(),
            twitch_last_ad_duration=self.settings.twitch_last_ad_duration,
            automatic_backups_enabled=(
                self.automatic_backups_check.isChecked()
            ),
            local_ai_enabled=self.local_ai_enabled_check.isChecked(),
            streamhouse_ai_endpoint=self.streamhouse_ai_endpoint_edit.text(),
            local_ai_endpoint=self.local_ai_endpoint_edit.text(),
            local_ai_model=self.local_ai_model_edit.text(),
            ai_viewer_memory_enabled=self.ai_viewer_memory_check.isChecked(),
            ai_memory_reasoning_enabled=(
                self.ai_memory_reasoning_check.isChecked()
            ),
            ai_memory_message_threshold=(
                self.ai_memory_threshold_spin.value()
            ),
            ai_memory_reset_hour=self.ai_memory_reset_time_edit.time().hour(),
            ai_memory_reset_minute=self.ai_memory_reset_time_edit.time().minute(),
            ai_memory_promo_enabled=self.ai_memory_promo_check.isChecked(),
            ai_memory_promo_interval_messages=(
                self.ai_memory_promo_interval_spin.value()
            ),
            ai_response_decisions_enabled=(
                self.ai_response_decisions_check.isChecked()
            ),
            ai_response_max_age_seconds=(
                self.ai_response_max_age_spin.value()
            ),
            ai_response_min_interval_seconds=(
                self.ai_response_interval_spin.value()
            ),
            ai_conversation_followup_seconds=(
                self.ai_conversation_followup_spin.value()
            ),
            ai_interjections_enabled=self.ai_interjections_check.isChecked(),
            ai_interjection_min_interval_seconds=(
                self.ai_interjection_interval_spin.value()
            ),
            ai_interjection_min_messages=(
                self.ai_interjection_min_messages_spin.value()
            ),
            ai_training_capture_enabled=(
                self.ai_training_capture_check.isChecked()
            ),
            ai_training_notice_enabled=(
                self.ai_training_notice_check.isChecked()
            ),
            ai_training_notice_message=(
                self.ai_training_notice_edit.text()
            ),
            ai_training_notice_stream_id=(
                self.settings.ai_training_notice_stream_id
            ),
            ai_personality=self.ai_personality_edit.toPlainText(),
            ai_allow_mild_profanity=(
                self.ai_allow_mild_profanity_check.isChecked()
            ),
            ai_allow_strong_profanity=(
                self.ai_allow_strong_profanity_check.isChecked()
            ),
        )

    def _apply_settings(self, settings: AppSettings) -> None:
        Logger.set_level(getattr(logging, settings.log_level))
        self.ui.logOutput.setMaximumBlockCount(settings.ui_log_limit)
        ad_duration_index = self.ad_length_combo.findData(
            settings.twitch_last_ad_duration
        )
        if ad_duration_index >= 0:
            self.ad_length_combo.blockSignals(True)
            self.ad_length_combo.setCurrentIndex(ad_duration_index)
            self.ad_length_combo.blockSignals(False)
        self.ui.toggleDeveloperToolsButton.setEnabled(
            settings.show_developer_tools
        )
        if not settings.show_developer_tools:
            self.developer_dock.hide()
        chat_font = QFont(
            settings.twitch_chat_font_family,
            settings.twitch_chat_font_size,
        )
        self.ui.twitchChatOutput.setFont(chat_font)
        self.ui.twitchChatOutput.document().setDefaultFont(chat_font)
        if not (
            settings.local_ai_enabled
            and settings.ai_viewer_memory_enabled
            and settings.ai_memory_reasoning_enabled
        ):
            self.memory_message_buffers.clear()
            self.recent_ai_chat = deque(
                (
                    item for item in self.recent_ai_chat
                    if item.get("memory_source") != "daily"
                ),
                maxlen=100,
            )
            self.memory_reasoning_status_label.setText(
                "Viewer memory is disabled."
            )
        elif self.memory_reasoning_status_label.text().endswith("disabled."):
            self.memory_reasoning_status_label.setText(
                "Local memory reasoning is waiting for enough chat context."
            )
        if not (
            settings.local_ai_enabled
            and settings.ai_response_decisions_enabled
        ):
            self.response_decision_queue.clear()
            self.reply_decision_status_label.setText(
                "Streamhouse AI reply decisions are disabled."
            )
        if not settings.ai_training_capture_enabled:
            self.training_opted_in_users.clear()
        self._update_memory_action_states()

    def _show_startup_page(self) -> None:
        page_actions = {
            "Dashboard": self.show_dashboard,
            "Live": self.show_live,
            "Twitch": self.show_twitch,
            "Automation": self.show_automation,
            "Timers": self.show_timers,
            "Counters": self.show_counters,
            "Logs": self.show_logs,
            "Settings": self.show_settings,
        }
        page_actions.get(self.settings.startup_page, self.show_dashboard)()

    @Slot()
    def show_dashboard(self) -> None:
        self.ui.mainStack.setCurrentWidget(self.ui.dashboardPage)
        self.ui.dashboardButton.setChecked(True)

    @Slot()
    def show_live(self) -> None:
        self.quick_actions_panel.refresh()
        self.ui.mainStack.setCurrentWidget(self.live_workspace)
        self.live_button.setChecked(True)

    @Slot()
    def show_twitch(self) -> None:
        page = self.module_pages.get("twitch.workspace")
        button = self.module_navigation_buttons.get("twitch.workspace")
        if page is None or button is None:
            self.show_dashboard()
            self.statusBar().showMessage(
                "The Twitch module is disabled or unavailable.",
                5_000,
            )
            return
        self.ui.mainStack.setCurrentWidget(page)
        button.setChecked(True)
        self.twitch_account_page.set_active(
            self.channel_tabs.currentWidget() is self.twitch_account_page
        )

    @Slot()
    def show_automation(self) -> None:
        self.automation_page.refresh()
        self.ui.mainStack.setCurrentWidget(self.automation_page)
        self.automation_button.setChecked(True)

    @Slot()
    def show_timers(self) -> None:
        self.timers_page.refresh()
        self.ui.mainStack.setCurrentWidget(self.automation_page)
        self.automation_page.tabs.setCurrentWidget(self.timers_page)
        self.automation_button.setChecked(True)

    @Slot(str)
    def open_routine(self, routine_id: str) -> bool:
        """Open one exact Automation Routine by its stable identity."""
        if (
            not routine_id
            or self.automation_page.routine_store.get(routine_id) is None
        ):
            self.statusBar().showMessage(
                "That routine is no longer available.",
                5_000,
            )
            return False
        self.ui.mainStack.setCurrentWidget(self.automation_page)
        self.automation_button.setChecked(True)
        return self.automation_page.select_routine(routine_id, reveal=True)

    @Slot()
    def show_wiki(self) -> None:
        self.ui.mainStack.setCurrentWidget(self.wiki_page)
        self.wiki_button.setChecked(True)

    @Slot()
    def show_counters(self) -> None:
        self.counters_page.refresh()
        self.show_automation()
        self.automation_page.tabs.setCurrentWidget(self.counters_page)

    @Slot(str)
    def _refresh_memory_viewer_list(self, _text: str = "") -> None:
        if QThread.currentThread() != self.thread():
            self.memory_viewer_refresh_requested.emit(_text)
            return
        if (
            self._shutting_down
            or not hasattr(self, "memory_viewer_list")
            or not isValid(self._memory_viewer_refresh_timer)
        ):
            return
        viewer_list = self.memory_viewer_list
        if not isValid(viewer_list):
            return
        if self._memory_viewer_refreshing:
            self._memory_viewer_refresh_pending = True
            return
        if not self._memory_viewer_refresh_timer.isActive():
            self._memory_viewer_refresh_timer.start(0)

    @Slot()
    def _apply_memory_viewer_list_refresh(self) -> None:
        if self._shutting_down or not hasattr(self, "memory_viewer_list"):
            return
        viewer_list = self.memory_viewer_list
        if not isValid(viewer_list):
            return
        if self._memory_viewer_refreshing:
            self._memory_viewer_refresh_pending = True
            return

        self._memory_viewer_refreshing = True
        try:
            selected_item = viewer_list.currentItem()
            selected_id = (
                str(selected_item.data(Qt.ItemDataRole.UserRole))
                if selected_item is not None
                else ""
            )
            # Do not retain a wrapper to an item that may be removed below.
            selected_item = None
            query = self.memory_search_edit.text().strip().casefold()
            records = sorted(
                self.chatter_history.records.values(),
                key=lambda record: record.user_name.casefold(),
            )
            desired = [
                (record.user_id, record.user_name or record.user_id)
                for record in records
                if not query or query in record.user_name.casefold()
            ]
            removed_items: list[QListWidgetItem] = []
            signal_blocker = QSignalBlocker(viewer_list)
            try:
                selected_row = -1
                for row, (user_id, label) in enumerate(desired):
                    item = viewer_list.item(row)
                    item_id = (
                        str(item.data(Qt.ItemDataRole.UserRole))
                        if item is not None
                        else ""
                    )
                    if item_id != user_id:
                        matching_row = next(
                            (
                                candidate_row
                                for candidate_row in range(
                                    row + 1,
                                    viewer_list.count(),
                                )
                                if str(
                                    viewer_list.item(candidate_row).data(
                                        Qt.ItemDataRole.UserRole
                                    )
                                )
                                == user_id
                            ),
                            -1,
                        )
                        if matching_row >= 0:
                            item = viewer_list.takeItem(matching_row)
                            viewer_list.insertItem(row, item)
                        else:
                            item = QListWidgetItem()
                            item.setData(Qt.ItemDataRole.UserRole, user_id)
                            viewer_list.insertItem(row, item)
                    item.setText(label)
                    if user_id == selected_id:
                        selected_row = row
                while viewer_list.count() > len(desired):
                    removed = viewer_list.takeItem(viewer_list.count() - 1)
                    if removed is not None:
                        removed_items.append(removed)
                if selected_row >= 0:
                    viewer_list.setCurrentRow(selected_row)
                else:
                    viewer_list.setCurrentRow(-1)
            finally:
                del signal_blocker
            # Items removed with takeItem remain valid until their Python
            # wrappers are released, avoiding QListWidget.clear() deleting a
            # selected native item beneath a live Shiboken wrapper.
            removed_items.clear()
            self._show_memory_viewer(viewer_list.currentItem(), None)
        finally:
            self._memory_viewer_refreshing = False
            if self._memory_viewer_refresh_pending and not self._shutting_down:
                self._memory_viewer_refresh_pending = False
                self._memory_viewer_refresh_timer.start(0)

    @Slot(object, object)
    def _show_memory_viewer(self, current: object, _previous: object) -> None:
        if not isinstance(current, QListWidgetItem):
            self.memory_name_label.setText("Select a viewer")
            self.memory_id_label.clear()
            self._update_memory_action_states()
            return
        user_id = str(current.data(Qt.ItemDataRole.UserRole))
        record = self.chatter_history.records.get(user_id)
        if record is None:
            self._update_memory_action_states()
            return
        self.memory_name_label.setText(record.user_name or "Unknown viewer")
        self.memory_id_label.setText(f"Twitch user ID: {record.user_id}")
        groups = list(record.roles)
        groups.extend(
            group.name
            for group in self.user_groups.groups_for_user(user_id)
            if group.name not in groups
        )
        self.memory_groups_label.setText(", ".join(groups) or "Viewer")
        self.memory_first_seen_label.setText(
            self._format_memory_timestamp(record.first_seen)
        )
        self.memory_last_seen_label.setText(
            self._format_memory_timestamp(record.last_seen)
        )
        self.memory_active_days_label.setText(str(len(record.active_days)))
        self.memory_snapshot_days_label.setText(str(record.snapshot_days))
        self.memory_messages_label.setText(str(record.message_count))
        self.memory_sessions_label.setText(str(len(record.session_messages)))
        self.memory_streak_label.setText(
            f"{self.chatter_history.engagement_streak(record.active_days)} day(s)"
        )
        self.memory_regular_progress_label.setText(
            f"{min(len(record.active_days), self.chatter_history.REGULAR_ACTIVE_DAYS)}"
            f"/{self.chatter_history.REGULAR_ACTIVE_DAYS} active days; "
            f"{min(record.message_count, self.chatter_history.REGULAR_MESSAGES)}"
            f"/{self.chatter_history.REGULAR_MESSAGES} messages; "
            f"{min(record.snapshot_days, self.chatter_history.REGULAR_SNAPSHOT_DAYS)}"
            f"/{self.chatter_history.REGULAR_SNAPSHOT_DAYS} chat days"
        )
        self.memory_follow_age_label.setText(
            self._format_follow_age(record.followed_at)
        )
        self.memory_tags_edit.setText(", ".join(record.tags))
        self.memory_private_notes_edit.setPlainText(record.private_notes)
        self.memory_enabled_check.blockSignals(True)
        self.memory_enabled_check.setChecked(record.memory_enabled)
        active_settings = getattr(self, "settings", AppSettings())
        self.memory_enabled_check.setEnabled(
            bool(
                active_settings.ai_viewer_memory_enabled
                and self.chatter_history.has_memory_consent(user_id)
            )
        )
        self.memory_enabled_check.setToolTip(
            "Viewer consent is required; this control can only pause or resume it."
        )
        self.memory_enabled_check.blockSignals(False)
        if not self.chatter_history.has_memory_consent(user_id):
            memory_status = "Viewer has not opted in to Sally Memory."
        elif not self.chatter_history.can_create_keynotes(user_id):
            memory_status = (
                "Daily memory is enabled. Persistent keynotes unlock after "
                f"5 opted-in streams ({len(record.memory_stream_ids)}/5)."
            )
        elif record.memory_enabled:
            memory_status = str(self.chatter_history.viewer_summary(user_id))
        else:
            memory_status = "AI memory is paused for this viewer."
        self.memory_summary_label.setText(memory_status)
        session_rows = sorted(
            record.session_messages.items(),
            reverse=True,
        )
        self.memory_sessions_table.setRowCount(len(session_rows))
        for row, (session_id, message_count) in enumerate(session_rows):
            session_values = (
                self._format_memory_timestamp(session_id),
                str(message_count),
                "Chatted" if message_count else "Present",
            )
            for column, value in enumerate(session_values):
                self.memory_sessions_table.setItem(
                    row,
                    column,
                    QTableWidgetItem(value),
                )
        self._refresh_memory_timeline()
        self.memory_recent_activity_list.clear()
        viewer_name = record.user_name.casefold()
        for activity in self.activity_entries:
            if viewer_name and viewer_name in activity.text.casefold():
                self.memory_recent_activity_list.addItem(
                    activity.display_text()
                )
            if self.memory_recent_activity_list.count() >= 20:
                break
        if self.memory_recent_activity_list.count() == 0:
            self.memory_recent_activity_list.addItem(
                "No recent Twitch activity recorded."
            )
        self.memory_ai_list.clear()
        visible_memories = [
            memory
            for memory in record.memories
            if self.show_archived_memories_check.isChecked()
            or not bool(memory.get("archived", False))
        ]
        selected_status = self.memory_status_filter.currentText()
        if selected_status == "Pending review":
            visible_memories = [
                memory for memory in visible_memories
                if memory.get("status", "approved") == "pending"
            ]
        elif selected_status == "Approved":
            visible_memories = [
                memory for memory in visible_memories
                if memory.get("status", "approved") == "approved"
            ]
        if visible_memories:
            visible_memories.sort(
                key=lambda memory: (
                    not bool(memory.get("pinned", False)),
                    str(memory.get("created_at", "")),
                )
            )
            for memory in visible_memories:
                prefix = "★ " if memory.get("pinned") else ""
                category = str(memory.get("category", "General"))
                status = str(memory.get("status", "approved")).upper()
                confidence = float(memory.get("confidence", 1.0))
                conflict = " | CONFLICT" if memory.get("conflicts_with") else ""
                item = QListWidgetItem(
                    f"{prefix}[{status} | {category} | {confidence:.0%}{conflict}] "
                    f"{memory.get('text', 'Memory')}"
                )
                item.setData(
                    Qt.ItemDataRole.UserRole,
                    str(memory.get("id", "")),
                )
                self.memory_ai_list.addItem(item)
        else:
            self.memory_ai_list.addItem(
                "No memories match this review filter."
            )
        self._update_memory_action_states()

    @Slot()
    def _refresh_memory_timeline(self) -> None:
        if not hasattr(self, "memory_timeline_list"):
            return
        viewer_item = self.memory_viewer_list.currentItem()
        self.memory_timeline_list.clear()
        if viewer_item is None:
            return
        user_id = str(viewer_item.data(Qt.ItemDataRole.UserRole))
        record = self.chatter_history.records.get(user_id)
        if record is None:
            return
        selected = self.memory_timeline_filter.currentText()
        type_groups = {
            "Follows": {"channel.follow"},
            "Subscriptions": {
                "channel.subscribe",
                "channel.subscription.gift",
                "channel.subscription.message",
            },
            "Cheers": {"channel.cheer"},
            "Raids": {"channel.raid"},
            "Rewards": {
                "channel.channel_points_custom_reward_redemption.add"
            },
            "Role changes": {"role_change"},
        }
        allowed_types = type_groups.get(selected)
        for event in reversed(record.timeline):
            if allowed_types is not None and str(event.get("type")) not in allowed_types:
                continue
            timestamp = self._format_memory_timestamp(
                str(event.get("timestamp", ""))
            )
            self.memory_timeline_list.addItem(
                f"{timestamp}  -  {event.get('text', 'Activity')}"
            )
        if self.memory_timeline_list.count() == 0:
            self.memory_timeline_list.addItem("No matching viewer activity.")

    @Slot()
    def _save_viewer_profile(self) -> None:
        viewer_item = self.memory_viewer_list.currentItem()
        if viewer_item is None:
            return
        user_id = str(viewer_item.data(Qt.ItemDataRole.UserRole))
        self.chatter_history.update_profile(
            user_id,
            self.memory_tags_edit.text().split(","),
            self.memory_private_notes_edit.toPlainText(),
        )
        self._save_chatter_history()
        self.statusBar().showMessage("Viewer profile saved.", 5000)

    @Slot()
    def _merge_viewer_record(self) -> None:
        viewer_item = self.memory_viewer_list.currentItem()
        if viewer_item is None:
            return
        source_id = str(viewer_item.data(Qt.ItemDataRole.UserRole))
        targets = sorted(
            (
                record.user_name,
                record.user_id,
            )
            for record in self.chatter_history.records.values()
            if record.user_id != source_id
        )
        if not targets:
            return
        labels = [f"{name} ({user_id})" for name, user_id in targets]
        selected, accepted = QInputDialog.getItem(
            self,
            "Merge Duplicate Viewer",
            "Merge the selected viewer into",
            labels,
            0,
            False,
        )
        if not accepted:
            return
        target_id = targets[labels.index(selected)][1]
        if QMessageBox.question(
            self,
            "Confirm Viewer Merge",
            "This combines both histories and removes the selected duplicate. Continue?",
        ) is not QMessageBox.StandardButton.Yes:
            return
        if bound_inventory_for(self.data_root) is None:
            self.statusBar().showMessage("Viewer Merge requires the active, exclusively owned Hub profile.", 5000)
            return
        try:
            merge = ViewerMerge.capture(self.chatter_history, self.user_groups, source_id, target_id)
        except (KeyError, ValueError) as error:
            self.statusBar().showMessage(f"Could not merge viewers: {error}", 5000)
            return

        def adopt(result) -> None:
            merge.adopt(self.chatter_history, self.user_groups, result)
            self._group_save_deferred = True
            cutoff = self.channel_snapshot_request_id
            self._merged_snapshot_viewers = {
                key: (target_id if target == source_id else target, generation)
                for key, (target, generation) in self._merged_snapshot_viewers.items()
            }
            self._merged_snapshot_viewers[source_id] = (target_id, cutoff)

        if not self.profile_publication.start(
            merge.publish,
            lambda _: self._select_merged_viewer(target_id),
            lambda error: self.statusBar().showMessage(f"Could not merge viewers: {error}", 7000),
            adopt=adopt,
        ):
            self.statusBar().showMessage("Another profile update is in progress.", 5000)

    def _select_merged_viewer(self, target_id: str) -> None:
        # This user-initiated flow needs the reconciled rows immediately so it
        # can select the merge target. Snapshot-driven refreshes remain queued
        # and coalesced outside their callback stack.
        self._apply_memory_viewer_list_refresh()
        for row in range(self.memory_viewer_list.count()):
            item = self.memory_viewer_list.item(row)
            if str(item.data(Qt.ItemDataRole.UserRole)) == target_id:
                self.memory_viewer_list.setCurrentRow(row)
                break

    @Slot()
    def _export_viewer_timeline_csv(self) -> None:
        viewer_item = self.memory_viewer_list.currentItem()
        if viewer_item is None:
            return
        user_id = str(viewer_item.data(Qt.ItemDataRole.UserRole))
        record = self.chatter_history.records.get(user_id)
        if record is None:
            return
        filename, _selected_filter = QFileDialog.getSaveFileName(
            self,
            "Export Viewer Timeline",
            f"{record.user_name or user_id}-timeline.csv",
            "CSV files (*.csv)",
        )
        if not filename:
            return
        with Path(filename).open("w", encoding="utf-8", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(("timestamp", "type", "text", "session_id"))
            for event in record.timeline:
                writer.writerow(
                    (
                        event.get("timestamp", ""),
                        event.get("type", ""),
                        event.get("text", ""),
                        event.get("session_id", ""),
                    )
                )
            writer.writerow(())
            writer.writerow(("session_id", "message_count"))
            for session_id, count in record.session_messages.items():
                writer.writerow((session_id, count))

    def _selected_memory_context(self) -> tuple[str, str] | None:
        viewer_item = self.memory_viewer_list.currentItem()
        memory_item = self.memory_ai_list.currentItem()
        if viewer_item is None or memory_item is None:
            return None
        user_id = str(viewer_item.data(Qt.ItemDataRole.UserRole) or "")
        memory_id = str(memory_item.data(Qt.ItemDataRole.UserRole) or "")
        if not user_id or not memory_id:
            return None
        return user_id, memory_id

    def _update_memory_action_states(self) -> None:
        viewer_item = self.memory_viewer_list.currentItem()
        user_id = (
            str(viewer_item.data(Qt.ItemDataRole.UserRole) or "")
            if viewer_item is not None
            else ""
        )
        record = self.chatter_history.records.get(user_id) if user_id else None
        memory = None
        context = self._selected_memory_context()
        if context is not None:
            try:
                memory = self.chatter_history.get_memory(*context)
            except (KeyError, ValueError):
                memory = None

        has_viewer = record is not None
        has_memory = memory is not None
        settings = getattr(self, "settings", AppSettings())
        can_create = bool(
            has_viewer
            and settings.ai_viewer_memory_enabled
            and self.chatter_history.can_create_keynotes(user_id)
        )
        self.save_viewer_profile_button.setEnabled(has_viewer)
        self.merge_viewer_button.setEnabled(
            has_viewer and len(self.chatter_history.records) > 1
        )
        self.export_timeline_csv_button.setEnabled(
            bool(has_viewer and (record.timeline or record.session_messages))
        )
        self.add_memory_button.setEnabled(can_create)
        for button in (
            self.edit_memory_button,
            self.pin_memory_button,
            self.delete_memory_button,
        ):
            button.setEnabled(has_memory)
        archived = bool(memory and memory.get("archived", False))
        self.archive_memory_button.setEnabled(has_memory and not archived)
        self.archive_memory_button.setText("Archived" if archived else "Archive")
        pinned = bool(memory and memory.get("pinned", False))
        self.pin_memory_button.setText("Unpin" if pinned else "Pin")
        pending = bool(memory and memory.get("status", "approved") == "pending")
        self.approve_memory_button.setEnabled(pending)
        self.reject_memory_button.setEnabled(pending)
        self.export_memory_button.setEnabled(has_viewer)
        self.erase_memories_button.setEnabled(
            bool(has_viewer and (record.memories or record.daily_memory))
        )

    @Slot(object, object)
    def _show_memory_details(self, current: object, _previous: object) -> None:
        if not isinstance(current, QListWidgetItem):
            self.memory_detail_label.setText(
                "Select a memory to inspect its evidence."
            )
            self._update_memory_action_states()
            return
        context = self._selected_memory_context()
        if context is None:
            self._update_memory_action_states()
            return
        user_id, memory_id = context
        memory = self.chatter_history.get_memory(user_id, memory_id)
        evidence = [
            str(item.get("text", ""))
            for item in memory.get("evidence", [])
            if isinstance(item, dict) and item.get("text")
        ]
        details = [
            f"Source: {memory.get('source', 'manual')}",
            f"Confidence: {float(memory.get('confidence', 1.0)):.0%}",
            "Created: " + self._format_memory_timestamp(
                str(memory.get("created_at", ""))
            ),
            "Last confirmed: " + self._format_memory_timestamp(
                str(memory.get("last_confirmed_at", ""))
            ),
        ]
        if memory.get("conflicts_with"):
            details.append("Conflict: may replace an existing memory")
        if memory.get("rejection_reason"):
            details.append(f"Rejection: {memory['rejection_reason']}")
        details.append(
            "Evidence: " + (" | ".join(evidence[:3]) if evidence else "Manual entry")
        )
        self.memory_detail_label.setText("\n".join(details))
        self._update_memory_action_states()

    @Slot(bool)
    def _set_viewer_memory_enabled(self, enabled: bool) -> None:
        viewer_item = self.memory_viewer_list.currentItem()
        if viewer_item is None:
            return
        user_id = str(viewer_item.data(Qt.ItemDataRole.UserRole))
        self.chatter_history.set_memory_enabled(user_id, enabled)
        if not enabled:
            self.memory_message_buffers.pop(user_id, None)
        self._save_chatter_history()
        self._show_memory_viewer(viewer_item, None)
        state = "enabled" if enabled else "disabled"
        self.statusBar().showMessage(f"Viewer AI memory {state}.", 5000)

    @Slot()
    def _approve_viewer_memory(self) -> None:
        context = self._selected_memory_context()
        if context is None:
            return
        user_id, memory_id = context
        self.chatter_history.review_memory(user_id, memory_id, True)
        self._save_chatter_history()
        self._show_memory_viewer(self.memory_viewer_list.currentItem(), None)

    @Slot()
    def _reject_viewer_memory(self) -> None:
        context = self._selected_memory_context()
        if context is None:
            return
        reason, accepted = QInputDialog.getText(
            self,
            "Reject AI Memory",
            "Reason (optional)",
        )
        if not accepted:
            return
        user_id, memory_id = context
        self.chatter_history.review_memory(
            user_id, memory_id, False, reason
        )
        self._save_chatter_history()
        self._show_memory_viewer(self.memory_viewer_list.currentItem(), None)

    @Slot()
    def _add_viewer_memory(self) -> None:
        viewer_item = self.memory_viewer_list.currentItem()
        if viewer_item is None:
            return
        text, accepted = QInputDialog.getMultiLineText(
            self,
            "Add Viewer Memory",
            "Memory",
        )
        if not accepted or not text.strip():
            return
        categories = ("General", "Preference", "Community")
        category, accepted = QInputDialog.getItem(
            self,
            "Memory Category",
            "Category",
            categories,
            0,
            False,
        )
        if not accepted:
            return
        user_id = str(viewer_item.data(Qt.ItemDataRole.UserRole))
        try:
            self.chatter_history.add_memory(user_id, text, category)
        except PermissionError as error:
            self.statusBar().showMessage(str(error), 8000)
            return
        self._save_chatter_history()
        self._show_memory_viewer(viewer_item, None)

    @Slot()
    def _edit_viewer_memory(self) -> None:
        context = self._selected_memory_context()
        if context is None:
            return
        user_id, memory_id = context
        memory = self.chatter_history.get_memory(user_id, memory_id)
        text, accepted = QInputDialog.getMultiLineText(
            self,
            "Edit Viewer Memory",
            "Memory",
            str(memory.get("text", "")),
        )
        if not accepted or not text.strip():
            return
        self.chatter_history.update_memory(user_id, memory_id, text=text)
        self._save_chatter_history()
        self._show_memory_viewer(self.memory_viewer_list.currentItem(), None)

    @Slot()
    def _toggle_viewer_memory_pin(self) -> None:
        context = self._selected_memory_context()
        if context is None:
            return
        user_id, memory_id = context
        memory = self.chatter_history.get_memory(user_id, memory_id)
        self.chatter_history.update_memory(
            user_id,
            memory_id,
            pinned=not bool(memory.get("pinned", False)),
        )
        self._save_chatter_history()
        self._show_memory_viewer(self.memory_viewer_list.currentItem(), None)

    @Slot()
    def _archive_viewer_memory(self) -> None:
        context = self._selected_memory_context()
        if context is None:
            return
        user_id, memory_id = context
        self.chatter_history.update_memory(
            user_id,
            memory_id,
            archived=True,
        )
        self._save_chatter_history()
        self._show_memory_viewer(self.memory_viewer_list.currentItem(), None)

    @Slot()
    def _delete_viewer_memory(self) -> None:
        context = self._selected_memory_context()
        if context is None:
            return
        if QMessageBox.question(
            self,
            "Delete Viewer Memory",
            "Permanently delete the selected memory?",
        ) is not QMessageBox.StandardButton.Yes:
            return
        user_id, memory_id = context
        self.chatter_history.delete_memory(user_id, memory_id)
        self._save_chatter_history()
        self._show_memory_viewer(self.memory_viewer_list.currentItem(), None)

    @Slot()
    def _export_viewer_memory(self) -> None:
        viewer_item = self.memory_viewer_list.currentItem()
        if viewer_item is None:
            return
        user_id = str(viewer_item.data(Qt.ItemDataRole.UserRole))
        record = self.chatter_history.records.get(user_id)
        if record is None:
            return
        filename, _selected_filter = QFileDialog.getSaveFileName(
            self,
            "Export Viewer Data",
            f"{record.user_name or user_id}-memories.json",
            "JSON files (*.json)",
        )
        if not filename:
            return
        Path(filename).write_text(
            json.dumps(
                self.chatter_history.management_record(record),
                indent=2,
            ),
            encoding="utf-8",
        )

    @Slot()
    def _erase_viewer_memories(self) -> None:
        viewer_item = self.memory_viewer_list.currentItem()
        if viewer_item is None:
            return
        if QMessageBox.question(
            self,
            "Erase Viewer Memories",
            "Erase every saved memory for this viewer? Participation statistics remain.",
        ) is not QMessageBox.StandardButton.Yes:
            return
        user_id = str(viewer_item.data(Qt.ItemDataRole.UserRole))
        self.chatter_history.clear_memories(user_id)
        self._save_chatter_history()
        self._show_memory_viewer(viewer_item, None)

    @staticmethod
    def _format_memory_timestamp(value: str) -> str:
        try:
            return datetime.fromisoformat(value).astimezone().strftime(
                "%b %d, %Y %H:%M"
            )
        except ValueError:
            return "Not available"

    @staticmethod
    def _format_follow_age(value: str) -> str:
        if not value:
            return "Not observed yet"
        try:
            followed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return "Not available"
        days = max(
            (datetime.now(timezone.utc) - followed).days,
            0,
        )
        if days < 30:
            return f"{days} day(s)"
        if days < 365:
            return f"{days // 30} month(s)"
        return f"{days // 365} year(s)"

    @Slot()
    def show_logs(self) -> None:
        self.ui.mainStack.setCurrentWidget(self.ui.logsPage)
        self.ui.logsButton.setChecked(True)

    @Slot()
    def show_connections(self) -> None:
        self.ui.mainStack.setCurrentWidget(self.connections_page)
        self.connections_button.setChecked(True)

    @Slot()
    def refresh_channel_snapshot(self) -> None:
        token = self.twitch_auth.token
        broadcaster_id = self.twitch_service.broadcaster_user_id
        if (
            self._shutting_down
            or token is None
            or not broadcaster_id
            or self.channel_snapshot_in_flight
        ):
            return
        self.channel_snapshot_request_id += 1
        request_id = self.channel_snapshot_request_id
        self._snapshot_ads_revision = self.ads_service.schedule_revision
        self._snapshot_ads_identity = (broadcaster_id, token)
        worker = ChannelSnapshotWorker(
            request_id,
            self.twitch_service.helix,
            broadcaster_id,
            token,
            fetch_followers=not self.followers_backfilled,
        )
        worker.signals.completed.connect(self._apply_channel_snapshot)
        worker.signals.failed.connect(self._channel_snapshot_failed)
        self.channel_snapshot_in_flight = True
        self.channel_snapshot_thread_pool.start(worker)

    @Slot(object)
    def _apply_channel_snapshot(
        self,
        result: ChannelSnapshotResult,
    ) -> None:
        if self._shutting_down or result.request_id != self.channel_snapshot_request_id:
            return
        self.channel_snapshot_in_flight = False
        if self._snapshot_ads_identity is not None and not self._snapshot_ad_identity_is_current():
            return
        self.last_channel_snapshot = result
        self._merged_snapshot_viewers = {
            source: entry for source, entry in self._merged_snapshot_viewers.items()
            if result.request_id <= entry[1]
        }
        snapshot = result.snapshot
        self.twitch_module.update_channel_snapshot(snapshot)
        self.variable_registry.notify_changed(
            (
                "stream.title",
                "stream.channel",
                "stream.category",
                "stream.viewer_count",
                "stream.game_id",
            )
        )
        stream = snapshot.get("stream")
        next_stream_id = ""
        if isinstance(stream, dict):
            next_stream_id = str(
                stream.get("id") or stream.get("started_at") or ""
            )
        if next_stream_id != self.current_memory_stream_id:
            self.current_memory_stream_id = next_stream_id
            self.memory_promo_message_count = 0
            self.last_memory_promo_at = 0.0
            self.training_notice_attempt_context = ""
        self._expire_daily_memory()
        self.twitch_module.observe_stream(
            stream if isinstance(stream, dict) else None
        )
        if self.session_tracker.observe_stream(snapshot.get("stream")):
            self._refresh_session_history()
        current_warnings = set(result.warnings)
        for warning in sorted(current_warnings - self.channel_snapshot_warning_cache):
            Logger.warning(
                f"Channel snapshot data unavailable ({warning})",
                source="TWITCH",
            )
        self.channel_snapshot_warning_cache = current_warnings
        self.twitch_health.channel_snapshot_succeeded(result.warnings)
        self._refresh_twitch_health()
        if any("401" in warning for warning in current_warnings):
            self.twitch_auth.recover_unauthorized()
        if isinstance(stream, dict):
            self._maybe_announce_training_capture()
        self._apply_stream_live_state(stream)
        self.counter_refresh_requested.emit()
        followers = snapshot.get("followers")
        self.stream_followers_label.setText(
            "—"
            if followers is None
            else f"{int(followers):,}"
        )
        subscribers = snapshot.get("subscribers")
        self.stream_subscribers_label.setText(
            "—"
            if subscribers is None
            else f"{int(subscribers):,}"
        )
        ad_schedule_error = next(
            (
                warning.partition(":")[2].strip()
                for warning in result.warnings
                if warning.casefold().startswith("ad schedule:")
            ),
            "",
        )
        # A GET started before Snooze/Run Ads cannot supersede the action result.
        if not self.ads_action_in_flight and self._snapshot_ad_identity_is_current():
            self._apply_ad_schedule(
                snapshot.get("ad_schedule") if self.stream_is_live else None,
                error=ad_schedule_error,
                expected_revision=self._snapshot_ads_revision,
            )
        self._update_stream_overview_clock()
        self._apply_chatter_groups(result)
        if result.followers:
            for follower in result.followers:
                user_id = str(follower.get("user_id", ""))
                if user_id not in self.chatter_history.records:
                    continue
                self.chatter_history.record_follow(
                    user_id,
                    str(follower.get("user_name", "")),
                    str(follower.get("followed_at", "")),
                )
            self.followers_backfilled = True
            self._refresh_memory_viewer_list()

    def _apply_stream_live_state(self, stream: object) -> None:
        self.stream_is_live = isinstance(stream, dict)
        session = str(stream.get("id") or "") if isinstance(stream, dict) else ""
        self.ads_service.set_channel_live(self.stream_is_live, session=session)
        self.stream_live_label.setText("LIVE" if self.stream_is_live else "OFFLINE")
        self.stream_status_card.set_accent(
            "#ff4f64" if self.stream_is_live else "#8c8cff"
        )
        if isinstance(stream, dict):
            self.stream_started_at = self._parse_twitch_timestamp(stream.get("started_at"))
            # EventSub does not carry viewer counts; the snapshot supplies them.
            if "viewer_count" in stream:
                self.stream_viewers_label.setText(f"{int(stream['viewer_count']):,}")
        else:
            self.stream_started_at = None
            self.stream_viewers_label.setText("0")
    def _apply_ad_schedule(
        self, value: object, *, error: str = "", expected_revision: int | None = None
    ) -> None:
        if not self.ads_service.apply_schedule(
            value, error=error, expected_revision=expected_revision
        ):
            return
        self.variable_registry.notify_changed(
            definition.name
            for definition in self.variable_registry.definitions()
            if definition.name.startswith("ads.")
        )

    def _snapshot_ad_identity_is_current(self) -> bool:
        if self._snapshot_ads_identity is None:
            return self.ads_service.state.write_failure is None
        broadcaster_id, token = self._snapshot_ads_identity
        owner = self.ads_service.state.broadcaster_id
        return (
            token is self.twitch_auth.token
            and broadcaster_id == self.twitch_service.broadcaster_user_id
            and (not owner or broadcaster_id == owner == getattr(token, "user_id", None))
        )

    def _stream_uptime_text(self, now: datetime | None = None) -> str:
        started_at = self.stream_started_at
        if not self.stream_is_live or started_at is None:
            return "00:00:00"
        now = now if now is not None else datetime.now(timezone.utc)
        return self._clock_text(int((now - started_at).total_seconds()), hours=True)

    @Slot()
    def _update_stream_overview_clock(self) -> None:
        if self._shutting_down:
            return
        now = datetime.now(timezone.utc)
        self.stream_time_label.setText(self._stream_uptime_text(now))

        self.ads_service.set_channel_live(self.stream_is_live)
        for event in self.ads_service.tick(now):
            self._publish_ads_event(event)

        token = self.twitch_auth.token
        scopes = set(token.scopes) if token is not None else set()
        can_read_schedule = "channel:read:ads" in scopes
        state = self.ads_service.state
        unknown = state.write_failure if state.write_failure and state.write_failure.unknown else None
        preroll = state.values(now)["preroll_free_time"]
        self.ad_preroll_label.setText(
            f"Preroll-free: {self._clock_text(preroll or 0)}"
            if self.stream_is_live and can_read_schedule and state.schedule_available
            else "Preroll-free: —"
        )
        if self.stream_is_live and state.in_progress and state.ends_at is not None:
            remaining = max(int((state.ends_at - now).total_seconds()), 0)
            self.ad_next_label.setText(
                f"Ads Running - {self._clock_text(remaining)}"
            )
            mode = (
                "Automatic"
                if state.is_automatic is True
                else "Manual" if state.is_automatic is False else "Ad"
            )
            self.ad_detail_label.setText(
                f"{mode} break • {state.duration} sec"
                + (f" • {unknown.message}" if unknown else "")
            )
            self.ad_snooze_status_label.setText(
                f"Snoozes: {state.snooze_count}"
                if state.schedule_available else "Snoozes —"
            )
            self._update_ad_control_state(now)
            return
        if unknown:
            self.ad_next_label.setText(
                "Ad schedule unconfirmed" if self.stream_is_live else "Channel offline"
            )
            self.ad_detail_label.setText(unknown.message)
            self.ad_snooze_status_label.setText("Snoozes —")
            self._update_ad_control_state(now)
            return
        if not self.stream_is_live:
            self.ad_next_label.setText("Channel offline")
            self.ad_detail_label.setText("Ad schedule available while live")
            self.ad_snooze_status_label.setText("Snoozes —")
            self._update_ad_control_state(now)
            return
        if not can_read_schedule:
            self.ad_next_label.setText("Enable ad schedule access")
            self.ad_detail_label.setText(
                "Update Twitch permissions to monitor ads"
            )
            self.ad_snooze_status_label.setText("Snoozes —")
            self._update_ad_control_state(now)
            return
        if not state.schedule_available:
            self.ad_next_label.setText(
                "Ad schedule error"
                if state.schedule_error
                else "Ad schedule unavailable"
            )
            self.ad_detail_label.setText(
                "Twitch rejected the schedule request; see Logs"
                if state.schedule_error
                else "Waiting for Twitch ad schedule data"
            )
            self.ad_snooze_status_label.setText("Snoozes —")
            self._update_ad_control_state(now)
            return

        if state.next_at is None:
            self.ad_next_label.setText("No automatic ad scheduled")
            self.ad_detail_label.setText("No scheduled ad")
        else:
            remaining = max(int((state.next_at - now).total_seconds()), 0)
            self.ad_next_label.setText(
                f"Next ads in - {self._clock_text(remaining)}"
                if remaining else "Next ads are due now"
            )
            self.ad_detail_label.setText(
                f"Next break: {state.next_duration} sec"
                if state.next_duration else "Next break duration unavailable"
            )

        snooze_text = f"Snoozes: {state.snooze_count}"
        if (
            state.snooze_refresh_at is not None
            and state.snooze_refresh_at > now
        ):
            snooze_text += (
                f" • Next in {self._clock_text(int((state.snooze_refresh_at - now).total_seconds()))}"
            )
        self.ad_snooze_status_label.setText(snooze_text)
        missing_actions = (TWITCH_AD_SCOPES - scopes) - {"channel:read:ads"}
        if missing_actions:
            unavailable = []
            if "channel:edit:commercial" in missing_actions:
                unavailable.append("Run Ads")
            if "channel:manage:ads" in missing_actions:
                unavailable.append("Snooze")
            self.ad_detail_label.setText(
                "Reconnect Twitch to enable " + " and ".join(unavailable)
            )
        self._update_ad_control_state(now)

    def _update_ad_control_state(self, now: datetime | None = None) -> None:
        current = now or datetime.now(timezone.utc)
        token = self.twitch_auth.token
        scopes = set(token.scopes) if token is not None else set()
        state = self.ads_service.state
        retry_ready = (
            state.manual_retry_until is None
            or state.manual_retry_until <= current
        )
        can_run_ads = "channel:edit:commercial" in scopes
        pending = self.ads_action_in_flight or self.ads_service.write_pending
        changing_broadcaster = bool(
            state.broadcaster_id and getattr(token, "user_id", None) != state.broadcaster_id
        )
        write_blocker = (
            "Waiting for Twitch to respond." if pending
            else "Waiting for the Twitch broadcaster to reconnect." if changing_broadcaster
            else state.write_failure.message if state.write_failure
            else ""
        )
        self.run_ad_button.setEnabled(
            not write_blocker
            and self.stream_is_live
            and can_run_ads
            and not state.in_progress
            and not state.commercial_cooldown_unknown
            and retry_ready
        )
        if write_blocker:
            self.run_ad_button.setToolTip(write_blocker)
        elif state.in_progress:
            self.run_ad_button.setToolTip("An ad break is already running.")
        elif not retry_ready and state.manual_retry_until is not None:
            remaining = max(
                int((state.manual_retry_until - current).total_seconds()),
                0,
            )
            self.run_ad_button.setToolTip(
                f"Another commercial can run in {self._clock_text(remaining)}."
            )
        elif state.commercial_cooldown_unknown:
            self.run_ad_button.setToolTip(COMMERCIAL_COOLDOWN_UNKNOWN)
        elif not can_run_ads:
            self.run_ad_button.setToolTip(
                "Reconnect Twitch to grant channel:edit:commercial."
            )
        elif not self.stream_is_live:
            self.run_ad_button.setToolTip("Available when Twitch reports your channel live.")
        else:
            self.run_ad_button.setToolTip(
                "Requires channel:edit:commercial and an eligible live channel."
            )
        snooze_unavailable = ""
        if write_blocker:
            snooze_unavailable = write_blocker
        elif "channel:manage:ads" not in scopes:
            snooze_unavailable = "Reconnect Twitch to grant channel:manage:ads."
        elif "channel:read:ads" not in scopes:
            snooze_unavailable = "Reconnect Twitch to grant channel:read:ads."
        elif not self.stream_is_live:
            snooze_unavailable = "Available when Twitch reports your channel live."
        elif state.in_progress:
            snooze_unavailable = "An ad break is already running."
        elif not state.schedule_available or state.next_at is None or state.next_at <= current:
            snooze_unavailable = "No upcoming automatic ad is known."
        elif not state.snooze_count:
            snooze_unavailable = "No snoozes remaining."
        self.snooze_ad_button.setEnabled(not snooze_unavailable)
        self.snooze_ad_button.setToolTip(snooze_unavailable or "Snooze the next automatic ad.")

    @staticmethod
    def _parse_twitch_timestamp(value: object) -> datetime | None:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc).astimezone(
            timezone.utc
        )

    @staticmethod
    def _clock_text(seconds: int, *, hours: bool = False) -> str:
        value = max(int(seconds), 0)
        if hours or value >= 3600:
            return (
                f"{value // 3600:02}:"
                f"{value % 3600 // 60:02}:{value % 60:02}"
            )
        return f"{value // 60:02}:{value % 60:02}"

    @staticmethod
    def _session_duration_text(seconds: int) -> str:
        value = max(int(seconds), 0)
        return f"{value // 3600}h:{value % 3600 // 60:02}m"

    @staticmethod
    def _elapsed_short(value: datetime, now: datetime) -> str:
        seconds = max(int((now - value).total_seconds()), 0)
        if seconds < 60:
            return "just now"
        if seconds < 3600:
            return f"{seconds // 60}m ago"
        return f"{seconds // 3600}h ago"

    @Slot()
    def _expire_daily_memory(self) -> None:
        removed = self.chatter_history.expire_daily_memories(
            reset_at=time(
                self.settings.ai_memory_reset_hour,
                self.settings.ai_memory_reset_minute,
            ),
            active_stream_id=self.current_memory_stream_id,
        )
        if removed:
            self.recent_ai_chat = deque(
                (
                    item for item in self.recent_ai_chat
                    if item.get("memory_source") != "daily"
                ),
                maxlen=100,
            )
            Logger.info(
                f"Expired {removed} daily Sally memory message(s).",
                source="AI",
            )
            self._save_chatter_history()
        if self.daily_memory_expiry_pending:
            self.daily_memory_expiry_pending = False
            self._restore_daily_memory_context()

    def _restore_daily_memory_context(self) -> None:
        if not self.settings.ai_viewer_memory_enabled:
            return
        restored: list[dict[str, str]] = []
        for user_id, record in self.chatter_history.records.items():
            if not self.chatter_history.has_memory_consent(user_id):
                continue
            for item in record.daily_memory:
                restored.append(
                    {**item, "user_id": user_id, "memory_source": "daily"}
                )
        restored.sort(key=lambda item: str(item.get("timestamp", "")))
        self.recent_ai_chat.extend(restored[-100:])

    def _apply_chatter_groups(
        self,
        result: ChannelSnapshotResult,
    ) -> None:
        self.chatter_list.clear()
        if not result.can_read_chatters:
            self.chatter_title_label.setText("Chatters")
            self.chatter_list.addTopLevelItem(
                QTreeWidgetItem(["Connections > Update Permissions"])
            )
            return
        self.chatter_history.observe_snapshot(
            result.chatters,
            moderator_ids=result.moderator_ids,
            vip_ids=result.vip_ids,
            subscriber_ids=result.subscriber_ids,
            session_id=(
                self.session_store.current.started_at
                if self.session_store.current is not None
                else ""
            ),
            merged_ids={source: target for source, (target, cutoff) in self._merged_snapshot_viewers.items()
                        if result.request_id <= cutoff},
        )
        self._sync_all_observed_user_groups()
        self._refresh_memory_viewer_list()
        groups: dict[str, list[tuple[str, str]]] = {
            "Moderators": [],
            "VIPs": [],
            "Subscribers": [],
            "Bots": [],
            "Regulars": [],
            "Viewers": [],
        }
        for chatter in result.chatters:
            user_id = str(chatter.get("user_id", ""))
            user_name = str(chatter.get("user_name", ""))
            if user_id == self.twitch_service.broadcaster_user_id:
                continue
            is_bot = self.user_groups.is_bot(user_id)
            if is_bot:
                groups["Bots"].append((user_name, user_id))
            elif user_id in result.moderator_ids:
                groups["Moderators"].append((user_name, user_id))
            elif user_id in result.vip_ids:
                groups["VIPs"].append((user_name, user_id))
            elif user_id in result.subscriber_ids:
                groups["Subscribers"].append((user_name, user_id))
            elif self.user_groups.is_regular(user_id):
                groups["Regulars"].append((user_name, user_id))
            else:
                groups["Viewers"].append((user_name, user_id))
        for group_name, users in groups.items():
            group_item = QTreeWidgetItem([f"{group_name} ({len(users)})"])
            for user_name, user_id in sorted(
                users, key=lambda user: user[0].casefold()
            ):
                child = QTreeWidgetItem([user_name])
                child.setData(
                    0,
                    Qt.ItemDataRole.UserRole,
                    {"user_id": user_id, "user_name": user_name},
                )
                group_item.addChild(child)
            self.chatter_list.addTopLevelItem(group_item)
            group_item.setExpanded(True)
        visible_chatter_count = sum(len(users) for users in groups.values())
        self.chatter_title_label.setText(
            f"Chatters ({visible_chatter_count:,})"
        )

    @Slot(object)
    def _show_chatter_tree_context_menu(self, position) -> None:
        item = self.chatter_list.itemAt(position)
        if item is None or item.parent() is None:
            return
        details = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(details, dict):
            return
        self._show_chatter_context_menu(
            str(details.get("user_id", "")),
            str(details.get("user_name", "")),
            "",
        )

    @Slot(object)
    def _show_chat_entry_context_menu(self, entry: TwitchChatEntry) -> None:
        if entry.message is None:
            return
        self._show_chatter_context_menu(
            entry.user_id,
            entry.username,
            entry.message_id,
            message_text=entry.text,
            entry=entry,
        )

    def _show_chatter_context_menu(
        self,
        user_id: str,
        user_name: str,
        message_id: str,
        *,
        message_text: str = "",
        entry: TwitchChatEntry | None = None,
    ) -> None:
        menu = self._build_chatter_context_menu(
            user_id,
            user_name,
            message_id,
            message_text=message_text,
            entry=entry,
        )
        if menu is not None:
            menu.exec(QCursor.pos())

    def _build_chatter_context_menu(
        self,
        user_id: str,
        user_name: str,
        message_id: str,
        *,
        message_text: str = "",
        entry: TwitchChatEntry | None = None,
    ) -> QMenu | None:
        if not user_id:
            return None
        menu = QMenu(self)
        heading = menu.addAction(user_name or user_id)
        heading.setEnabled(False)
        if message_text:
            reply_action = menu.addAction("Reply")
            reply_action.triggered.connect(
                lambda: self._reply_to_chat_user(user_name)
            )
            copy_message = menu.addAction("Copy message")
            copy_message.triggered.connect(
                lambda: QApplication.clipboard().setText(message_text)
            )
        copy_username = menu.addAction("Copy username")
        copy_username.triggered.connect(
            lambda: QApplication.clipboard().setText(user_name)
        )
        user_info = menu.addAction("View user information")
        user_info.triggered.connect(
            lambda: self._open_chat_user(entry, user_id, user_name)
        )
        menu.addSeparator()
        move_menu = menu.addMenu("User groups")
        for group in self.user_groups.list_groups():
            action = move_menu.addAction(group.name)
            action.setCheckable(True)
            action.setChecked(self.user_groups.is_member(user_id, group.group_id))
            action.setEnabled(group.membership_editable)
            action.triggered.connect(
                lambda checked=False, selected=group.group_id: self._set_user_group_membership(
                    user_id, selected, checked
                )
            )

        menu.addSeparator()
        token = self.twitch_auth.token
        scopes = set(token.scopes) if token is not None else set()
        moderation_target = user_id not in {
            self.twitch_service.broadcaster_user_id,
            token.user_id if token is not None else "",
        }
        can_ban = (
            "moderator:manage:banned_users" in scopes
            and bool(self.twitch_service.broadcaster_user_id)
            and moderation_target
        )
        can_delete = (
            "moderator:manage:chat_messages" in scopes
            and bool(self.twitch_service.broadcaster_user_id)
            and bool(message_id)
        )
        timeout_menu = menu.addMenu("Timeout user")
        timeout_menu.setEnabled(can_ban)
        timeout_menu.menuAction().setVisible(can_ban)
        for timeout_title, timeout_seconds in (
            ("10 seconds", 10),
            ("1 minute", 60),
            ("10 minutes", 600),
            ("1 hour", 3600),
            ("24 hours", 86400),
        ):
            timeout_action = timeout_menu.addAction(timeout_title)
            timeout_action.triggered.connect(
                lambda _checked=False, seconds=timeout_seconds: self._run_moderation_action(
                    "timeout", user_id, user_name, duration=seconds
                )
            )
        custom_timeout = timeout_menu.addAction("Custom...")
        custom_timeout.triggered.connect(
            lambda: self._run_custom_timeout(user_id, user_name)
        )
        for title, action_name, duration in (
            ("Ban…", "ban", None),
            ("Remove ban / timeout", "unban", None),
        ):
            action = menu.addAction(title)
            action.setEnabled(can_ban)
            action.setVisible(can_ban)
            action.triggered.connect(
                lambda _checked=False, name=action_name, seconds=duration: self._run_moderation_action(
                    name,
                    user_id,
                    user_name,
                    duration=seconds,
                )
            )
        broadcaster_actions = bool(
            token is not None
            and token.user_id == self.twitch_service.broadcaster_user_id
            and moderation_target
        )
        role_menu = menu.addMenu("Channel role")
        role_actions = (
            ("Add Moderator", "mod", "channel:manage:moderators"),
            ("Remove Moderator", "unmod", "channel:manage:moderators"),
            ("Add VIP", "vip", "channel:manage:vips"),
            ("Remove VIP", "unvip", "channel:manage:vips"),
        )
        any_role_action = False
        for title, role_action, required_scope in role_actions:
            available = broadcaster_actions and required_scope in scopes
            action = role_menu.addAction(title)
            action.setEnabled(available)
            action.triggered.connect(
                lambda _checked=False, selected=role_action: self._dispatch_twitch_slash_action(
                    TwitchSlashRequest(
                        action=selected,
                        user_reference=user_name or user_id,
                        user_id=user_id,
                    )
                )
            )
            any_role_action = any_role_action or available
        role_menu.setEnabled(any_role_action)
        role_menu.menuAction().setVisible(any_role_action)
        delete_action = menu.addAction("Delete this message")
        delete_action.setEnabled(can_delete)
        delete_action.setVisible(can_delete)
        delete_action.triggered.connect(
            lambda _checked=False: self._run_moderation_action(
                "delete_message",
                user_id,
                user_name,
                message_id=message_id,
            )
        )
        if not can_ban or not any_role_action or (message_id and not can_delete):
            menu.addSeparator()
            permissions = menu.addAction("Enable moderation permissions…")
            permissions.triggered.connect(self.twitch_auth.sign_in)
        return menu

    def _reply_to_chat_user(self, user_name: str) -> None:
        self.ui.twitchSendEdit.setText(f"@{user_name} ")
        self.ui.twitchSendEdit.setFocus()

    def _open_chat_user(
        self,
        entry: TwitchChatEntry | None,
        user_id: str,
        user_name: str,
    ) -> None:
        self._selected_chat_entry = entry
        self._selected_chat_user_id = user_id
        self._selected_chat_user_name = user_name
        badges = []
        if entry is not None and entry.message is not None:
            badges = [badge.set_id for badge in entry.message.badges]
        self.chat_user_title.setText(user_name or user_id)
        details = f"Twitch user ID: {user_id or 'Unavailable'}"
        if badges:
            details += f"  -  Roles: {', '.join(badges)}"
        self.chat_user_details.setText(details)
        self.chat_user_recent.clear()
        for recent in self.ui.twitchChatOutput.history.recent_for_user(user_id):
            stamp = recent.received_at.astimezone().strftime("%H:%M:%S")
            self.chat_user_recent.addItem(f"{stamp}  {recent.text}")
        self.chat_user_reply_button.setEnabled(bool(user_name))
        token = self.twitch_auth.token
        scopes = set(token.scopes) if token is not None else set()
        can_ban = "moderator:manage:banned_users" in scopes
        can_ban = can_ban and user_id != self.twitch_service.broadcaster_user_id
        self.chat_user_timeout_button.setEnabled(can_ban and bool(user_id))
        self.chat_user_ban_button.setEnabled(can_ban and bool(user_id))
        self.chat_user_page.select_user(user_id)
        self.channel_tabs.setCurrentWidget(self.chat_user_page)

    def _reply_to_selected_chat_user(self) -> None:
        if self._selected_chat_user_name:
            self._reply_to_chat_user(self._selected_chat_user_name)

    def _moderate_selected_chat_user(
        self, action: str, *, duration: int | None = None
    ) -> None:
        if self._selected_chat_user_id:
            self._run_moderation_action(
                action,
                self._selected_chat_user_id,
                self._selected_chat_user_name,
                duration=duration,
            )

    def _run_custom_timeout(self, user_id: str, user_name: str) -> None:
        duration, accepted = QInputDialog.getInt(
            self,
            f"Timeout {user_name}",
            "Duration in seconds:",
            600,
            1,
            1_209_600,
        )
        if accepted:
            self._run_moderation_action(
                "timeout", user_id, user_name, duration=duration
            )

    def _set_user_group_membership(
        self, user_id: str, group_id: str, enabled: bool
    ) -> None:
        if user_id not in self.chatter_history.records:
            return
        try:
            if enabled:
                self.user_groups.assign_member(group_id, user_id)
            else:
                self.user_groups.remove_member(group_id, user_id)
        except (OSError, ValueError) as error:
            Logger.warning(f"Could not update user group: {error}", source="DATA")
            return
        if self.last_channel_snapshot is not None:
            self._apply_chatter_groups(self.last_channel_snapshot)
        self._refresh_memory_viewer_list()

    def _count_user_group_references(self, group_id: str) -> int:
        def count(tasks) -> int:
            total = 0
            for task in tasks:
                if (
                    task.task_type == "core.if"
                    and task.config.get("operator") == "user_in_group"
                    and str(task.config.get("group_id", "")) == group_id
                ):
                    total += 1
                total += count(task.child_tasks)
            return total

        return sum(
            count(routine.tasks)
            for routine in self.twitch_command_trigger_store.routine_store.routines
        )

    def _migrate_and_sync_user_groups(self) -> None:
        if isinstance(getattr(self.chatter_history, "legacy_manual_groups", None), dict):
            self.user_groups.migrate_chatter_store(self.chatter_history)

    def _sync_observed_user_groups(
        self, user_id: str, *, observed_bot: bool = False
    ) -> None:
        save = not self.profile_publication.busy and not self._group_save_deferred
        changed = self.user_groups.sync_chatter_record(
            self.chatter_history,
            user_id,
            observed_bot=observed_bot,
            save=save,
        )
        if not save and changed:
            self._group_save_deferred = True

    def _sync_all_observed_user_groups(self) -> None:
        save = not self.profile_publication.busy and not self._group_save_deferred
        if self.user_groups.sync_all_chatter_records(self.chatter_history, save=save) and not save:
            self._group_save_deferred = True

    def _run_moderation_action(
        self,
        action: str,
        user_id: str,
        user_name: str,
        *,
        message_id: str = "",
        duration: int | None = None,
    ) -> None:
        reason = ""
        if action == "ban":
            reason, accepted = QInputDialog.getText(
                self,
                f"Ban {user_name}",
                "Reason (optional):",
            )
            if not accepted:
                return
        labels = {
            "timeout": f"timeout {user_name}",
            "ban": f"ban {user_name}",
            "unban": f"remove the ban or timeout for {user_name}",
            "delete_message": f"delete {user_name}'s message",
        }
        answer = QMessageBox.question(
            self,
            "Confirm Twitch moderation",
            f"Are you sure you want to {labels[action]}?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self.twitch_service.moderate_user(
            action,
            user_id,
            message_id=message_id,
            duration=duration,
            reason=reason,
        ):
            if action == "delete_message" and message_id:
                self.ui.twitchChatOutput.mark_deleted(message_id)
            self.statusBar().showMessage(
                f"Twitch moderation completed for {user_name}.",
                5000,
            )

    def _refresh_session_history(self) -> None:
        if not hasattr(self, "analytics_sessions_table"):
            return
        current = self.session_store.current
        if current is None:
            self.session_summary_label.setText("No active stream session")
        else:
            self.session_summary_label.setText(
                "Live session: "
                f"{current.peak_viewers:,} peak viewers, "
                f"{current.messages:,} messages, "
                f"{current.follows:,} follows, "
                f"{current.subscriptions:,} subscriptions"
            )
        self._refresh_analytics()

    def _analytics_snapshot(self) -> AnalyticsSnapshot:
        days = self.analytics_range_combo.currentData()
        return build_analytics(
            self.session_store.sessions,
            self.chatter_history.records.values(),
            int(days) if days is not None else None,
        )

    def _refresh_analytics(self) -> None:
        if not hasattr(self, "analytics_sessions_table"):
            return
        snapshot = self._analytics_snapshot()
        values = {
            "sessions": f"{snapshot.session_count:,}",
            "hours": f"{snapshot.total_hours:,.1f}",
            "average_peak": f"{snapshot.average_peak_viewers:,.1f}",
            "highest_peak": f"{snapshot.highest_peak_viewers:,}",
            "messages": f"{snapshot.total_messages:,}",
            "messages_hour": f"{snapshot.messages_per_hour:,.1f}",
            "follows": f"{snapshot.follows:,}",
            "subscriptions": f"{snapshot.subscriptions:,}",
            "cheers": f"{snapshot.cheers:,}",
            "raids": f"{snapshot.raids:,}",
            "known_viewers": f"{snapshot.known_viewers:,}",
            "returning_viewers": f"{snapshot.returning_viewers:,}",
            "new_viewers": f"{snapshot.new_viewers:,}",
            "regular_viewers": f"{snapshot.regular_viewers:,}",
        }
        for key, value in values.items():
            self.analytics_labels[key].setText(value)
        self.analytics_sessions_table.setRowCount(len(snapshot.sessions))
        for row, session in enumerate(snapshot.sessions):
            try:
                started = datetime.fromisoformat(session.started_at)
                ended = datetime.fromisoformat(session.ended_at)
                duration_seconds = max(int((ended - started).total_seconds()), 0)
                started_text = started.astimezone().strftime("%b %d, %Y %H:%M")
                duration_text = self._session_duration_text(duration_seconds)
            except ValueError:
                started_text = session.started_at
                duration_text = "--"
            row_values = (
                started_text,
                duration_text,
                f"{session.peak_viewers:,}",
                f"{session.messages:,}",
                f"{session.follows:,}",
                f"{session.subscriptions:,}",
                f"{session.cheers:,}",
                f"{session.raids:,}",
            )
            for column, value in enumerate(row_values):
                self.analytics_sessions_table.setItem(
                    row,
                    column,
                    QTableWidgetItem(value),
                )
        self.analytics_viewers_table.setRowCount(len(snapshot.top_viewers))
        for row, viewer in enumerate(snapshot.top_viewers):
            row_values = (
                viewer.user_name,
                f"{viewer.messages:,}",
                f"{viewer.active_days:,}",
                self._format_memory_timestamp(viewer.first_seen),
                self._format_memory_timestamp(viewer.last_seen),
            )
            for column, value in enumerate(row_values):
                self.analytics_viewers_table.setItem(
                    row,
                    column,
                    QTableWidgetItem(value),
                )

    @Slot()
    def _export_analytics_csv(self) -> None:
        filename, _selected_filter = QFileDialog.getSaveFileName(
            self,
            "Export Stream Analytics",
            "streamhouse-hub-stream-analytics.csv",
            "CSV files (*.csv)",
        )
        if not filename:
            return
        snapshot = self._analytics_snapshot()
        with Path(filename).open("w", encoding="utf-8", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(
                ("started_at", "ended_at", "peak_viewers", "messages", "follows", "subscriptions", "cheers", "raids")
            )
            for session in snapshot.sessions:
                writer.writerow(
                    (
                        session.started_at,
                        session.ended_at,
                        session.peak_viewers,
                        session.messages,
                        session.follows,
                        session.subscriptions,
                        session.cheers,
                        session.raids,
                    )
                )
            writer.writerow(())
            writer.writerow(
                ("viewer", "messages", "active_days", "first_seen", "last_seen")
            )
            for viewer in snapshot.top_viewers:
                writer.writerow(
                    (
                        viewer.user_name,
                        viewer.messages,
                        viewer.active_days,
                        viewer.first_seen,
                        viewer.last_seen,
                    )
                )

    @Slot()
    def _export_analytics_json(self) -> None:
        filename, _selected_filter = QFileDialog.getSaveFileName(
            self,
            "Export Stream Analytics",
            "streamhouse-hub-stream-analytics.json",
            "JSON files (*.json)",
        )
        if not filename:
            return
        snapshot = self._analytics_snapshot()
        payload = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "range_days": self.analytics_range_combo.currentData(),
            "summary": {
                "session_count": snapshot.session_count,
                "total_hours": snapshot.total_hours,
                "average_peak_viewers": snapshot.average_peak_viewers,
                "highest_peak_viewers": snapshot.highest_peak_viewers,
                "total_messages": snapshot.total_messages,
                "messages_per_hour": snapshot.messages_per_hour,
                "follows": snapshot.follows,
                "subscriptions": snapshot.subscriptions,
                "cheers": snapshot.cheers,
                "raids": snapshot.raids,
                "known_viewers": snapshot.known_viewers,
                "new_viewers": snapshot.new_viewers,
                "returning_viewers": snapshot.returning_viewers,
                "regular_viewers": snapshot.regular_viewers,
            },
            "sessions": [asdict(session) for session in snapshot.sessions],
            "top_viewers": [
                asdict(viewer) for viewer in snapshot.top_viewers
            ],
        }
        Path(filename).write_text(
            json.dumps(payload, indent=2),
            encoding="utf-8",
        )

    @Slot()
    def _apply_analytics_retention(self) -> None:
        removed = self.session_store.prune(
            self.analytics_retention_spin.value()
        )
        self._refresh_session_history()
        self.statusBar().showMessage(
            f"Session retention applied; removed {removed} old session(s).",
            8000,
        )

    @Slot(int, str)
    def _channel_snapshot_failed(
        self,
        request_id: int,
        message: str,
    ) -> None:
        if self._shutting_down or request_id != self.channel_snapshot_request_id:
            return
        self.channel_snapshot_in_flight = False
        if self._snapshot_ads_identity is not None and not self._snapshot_ad_identity_is_current():
            return
        if not self.ads_action_in_flight and self._snapshot_ad_identity_is_current():
            self._apply_ad_schedule(
                None, error=redact_secret_text(message),
                expected_revision=self._snapshot_ads_revision,
            )
            self._update_stream_overview_clock()
        self.twitch_health.channel_snapshot_failed(message)
        self._refresh_twitch_health()
        if "401" in message and self.twitch_auth.recover_unauthorized():
            Logger.info(
                "Recovering Twitch login after channel API authorization failed.",
                source="TWITCH",
            )
            return
        Logger.warning(
            f"Could not refresh channel snapshot: {message}",
            source="TWITCH",
        )

    @Slot()
    def _retry_twitch_health(self) -> None:
        self.channel_snapshot_warning_cache.clear()
        self.twitch_auth.maintain()
        self.refresh_channel_snapshot()
        self.statusBar().showMessage("Retrying Twitch services...", 5000)

    def _refresh_twitch_health(
        self,
        *,
        connection_state: TwitchConnectionState | None = None,
    ) -> None:
        broadcaster_state = self._last_twitch_auth_state
        bot_state = self._last_twitch_bot_auth_state
        broadcaster_missing = (
            self.twitch_auth.missing_scopes(set(TWITCH_SCOPES))
            if broadcaster_state is TwitchAuthState.SIGNED_IN
            else set()
        )
        bot_missing = (
            self.twitch_bot_auth.missing_scopes(set(TWITCH_BOT_SCOPES))
            if bot_state is TwitchAuthState.SIGNED_IN
            else set()
        )
        self.dashboard_page.update_twitch(
            broadcaster_state,
            connection_state or self.twitch_service.state,
            broadcaster_missing_scopes=broadcaster_missing,
            bot_auth_state=bot_state,
            bot_missing_scopes=bot_missing,
        )
        if not hasattr(self, "health_auth_label"):
            return
        self.health_auth_label.setText(
            self._twitch_auth_health_text(broadcaster_state, broadcaster_missing)
        )
        self.health_bot_auth_label.setText(
            self._twitch_auth_health_text(bot_state, bot_missing)
        )
        effective_connection_state = connection_state or self.twitch_service.state
        if effective_connection_state is TwitchConnectionState.CONNECTED:
            operational_state = "Connected"
        elif effective_connection_state is TwitchConnectionState.CONNECTING:
            operational_state = "Connecting"
        elif effective_connection_state is TwitchConnectionState.RECONNECTING:
            operational_state = "Reconnecting"
        elif broadcaster_state is not TwitchAuthState.SIGNED_IN:
            operational_state = "Needs Authorization"
        elif broadcaster_missing or bot_missing:
            operational_state = "Missing Scope"
        elif effective_connection_state is TwitchConnectionState.ERROR:
            operational_state = "Error"
        else:
            operational_state = "Disconnected"
        self.health_chat_label.setText(operational_state)
        self.health_eventsub_label.setText(operational_state)
        token = self.twitch_auth.token
        if token is None or not isinstance(token.expires_at, (int, float)):
            self.health_token_label.setText("Not available")
        else:
            expires = datetime.fromtimestamp(
                token.expires_at,
                timezone.utc,
            )
            remaining = max(
                int((expires - datetime.now(timezone.utc)).total_seconds()),
                0,
            )
            self.health_token_label.setText(
                f"{remaining // 60} minutes ({expires.astimezone():%H:%M})"
            )
        self.health_channel_snapshot_label.setText(
            TwitchHealth.elapsed_text(
                self.twitch_health.last_channel_snapshot_success
            )
        )
        missing = sorted(broadcaster_missing | bot_missing)
        missing_details = []
        if broadcaster_state is not TwitchAuthState.SIGNED_IN:
            self.health_permissions_label.setText("Needs Authorization")
            missing_details.append(
                "Sign in with the Main / Broadcaster Account to check scopes."
            )
        elif not missing:
            self.health_permissions_label.setText("Ready")
        elif len(missing) == 1:
            self.health_permissions_label.setText("Missing Scope")
        else:
            self.health_permissions_label.setText(
                f"Missing Scopes ({len(missing)})"
            )
        if broadcaster_missing:
            missing_details.append(
                "Broadcaster: " + ", ".join(sorted(broadcaster_missing))
            )
        if bot_missing:
            missing_details.append("Bot: " + ", ".join(sorted(bot_missing)))
        self.health_permissions_label.setToolTip("\n".join(missing_details))
        self.health_error_label.setText(
            self.twitch_health.last_channel_snapshot_error or "None"
        )

    @staticmethod
    def _twitch_auth_health_text(
        state: TwitchAuthState,
        missing_scopes: set[str],
    ) -> str:
        if state is TwitchAuthState.SIGNED_IN:
            return "Needs Authorization" if missing_scopes else "Connected"
        if state is TwitchAuthState.WAITING:
            return "Authorizing"
        if state is TwitchAuthState.ERROR:
            return "Needs Authorization"
        if state is TwitchAuthState.UNAVAILABLE:
            return "Unavailable"
        return "Disconnected"

    @Slot()
    def _save_chatter_history(self) -> bool:
        if self.profile_publication.busy:
            # The periodic save will run again; do not wait on publication I/O from Qt.
            return True
        succeeded = True
        try:
            self.chatter_history.save()
        except OSError as error:
            succeeded = False
            Logger.error(
                f"Could not save Twitch chatter history: {error}",
                source="TWITCH",
            )
        if succeeded and self._group_save_deferred:
            try:
                self.user_groups.save_synced_memberships()
            except OSError as error:
                succeeded = False
                Logger.error(f"Could not save observed viewer groups: {error}", source="TWITCH")
            else:
                self._group_save_deferred = False
        try:
            self.session_store.save()
        except OSError as error:
            succeeded = False
            Logger.error(
                f"Could not save Twitch stream sessions: {error}",
                source="TWITCH",
            )
        try:
            self.activity_history.flush_pending()
        except OSError as error:
            succeeded = False
            Logger.error(f"Could not save pending Twitch activity: {error}", source="TWITCH")
        return succeeded

    @Slot()
    def run_commercial(self) -> None:
        self._update_ad_control_state()
        if self._shutting_down or not self.run_ad_button.isEnabled():
            return
        duration = int(self.ad_length_combo.currentData())
        if self.settings.twitch_last_ad_duration != duration:
            self.settings.twitch_last_ad_duration = duration
            try:
                self.settings_store.save(self.settings)
            except OSError as error:
                Logger.warning(
                    f"Could not save the last ad duration: {error}",
                    source="SETTINGS",
                )
        service = self.ads_service
        state = service.state
        self._start_ads_action(
            "commercial", lambda: service.run_commercial(duration, expected_state=state)
        )

    @Slot()
    def _ad_duration_changed(self) -> None:
        duration = int(self.ad_length_combo.currentData() or 180)
        if self.settings.twitch_last_ad_duration == duration:
            return
        self.settings.twitch_last_ad_duration = duration
        try:
            self.settings_store.save(self.settings)
        except OSError as error:
            Logger.warning(
                f"Could not save the last ad duration: {error}",
                source="SETTINGS",
            )

    @Slot()
    def snooze_next_ad(self) -> None:
        self._update_ad_control_state()
        if self._shutting_down or not self.snooze_ad_button.isEnabled():
            return
        service = self.ads_service
        state = service.state
        self._start_ads_action("snooze", lambda: service.snooze(expected_state=state))

    def _start_ads_action(self, action: str, operation) -> None:
        if self._shutting_down or self.ads_action_in_flight:
            return
        self.ads_action_in_flight = True
        service = self.ads_service
        auth = self.twitch_auth
        action_token = auth.token
        action_state = self._ads_action_state = service.state

        def run_for_current_account() -> dict:
            if service.state is not action_state or auth.token is not action_token:
                raise ValueError("Twitch authentication changed before the ad request.")
            return operation()

        self._update_ad_control_state()
        worker = AdsActionWorker(action, run_for_current_account)
        self._ads_workers.add(worker)
        worker.signals.completed.connect(self._ads_action_completed)
        worker.signals.failed.connect(self._ads_action_failed)
        self.ads_thread_pool.start(worker)

    def _finish_ads_action(self) -> bool:
        self._ads_workers.clear()
        self.ads_action_in_flight = False
        action_state, self._ads_action_state = self._ads_action_state, None
        if self._shutting_down:
            return False
        if action_state is not self.ads_service.state:
            self._update_ad_control_state()
            return False
        return True

    @Slot(str, object)
    def _ads_action_completed(self, action: str, result: object) -> None:
        if not self._finish_ads_action():
            return
        self.channel_snapshot_request_id += 1
        self.channel_snapshot_in_flight = False
        payload = result if isinstance(result, dict) else {}
        if action == "commercial":
            self.statusBar().showMessage(
                redact_secret_text(str(payload.get("message") or "Commercial started.")), 8000
            )
            QTimer.singleShot(1_000, self, self.refresh_channel_snapshot)
        else:
            self.statusBar().showMessage("Next ad snoozed.", 8000)
            self.refresh_channel_snapshot()
        self._update_stream_overview_clock()

    @Slot(str, str)
    def _ads_action_failed(self, action: str, error: str) -> None:
        if not self._finish_ads_action():
            return
        label = "start commercial" if action == "commercial" else "snooze ad"
        issue = self.ads_service.state.write_failure
        failure = issue if issue and issue.action == action else None
        message = (
            failure.message if failure and failure.unknown
            else f"Could not {label}: {redact_secret_text(error)}"
        )
        if failure:
            # Replace any pre-failure GET with one issued at the new revision.
            # This refresh is read-only; never replay an ad POST.
            self.channel_snapshot_request_id += 1
            self.channel_snapshot_in_flight = False
            self.refresh_channel_snapshot()
            self._update_stream_overview_clock()
        self.handle_twitch_error(message)
        self.ad_detail_label.setText(message)
        self.statusBar().showMessage(message, 12_000)
        Logger.warning(message, source="TWITCH")
        self._update_ad_control_state()

    @Slot()
    def show_settings(self) -> None:
        self.ui.mainStack.setCurrentWidget(self.settings_container)
        self.ui.settingsButton.setChecked(True)

    @Slot()
    def test_info_log(self) -> None:
        Logger.info("Developer test information message.", source="DEV")

    @Slot()
    def test_warning_log(self) -> None:
        Logger.warning("Developer test warning message.", source="DEV")

    @Slot()
    def test_error_log(self) -> None:
        Logger.error("Developer test error message.", source="DEV")

    @Slot()
    def save_settings(self) -> None:
        settings = self._settings_from_controls()

        try:
            self.settings_store.save(settings)
        except OSError as error:
            self.ui.settingsStatusLabel.setText(
                f"Could not save settings: {error}"
            )
            Logger.error(
                f"Could not save settings: {error}",
                source="SETTINGS",
            )
            return

        self.settings = settings
        self.last_ai_settings_saved = False
        try:
            if self.ai_lifecycle.state is not AIConnectionState.READY:
                raise RuntimeError("Streamhouse AI is not connected")
            StreamhouseAIClient(
                self.ai_lifecycle.endpoint,
                timeout=7.0,
            ).update_settings(
                {
                    "ollama_endpoint": settings.local_ai_endpoint,
                    "model": settings.local_ai_model,
                    "personality": settings.ai_personality,
                    "allow_mild_profanity": settings.ai_allow_mild_profanity,
                    "allow_strong_profanity": settings.ai_allow_strong_profanity,
                }
            )
            self.last_ai_settings_saved = True
        except (OSError, RuntimeError) as error:
            if isinstance(error, OSError):
                self.ai_lifecycle.transport_failed(error)
            Logger.info(
                f"Streamhouse AI settings will sync when it is available: {error}",
                source="AI",
            )
        self._apply_settings(settings)
        self.ui.settingsStatusLabel.setText("Settings saved.")
        Logger.info("Application settings saved.", source="SETTINGS")

    @Slot()
    def reset_settings(self) -> None:
        self._settings_to_controls(AppSettings())
        self.ui.settingsStatusLabel.setText(
            "Defaults restored. Select Save Settings to apply them."
        )

    @Slot()
    def _create_automatic_backup(self) -> None:
        if self._shutting_down or self.restore_on_exit is not None:
            return
        self._start_backup_job(
            lambda: self.release_controller.automatic_backup(
                enabled=self.settings.automatic_backups_enabled
            ),
            self._automatic_backup_finished,
            quiet=True,
        )

    @Slot()
    def _create_manual_backup(self) -> None:
        dialog = BackupSelectionDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        preset = dialog.preset()
        components = dialog.selected_components()
        self.release_tools_status.setText("Preparing backup summary…")
        self._start_backup_job(
            lambda: self.release_controller.summarize_backup(preset, components),
            lambda summary: self._confirm_manual_backup(
                preset, components, summary
            ),
        )

    def _confirm_manual_backup(self, preset, components, summary: object) -> None:
        counts = "\n".join(
            f"{name.replace('_', ' ').title()}: {value}"
            for name, value in summary.counts.items()
        )
        included = ", ".join(
            item.value.replace("_", " ") for item in summary.components
        )
        if QMessageBox.question(
            self,
            "Create Streamhouse Backup?",
            f"Included components:\n{included}\n\n"
            f"Safe item counts:\n{counts or 'No counted records'}\n\n"
            "Credentials and chat/message history are never included.",
        ) is not QMessageBox.StandardButton.Yes:
            self.release_tools_status.setText("Backup cancelled.")
            return
        self.release_tools_status.setText("Creating backup…")
        self._start_backup_job(
            lambda: self.release_controller.create_backup(preset, components),
            self._manual_backup_finished,
        )

    @Slot()
    def _choose_restore_backup(self) -> None:
        archive, _selected_filter = QFileDialog.getOpenFileName(
            self,
            "Choose Streamhouse Backup",
            str(self.release_controller.backup_directory),
            "Streamhouse Backup (*.streamhousebackup)",
        )
        if not archive:
            return
        path = Path(archive)
        self.release_tools_status.setText("Validating backup…")
        self._start_backup_job(
            lambda: self.release_controller.inspect_backup(path),
            self._restore_inspected,
        )

    def _restore_inspected(self, inspection: object) -> None:
        if bound_inventory_for(self.data_root) is None:
            self.release_tools_status.setText("Restore requires the active, exclusively owned Hub profile.")
            return
        dialog = RestoreSelectionDialog(inspection, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self.release_tools_status.setText("Restore cancelled.")
            return
        components = dialog.selected_components()
        names = ", ".join(
            component.value.replace("_", " ") for component in components
        )
        if QMessageBox.question(
            self,
            "Replace Selected Hub Data?",
            "The following current data will be replaced:\n\n"
            f"{names}\n\n"
            "Hub will close, finish saving the active profile, and create a safety backup. "
            "Reopen Hub to apply the queued restore. Continue?",
        ) is not QMessageBox.StandardButton.Yes:
            self.release_tools_status.setText("Restore cancelled.")
            return
        self.release_tools_status.setText("Closing Hub to prepare Restore…")
        active_stream_id = (
            self.current_memory_stream_id if self.stream_is_live else ""
        )
        self.restore_on_exit = RestoreOnExit(inspection.archive, components, active_stream_id)
        self.close()

    def _start_backup_job(self, operation, completed, *, quiet: bool = False) -> None:
        worker = BackupJob(operation)
        self._backup_workers.add(worker)
        for button in (
            self.create_backup_button,
            self.restore_backup_button,
            self.open_backup_folder_button,
        ):
            button.setEnabled(False)

        def finish(result: object) -> None:
            self._backup_workers.discard(worker)
            if self._shutting_down:
                return
            self._set_backup_actions_enabled(True)
            completed(result)

        def fail(message: str) -> None:
            self._backup_workers.discard(worker)
            if self._shutting_down:
                return
            self._set_backup_actions_enabled(True)
            if quiet:
                Logger.warning(
                    f"Automatic backup failed: {message}", source="DATA"
                )
            else:
                self.release_tools_status.setText(
                    f"Backup operation failed: {message}"
                )

        worker.signals.completed.connect(finish)
        worker.signals.failed.connect(fail)
        self.backup_thread_pool.start(worker)

    def _set_backup_actions_enabled(self, enabled: bool) -> None:
        self.create_backup_button.setEnabled(enabled)
        self.restore_backup_button.setEnabled(enabled)
        self.open_backup_folder_button.setEnabled(enabled)

    def _automatic_backup_finished(self, archive: object) -> None:
        if archive is not None:
            Logger.info(
                f"Created automatic backup: {Path(archive).name}",
                source="DATA",
            )

    def _manual_backup_finished(self, archive: object) -> None:
        self.release_tools_status.setText(f"Backup created: {archive}")

    @Slot()
    def _open_backup_folder(self) -> None:
        directory = self.release_controller.backup_directory
        directory.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    @Slot()
    def _open_user_data_folder(self) -> None:
        try:
            self.data_root.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            Logger.warning(
                f"Could not create the Hub user-data directory: {error}",
                source="DATA",
            )
            QMessageBox.warning(
                self,
                "User Data Folder",
                "Streamhouse Hub could not open its User Data Folder.",
            )
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.data_root))):
            Logger.warning(
                "Windows did not open the Hub user-data directory.",
                source="DATA",
            )
            QMessageBox.warning(
                self,
                "User Data Folder",
                "Streamhouse Hub could not open its User Data Folder.",
            )
            return
        self.statusBar().showMessage("Opened User Data Folder.", 8_000)

    @Slot()
    @Slot()
    def _create_support_bundle(self) -> None:
        if self.diagnostics_service is None:
            return
        try:
            destination = self.diagnostics_service.create_support_bundle()
        except OSError as error:
            Logger.warning(f"Could not create Support Bundle: {error}", source="SUPPORT")
            QMessageBox.warning(self, "Support Bundle", f"Support Bundle failed: {error}")
            return
        self.statusBar().showMessage(f"Support Bundle created: {destination}", 15_000)
        if QMessageBox.question(
            self,
            "Support Bundle Created",
            f"Created:\n{destination}\n\nOpen its folder now?",
        ) is QMessageBox.StandardButton.Yes:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(destination.parent)))

    @Slot()
    def _copy_diagnostic_summary(self) -> None:
        if self.diagnostics_service is None:
            return
        QApplication.clipboard().setText(
            self.diagnostics_service.diagnostic_summary()
        )
        self.statusBar().showMessage("Diagnostic Summary copied.", 8_000)

    @Slot()
    def _report_bug(self) -> None:
        QDesktopServices.openUrl(QUrl(f"{ISSUE_TRACKER_URL}/new?title=%5BBug%5D%20"))
        self.statusBar().showMessage(
            "If you created a Support Bundle, attach it to the GitHub issue.",
            12_000,
        )

    @Slot()
    def _open_logs_folder(self) -> None:
        if self.diagnostics_service is not None:
            QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(self.diagnostics_service.logs_directory))
            )

    def _diagnostic_state(self) -> dict[str, object]:
        displays = []
        for screen in QApplication.screens():
            geometry = screen.geometry()
            available = screen.availableGeometry()
            displays.append(
                {
                    "name": screen.name(),
                    "resolution": f"{geometry.width()}x{geometry.height()}",
                    "available": f"{available.width()}x{available.height()}",
                    "device_pixel_ratio": screen.devicePixelRatio(),
                    "primary": screen is QApplication.primaryScreen(),
                }
            )
        return {
            "displays": {"count": len(displays), "details": displays},
            "twitch": {
                "broadcaster_auth": self._last_twitch_auth_state.value,
                "bot_auth": self._last_twitch_bot_auth_state.value,
                "connection": self.twitch_health.connection_state,
                "chat": self.twitch_service.state.value,
                "eventsub": self.twitch_health.eventsub_state,
                "missing_scope_count": len(self.twitch_health.missing_scopes),
            },
            "modules": {
                status.module_id: {
                    "enabled": status.enabled,
                    "state": status.lifecycle.value,
                    "restart_required": status.restart_required,
                }
                for status in self.module_registry.statuses()
            },
            "music_player": {
                "connected": self.music_player_service.connected,
                "state": self.music_player_service.connection_state.value,
                "protocol": MUSIC_PROTOCOL_VERSION,
                "capability_count": len(self.music_player_service.capabilities),
            },
            "automation": {
                "routines": len(self.twitch_command_trigger_store.routine_store.routines),
                "triggers": (
                    len(self.twitch_command_trigger_store.triggers)
                    + len(self.twitch_event_trigger_store.triggers)
                    + len(self.core_trigger_store.triggers)
                    + sum(
                        len(getattr(provider.store, "triggers", ()))
                        for provider in self.trigger_provider_registry.contributions()
                    )
                    + len(self.music_trigger_store.triggers)
                ),
                "commands": len(self.twitch_command_trigger_store.triggers),
                "queues": len(self.automation_queue_store.queues),
                "counters": len(self.counter_service.list_counters()),
                "default_queue": bool(self.automation_queue_store.default()),
                "running_queues": len(self.automation_queue_manager.current),
            },
            "storage_schemas": {
                "routines": self.twitch_command_trigger_store.routine_store.VERSION,
                "commands": self.twitch_command_trigger_store.VERSION,
                "event_triggers": self.twitch_event_trigger_store.VERSION,
                "core_triggers": self.core_trigger_store.VERSION,
                **{
                    f"{provider.provider_id}_triggers": getattr(
                        provider.store,
                        "VERSION",
                        0,
                    )
                    for provider in self.trigger_provider_registry.contributions()
                },
                "music_triggers": self.music_trigger_store.VERSION,
                "queues": self.automation_queue_store.VERSION,
                "chatter": self.chatter_history.VERSION,
                "first_message": self.twitch_event_trigger_store.FIRST_MESSAGE_STATE_VERSION,
            },
            "window": {
                "geometry": (
                    f"{self.width()}x{self.height()}+{self.x()}+{self.y()}"
                ),
                "maximized": self.isMaximized(),
            },
        }

    @Slot(bool)
    def _profile_publication_busy(self, busy: bool) -> None:
        self.centralWidget().setEnabled(not busy)
        if not busy:
            self.twitch_event_trigger_store.flush_deferred_first_message()
            self.core_if_trigger_runtime.resume_profile_reads()
            if self._counter_refresh_deferred:
                self._refresh_counters_page()
            self.automation_task_dispatcher.resume_delivery()

    @Slot()
    def _profile_publication_failed(self) -> None:
        inventory = bound_inventory_for(self.data_root)
        if inventory is not None and inventory.recovery_required:
            Logger.error("Profile publication was interrupted. Reopen Hub for recovery.", source="DATA")
            self.close()

    def finish_profile_publication(self) -> None:
        """Drain Qt ownership handoff before any last save and profile unlock."""
        self.profile_publication.finish_after_event_loop()
        if self._shutting_down:
            return
        self.automation_page.queue_timer.stop()
        self.automation_queue_manager.clear_all_pending("Hub is shutting down.")
        self.automation_queue_manager.cancel_all_current("Hub is shutting down.")
        self.automation_task_dispatcher.shutdown()
        inventory = bound_inventory_for(self.data_root)
        if inventory is not None and inventory.recovery_required:
            self.persistence_shutdown_ok = False
            return
        self.twitch_event_trigger_store.flush_deferred_first_message()
        if not self._save_chatter_history():
            self.persistence_shutdown_ok = False

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.profile_publication.defer_close():
            event.ignore()
            return
        self._shutting_down = True
        inventory = bound_inventory_for(self.data_root)
        recover_on_open = inventory is not None and inventory.recovery_required
        self.twitch_manual_chat.shutdown()
        self.ads_service.set_channel_live(False)
        self.custom_event_dispatcher.stop()
        self.system_trigger_runtime.stop()
        self.daily_memory_timer.stop()
        self.chatter_history_save_timer.stop()
        self._memory_viewer_refresh_timer.stop()
        self.counter_service.unsubscribe_changes(self._counter_change_callback)
        self.custom_variable_store.unsubscribe_changes(
            self._custom_variable_change_callback
        )
        self.activity_age_timer.stop()
        self._activity_rows.clear()
        self.local_integration.shutdown()
        self.music_player_service.shutdown()
        self.chat_user_page.shutdown()
        self.raid_page.shutdown()
        self.engagement_page.shutdown()
        self.timers_page.shutdown()
        self.automation_timer_scheduler.shutdown()
        self.core_if_trigger_runtime.stop()
        self.automation_page.queue_timer.stop()
        discarded_pending = self.automation_queue_manager.clear_all_pending("Hub is shutting down.")
        self.automation_queue_manager.cancel_all_current(
            "Hub is shutting down."
        )
        self.automation_task_dispatcher.retire_waiters()
        self.wait_task.cancel_all()
        try:
            self.play_audio_task.stop_all()
        except RuntimeError:
            Logger.warning("Hub could not stop all active audio on shutdown.", source="AUTOMATION")
        try:
            if not self._core_closing_fired and not recover_on_open:
                self._core_closing_fired = True
                self._fire_core_automation_event("application.closing")
        finally:
            self.automation_task_dispatcher.shutdown()
        discarded_pending += self.automation_queue_manager.clear_all_pending("Hub is shutting down.")
        if discarded_pending:
            Logger.info(
                f"Cancelled {discarded_pending} pending Automation execution(s) on shutdown.",
                source="AUTOMATION",
            )
        self.module_registry.stop_started()
        if not recover_on_open:
            self.twitch_event_trigger_store.flush_deferred_first_message()
            self.window_state_store.save(self)
        if recover_on_open or not self._save_chatter_history():
            self.persistence_shutdown_ok = False
        self.ai_test_report_flush_timer.stop()
        try:
            self.test_report_store.save()
        except OSError as error:
            Logger.warning(
                f"Could not save anonymous AI test diagnostics: {error}",
                source="AI",
            )
        self.channel_snapshot_request_id += 1
        self.channel_snapshot_thread_pool.clear()
        self.channel_snapshot_thread_pool.waitForDone(2_000)
        self.backup_thread_pool.clear()
        if self.backup_thread_pool.waitForDone(5_000):
            self._backup_workers.clear()
        self.slash_action_thread_pool.clear()
        if self.slash_action_thread_pool.waitForDone(2_000):
            self._slash_action_workers.clear()
        self.ads_thread_pool.clear()
        if self.ads_thread_pool.waitForDone(2_000):
            self._ads_workers.clear()
        self.ai_health_pool.clear()
        self.ai_health_pool.waitForDone(2_000)
        self.channel_points_page.shutdown()
        self.soundboard_server.stop()
        self.soundboard_relay_client.disconnect_relay()
        self.memory_reasoning_thread_pool.clear()
        self.memory_reasoning_thread_pool.waitForDone(2_000)
        self.memory_message_buffers.clear()
        self.response_decision_thread_pool.clear()
        self.response_decision_thread_pool.waitForDone(2_000)
        self.response_decision_queue.clear()
        self.recent_ai_chat.clear()
        Events.unsubscribe(
            "twitch_status_changed",
            self.twitch_bridge.handle_status_changed,
        )
        Events.unsubscribe(
            "twitch_message_received",
            self.twitch_bridge.handle_message_received,
        )
        Events.unsubscribe(
            "twitch_error",
            self.twitch_bridge.handle_error,
        )
        Events.unsubscribe(
            "twitch_event_received",
            self.twitch_bridge.handle_diagnostic,
        )
        Events.unsubscribe(
            "twitch_auth_changed",
            self.twitch_bridge.handle_auth_changed,
        )
        Events.unsubscribe(
            "twitch_bot_auth_changed",
            self.twitch_bridge.handle_bot_auth_changed,
        )
        Events.unsubscribe(
            "twitch_notice_received",
            self.twitch_bridge.handle_notice_received,
        )
        Events.unsubscribe(
            "twitch_event",
            self.twitch_bridge.handle_activity_received,
        )
        Events.unsubscribe(
            "twitch_transport_health_changed",
            self.twitch_bridge.handle_transport_health_changed,
        )
        Logger.remove_handler(self.log_handler)
        super().closeEvent(event)
