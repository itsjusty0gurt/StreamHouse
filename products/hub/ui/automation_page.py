from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
from uuid import uuid4

from PySide6.QtCore import QByteArray, QMimeData, QPoint, QTimer, Qt, Signal
from PySide6.QtGui import QDrag, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QKeySequenceEdit,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from products.hub.ui.run_history_variables import RunHistoryVariableInspector
from products.hub.automation.models import (
    DEFAULT_AUTOMATION_QUEUE_ID,
    END_ROUTINE_ACTION,
    AutomationExecutionResult,
    RoutineExecutionResult,
    TaskDefinition,
    TriggerEvent,
)
from products.hub.core.diagnostics import redact_sensitive_text
from shared.streamhouse_runtime.logger import Logger
from products.hub.automation.core_triggers import (
    CORE_TRIGGER_TYPES,
    IF_TRIGGER_FIRING_MODES,
    TIMER_MODES,
    TIMER_UNIT_LABELS,
    CoreAutomationTrigger,
    CoreTriggerStore,
    normalize_custom_event_name,
)
from products.hub.automation.routines import RoutineDefinition, RoutineStore
from products.hub.automation.http_request_task import HTTP_METHODS, validate_http_config
from products.hub.automation.keyboard_press_task import shortcut_keys
from products.hub.automation.system_trigger_config import SYSTEM_TRIGGER_TYPES, system_trigger_summary
from products.hub.ui.system_trigger_dialog import SystemTriggerDialog, single_shortcut_editor
from products.hub.automation.conditions import (
    condition_definitions,
    primary_condition_subject,
)
from products.hub.automation.service import AutomationService
from products.hub.automation.tasks import TaskRegistry
from products.hub.automation.task_catalog import VARIABLE_INPUT_FIELDS
from products.hub.automation.task_config import (
    COUNTER_SCOPE_OPTIONS,
    COUNTER_TASK_TYPES,
    normalize_task_config,
)
from products.hub.automation.variable_registry import (
    VariableAvailability,
    VariableRegistry,
)
from products.hub.automation.core_tasks import CORE_TASK_LABELS, PlayAudioTask
from products.hub.automation.variable_tasks import (
    VARIABLE_MANAGEMENT_TASK_TYPES,
    VARIABLE_TASK_LABELS,
)
from products.hub.automation.logic_tasks import (
    COMPARISON_CHOICES,
    IF_COMPARISON_CHOICES,
    IF_UNARY_OPERATORS,
    LOGIC_TASK_LABELS,
    UNARY_OPERATORS,
    comparison_choices_for_type,
)
from products.hub.automation.music_tasks import MUSIC_TASK_LABELS
from products.hub.integrations.music_triggers import (
    MUSIC_TRIGGER_TYPES,
    MusicAutomationTrigger,
    MusicTriggerStore,
)
from products.hub.automation.file_tasks import FILE_TASK_TYPES
from products.hub.automation.queues import (
    DEFAULT_PENDING_LIMIT,
    OVERFLOW_POLICIES,
    AutomationQueueDefinition,
    AutomationQueueManager,
    AutomationQueueStore,
)
from products.hub.counters.service import CounterService
from products.hub.counters.tasks import COUNTER_TASK_LABELS
from products.hub.automation.transfer import (
    export_routine, import_routine, publish_automation_edit, publish_routine_deletion, reserve_provider_edit,
    reserve_routine_import, validate_import,
)
from products.hub.automation.variable_outputs import (
    generated_output_definitions,
    output_config_key,
    output_id,
    task_output_definitions,
)
from products.hub.automation.variable_registry import (
    PLACEHOLDER_PATTERN,
    VariableDefinition,
    validate_variable_name,
)
from products.hub.obs_service.tasks import OBS_TASK_LABELS
from products.hub.obs_service.service import ObsWebSocketService
from products.hub.obs_service.triggers import (
    OBS_TRIGGER_FILTER_DEFINITIONS,
    OBS_TRIGGER_TYPES,
    ObsAutomationTrigger,
    ObsTriggerFilterDefinition,
    ObsTriggerStore,
)
from products.hub.modules import AutomationSubpageRegistry, TriggerProviderRegistry
from products.hub.soundboard.store import SoundboardStore
from products.hub.twitch.commands import TwitchCommandTriggerStore
from products.hub.twitch.engagement import ENGAGEMENT_TASKS
from products.hub.twitch.general_catalog import GENERAL_MENU, GENERAL_SCHEMAS, LANGUAGES, TWITCH_MENU_GROUPS
from products.hub.twitch.tasks import SendTwitchChatMessageTask, TWITCH_TASK_LABELS
from products.hub.twitch.automation_triggers import (
    ADS_TRIGGER_TYPES,
    CHANNEL_POINT_REDEMPTION_EVENT_TYPE,
    REDEMPTION_EVENT_TYPES,
    REDEMPTION_UPDATED_EVENT_TYPE,
    KEYWORD_MATCH_TYPES,
    KEYWORD_PHRASE_EVENT_TYPE,
    OUTGOING_RAID_STARTED_EVENT_TYPE,
    TWITCH_EVENT_AUTOMATION_TYPES,
    TWITCH_STATUS_FILTER_TYPES,
    TWITCH_USER_FILTER_TYPES,
    TwitchEventAutomationTrigger,
    TwitchEventTriggerStore,
    twitch_trigger_display_name,
)
from products.hub.twitch.auth import TwitchAuthService
from products.hub.twitch.service import TwitchService
from products.hub.ui.channel_point_trigger_dialog import ChannelPointRedemptionTriggerDialog
from products.hub.ui.automation_task_cards import (
    IfTaskCardWidget,
    QueueCardContent,
    QueueCardWidget,
    RoutineCardContent,
    RoutineCardWidget,
    TaskCardContent,
    TaskCardWidget,
    TriggerCardContent,
    TriggerCardWidget,
)
from products.hub.ui.twitch_command_dialog import TwitchCommandDialog, TwitchCommandManagerDialog
from products.hub.ui.counters_page import CounterDefinitionDialog
from products.hub.ui.variables_page import VariablesPage
from products.hub.ui.variable_picker import VariablePickerButton
from products.hub.ui.condition_builder import ConditionBuilderWidget
from products.hub.ui.page_header import PageHeader
from products.hub.ui.table_sizing import configure_semantic_columns


def _parse_event_filters(text: str) -> dict[str, str]:
    filters: dict[str, str] = {}
    for entry in text.split(","):
        if not entry.strip():
            continue
        path, separator, value = entry.partition("=")
        if not separator or not path.strip() or not value.strip():
            raise ValueError(
                "Event filters use field=value pairs separated by commas."
            )
        filters[path.strip()] = value.strip()
    return filters


def _twitch_event_filters(
    event_type: str,
    raw_filters: str,
    *,
    user_login: str = "",
    status: str = "",
) -> dict[str, str]:
    filters = _parse_event_filters(raw_filters)
    if event_type in TWITCH_USER_FILTER_TYPES:
        clean_login = user_login.strip().lstrip("@").casefold()
        if clean_login:
            filters["user_login"] = clean_login
        else:
            filters.pop("user_login", None)
    if event_type in TWITCH_STATUS_FILTER_TYPES:
        clean_status = status.strip().casefold()
        if clean_status:
            filters["status"] = clean_status
        else:
            filters.pop("status", None)
    return filters


class NewRoutineDialog(QDialog):
    def __init__(
        self,
        store: RoutineStore,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Create Routine")
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Welcome Chatters")
        self.group_combo = QComboBox()
        self.group_combo.setEditable(True)
        self.group_combo.addItem("Ungrouped", "")
        for group in store.groups:
            self.group_combo.addItem(group.name, group.group_id)
        self.group_combo.lineEdit().setPlaceholderText(
            "Choose an existing group or type a new one"
        )
        self.description_edit = QLineEdit()
        self.description_edit.setPlaceholderText("Optional description")
        form.addRow("Name", self.name_edit)
        form.addRow("Group", self.group_combo)
        form.addRow("Description", self.description_edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Create")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, object]:
        return {
            "name": self.name_edit.text(),
            "group_name": self.group_combo.currentText(),
            "group_id": str(self.group_combo.currentData() or ""),
            "description": self.description_edit.text(),
        }


def _fixed_trigger_event_heading(name: str) -> QLabel:
    heading = QLabel(name)
    heading.setTextFormat(Qt.TextFormat.PlainText)
    heading.setObjectName("fixedTriggerEvent")
    heading.setStyleSheet("font-weight: 650;")
    heading.setWordWrap(True)
    heading.setToolTip("The event is fixed for an existing trigger. Create a new trigger to change it.")
    return heading


class TwitchEventTriggerDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        trigger: TwitchEventAutomationTrigger | None = None,
        raid_suppression_enabled: bool = True,
        raid_suppression_minutes: int = (
            TwitchEventTriggerStore.DEFAULT_RAID_SUPPRESSION_MINUTES
        ),
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Twitch Trigger" if trigger else "Add Twitch Trigger")
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self._fixed_event_type = trigger.event_type if trigger else ""
        self.event_type_combo = None if trigger else QComboBox()
        if self.event_type_combo is not None:
            for event_type in TWITCH_EVENT_AUTOMATION_TYPES:
                self.event_type_combo.addItem(
                    twitch_trigger_display_name(event_type, menu=True), event_type
                )
        self.filters_edit = QLineEdit()
        self.filters_edit.setPlaceholderText("reward.id=abc123, tier=1000")
        seeded_filters = dict(trigger.filters) if trigger else {}
        self.user_filter_edit = QLineEdit()
        self.user_filter_edit.setPlaceholderText("Any user")
        if trigger and trigger.event_type in TWITCH_USER_FILTER_TYPES:
            self.user_filter_edit.setText(seeded_filters.pop("user_login", ""))
        self.status_filter_combo = QComboBox()
        self.status_filter_combo.addItem("Any", "")
        self.status_filter_combo.addItem("Approved", "approved")
        self.status_filter_combo.addItem("Denied", "denied")
        if trigger and trigger.event_type in TWITCH_STATUS_FILTER_TYPES:
            status = seeded_filters.pop("status", "")
            self.status_filter_combo.setCurrentIndex(
                max(self.status_filter_combo.findData(status.casefold()), 0)
            )
        self.filters_edit.setText(
            ", ".join(f"{key}={value}" for key, value in seeded_filters.items())
        )
        self.enabled_check = QCheckBox("Enabled")
        self.enabled_check.setChecked(trigger.enabled if trigger else True)
        self.reset_spin = QSpinBox()
        self.reset_spin.setRange(1, 180)
        self.reset_spin.setValue(trigger.reset_minutes if trigger else 15)
        self.reset_spin.setSuffix(" minutes offline")
        self.raid_suppression_check = QCheckBox(
            "Suppress First Message after incoming raids"
        )
        self.raid_suppression_check.setChecked(raid_suppression_enabled)
        self.raid_suppression_spin = QSpinBox()
        self.raid_suppression_spin.setRange(
            1,
            TwitchEventTriggerStore.MAX_RAID_SUPPRESSION_MINUTES,
        )
        self.raid_suppression_spin.setValue(raid_suppression_minutes)
        self.raid_suppression_spin.setSuffix(" minutes")
        self.raid_suppression_help = QLabel(
            "This setting is shared by all First Message triggers."
        )
        self.raid_suppression_help.setWordWrap(True)
        if self.event_type_combo is None:
            form.addRow(_fixed_trigger_event_heading(twitch_trigger_display_name(self._fixed_event_type, menu=True)))
        else:
            form.addRow("Event", self.event_type_combo)
        form.addRow("User", self.user_filter_edit)
        form.addRow("Status", self.status_filter_combo)
        form.addRow("Advanced field filters", self.filters_edit)
        form.addRow("Reset welcomes after", self.reset_spin)
        form.addRow("", self.raid_suppression_check)
        form.addRow("Raid suppression duration", self.raid_suppression_spin)
        form.addRow("", self.raid_suppression_help)
        form.addRow("", self.enabled_check)
        layout.addLayout(form)
        help_label = QLabel(
            "No filters means every event of the selected type. Use field=value "
            "pairs for specific events; nested payload fields use dots. Example: "
            "reward.title=Hydrate."
        )
        help_label.setWordWrap(True)
        layout.addWidget(help_label)
        if self.event_type_combo is not None:
            self.event_type_combo.currentIndexChanged.connect(self._update_reset_visibility)
        self.raid_suppression_check.toggled.connect(
            self._update_reset_visibility
        )
        self._update_reset_visibility()
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, object]:
        event_type = self._selected_event_type()
        return {
            "event_type": event_type,
            "filters": _twitch_event_filters(
                event_type,
                self.filters_edit.text(),
                user_login=self.user_filter_edit.text(),
                status=str(self.status_filter_combo.currentData() or ""),
            ),
            "enabled": self.enabled_check.isChecked(),
            "reset_minutes": self.reset_spin.value(),
            "raid_suppression_enabled": self.raid_suppression_check.isChecked(),
            "raid_suppression_minutes": self.raid_suppression_spin.value(),
        }

    def _selected_event_type(self) -> str:
        return self._fixed_event_type if self.event_type_combo is None else str(self.event_type_combo.currentData())

    def _update_reset_visibility(self) -> None:
        event_type = self._selected_event_type()
        visible = event_type == "channel.chat.first_message"
        self.reset_spin.setVisible(visible)
        form = self.layout().itemAt(0).layout()
        label = form.labelForField(self.reset_spin)
        if label is not None:
            label.setVisible(visible)
        self.raid_suppression_check.setVisible(visible)
        self.raid_suppression_spin.setVisible(
            visible and self.raid_suppression_check.isChecked()
        )
        self.raid_suppression_help.setVisible(visible)
        for field, field_visible in (
            (self.user_filter_edit, event_type in TWITCH_USER_FILTER_TYPES),
            (self.status_filter_combo, event_type in TWITCH_STATUS_FILTER_TYPES),
        ):
            field.setVisible(field_visible)
            field_label = form.labelForField(field)
            if field_label is not None:
                field_label.setVisible(field_visible)
        suppression_label = form.labelForField(self.raid_suppression_spin)
        if suppression_label is not None:
            suppression_label.setVisible(
                visible and self.raid_suppression_check.isChecked()
            )


class KeywordPhraseTriggerDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        trigger: TwitchEventAutomationTrigger | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(
            "Edit Keyword / Phrase Trigger"
            if trigger
            else "Add Keyword / Phrase Trigger"
        )
        self.setMinimumWidth(480)
        filters = trigger.filters if trigger is not None else {}
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.phrase_edit = QLineEdit(filters.get("phrase", ""))
        self.phrase_edit.setPlaceholderText("coffee or I love you Sally")
        self.match_combo = QComboBox()
        for value, label in KEYWORD_MATCH_TYPES.items():
            self.match_combo.addItem(label, value)
        self.match_combo.setCurrentIndex(
            max(self.match_combo.findData(filters.get("match_type", "contains")), 0)
        )
        self.ignore_case_check = QCheckBox("Ignore case")
        self.ignore_case_check.setChecked(
            filters.get("ignore_case", "true").casefold() == "true"
        )
        self.whole_word_check = QCheckBox("Match whole word / phrase")
        self.whole_word_check.setChecked(
            filters.get("whole_word", "true").casefold() == "true"
        )
        self.ignore_bots_check = QCheckBox("Ignore bot messages")
        self.ignore_bots_check.setChecked(
            filters.get("ignore_bots", "true").casefold() == "true"
        )
        self.enabled_check = QCheckBox("Enabled")
        self.enabled_check.setChecked(trigger.enabled if trigger else True)
        form.addRow("Keyword / Phrase", self.phrase_edit)
        form.addRow("Match", self.match_combo)
        form.addRow("", self.ignore_case_check)
        form.addRow("", self.whole_word_check)
        form.addRow("", self.ignore_bots_check)
        form.addRow("", self.enabled_check)
        layout.addLayout(form)
        help_label = QLabel(
            "One trigger handles both single words and multi-word phrases. "
            "Whole-word matching prevents text such as cat from matching category."
        )
        help_label.setWordWrap(True)
        layout.addWidget(help_label)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept_values)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _accept_values(self) -> None:
        if not self.phrase_edit.text().strip():
            QMessageBox.warning(
                self,
                "Keyword / Phrase Required",
                "Enter the text this trigger should match.",
            )
            return
        self.accept()

    def values(self) -> dict[str, object]:
        return {
            "phrase": self.phrase_edit.text().strip(),
            "match_type": str(self.match_combo.currentData()),
            "ignore_case": self.ignore_case_check.isChecked(),
            "whole_word": self.whole_word_check.isChecked(),
            "ignore_bots": self.ignore_bots_check.isChecked(),
            "enabled": self.enabled_check.isChecked(),
        }

class AdsTriggerDialog(QDialog):
    def __init__(
        self,
        trigger: TwitchEventAutomationTrigger,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.trigger = trigger
        self.setWindowTitle("Edit Twitch Ads Trigger")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(ADS_TRIGGER_TYPES.get(trigger.event_type, trigger.event_type)))
        self.enabled_check = QCheckBox("Enabled")
        self.enabled_check.setChecked(trigger.enabled)
        layout.addWidget(self.enabled_check)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def enabled(self) -> bool:
        return self.enabled_check.isChecked()


class CoreTriggerDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        trigger: CoreAutomationTrigger | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Core Trigger" if trigger else "Add Core Trigger")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.event_type_combo = QComboBox()
        for event_type, label in CORE_TRIGGER_TYPES.items():
            if event_type in {"timer", "if", "custom_event", *SYSTEM_TRIGGER_TYPES}:
                continue
            self.event_type_combo.addItem(label, event_type)
        if trigger is not None:
            self.event_type_combo.setCurrentIndex(
                max(self.event_type_combo.findData(trigger.event_type), 0)
            )
        self.enabled_check = QCheckBox("Enabled")
        self.enabled_check.setChecked(trigger.enabled if trigger else True)
        form.addRow("Program event", self.event_type_combo)
        form.addRow("", self.enabled_check)
        layout.addLayout(form)
        help_label = QLabel(
            "Core triggers run locally. Closing routines finish before Streamhouse Hub "
            "disconnects Twitch and clears its services."
        )
        help_label.setWordWrap(True)
        layout.addWidget(help_label)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, object]:
        return {
            "event_type": str(self.event_type_combo.currentData()),
            "enabled": self.enabled_check.isChecked(),
        }


class CustomEventTriggerDialog(QDialog):
    def __init__(self, parent=None, trigger: CoreAutomationTrigger | None = None):
        super().__init__(parent)
        self.setWindowTitle("Edit Custom Event" if trigger else "Add Custom Event")
        layout = QFormLayout(self)
        self.event_name_edit = QLineEdit(trigger.event_name if trigger else "")
        self.event_name_edit.setPlaceholderText("break.started")
        self.enabled_check = QCheckBox("Enabled")
        self.enabled_check.setChecked(trigger.enabled if trigger else True)
        layout.addRow("Event Name", self.event_name_edit)
        layout.addRow("", self.enabled_check)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def values(self) -> dict[str, object]:
        name = normalize_custom_event_name(self.event_name_edit.text())
        if not name:
            raise ValueError("Custom Event name is required.")
        return {"event_name": name, "enabled": self.enabled_check.isChecked()}

    def accept(self) -> None:
        try:
            self.values()
        except ValueError as error:
            QMessageBox.warning(self, "Invalid Custom Event", str(error))
            return
        super().accept()


class IfTriggerDialog(QDialog):
    def __init__(
        self,
        variable_registry: VariableRegistry,
        parent: QWidget | None = None,
        trigger: CoreAutomationTrigger | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit If Trigger" if trigger else "Add If Trigger")
        self.resize(720, 560)
        self.setMinimumSize(620, 460)
        layout = QVBoxLayout(self)
        config = trigger.condition_config() if trigger else None
        self.condition_builder = ConditionBuilderWidget(
            config,
            registry=variable_registry,
            allow_user_groups=False,
            variable_filter=lambda definition: (
                definition.availability is VariableAvailability.GLOBAL
            ),
            parent=self,
        )
        layout.addWidget(self.condition_builder, 1)
        form = QFormLayout()
        self.firing_mode_combo = QComboBox(self)
        for value, label in IF_TRIGGER_FIRING_MODES.items():
            self.firing_mode_combo.addItem(label, value)
        self.firing_mode_combo.setCurrentIndex(
            max(
                self.firing_mode_combo.findData(
                    trigger.firing_mode if trigger else "becomes_true"
                ),
                0,
            )
        )
        self.enabled_check = QCheckBox("Enabled", self)
        self.enabled_check.setChecked(trigger.enabled if trigger else True)
        form.addRow("Fire when", self.firing_mode_combo)
        form.addRow("", self.enabled_check)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, object]:
        values = self.condition_builder.value()
        return {
            "condition_join": values["condition_join"],
            "conditions": values["conditions"],
            "firing_mode": str(self.firing_mode_combo.currentData()),
            "enabled": self.enabled_check.isChecked(),
        }

    def accept(self) -> None:
        try:
            values = self.values()
            CoreTriggerStore._validate(
                CoreAutomationTrigger(
                    "preview",
                    "preview",
                    "if",
                    enabled=bool(values["enabled"]),
                    condition_join=str(values["condition_join"]),
                    conditions=list(values["conditions"]),
                    firing_mode=str(values["firing_mode"]),
                )
            )
        except (TypeError, ValueError) as error:
            QMessageBox.warning(self, "Invalid If Trigger", str(error))
            return
        super().accept()


class TimerTriggerDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        trigger: CoreAutomationTrigger | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Timer Trigger" if trigger else "Add Timer Trigger")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.exact_radio = QRadioButton(TIMER_MODES["fixed"])
        self.random_radio = QRadioButton(TIMER_MODES["random"])
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.exact_radio)
        self.mode_group.addButton(self.random_radio)
        mode_row = QWidget()
        mode_layout = QHBoxLayout(mode_row)
        mode_layout.setContentsMargins(0, 0, 0, 0)
        mode_layout.addWidget(self.exact_radio)
        mode_layout.addWidget(self.random_radio)
        mode_layout.addStretch(1)
        self.minimum_edit = self._duration_edit()
        self.minimum_unit = self._unit_combo()
        self.maximum_edit = self._duration_edit()
        self.maximum_unit = self._unit_combo()
        self.interval_row = QWidget()
        interval_layout = QHBoxLayout(self.interval_row)
        interval_layout.setContentsMargins(0, 0, 0, 0)
        interval_layout.addWidget(self.minimum_edit)
        interval_layout.addWidget(self.minimum_unit)
        self.range_separator = QLabel("to")
        interval_layout.addWidget(self.range_separator)
        interval_layout.addWidget(self.maximum_edit)
        interval_layout.addWidget(self.maximum_unit)
        interval_layout.addStretch(1)
        self.interval_label = QLabel("Interval")
        self.enabled_check = QCheckBox("Enabled")
        self.enabled_check.setChecked(trigger.enabled if trigger else True)
        form.addRow("Mode", mode_row)
        form.addRow(self.interval_label, self.interval_row)
        form.addRow("", self.enabled_check)
        layout.addLayout(form)
        help_label = QLabel(
            "Fixed timers repeat at one interval. Random timers choose a new "
            "interval within the range after every firing. Timers restart fresh "
            "when Hub starts."
        )
        help_label.setWordWrap(True)
        layout.addWidget(help_label)
        if trigger is not None:
            self.random_radio.setChecked(trigger.timer_mode == "random")
            self.exact_radio.setChecked(trigger.timer_mode != "random")
            self.minimum_edit.setText(trigger.timer_minimum)
            self.minimum_unit.setCurrentIndex(
                max(self.minimum_unit.findData(trigger.timer_minimum_unit), 0)
            )
            if trigger.timer_maximum:
                self.maximum_edit.setText(trigger.timer_maximum)
            self.maximum_unit.setCurrentIndex(
                max(self.maximum_unit.findData(trigger.timer_maximum_unit), 0)
            )
        else:
            self.exact_radio.setChecked(True)
            self.minimum_edit.setText("10")
            self.minimum_unit.setCurrentIndex(self.minimum_unit.findData("minutes"))
            self.maximum_edit.setText("10")
            self.maximum_unit.setCurrentIndex(self.maximum_unit.findData("minutes"))
        self.exact_radio.toggled.connect(self._update_mode)
        self._update_mode()
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, object]:
        random_mode = self.random_radio.isChecked()
        return {
            "timer_mode": "random" if random_mode else "fixed",
            "timer_minimum": self._number_text(self.minimum_edit.text()),
            "timer_minimum_unit": str(self.minimum_unit.currentData()),
            "timer_maximum": (
                self._number_text(self.maximum_edit.text()) if random_mode else ""
            ),
            "timer_maximum_unit": str(self.maximum_unit.currentData()),
            "enabled": self.enabled_check.isChecked(),
        }

    def accept(self) -> None:
        values = self.values()
        candidate = CoreAutomationTrigger(
            "preview",
            "preview",
            "timer",
            enabled=bool(values["enabled"]),
            timer_mode=str(values["timer_mode"]),
            timer_minimum=str(values["timer_minimum"]),
            timer_minimum_unit=str(values["timer_minimum_unit"]),
            timer_maximum=str(values["timer_maximum"]),
            timer_maximum_unit=str(values["timer_maximum_unit"]),
        )
        try:
            CoreTriggerStore.validate_timer(candidate)
        except ValueError as error:
            QMessageBox.warning(self, "Invalid Timer", str(error))
            return
        super().accept()

    def _update_mode(self) -> None:
        random_mode = self.random_radio.isChecked()
        self.interval_label.setText("Range" if random_mode else "Interval")
        self.range_separator.setVisible(random_mode)
        self.maximum_edit.setVisible(random_mode)
        self.maximum_unit.setVisible(random_mode)

    @staticmethod
    def _duration_edit() -> QLineEdit:
        edit = QLineEdit()
        edit.setPlaceholderText("Positive number")
        edit.setMaximumWidth(130)
        return edit

    @staticmethod
    def _unit_combo() -> QComboBox:
        combo = QComboBox()
        for unit, label in TIMER_UNIT_LABELS.items():
            combo.addItem(label, unit)
        return combo

    @staticmethod
    def _number_text(value: str) -> str:
        clean = value.strip()
        try:
            number = Decimal(clean)
        except (InvalidOperation, ValueError):
            return clean
        if not number.is_finite():
            return clean
        normalized = format(number, "f")
        if "." in normalized:
            normalized = normalized.rstrip("0").rstrip(".")
        return normalized


class ObsTriggerDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        trigger: ObsAutomationTrigger | None = None,
        obs_service: ObsWebSocketService | None = None,
        initial_event_type: str = "",
    ) -> None:
        super().__init__(parent)
        self.obs_service = obs_service
        self._active_event_type = ""
        self._filter_seed = dict(trigger.filters) if trigger is not None else {}
        self._discovery_generation = 0
        self.filter_widgets: dict[str, QComboBox] = {}
        self.setWindowTitle("Edit OBS Trigger" if trigger else "Add OBS Trigger")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self._fixed_event_type = trigger.event_type if trigger else ""
        self.event_combo = None if trigger else QComboBox()
        if self.event_combo is not None:
            for event_type, label in OBS_TRIGGER_TYPES.items():
                self.event_combo.addItem(label, event_type)
        self.enabled_check = QCheckBox("Enabled")
        self.enabled_check.setChecked(trigger.enabled if trigger else True)
        if self.event_combo is None:
            form.addRow(_fixed_trigger_event_heading(OBS_TRIGGER_TYPES.get(self._fixed_event_type, self._fixed_event_type)))
        else:
            if initial_event_type:
                self.event_combo.setCurrentIndex(max(self.event_combo.findData(initial_event_type), 0))
            form.addRow("OBS event", self.event_combo)
        form.addRow("", self.enabled_check)
        layout.addLayout(form)

        self.filter_group = QGroupBox("Filters")
        self.filter_form = QFormLayout(self.filter_group)
        layout.addWidget(self.filter_group)

        discovery_row = QHBoxLayout()
        self.discovery_status = QLabel("")
        self.refresh_button = QPushButton("Refresh OBS Lists")
        self.refresh_button.clicked.connect(self._refresh_discovery)
        discovery_row.addWidget(self.discovery_status, 1)
        discovery_row.addWidget(self.refresh_button)
        layout.addLayout(discovery_row)

        self.advanced_toggle = QPushButton("Advanced filters ▸")
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setFlat(True)
        self.advanced_toggle.toggled.connect(self._set_advanced_visible)
        layout.addWidget(self.advanced_toggle)
        self.advanced_container = QWidget()
        advanced_form = QFormLayout(self.advanced_container)
        self.filters_edit = QLineEdit()
        self.filters_edit.setPlaceholderText("fieldName=value, otherField=value")
        advanced_form.addRow("Raw field filters", self.filters_edit)
        advanced_help = QLabel(
            "Advanced filters use canonical OBS event-data field names. Unknown "
            "saved fields are preserved here."
        )
        advanced_help.setWordWrap(True)
        advanced_form.addRow("", advanced_help)
        self.advanced_container.setVisible(False)
        layout.addWidget(self.advanced_container)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept_values)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        if self.event_combo is not None:
            self.event_combo.currentIndexChanged.connect(self._event_changed)
        self.finished.connect(lambda _result: self._invalidate_discovery())
        self._event_changed()

    def values(self) -> dict[str, object]:
        filters = _parse_event_filters(self.filters_edit.text())
        for definition in self._definitions():
            value = self._filter_value(definition.key)
            if value:
                filters[definition.key] = value
        return {
            "event_type": self._selected_event_type(),
            "filters": filters,
            "enabled": self.enabled_check.isChecked(),
        }

    def _accept_values(self) -> None:
        try:
            self.values()
        except ValueError as error:
            QMessageBox.warning(self, "Invalid OBS Filters", str(error))
            return
        self.accept()

    def _selected_event_type(self) -> str:
        return self._fixed_event_type if self.event_combo is None else str(self.event_combo.currentData())

    def _definitions(self) -> tuple[ObsTriggerFilterDefinition, ...]:
        return OBS_TRIGGER_FILTER_DEFINITIONS.get(
            self._selected_event_type(), ()
        )

    def _event_changed(self, _index: int = -1) -> None:
        if self._active_event_type:
            self._filter_seed = self._current_filters()
        self._active_event_type = self._selected_event_type()
        definitions = self._definitions()
        while self.filter_form.rowCount():
            self.filter_form.removeRow(0)
        self.filter_widgets = {}
        recognized: set[str] = set()
        for definition in definitions:
            combo = QComboBox()
            combo.setObjectName(f"obsTriggerFilter_{definition.key}")
            combo.addItem("Any", "")
            if definition.choices:
                for label, value in definition.choices:
                    combo.addItem(label, value)
            else:
                combo.setEditable(True)
            current = self._filter_seed.get(definition.key, "")
            supported_values = {value for _label, value in definition.choices}
            current_is_supported = not definition.choices or current in supported_values
            if current and current_is_supported:
                match = combo.findData(current)
                if match < 0:
                    combo.addItem(current, current)
                    match = combo.count() - 1
                combo.setCurrentIndex(match)
            if not current or current_is_supported:
                recognized.add(definition.key)
            self.filter_widgets[definition.key] = combo
            self.filter_form.addRow(definition.label, combo)
        unknown = {
            key: value
            for key, value in self._filter_seed.items()
            if key not in recognized
        }
        self.filters_edit.setText(
            ", ".join(f"{key}={value}" for key, value in unknown.items())
        )
        self.filter_group.setVisible(bool(definitions))
        has_discovery = any(definition.discovery for definition in definitions)
        self.refresh_button.setVisible(has_discovery)
        self.discovery_status.setVisible(has_discovery)
        self.advanced_toggle.setChecked(bool(unknown))
        self._wire_dependent_scene_filter(definitions)
        self._refresh_discovery()

    def _current_filters(self) -> dict[str, str]:
        try:
            filters = _parse_event_filters(self.filters_edit.text())
        except ValueError:
            filters = dict(self._filter_seed)
        for definition in OBS_TRIGGER_FILTER_DEFINITIONS.get(
            self._active_event_type, ()
        ):
            value = self._filter_value(definition.key)
            if value:
                filters[definition.key] = value
        return filters

    def _filter_value(self, key: str) -> str:
        combo = self.filter_widgets.get(key)
        if combo is None:
            return ""
        if combo.isEditable():
            text = combo.currentText().strip()
            if not text or text.casefold() == "any":
                return ""
            if (
                combo.currentIndex() >= 0
                and combo.itemText(combo.currentIndex()) == text
            ):
                data = combo.currentData()
                if data is not None:
                    return str(data).strip()
            return text
        if combo.currentIndex() >= 0:
            data = combo.currentData()
            if data is not None:
                return str(data).strip()
        text = combo.currentText().strip()
        return "" if text.casefold() == "any" else text

    def _set_advanced_visible(self, visible: bool) -> None:
        self.advanced_container.setVisible(visible)
        self.advanced_toggle.setText(
            "Advanced filters ▾" if visible else "Advanced filters ▸"
        )

    def _wire_dependent_scene_filter(
        self, definitions: tuple[ObsTriggerFilterDefinition, ...]
    ) -> None:
        if not any(item.discovery == "scene_source" for item in definitions):
            return
        scene = self.filter_widgets.get("sceneName")
        if scene is None:
            return
        scene.activated.connect(lambda _index: self._scene_filter_changed())
        if scene.lineEdit() is not None:
            scene.lineEdit().editingFinished.connect(self._scene_filter_changed)

    def _scene_filter_changed(self) -> None:
        source = self.filter_widgets.get("sceneItemId")
        if source is not None:
            source.setCurrentIndex(0)
        self._refresh_discovery()

    def _refresh_discovery(self) -> None:
        definitions = self._definitions()
        discoveries = {item.discovery for item in definitions if item.discovery}
        generation = self._invalidate_discovery()
        if not discoveries:
            self.discovery_status.clear()
            return
        if self.obs_service is None or not self.obs_service.connected:
            self.discovery_status.setText(
                "OBS is disconnected; saved values remain editable."
            )
            return
        self.discovery_status.setText("Loading OBS choices…")
        if "scene" in discoveries:
            self._request_discovery("GetSceneList", {}, generation)
        if discoveries & {"input", "media_input"}:
            self._request_discovery("GetInputList", {}, generation)
        if "scene_source" in discoveries:
            scene_name = self._filter_value("sceneName")
            if scene_name:
                self._request_discovery(
                    "GetSceneItemList",
                    {"sceneName": scene_name},
                    generation,
                )

    def _request_discovery(
        self,
        request_type: str,
        request_data: dict[str, object],
        generation: int,
    ) -> None:
        if self.obs_service is None:
            return

        def completed(result: object) -> None:
            if generation != self._discovery_generation:
                return
            if not bool(getattr(result, "succeeded", False)):
                self.discovery_status.setText("OBS choices are temporarily unavailable.")
                return
            response = getattr(result, "response_data", {})
            if not isinstance(response, dict):
                return
            if request_type == "GetSceneList":
                values = [
                    (str(item.get("sceneName", "")).strip(),) * 2
                    for item in response.get("scenes", [])
                    if isinstance(item, dict)
                    and str(item.get("sceneName", "")).strip()
                ]
                self._populate_filter("sceneName", values)
            elif request_type == "GetInputList":
                inputs = [
                    item
                    for item in response.get("inputs", [])
                    if isinstance(item, dict)
                    and str(item.get("inputName", "")).strip()
                ]
                all_inputs = [
                    (str(item["inputName"]).strip(),) * 2 for item in inputs
                ]
                media_inputs = [
                    (str(item["inputName"]).strip(),) * 2
                    for item in inputs
                    if str(item.get("inputKind", "")).casefold()
                    in {"ffmpeg_source", "vlc_source"}
                ]
                wants_media = any(
                    item.discovery == "media_input" for item in self._definitions()
                )
                self._populate_filter(
                    "inputName", media_inputs if wants_media else all_inputs
                )
            elif request_type == "GetSceneItemList":
                values = [
                    (
                        str(item.get("sourceName", "")).strip(),
                        str(item.get("sceneItemId", "")).strip(),
                    )
                    for item in response.get("sceneItems", [])
                    if isinstance(item, dict)
                    and str(item.get("sourceName", "")).strip()
                    and str(item.get("sceneItemId", "")).strip()
                ]
                self._populate_filter("sceneItemId", values)
            self.discovery_status.clear()

        try:
            self.obs_service.send_request(
                request_type,
                request_data,
                callback=completed,
            )
        except ValueError:
            if generation == self._discovery_generation:
                self.discovery_status.setText(
                    "OBS choices are temporarily unavailable."
                )

    def _populate_filter(
        self, key: str, values: list[tuple[str, str]]
    ) -> None:
        combo = self.filter_widgets.get(key)
        if combo is None:
            return
        current = self._filter_value(key)
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("Any", "")
        for label, value in sorted(set(values), key=lambda item: item[0].casefold()):
            combo.addItem(label, value)
        if current:
            index = combo.findData(current)
            if index < 0:
                combo.addItem(current, current)
                index = combo.count() - 1
            combo.setCurrentIndex(index)
        combo.blockSignals(False)

    def _invalidate_discovery(self) -> int:
        self._discovery_generation += 1
        return self._discovery_generation


class MusicTriggerDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        trigger: MusicAutomationTrigger | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Music Trigger" if trigger else "Add Music Trigger")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.event_combo = QComboBox()
        for event_type, label in MUSIC_TRIGGER_TYPES.items():
            self.event_combo.addItem(label, event_type)
        self.enabled_check = QCheckBox("Enabled")
        self.enabled_check.setChecked(trigger.enabled if trigger else True)
        if trigger is not None:
            self.event_combo.setCurrentIndex(max(self.event_combo.findData(trigger.event_type), 0))
        form.addRow("Music event", self.event_combo)
        form.addRow("", self.enabled_check)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, object]:
        return {
            "event_type": str(self.event_combo.currentData()),
            "enabled": self.enabled_check.isChecked(),
        }


class SwitchCasesEditor(QWidget):
    def __init__(
        self,
        routine_store: RoutineStore | None,
        cases: object = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.routine_store = routine_store
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(("Case value", "Routine"))
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)
        buttons = QHBoxLayout()
        add_button = QPushButton("+ Case")
        remove_button = QPushButton("Remove Selected")
        buttons.addWidget(add_button)
        buttons.addWidget(remove_button)
        buttons.addStretch()
        layout.addLayout(buttons)
        add_button.clicked.connect(lambda: self.add_case())
        remove_button.clicked.connect(self.remove_selected)
        if isinstance(cases, dict):
            for value, routine_id in cases.items():
                self.add_case(str(value), str(routine_id))

    def add_case(self, value: str = "", routine_id: str = "") -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setItem(row, 0, QTableWidgetItem(value))
        routine = QComboBox()
        routine.addItem("Choose a routine…", "")
        if self.routine_store is not None:
            for definition in self.routine_store.routines:
                routine.addItem(definition.name, definition.routine_id)
        routine.setCurrentIndex(max(routine.findData(routine_id), 0))
        self.table.setCellWidget(row, 1, routine)

    def remove_selected(self) -> None:
        rows = sorted(
            {index.row() for index in self.table.selectedIndexes()},
            reverse=True,
        )
        for row in rows:
            self.table.removeRow(row)

    def value(self) -> dict[str, str]:
        cases: dict[str, str] = {}
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            combo = self.table.cellWidget(row, 1)
            value = item.text().strip() if item is not None else ""
            routine_id = str(combo.currentData() or "") if isinstance(combo, QComboBox) else ""
            if value and routine_id:
                cases[value] = routine_id
        return cases


class RandomChoicesEditor(QWidget):
    def __init__(
        self,
        routine_store: RoutineStore | None,
        choices: object = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.routine_store = routine_store
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(("Label", "Weight", "Routine"))
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)
        buttons = QHBoxLayout()
        add_button = QPushButton("+ Choice")
        remove_button = QPushButton("Remove Selected")
        buttons.addWidget(add_button)
        buttons.addWidget(remove_button)
        buttons.addStretch()
        layout.addLayout(buttons)
        add_button.clicked.connect(lambda: self.add_choice())
        remove_button.clicked.connect(self.remove_selected)
        if isinstance(choices, list):
            for entry in choices:
                if isinstance(entry, dict):
                    self.add_choice(
                        str(entry.get("label", "")),
                        float(entry.get("weight", 1)),
                        str(entry.get("routine_id", "")),
                    )

    def add_choice(
        self,
        label: str = "",
        weight: float = 1,
        routine_id: str = "",
    ) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setItem(row, 0, QTableWidgetItem(label))
        weight_input = QDoubleSpinBox()
        weight_input.setRange(0.01, 1000000)
        weight_input.setDecimals(2)
        weight_input.setValue(weight)
        self.table.setCellWidget(row, 1, weight_input)
        routine = QComboBox()
        routine.addItem("Choose a routine…", "")
        if self.routine_store is not None:
            for definition in self.routine_store.routines:
                routine.addItem(definition.name, definition.routine_id)
        routine.setCurrentIndex(max(routine.findData(routine_id), 0))
        self.table.setCellWidget(row, 2, routine)

    def remove_selected(self) -> None:
        rows = sorted(
            {index.row() for index in self.table.selectedIndexes()},
            reverse=True,
        )
        for row in rows:
            self.table.removeRow(row)

    def value(self) -> list[dict[str, object]]:
        choices: list[dict[str, object]] = []
        for row in range(self.table.rowCount()):
            label_item = self.table.item(row, 0)
            weight = self.table.cellWidget(row, 1)
            routine = self.table.cellWidget(row, 2)
            routine_id = (
                str(routine.currentData() or "")
                if isinstance(routine, QComboBox)
                else ""
            )
            if not routine_id:
                continue
            choices.append(
                {
                    "label": label_item.text().strip() if label_item else "",
                    "weight": weight.value() if isinstance(weight, QDoubleSpinBox) else 1,
                    "routine_id": routine_id,
                }
            )
        return choices


class NestedTaskListEditor(QGroupBox):
    """Edits one branch owned directly by a structured control-flow task."""

    def __init__(
        self,
        title: str,
        tasks: list[TaskDefinition],
        owner: TaskEditorDialog,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(title, parent)
        self.owner = owner
        self.tasks = deepcopy(tasks)
        layout = QVBoxLayout(self)
        self.task_list = QListWidget()
        self.task_list.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop)
        self.task_list.itemDoubleClicked.connect(lambda _item: self.edit_selected())
        layout.addWidget(self.task_list)
        controls = QHBoxLayout()
        self.add_button = QPushButton("+ Add Task")
        self.edit_button = QPushButton("Edit")
        self.delete_button = QPushButton("Delete")
        self.up_button = QPushButton("Move Up")
        self.down_button = QPushButton("Move Down")
        for button in (
            self.add_button,
            self.edit_button,
            self.delete_button,
            self.up_button,
            self.down_button,
        ):
            controls.addWidget(button)
        controls.addStretch()
        layout.addLayout(controls)
        self.add_button.clicked.connect(self.add_task)
        self.edit_button.clicked.connect(self.edit_selected)
        self.delete_button.clicked.connect(self.delete_selected)
        self.up_button.clicked.connect(lambda: self.move_selected(-1))
        self.down_button.clicked.connect(lambda: self.move_selected(1))
        self.task_list.itemSelectionChanged.connect(self._update_controls)
        self._refresh()

    def value(self) -> list[TaskDefinition]:
        return deepcopy(self.tasks)

    def add_task(self) -> None:
        choices = sorted(
            (
                (label.partition("—")[2].strip() or label, task_type)
                for task_type, label in TaskEditorDialog.LABELS.items()
            ),
            key=lambda item: item[0].casefold(),
        )
        label, accepted = QInputDialog.getItem(
            self,
            "Add Nested Task",
            "Task",
            [item[0] for item in choices],
            editable=False,
        )
        if not accepted:
            return
        task_type = next(task_type for name, task_type in choices if name == label)
        task = self._run_editor(task_type)
        if task is None:
            return
        self.tasks.append(task)
        self._refresh(len(self.tasks) - 1)

    def edit_selected(self) -> None:
        row = self.task_list.currentRow()
        if row < 0:
            return
        updated = self._run_editor(self.tasks[row].task_type, self.tasks[row])
        if updated is None:
            return
        self.tasks[row] = updated
        self._refresh(row)

    def delete_selected(self) -> None:
        row = self.task_list.currentRow()
        if row < 0:
            return
        del self.tasks[row]
        self._refresh(min(row, len(self.tasks) - 1))

    def move_selected(self, offset: int) -> None:
        row = self.task_list.currentRow()
        destination = row + offset
        if row < 0 or destination < 0 or destination >= len(self.tasks):
            return
        task = self.tasks.pop(row)
        self.tasks.insert(destination, task)
        self._refresh(destination)

    def _run_editor(
        self,
        task_type: str,
        task: TaskDefinition | None = None,
    ) -> TaskDefinition | None:
        output_definitions = {
            definition.name: definition
            for definition in self.owner._output_definitions
        }
        position = self.tasks.index(task) if task in self.tasks else len(self.tasks)
        for previous in self.tasks[:position]:
            for definition in task_output_definitions(previous, source=previous.name):
                output_definitions[definition.name] = definition
        dialog = TaskEditorDialog(
            task_type,
            self,
            task,
            self.owner.obs_service,
            self.owner.variables,
            self.owner.routine_store,
            self.owner.queue_store,
            self.owner.counter_service,
            self.owner.variable_registry,
            tuple(output_definitions.values()),
            self.owner.user_groups,
            trigger_options=self.owner.trigger_options,
            publication=self.owner._publication,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        values = dialog.values()
        return TaskDefinition(
            task_id=task.task_id if task is not None else uuid4().hex,
            task_type=str(values["task_type"]),
            name=str(values["name"]),
            config=dict(values["config"]),
            enabled=bool(values["enabled"]),
            then_tasks=deepcopy(list(values.get("then_tasks", []))),
            else_tasks=deepcopy(list(values.get("else_tasks", []))),
        )

    def _refresh(self, selected_row: int = -1) -> None:
        self.task_list.clear()
        for index, task in enumerate(self.tasks, start=1):
            label = TaskEditorDialog.LABELS.get(task.task_type, task.task_type)
            state = "" if task.enabled else " [Disabled]"
            self.task_list.addItem(f"{index}. {label} — {task.name}{state}")
        if 0 <= selected_row < self.task_list.count():
            self.task_list.setCurrentRow(selected_row)
        self._update_controls()

    def _update_controls(self) -> None:
        row = self.task_list.currentRow()
        selected = row >= 0
        self.edit_button.setEnabled(selected)
        self.delete_button.setEnabled(selected)
        self.up_button.setEnabled(selected and row > 0)
        self.down_button.setEnabled(
            selected and row < self.task_list.count() - 1
        )


class CounterScopesEditor(QWidget):
    def __init__(self, selected: object = (), parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        selected_scopes = {
            str(value).strip().casefold()
            for value in selected
            if str(value).strip()
        } if isinstance(selected, (list, tuple)) else set()
        self.checkboxes: dict[str, QCheckBox] = {}
        for label, scope in COUNTER_SCOPE_OPTIONS:
            checkbox = QCheckBox(label)
            checkbox.setChecked(scope in selected_scopes)
            checkbox.setVisible(False)
            self.checkboxes[scope] = checkbox
            layout.addWidget(checkbox)
        layout.addStretch()

    def set_counter_scopes(
        self,
        available: tuple[str, ...],
        *,
        select_all: bool,
    ) -> None:
        allowed = set(available)
        for _label, scope in COUNTER_SCOPE_OPTIONS:
            checkbox = self.checkboxes[scope]
            checkbox.setVisible(scope in allowed)
            if scope not in allowed:
                checkbox.setChecked(False)
            elif select_all:
                checkbox.setChecked(True)

    def value(self) -> list[str]:
        return [
            scope
            for _label, scope in COUNTER_SCOPE_OPTIONS
            if not self.checkboxes[scope].isHidden()
            and self.checkboxes[scope].isChecked()
        ]


OBS_SCREENSHOT_PNG_FILTER = "PNG images (*.png)"
OBS_SCREENSHOT_JPEG_FILTER = "JPEG images (*.jpg *.jpeg)"
OBS_SCREENSHOT_FILE_FILTER = (
    f"{OBS_SCREENSHOT_PNG_FILTER};;{OBS_SCREENSHOT_JPEG_FILTER}"
)
OBS_SCREENSHOT_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg"})


def _screenshot_filter_for_path(path: str) -> str:
    return (
        OBS_SCREENSHOT_JPEG_FILTER
        if Path(str(path)).suffix.casefold() in {".jpg", ".jpeg"}
        else OBS_SCREENSHOT_PNG_FILTER
    )


def _normalize_screenshot_save_path(
    filename: str,
    selected_filter: str,
    original_path: str = "",
) -> str:
    """Apply the selected screenshot filter without overriding a typed format."""

    clean = str(filename).strip()
    if not clean:
        return ""
    selected_extension = (
        ".jpg"
        if selected_filter == OBS_SCREENSHOT_JPEG_FILTER
        else ".png"
    )
    suffix = Path(clean).suffix.casefold()
    original_suffix = Path(str(original_path)).suffix.casefold()
    selected_format_changed = (
        selected_filter != _screenshot_filter_for_path(original_path)
    )
    if suffix not in OBS_SCREENSHOT_EXTENSIONS or (
        selected_format_changed and suffix == original_suffix
    ):
        return str(Path(clean).with_suffix(selected_extension))
    return clean


def _engagement_target(family: str, *, lookup: bool = False) -> tuple[dict[str, object], ...]:
    active_label = "Current active or locked" if family == "Prediction" else "Current active"
    modes = ((active_label, "current"), ("Specific ID", "id"))
    if lookup:
        modes += (("Latest (including ended)", "latest"),)
    return (
        {"key": "mode", "label": f"{family} selection", "kind": "choice", "default": "current", "choices": modes},
        {"key": "identifier", "label": f"{family} ID", "kind": "text", "default": "", "placeholder": f"Paste a {family.lower()} ID or insert a Variable"},
    )


class TaskEditorDialog(QDialog):
    SOURCE_TRANSFORM_FIELD_MINIMUM_WIDTH = 180
    SOURCE_TRANSFORM_CONTENT_MINIMUM_WIDTH = 460

    LABELS = {
        **TWITCH_TASK_LABELS,
        **CORE_TASK_LABELS,
        **OBS_TASK_LABELS,
        **COUNTER_TASK_LABELS,
        **MUSIC_TASK_LABELS,
    }
    SCHEMAS: dict[str, tuple[dict[str, object], ...]] = {
        **GENERAL_SCHEMAS,
        "core.comment": (
            {
                "key": "comment",
                "label": "Comment",
                "kind": "multiline",
                "default": "",
                "placeholder": "Explain this part of the routine",
            },
        ),
        "music.play": (),
        "music.pause": (),
        "music.play_pause": (),
        "music.next": (),
        "music.previous": (),
        "music.set_volume": (
            {"key": "volume", "label": "Volume", "kind": "text", "default": "100", "required": True, "placeholder": "0–100 or {custom.music_volume}"},
        ),
        "music.set_muted": (
            {"key": "muted", "label": "Muted", "kind": "choice", "default": True, "choices": (("Yes", True), ("No", False))},
        ),
        "twitch.send_chat_message": (
            {"key": "message", "label": "Message", "kind": "multiline", "default": "", "required": True, "placeholder": "Hello {user.display_name}!"},
            {"key": "as_bot", "label": "", "kind": "bool", "default": True, "text": "Send through the configured bot account"},
        ),
        "twitch.send_pinned_message": (
            {"key": "message", "label": "Message", "kind": "multiline", "default": "", "required": True, "placeholder": "Important message for {user.display_name}"},
        ),
        "twitch.resolve_user": (
            {"key": "reference", "label": "User ID or login", "kind": "text", "default": "{command.target}", "required": True, "placeholder": "{command.target}, {user.id}, @username, or a Twitch ID"},
        ),
        "twitch.shoutout_user": (
            {"key": "target", "label": "Target User", "kind": "text", "default": "{command.data}", "required": True, "placeholder": "Twitch login, user ID, or Variable"},
        ),
        "twitch.get_user_clip": (
            {"key": "target", "label": "Target User", "kind": "text", "default": "{user.id}", "required": True, "placeholder": "Twitch login, user ID, or Variable"},
            {"key": "selection_mode", "label": "Selection", "kind": "choice", "default": "random", "choices": (("Random", "random"), ("Random Featured", "random_featured"), ("Recent", "recent"), ("Most Viewed", "most_viewed"))},
        ),
        "twitch.get_user_info": (
            {"key": "target", "label": "Target User", "kind": "text", "default": "{user.id}", "required": True, "placeholder": "Twitch login, user ID, or Variable"},
        ),
        "twitch.get_stream_information": (),
        "twitch.create_poll": (
            {"key": "title", "label": "Poll title", "kind": "text", "required": True, "placeholder": "Up to 60 characters"},
            {"key": "choices", "label": "Choices", "kind": "multiline", "required": True, "placeholder": "2–5 choices in display order, one per line (up to 25 characters each)"},
            {"key": "duration", "label": "Duration (seconds)", "kind": "text", "default": "60", "required": True, "placeholder": "15–1800 or a Variable"},
            {"key": "channel_points_voting_enabled", "label": "", "kind": "bool", "default": False, "text": "Allow extra votes with Channel Points"},
            {"key": "channel_points_per_vote", "label": "Points per extra vote", "kind": "text", "default": "100", "placeholder": "1–1,000,000 or a Variable"},
        ),
        "twitch.end_poll": (
            *_engagement_target("Poll"),
            {"key": "end_status", "label": "Operation", "kind": "choice", "default": "TERMINATED", "choices": (("Terminate voting (keep results visible)", "TERMINATED"), ("Archive (hide the poll from chat)", "ARCHIVED"))},
        ),
        "twitch.get_poll_information": _engagement_target("Poll", lookup=True),
        "twitch.create_prediction": (
            {"key": "title", "label": "Prediction title", "kind": "text", "required": True, "placeholder": "Up to 45 characters"},
            {"key": "outcomes", "label": "Outcomes", "kind": "multiline", "required": True, "placeholder": "2–10 outcomes in display order, one per line (up to 25 characters each)"},
            {"key": "prediction_window", "label": "Entry window (seconds)", "kind": "text", "default": "60", "required": True, "placeholder": "1–1800 or a Variable"},
        ),
        "twitch.lock_prediction": _engagement_target("Prediction"),
        "twitch.resolve_prediction": (
            *_engagement_target("Prediction"),
            {"key": "winner", "label": "Winning outcome", "kind": "text", "required": True, "placeholder": "Outcome ID, exact title, or Variable"},
        ),
        "twitch.cancel_prediction": _engagement_target("Prediction"),
        "twitch.get_prediction_information": _engagement_target("Prediction", lookup=True),
        "twitch.get_follow_relationship": (
            {"key": "user_id", "label": "Target user ID", "kind": "text", "default": "{automation.target_user_id}", "required": True},
        ),
        "twitch.build_command_list": (
            {"key": "maximum_characters", "label": "Maximum characters", "kind": "number", "default": 440, "minimum": 50, "maximum": 480},
        ),
        "twitch.build_social_links_message": (
            {"key": "maximum_characters", "label": "Maximum characters", "kind": "number", "default": 480, "minimum": 50, "maximum": 480},
            {"key": "output_variable", "label": "Optional output name", "kind": "text", "default": "", "placeholder": "Blank uses social_links_message"},
        ),
        "twitch.run_commercial": (
            {"key": "length", "label": "Length", "kind": "choice", "default": 30, "choices": (("30 seconds", 30), ("60 seconds", 60), ("90 seconds", 90), ("120 seconds", 120), ("150 seconds", 150), ("180 seconds", 180))},
        ),
        "twitch.snooze_ad": (),
        "twitch.update_stream_title": (
            {"key": "title", "label": "Stream title", "kind": "text", "default": "", "required": True, "placeholder": "Playing {stream.category} with {user.display_name}"},
        ),
        "twitch.update_stream_category": (
            {"key": "category", "label": "Category name", "kind": "text", "default": "", "required": True, "placeholder": "Science & Technology"},
        ),
        "twitch.moderate_user": (
            {"key": "action", "label": "Action", "kind": "choice", "default": "timeout", "choices": (("Timeout", "timeout"), ("Ban", "ban"), ("Unban", "unban"), ("Delete message", "delete_message"))},
            {"key": "user", "label": "User ID or login", "kind": "text", "default": "{user.id}", "required": True, "placeholder": "{user.id}, {command.target}, or a login"},
            {"key": "duration_seconds", "label": "Timeout duration", "kind": "number", "default": 600, "minimum": 1, "maximum": 1209600, "suffix": " seconds"},
            {"key": "reason", "label": "Reason", "kind": "text", "default": "", "placeholder": "Optional; up to 500 characters"},
            {"key": "message_id", "label": "Message ID", "kind": "text", "default": "{chat.message_id}", "placeholder": "Used only by Delete message"},
        ),
        "twitch.update_redemption": (
            {"key": "reward_id", "label": "Reward ID", "kind": "text", "default": "{event.reward_id}", "required": True},
            {"key": "redemption_id", "label": "Redemption ID", "kind": "text", "default": "{event.redemption_id}", "required": True},
            {"key": "action", "label": "Result", "kind": "choice", "default": "fulfill", "choices": (("Fulfill", "fulfill"), ("Cancel and refund", "refund"))},
        ),
        "counter.increase": (
            {"key": "counter_id", "label": "Counter", "kind": "counter", "default": "", "required": True},
            {"key": "scopes", "label": "Update", "kind": "counter_scopes", "default": ()},
            {"key": "amount", "label": "Amount", "kind": "text", "default": "1", "required": True, "placeholder": "1, 0.5, or {command.data}"},
        ),
        "counter.decrease": (
            {"key": "counter_id", "label": "Counter", "kind": "counter", "default": "", "required": True},
            {"key": "scopes", "label": "Update", "kind": "counter_scopes", "default": ()},
            {"key": "amount", "label": "Amount", "kind": "text", "default": "1", "required": True, "placeholder": "1, 0.5, or {command.data}"},
        ),
        "counter.set_value": (
            {"key": "counter_id", "label": "Counter", "kind": "counter", "default": "", "required": True},
            {"key": "scopes", "label": "Update", "kind": "counter_scopes", "default": ()},
            {"key": "value", "label": "Value", "kind": "text", "default": "0", "required": True, "placeholder": "4.5 or {command.data}"},
        ),
        "counter.reset": (
            {"key": "counter_id", "label": "Counter", "kind": "counter", "default": "", "required": True},
            {"key": "scopes", "label": "Reset", "kind": "counter_scopes", "default": ()},
        ),
        "core.launch_application": (
            {"key": "executable", "label": "Application", "kind": "file", "default": "", "required": True},
            {"key": "arguments", "label": "Arguments", "kind": "text", "default": "", "placeholder": "Optional command-line arguments"},
            {"key": "working_directory", "label": "Working folder", "kind": "folder", "default": ""},
            {"key": "start_minimized", "label": "", "kind": "bool", "default": False, "text": "Start minimized"},
            {"key": "only_if_not_running", "label": "", "kind": "bool", "default": True, "text": "Only launch if it is not already running"},
        ),
        "core.close_application": (
            {"key": "process_name", "label": "Process name", "kind": "text", "default": "", "required": True, "placeholder": "obs64.exe"},
            {"key": "force", "label": "", "kind": "bool", "default": False, "text": "Force close if a normal close fails"},
        ),
        "core.wait": (
            {"key": "duration", "label": "Duration", "kind": "text", "default": "1", "required": True, "placeholder": "8 or {custom.overlay_delay}"},
            {"key": "unit", "label": "Unit", "kind": "choice", "default": "seconds", "choices": (("Milliseconds", "milliseconds"), ("Seconds", "seconds"), ("Minutes", "minutes"))},
        ),
        "core.random_delay": (
            {"key": "minimum_seconds", "label": "Minimum", "kind": "number", "default": 1.0, "minimum": 0.0, "maximum": 86400.0, "suffix": " seconds"},
            {"key": "maximum_seconds", "label": "Maximum", "kind": "number", "default": 5.0, "minimum": 0.0, "maximum": 86400.0, "suffix": " seconds"},
        ),
        "core.wait_for_service": (
            {"key": "service", "label": "Service", "kind": "choice", "default": "obs", "choices": (("OBS Studio", "obs"), ("Twitch", "twitch"))},
            {"key": "timeout_seconds", "label": "Timeout", "kind": "number", "default": 15.0, "minimum": 0.1, "maximum": 3600.0, "suffix": " seconds"},
        ),
        "core.open_target": (
            {"key": "target", "label": "File, folder, or URL", "kind": "target", "default": "", "required": True, "placeholder": "https://twitch.tv or C:/path"},
        ),
        "core.show_notification": (
            {"key": "title", "label": "Title", "kind": "text", "default": "Streamhouse Hub", "required": True, "placeholder": "Stream reminder"},
            {"key": "message", "label": "Message", "kind": "multiline", "default": "", "required": True, "placeholder": "{user.display_name} triggered a reminder"},
            {"key": "icon", "label": "Icon", "kind": "choice", "default": "information", "choices": (("Information", "information"), ("Warning", "warning"), ("Critical", "critical"), ("No icon", "none"))},
            {"key": "duration_seconds", "label": "Display duration", "kind": "number", "default": 5, "minimum": 1, "maximum": 60, "suffix": " seconds"},
        ),
        "core.play_audio": (
            {"key": "file", "label": "Audio file", "kind": "file", "default": "", "required": True, "placeholder": "C:/Sounds/{automation.random_number}.mp3"},
            {"key": "volume", "label": "Volume", "kind": "number", "default": 80, "minimum": 0, "maximum": 100, "suffix": "%"},
            {"key": "wait_for_completion", "label": "", "kind": "bool", "default": False, "text": "Wait until audio finishes"},
            {"key": "timeout_seconds", "label": "Timeout", "kind": "number", "default": 30.0, "minimum": 0.1, "maximum": 86400.0, "suffix": " seconds"},
        ),
        "core.create_global_variable": (
            {"key": "name", "label": "Variable name", "kind": "text", "default": "", "required": True, "placeholder": "death_count"},
            {"key": "value", "label": "Value", "kind": "text", "default": "", "placeholder": "0 or a template such as {user.display_name}"},
        ),
        "core.create_session_variable": (
            {"key": "name", "label": "Variable name", "kind": "text", "default": "", "required": True, "placeholder": "current_song"},
            {"key": "value", "label": "Value", "kind": "text", "default": "", "placeholder": "Value is forgotten when Streamhouse Hub closes"},
        ),
        "core.create_routine_variable": (
            {"key": "name", "label": "Variable name", "kind": "text", "default": "", "required": True, "placeholder": "winner"},
            {"key": "value", "label": "Value", "kind": "text", "default": "", "placeholder": "Shared with nested routines during this run"},
        ),
        "core.delete_variable": (
            {"key": "name", "label": "Variable name", "kind": "text", "default": "", "required": True, "placeholder": "death_count"},
        ),
        "core.adjust_variable": (
            {"key": "name", "label": "Variable name", "kind": "text", "default": "", "required": True, "placeholder": "death_count"},
            {"key": "amount", "label": "Amount", "kind": "number", "default": 1.0, "minimum": -1000000.0, "maximum": 1000000.0},
        ),
        "core.toggle_variable": (
            {"key": "name", "label": "Variable name", "kind": "text", "default": "", "required": True, "placeholder": "feature_enabled"},
        ),
        "core.run_routine": (
            {"key": "routine_id", "label": "Routine", "kind": "routine", "default": "", "required": True},
            {"key": "stop_on_failure", "label": "", "kind": "bool", "default": True, "text": "Stop this routine if the nested routine fails"},
        ),
        "core.format_duration": (
            {"key": "start", "label": "Start date/time", "kind": "text", "default": "", "placeholder": "{automation.stream_started_at} or {automation.followed_at}"},
            {"key": "end", "label": "End date/time", "kind": "text", "default": "", "placeholder": "Optional; blank uses the current time"},
            {"key": "seconds", "label": "Duration in seconds", "kind": "text", "default": "", "placeholder": "Optional alternative to start/end dates"},
            {"key": "output_variable", "label": "Output variable", "kind": "text", "default": "formatted_duration", "required": True},
        ),
        "core.select_text": (
            {"key": "selector", "label": "Value to match", "kind": "text", "default": "", "required": True, "placeholder": "{automation.stream_status}"},
            {"key": "cases", "label": "Text for each value", "kind": "json", "default": {}, "placeholder": "{\"live\": \"Live for {automation.uptime}.\", \"offline\": \"Offline.\"}"},
            {"key": "default", "label": "Default text", "kind": "multiline", "default": "", "required": True},
            {"key": "output_variable", "label": "Output variable", "kind": "text", "default": "selected_text", "required": True},
        ),
        "core.set_routine_state": (
            {"key": "routine_id", "label": "Routine", "kind": "routine", "default": "", "required": True},
            {"key": "action", "label": "Action", "kind": "choice", "default": "toggle", "choices": (("Toggle", "toggle"), ("Enable", "enable"), ("Disable", "disable"))},
        ),
        "core.set_task_state": (
            {"key": "routine_id", "label": "Routine", "kind": "routine", "default": "", "required": True},
            {"key": "task_id", "label": "Task", "kind": "routine_task", "default": "", "required": True},
            {"key": "action", "label": "Action", "kind": "choice", "default": "toggle", "choices": (("Toggle", "toggle"), ("Enable", "enable"), ("Disable", "disable"))},
        ),
        "core.send_custom_event": (
            {"key": "event_name", "label": "Event Name", "kind": "text", "default": "", "required": True, "placeholder": "break.started"},
            {"key": "event_data", "label": "Event Data", "kind": "multiline", "default": "", "preserve_whitespace": True},
        ),
        "core.set_trigger_state": (
            {"key": "routine_id", "label": "Routine", "kind": "routine", "default": "", "required": True},
            {"key": "trigger_id", "label": "Trigger", "kind": "routine_trigger", "default": "", "required": True},
            {"key": "action", "label": "State", "kind": "choice", "default": "toggle", "choices": (("Enable", "enable"), ("Disable", "disable"), ("Toggle", "toggle"))},
        ),
        "core.log_message": (
            {"key": "message", "label": "Message", "kind": "multiline", "default": "", "required": True, "preserve_whitespace": True},
            {"key": "level", "label": "Log Level", "kind": "choice", "default": "info", "choices": (("Debug", "debug"), ("Info", "info"), ("Warning", "warning"), ("Error", "error"))},
        ),
        "core.http_request": (
            {"key": "url", "label": "URL", "kind": "text", "default": "", "required": True, "placeholder": "https://example.com/status"},
            {"key": "method", "label": "Method", "kind": "choice", "default": "GET", "choices": tuple((method, method) for method in HTTP_METHODS)},
            {"key": "headers", "label": "Headers", "kind": "multiline", "default": "", "placeholder": "Accept: application/json"},
            {"key": "body", "label": "Body Variable", "kind": "text", "default": "", "placeholder": "{automation.request_body}"},
            {"key": "timeout_seconds", "label": "Timeout", "kind": "number", "default": 10, "minimum": 1, "maximum": 60, "suffix": " seconds"},
            {"key": "result_prefix", "label": "Result prefix (optional)", "kind": "text", "default": "", "placeholder": "status_check"},
        ),
        "core.keyboard_press": (
            {"key": "shortcut", "label": "Shortcut", "kind": "shortcut", "default": "", "required": True},
        ),
        "core.stop_audio": (),
        "core.set_queue_state": (
            {"key": "queue_id", "label": "Queue", "kind": "queue", "default": "", "required": True},
            {"key": "action", "label": "Action", "kind": "choice", "default": "toggle", "choices": (("Toggle pause", "toggle"), ("Pause", "pause"), ("Resume", "resume"))},
        ),
        "core.clear_queue": (
            {"key": "queue_id", "label": "Queue", "kind": "queue", "default": "", "required": True},
        ),
        "core.end_routine": (),
        "core.logic_get_input": (
            {"key": "name", "label": "Output variable", "kind": "text", "default": "input_result", "required": True},
            {"key": "title", "label": "Window title", "kind": "text", "default": "Streamhouse Hub Input", "required": True},
            {"key": "prompt", "label": "Prompt", "kind": "text", "default": "Enter a value:", "required": True},
            {"key": "default", "label": "Default text", "kind": "text", "default": ""},
            {"key": "break_on_cancel", "label": "", "kind": "bool", "default": False, "text": "Break the routine if the input is cancelled"},
        ),
        "core.logic_random_number": (
            {"key": "name", "label": "Output variable", "kind": "text", "default": "random_number", "required": True},
            {"key": "mode", "label": "Number type", "kind": "choice", "default": "integer", "choices": (("Integer between two values", "integer"), ("Decimal from 0 to 1", "decimal"))},
            {"key": "minimum", "label": "Minimum", "kind": "number", "default": 0, "minimum": -1000000000, "maximum": 1000000000},
            {"key": "maximum", "label": "Maximum", "kind": "number", "default": 100, "minimum": -1000000000, "maximum": 1000000000},
        ),
        "core.logic_random_choice": (
            {"key": "choices", "label": "Weighted choices", "kind": "random_choices", "default": []},
        ),
        "core.file_read": (
            {"key": "path", "label": "Text file", "kind": "file", "default": "", "required": True},
            {"key": "variable", "label": "Output variable", "kind": "text", "default": "file_text", "required": True},
            {"key": "trim", "label": "", "kind": "bool", "default": False, "text": "Trim whitespace from the beginning and end"},
            {"key": "stop_on_failure", "label": "", "kind": "bool", "default": True, "text": "Stop the routine if the file cannot be read"},
        ),
        "core.file_random_line": (
            {"key": "path", "label": "Text file", "kind": "file", "default": "", "required": True},
            {"key": "variable", "label": "Output variable", "kind": "text", "default": "random_line", "required": True},
            {"key": "ignore_blank_lines", "label": "", "kind": "bool", "default": True, "text": "Ignore blank lines"},
            {"key": "stop_on_failure", "label": "", "kind": "bool", "default": True, "text": "Stop the routine if the file cannot be read"},
        ),
        "core.file_specific_line": (
            {"key": "path", "label": "Text file", "kind": "file", "default": "", "required": True},
            {"key": "line_number", "label": "Line number", "kind": "text", "default": "1", "required": True, "placeholder": "1 or {automation.line_number}"},
            {"key": "variable", "label": "Output variable", "kind": "text", "default": "file_line", "required": True},
            {"key": "ignore_blank_lines", "label": "", "kind": "bool", "default": False, "text": "Ignore blank lines when counting"},
            {"key": "stop_on_failure", "label": "", "kind": "bool", "default": True, "text": "Stop the routine if the line cannot be read"},
        ),
        "core.file_write": (
            {"key": "path", "label": "Text file", "kind": "file", "default": "", "required": True},
            {"key": "mode", "label": "Write mode", "kind": "choice", "default": "append", "choices": (("Append to the file", "append"), ("Overwrite the file", "overwrite"))},
            {"key": "text", "label": "Text", "kind": "multiline", "default": "", "placeholder": "{user.display_name} redeemed {event.reward}"},
            {"key": "add_newline", "label": "", "kind": "bool", "default": True, "text": "Add a new line after the text"},
            {"key": "create_folders", "label": "", "kind": "bool", "default": False, "text": "Create missing parent folders"},
            {"key": "stop_on_failure", "label": "", "kind": "bool", "default": True, "text": "Stop the routine if the file cannot be written"},
        ),
        "core.path_exists": (
            {"key": "path", "label": "Path", "kind": "target", "default": "", "required": True},
            {"key": "path_type", "label": "Expected type", "kind": "choice", "default": "either", "choices": (("File or folder", "either"), ("File", "file"), ("Folder", "folder"))},
            {"key": "variable", "label": "Output variable", "kind": "text", "default": "path_exists", "required": True},
        ),
        "core.file_count_lines": (
            {"key": "path", "label": "Text file", "kind": "file", "default": "", "required": True},
            {"key": "variable", "label": "Output variable", "kind": "text", "default": "line_count", "required": True},
            {"key": "ignore_blank_lines", "label": "", "kind": "bool", "default": False, "text": "Do not count blank lines"},
            {"key": "stop_on_failure", "label": "", "kind": "bool", "default": True, "text": "Stop the routine if the file cannot be read"},
        ),
        "core.if": (
            {"key": "left", "label": "Left Value", "kind": "text", "default": "", "required": True, "placeholder": "{counter.deaths.total}"},
            {"key": "operator", "label": "Comparison", "kind": "choice", "default": "equals", "choices": IF_COMPARISON_CHOICES},
            {"key": "right", "label": "Right Value", "kind": "text", "default": ""},
            {"key": "group_id", "label": "User Group", "kind": "user_group", "default": ""},
            {"key": "ignore_case", "label": "", "kind": "bool", "default": False, "text": "Ignore uppercase and lowercase differences"},
        ),
        "core.logic_switch": (
            {"key": "input", "label": "Input", "kind": "text", "default": "", "required": True, "placeholder": "{event.reward}"},
            {"key": "cases", "label": "Cases", "kind": "switch_cases", "default": {}},
            {"key": "default_routine_id", "label": "Default routine", "kind": "routine", "default": ""},
            {"key": "ignore_case", "label": "", "kind": "bool", "default": True, "text": "Ignore uppercase and lowercase differences"},
        ),
        "core.logic_while": (
            {"key": "left", "label": "Input", "kind": "text", "default": "", "required": True, "placeholder": "{automation.counter}"},
            {"key": "operator", "label": "Comparison", "kind": "choice", "default": "less_than", "choices": COMPARISON_CHOICES},
            {"key": "right", "label": "Value", "kind": "text", "default": "10"},
            {"key": "routine_id", "label": "Repeat routine", "kind": "routine", "default": "", "required": True},
            {"key": "max_iterations", "label": "Maximum iterations", "kind": "number", "default": 100, "minimum": 1, "maximum": 10000},
            {"key": "timeout_seconds", "label": "Time limit", "kind": "number", "default": 10, "minimum": 0.1, "maximum": 3600, "suffix": " seconds"},
        ),
        "core.run_python_script": (
            {"key": "script", "label": "Python script", "kind": "python_file", "default": "", "required": True, "placeholder": "C:/path/to/script.py"},
            {"key": "python_executable", "label": "Python executable", "kind": "file", "default": "", "placeholder": "Optional; automatically uses Streamhouse Hub's Python when available"},
            {"key": "arguments", "label": "Arguments", "kind": "text", "default": "", "placeholder": "Optional, for example: --user \"{user.display_name}\""},
            {"key": "working_directory", "label": "Working folder", "kind": "folder", "default": ""},
            {"key": "timeout_seconds", "label": "Timeout", "kind": "number", "default": 30.0, "minimum": 0.1, "maximum": 86400.0, "suffix": " seconds"},
            {"key": "wait_for_completion", "label": "", "kind": "bool", "default": True, "text": "Wait for the script to finish"},
            {"key": "capture_output", "label": "", "kind": "bool", "default": True, "text": "Capture script output in run history"},
            {"key": "stop_on_failure", "label": "", "kind": "bool", "default": True, "text": "Stop the routine if the script fails or times out"},
        ),
        "obs.set_program_scene": (
            {"key": "scene", "label": "Scene", "kind": "obs_scene", "default": "", "required": True},
        ),
        "obs.set_preview_scene": (
            {"key": "scene", "label": "Preview scene", "kind": "obs_scene", "default": "", "required": True},
        ),
        "obs.set_scene_item_enabled": (
            {"key": "scene", "label": "Scene", "kind": "obs_scene", "default": "", "required": True},
            {"key": "source", "label": "Source", "kind": "obs_source", "default": "", "required": True},
            {"key": "action", "label": "Action", "kind": "choice", "default": "toggle", "choices": (("Toggle", "toggle"), ("Show", "show"), ("Hide", "hide"))},
        ),
        "obs.set_input_mute": (
            {"key": "input", "label": "Audio input", "kind": "obs_input", "default": "", "required": True},
            {"key": "action", "label": "Action", "kind": "choice", "default": "toggle", "choices": (("Toggle mute", "toggle"), ("Mute", "mute"), ("Unmute", "unmute"))},
        ),
        "obs.set_input_volume": (
            {"key": "input", "label": "Audio input", "kind": "obs_input", "default": "", "required": True},
            {"key": "volume_db", "label": "Volume", "kind": "number", "default": 0.0, "minimum": -100.0, "maximum": 26.0, "suffix": " dB"},
        ),
        "obs.set_source_filter_state": (
            {"key": "source", "label": "Source", "kind": "obs_input", "default": "", "required": True},
            {"key": "filter", "label": "Filter", "kind": "obs_filter", "default": "", "required": True},
            {"key": "action", "label": "Action", "kind": "choice", "default": "toggle", "choices": (("Toggle", "toggle"), ("Enable", "enable"), ("Disable", "disable"))},
        ),
        "obs.set_scene_filter_state": (
            {"key": "scene", "label": "Scene", "kind": "obs_scene", "default": "", "required": True},
            {"key": "filter", "label": "Filter", "kind": "obs_filter", "default": "", "required": True},
            {"key": "action", "label": "Action", "kind": "choice", "default": "toggle", "choices": (("Toggle", "toggle"), ("Enable", "enable"), ("Disable", "disable"))},
        ),
        "obs.set_text_source": (
            {"key": "input", "label": "Text source", "kind": "obs_input", "default": "", "required": True},
            {"key": "text", "label": "Text", "kind": "multiline", "default": "", "placeholder": "Now playing: {stream.category}", "preserve_whitespace": True},
        ),
        "obs.set_image_source": (
            {"key": "input", "label": "Image source", "kind": "obs_input", "default": "", "required": True},
            {"key": "file", "label": "Image file", "kind": "file", "default": "", "required": True},
        ),
        "obs.set_browser_source_url": (
            {"key": "input", "label": "Browser Source", "kind": "obs_input", "default": "", "required": True},
            {"key": "url", "label": "URL", "kind": "text", "default": "{automation.clip_embed_url}", "required": True, "placeholder": "https://example.com or {automation.clip_embed_url}"},
        ),
        "obs.set_media_source_file": (
            {"key": "input", "label": "Media Source", "kind": "obs_input", "default": "", "required": True},
            {"key": "file", "label": "Media file", "kind": "file", "default": "", "required": True},
        ),
        "obs.set_source_audio_track": (
            {"key": "input", "label": "Source", "kind": "obs_input", "default": "", "required": True},
            {"key": "track", "label": "Audio output track", "kind": "choice", "default": 1, "choices": tuple((f"Track {track}", track) for track in range(1, 7))},
            {"key": "action", "label": "Routing action", "kind": "choice", "default": "toggle", "choices": (("Enable on track", "enable"), ("Disable on track", "disable"), ("Toggle on track", "toggle"))},
        ),
        "obs.set_color_source_color": (
            {"key": "input", "label": "Color Source", "kind": "obs_input", "default": "", "required": True},
            {"key": "color", "label": "Color", "kind": "text", "default": "#FFFFFF", "required": True, "placeholder": "#RRGGBB"},
        ),
        "obs.restart_media_source": (
            {"key": "input", "label": "Media Source", "kind": "obs_input", "default": "", "required": True},
        ),
        "obs.set_transition": (
            {"key": "transition", "label": "Transition", "kind": "obs_transition", "default": "", "required": True},
        ),
        "obs.take_screenshot": (
            {"key": "target_type", "label": "Target type", "kind": "choice", "default": "source", "choices": (("Source", "source"), ("Scene", "scene"))},
            {"key": "target", "label": "Target name", "kind": "obs_screenshot_target", "default": "", "required": True},
            {"key": "file", "label": "Output file", "kind": "screenshot_file", "default": "", "required": True},
        ),
        "obs.set_source_transform": (
            {"key": "scene", "label": "Scene", "kind": "obs_scene", "default": "", "required": True},
            {"key": "source", "label": "Source", "kind": "obs_source", "default": "", "required": True},
            {"key": "position_x", "label": "Position X", "kind": "text", "default": "", "placeholder": "Leave blank to preserve"},
            {"key": "position_y", "label": "Position Y", "kind": "text", "default": "", "placeholder": "Leave blank to preserve"},
            {"key": "scale_x", "label": "Scale X", "kind": "text", "default": "", "placeholder": "Leave blank to preserve"},
            {"key": "scale_y", "label": "Scale Y", "kind": "text", "default": "", "placeholder": "Leave blank to preserve"},
            {"key": "rotation", "label": "Rotation", "kind": "text", "default": "", "placeholder": "Leave blank to preserve"},
            {"key": "crop_top", "label": "Crop top", "kind": "text", "default": "", "placeholder": "Leave blank to preserve"},
            {"key": "crop_right", "label": "Crop right", "kind": "text", "default": "", "placeholder": "Leave blank to preserve"},
            {"key": "crop_bottom", "label": "Crop bottom", "kind": "text", "default": "", "placeholder": "Leave blank to preserve"},
            {"key": "crop_left", "label": "Crop left", "kind": "text", "default": "", "placeholder": "Leave blank to preserve"},
        ),
        "obs.create_record_chapter": (
            {"key": "title", "label": "Chapter title", "kind": "text", "default": "", "required": True, "placeholder": "Chapter name or canonical Variable"},
        ),
        "obs.stream_control": (
            {"key": "action", "label": "Action", "kind": "choice", "default": "start", "choices": (("Start streaming", "start"), ("Stop streaming", "stop"))},
        ),
        "obs.record_control": (
            {"key": "action", "label": "Action", "kind": "choice", "default": "start", "choices": (("Start recording", "start"), ("Stop recording", "stop"), ("Pause recording", "pause"), ("Resume recording", "resume"))},
        ),
        "obs.replay_buffer_control": (
            {"key": "action", "label": "Action", "kind": "choice", "default": "save", "choices": (("Save replay", "save"), ("Start replay buffer", "start"), ("Stop replay buffer", "stop"))},
        ),
        "obs.media_control": (
            {"key": "input", "label": "Media source", "kind": "obs_input", "default": "", "required": True},
            {"key": "action", "label": "Action", "kind": "choice", "default": "restart", "choices": (("Play", "play"), ("Pause", "pause"), ("Stop", "stop"), ("Restart", "restart"), ("Next", "next"), ("Previous", "previous"))},
        ),
        "obs.trigger_hotkey": (
            {"key": "hotkey", "label": "Hotkey", "kind": "obs_hotkey", "default": "", "required": True},
        ),
        "obs.set_studio_mode": (
            {"key": "enabled", "label": "Studio Mode", "kind": "choice", "default": True, "choices": (("Enable", True), ("Disable", False))},
        ),
        "obs.raw_request": (
            {"key": "request_type", "label": "Request type", "kind": "text", "default": "GetVersion", "required": True},
            {"key": "request_data", "label": "Request data", "kind": "json", "default": {}},
        ),
    }
    TEMPLATED_FIELDS = VARIABLE_INPUT_FIELDS
    OBS_PRIMARY_DISCOVERY: dict[str, str] = {
        "obs.set_program_scene": "obs_scene",
        "obs.set_preview_scene": "obs_scene",
        "obs.set_scene_item_enabled": "obs_scene",
        "obs.set_input_mute": "obs_input",
        "obs.set_input_volume": "obs_input",
        "obs.set_source_filter_state": "obs_input",
        "obs.set_scene_filter_state": "obs_scene",
        "obs.set_text_source": "obs_input",
        "obs.set_image_source": "obs_input",
        "obs.set_browser_source_url": "obs_input",
        "obs.set_media_source_file": "obs_input",
        "obs.set_source_audio_track": "obs_input",
        "obs.set_color_source_color": "obs_input",
        "obs.restart_media_source": "obs_input",
        "obs.set_transition": "obs_transition",
        "obs.take_screenshot": "obs_screenshot_target",
        "obs.set_source_transform": "obs_scene",
        "obs.media_control": "obs_input",
        "obs.trigger_hotkey": "obs_hotkey",
    }

    def __init__(
        self,
        task_type: str,
        parent: QWidget | None = None,
        task: TaskDefinition | None = None,
        obs_service: ObsWebSocketService | None = None,
        variables: dict[str, str] | None = None,
        routine_store: RoutineStore | None = None,
        queue_store: AutomationQueueStore | None = None,
        counter_service: CounterService | None = None,
        variable_registry: VariableRegistry | None = None,
        output_definitions: tuple[VariableDefinition, ...] = (),
        user_groups=None,
        fixed_condition_subject: str = "",
        trigger_options: Callable[[str], tuple[tuple[str, str], ...]] | None = None,
        publication=None,
    ) -> None:
        super().__init__(parent)
        self.task = task
        self.task_type = task.task_type if task is not None else task_type
        self.obs_service = obs_service
        self.variables = dict(variables or {})
        self.routine_store = routine_store
        self.trigger_options = trigger_options or (lambda _routine_id: ())
        self.queue_store = queue_store
        self.counter_service = counter_service
        self._publication = publication
        self._pending_counter = False
        self.variable_registry = variable_registry
        self._output_definitions = output_definitions
        self.user_groups = user_groups
        self.fixed_condition_subject = fixed_condition_subject
        self._obs_request_generation = 0
        self._obs_refresh_scheduled = False
        self.field_widgets: dict[str, dict[str, QWidget]] = {}
        self.variable_picker_buttons: dict[str, VariablePickerButton] = {}
        self.setWindowTitle("Edit Task" if task else "Add Task")
        if self.task_type == "core.if":
            self.setMinimumSize(680, 500)
            self.resize(720, 560)
        else:
            self.setMinimumWidth(
                360 if self.task_type == "obs.set_source_transform" else 620
            )
        layout = QVBoxLayout(self)
        form = QFormLayout()
        task_label = QLabel(self.LABELS.get(self.task_type, self.task_type))
        self.name_edit = QLineEdit(task.name if task else "")
        self.enabled_check = QCheckBox("Enabled")
        self.enabled_check.setChecked(task.enabled if task else True)
        form.addRow("Task", task_label)
        form.addRow("Name", self.name_edit)
        form.addRow("", self.enabled_check)
        layout.addLayout(form)

        obs_toolbar = QHBoxLayout()
        self.obs_choices_status = QLabel("")
        self.refresh_obs_choices_button = QPushButton("Refresh OBS Lists")
        self.refresh_obs_choices_button.clicked.connect(self._refresh_obs_choices)
        obs_toolbar.addWidget(self.obs_choices_status)
        obs_toolbar.addStretch()
        obs_toolbar.addWidget(self.refresh_obs_choices_button)
        layout.addLayout(obs_toolbar)

        layout.addWidget(self._build_page(self.task_type))
        if self.task_type == "core.play_audio":
            self._audio_preview = PlayAudioTask()
            preview_row = QHBoxLayout()
            self.test_audio_button = QPushButton("Test Audio")
            self.test_audio_button.setToolTip(
                "Previews a file using currently available Variables. "
                "Use Test Run to produce Variables from earlier tasks."
            )
            self.audio_test_status = QLabel("")
            self.audio_test_status.setWordWrap(True)
            preview_row.addWidget(self.test_audio_button)
            preview_row.addWidget(self.audio_test_status, 1)
            layout.addLayout(preview_row)
            self.test_audio_button.clicked.connect(self._test_audio)
            self.finished.connect(lambda _result: self._audio_preview.stop_all())
        if self.task_type == "core.run_python_script":
            warning = QLabel(
                "Trusted local code: this script runs outside Streamhouse Hub and has the "
                "same access to your computer as your user account. Only run "
                "scripts you trust. Trigger values are provided through arguments "
                "and STREAMHOUSE_* environment variables."
            )
            warning.setObjectName("pythonScriptWarning")
            warning.setWordWrap(True)
            warning.setStyleSheet(
                "background-color:#332b18; border:1px solid #80651f; "
                "border-radius:4px; color:#f2d675; padding:8px;"
            )
            layout.addWidget(warning)
            helpers = QLabel(
                "Available while Wait for the script to finish is enabled:\n"
                "hub.set_output(\"song\", value)  →  {automation.song}\n"
                "hub.get_variable(\"user.display_name\")\n"
                "hub.log(\"Script completed\")\n"
                "Outputs are available to later tasks and nested routines in "
                "this execution only."
            )
            helpers.setObjectName("pythonScriptHelpers")
            helpers.setWordWrap(True)
            helpers.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            helpers.setStyleSheet(
                "background-color:palette(base); border:1px solid palette(mid); "
                "border-radius:4px; padding:8px;"
            )
            layout.addWidget(helpers)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._update_page()
        state_changed = getattr(self.obs_service, "state_changed", None)
        if state_changed is not None and hasattr(state_changed, "connect"):
            state_changed.connect(self._obs_state_changed)
        self.finished.connect(lambda _result: self._invalidate_obs_request())
        self._schedule_obs_refresh()

    def _build_page(self, task_type: str) -> QWidget:
        if task_type == "core.if":
            config = normalize_task_config(
                task_type,
                self.task.config if self.task is not None else {},
            )
            self.condition_builder = ConditionBuilderWidget(
                config,
                registry=self.variable_registry,
                context=self.variables,
                extra_definitions=self._output_definitions,
                user_groups=self.user_groups,
                fixed_subject=self.fixed_condition_subject,
                parent=self,
            )
            self.field_widgets[task_type] = self.condition_builder.first_row_widgets()
            first_row = self.condition_builder.rows[0]
            self.variable_picker_buttons["left"] = first_row.left_picker
            self.variable_picker_buttons["right"] = first_row.right_picker
            return self.condition_builder
        page = QWidget()
        form = QFormLayout(page)
        if task_type == "obs.set_source_transform":
            form.setFieldGrowthPolicy(
                QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
            )
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.DontWrapRows)
            page.setMinimumWidth(self.SOURCE_TRANSFORM_CONTENT_MINIMUM_WIDTH)
        fields: dict[str, QWidget] = {}
        values = (
            normalize_task_config(task_type, self.task.config)
            if self.task and self.task.task_type == task_type
            else {}
        )
        schema = self.SCHEMAS.get(task_type, ())
        if task_type == "core.stop_audio":
            form.addRow(QLabel("Stops all audio started by Hub routines. Other apps are unaffected."))
        elif not schema:
            form.addRow(QLabel("This task provider has no editable settings."))
        engagement_rows = {}
        for spec in schema:
            key, kind = str(spec["key"]), str(spec["kind"])
            value = values.get(key, spec.get("default"))
            widget, row_widget = self._create_field(kind, spec, value)
            if task_type == "obs.set_source_transform":
                widget.setMinimumWidth(self.SOURCE_TRANSFORM_FIELD_MINIMUM_WIDTH)
            fields[key] = widget
            row_widget = self._with_variable_picker(key, widget, row_widget)
            if task_type in ENGAGEMENT_TASKS or task_type in GENERAL_SCHEMAS:
                engagement_rows[key] = row_widget
            form.addRow(str(spec.get("label", "")), row_widget)
        self.field_widgets[task_type] = fields
        if task_type == "twitch.update_chat_settings":
            def wire_duration(mode_key, duration_key):
                mode, duration = fields[mode_key], engagement_rows[duration_key]
                def refresh_duration():
                    duration.setEnabled(mode.currentData() == "on")
                refresh_duration()
                mode.currentIndexChanged.connect(refresh_duration)

            wire_duration("follower_mode", "follower_mode_duration")
            wire_duration("slow_mode", "slow_mode_wait_time")
        if task_type == "twitch.update_stream_language":
            picker = QComboBox()
            picker.addItem("Choose a language…", "")
            for code, label in sorted(LANGUAGES.items(), key=lambda row: row[1]):
                picker.addItem(f"{label} ({code})", code)
            picker.activated.connect(
                lambda index: fields["language"].setText(picker.itemData(index))
                if index else None
            )
            form.addRow("", picker)
        if task_type in ENGAGEMENT_TASKS:
            if "mode" in fields:
                selector = fields["mode"]
                identifier = engagement_rows["identifier"]
                identifier.setEnabled(selector.currentData() == "id")
                selector.currentIndexChanged.connect(
                    lambda: identifier.setEnabled(selector.currentData() == "id")
                )
            if "channel_points_voting_enabled" in fields:
                checkbox = fields["channel_points_voting_enabled"]
                cost = engagement_rows["channel_points_per_vote"]
                cost.setEnabled(checkbox.isChecked())
                checkbox.toggled.connect(cost.setEnabled)
        if task_type in {"core.http_request", "core.keyboard_press"}:
            hint = QLabel(
                "Use a non-secret URL without a query string. No credentials or redirects. "
                "Review the destination before enabling an imported task."
                if task_type == "core.http_request" else
                "The window in front when the task runs receives the shortcut."
            )
            hint.setWordWrap(True)
            form.addRow(hint)
        if task_type == "core.set_trigger_state":
            routine_combo, trigger_combo = fields["routine_id"], fields["trigger_id"]

            def populate_triggers(selected: str = "") -> None:
                trigger_combo.clear()
                trigger_combo.addItem("Choose a trigger…", "")
                for label, trigger_id in self.trigger_options(routine_combo.currentData()):
                    trigger_combo.addItem(label, trigger_id)
                trigger_combo.setCurrentIndex(max(trigger_combo.findData(selected), 0))

            populate_triggers("" if values.get("requires_relink") else str(values.get("trigger_id", "")))
            routine_combo.currentIndexChanged.connect(lambda _index: populate_triggers())
            if values.get("requires_relink"):
                form.addRow(QLabel("Choose the target trigger for this imported task."))
        if task_type in COUNTER_TASK_TYPES:
            self._wire_counter_scope_editor(fields)
        self._add_generated_output_hint(form, task_type, fields, values)
        if task_type == "obs.set_source_transform":
            scroll = QScrollArea()
            scroll.setObjectName("sourceTransformScrollArea")
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAsNeeded
            )
            scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            scroll.setWidget(page)
            return scroll
        return page

    def _with_variable_picker(
        self,
        key: str,
        editor: QWidget,
        row_widget: QWidget,
    ) -> QWidget:
        if key not in self.TEMPLATED_FIELDS.get(self.task_type, ()):
            return row_widget
        if not isinstance(editor, (QLineEdit, QTextEdit)):
            return row_widget
        container = QWidget()
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(row_widget, 1)
        button = VariablePickerButton(
            self.variable_registry,
            editor,
            self.variables,
            container,
            extra_definitions=self._output_definitions,
        )
        button.setObjectName(f"variablePickerButton_{key}")
        row.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
        self.variable_picker_buttons[key] = button
        return container

    def _wire_counter_scope_editor(self, fields: dict[str, QWidget]) -> None:
        counter = fields.get("counter_id")
        scopes = fields.get("scopes")
        if not isinstance(counter, QComboBox) or not isinstance(scopes, CounterScopesEditor):
            return

        def refresh(_index: int = -1) -> None:
            definition = (
                self.counter_service.get_counter(str(counter.currentData() or ""))
                if self.counter_service is not None
                else None
            )
            available = tuple(
                scope
                for _label, scope in COUNTER_SCOPE_OPTIONS
                if definition is not None and definition.tracks(scope)
            )
            scopes.set_counter_scopes(
                available,
                select_all=self.task is None,
            )

        counter.currentIndexChanged.connect(refresh)
        refresh()

    def _add_generated_output_hint(
        self,
        form: QFormLayout,
        task_type: str,
        fields: dict[str, QWidget],
        values: dict[str, object],
    ) -> None:
        key = output_config_key(task_type)
        editor = fields.get(key)
        if not key or not isinstance(editor, QLineEdit):
            return
        hint = QLabel()
        hint.setObjectName("generatedOutputPlaceholder")
        hint.setWordWrap(True)

        def refresh(text: str) -> None:
            config = dict(values)
            config[key] = text
            definitions = generated_output_definitions(task_type, config)
            if definitions:
                hint.setText(
                    "Generated placeholder: "
                    + ", ".join(definition.placeholder for definition in definitions)
                )
                hint.setProperty("state", "ready")
            else:
                hint.setText(
                    "Enter a lowercase output name; generated outputs use the automation.* namespace."
                )
                hint.setProperty("state", "error")
            hint.style().unpolish(hint)
            hint.style().polish(hint)

        editor.textChanged.connect(refresh)
        refresh(editor.text())
        form.addRow("Available afterward", hint)

    def _create_field(
        self, kind: str, spec: dict[str, object], value: object
    ) -> tuple[QWidget, QWidget]:
        if kind == "shortcut":
            editor = single_shortcut_editor(str(value or ""))
            return editor, editor
        if kind in {
            "text",
            "file",
            "folder",
            "target",
            "python_file",
            "screenshot_file",
        }:
            edit = QLineEdit(str(value or ""))
            edit.setPlaceholderText(str(spec.get("placeholder", "")))
            if kind == "text":
                return edit, edit
            container = QWidget()
            row = QHBoxLayout(container)
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(edit)
            if kind == "target":
                file_button = QPushButton("File…")
                folder_button = QPushButton("Folder…")
                file_button.clicked.connect(lambda: self._choose_file(edit))
                folder_button.clicked.connect(lambda: self._choose_folder(edit))
                row.addWidget(file_button)
                row.addWidget(folder_button)
            else:
                button = QPushButton("Browse…")
                button.clicked.connect(
                    (lambda: self._choose_screenshot_file(edit))
                    if kind == "screenshot_file"
                    else (lambda: self._choose_file(edit))
                    if kind == "file"
                    else (
                        lambda: self._choose_file(
                            edit, "Python Scripts (*.py *.pyw);;All Files (*)"
                        )
                    )
                    if kind == "python_file"
                    else (lambda: self._choose_folder(edit))
                )
                row.addWidget(button)
            return edit, container
        if kind == "multiline":
            edit = QTextEdit()
            edit.setAcceptRichText(False)
            edit.setMaximumHeight(120)
            edit.setPlaceholderText(str(spec.get("placeholder", "")))
            edit.setPlainText(str(value or ""))
            return edit, edit
        if kind == "bool":
            check = QCheckBox(str(spec.get("text", "")))
            check.setChecked(bool(value))
            return check, check
        if kind == "number":
            spin = QDoubleSpinBox()
            spin.setRange(float(spec.get("minimum", -1_000_000)), float(spec.get("maximum", 1_000_000)))
            spin.setDecimals(2)
            spin.setSuffix(str(spec.get("suffix", "")))
            spin.setValue(float(value or 0))
            return spin, spin
        if kind == "choice":
            combo = QComboBox()
            for label, data in spec.get("choices", ()):
                if spec.get("key") == "viewer_source" and data == "trigger" and "user_id" not in self.variables and self.task is None:
                    continue
                combo.addItem(str(label), data)
            index = combo.findData(value)
            combo.setCurrentIndex(max(index, 0))
            return combo, combo
        if kind == "counter":
            combo = QComboBox()
            combo.addItem("Choose a counter…", "")
            if self.counter_service is not None:
                for definition in self.counter_service.list_counters():
                    combo.addItem(definition.display_name, definition.counter_id)
                current_id = str(value or "")
                if current_id and combo.findData(current_id) < 0:
                    combo.addItem(f"Missing Counter — {current_id}", current_id)
                combo.addItem("+ Create New Counter…", "__create__")
                combo.activated.connect(lambda _index, field=combo: self._create_inline_counter(field))
            index = combo.findData(str(value or ""))
            combo.setCurrentIndex(max(index, 0))
            return combo, combo
        if kind == "counter_scopes":
            editor = CounterScopesEditor(value)
            return editor, editor
        if kind == "user_group":
            combo = QComboBox()
            combo.addItem("Choose a user group…", "")
            if self.user_groups is not None:
                for group in self.user_groups.list_groups():
                    combo.addItem(group.name, group.group_id)
            current_id = str(value or "")
            if current_id and combo.findData(current_id) < 0:
                combo.addItem("Missing Group", current_id)
            combo.setCurrentIndex(max(combo.findData(current_id), 0))
            return combo, combo
        if kind == "routine":
            combo = QComboBox()
            combo.addItem("Choose a routine…", "")
            if self.routine_store is not None:
                for routine in self.routine_store.routines:
                    combo.addItem(routine.name, routine.routine_id)
            index = combo.findData(str(value or ""))
            combo.setCurrentIndex(max(index, 0))
            return combo, combo
        if kind == "routine_trigger":
            combo = QComboBox()
            return combo, combo
        if kind == "routine_task":
            combo = QComboBox()
            combo.addItem("Choose a task...", "")
            if self.routine_store is not None:
                for routine in self.routine_store.routines:
                    for routine_task in routine.tasks:
                        combo.addItem(
                            f"{routine.name} / {routine_task.name}",
                            routine_task.task_id,
                        )
            index = combo.findData(str(value or ""))
            combo.setCurrentIndex(max(index, 0))
            return combo, combo
        if kind == "queue":
            combo = QComboBox()
            combo.addItem("Choose a queue...", "")
            if self.queue_store is not None:
                for queue in self.queue_store.queues:
                    combo.addItem(queue.name, queue.queue_id)
            index = combo.findData(str(value or ""))
            combo.setCurrentIndex(max(index, 0))
            return combo, combo
        if kind == "switch_cases":
            editor = SwitchCasesEditor(self.routine_store, value)
            editor.setMinimumHeight(180)
            return editor, editor
        if kind == "random_choices":
            editor = RandomChoicesEditor(self.routine_store, value)
            editor.setMinimumHeight(200)
            return editor, editor
        if kind.startswith("obs_"):
            combo = QComboBox()
            combo.setEditable(True)
            combo.setCurrentText(str(value or ""))
            combo.setProperty("obs_choice_kind", kind)
            has_dependent_choices = (
                kind == "obs_scene"
                and self.task_type
                in {
                    "obs.set_scene_item_enabled",
                    "obs.set_scene_filter_state",
                    "obs.set_source_transform",
                }
            ) or (
                kind == "obs_input"
                and self.task_type == "obs.set_source_filter_state"
            )
            if has_dependent_choices:
                combo.activated.connect(
                    lambda _index, field=combo, choice_kind=kind: (
                        self._refresh_obs_dependent_choices(
                            choice_kind, field.currentText()
                        )
                    )
                )
                if combo.lineEdit() is not None:
                    combo.lineEdit().editingFinished.connect(
                        lambda field=combo, choice_kind=kind: (
                            self._refresh_obs_dependent_choices(
                                choice_kind, field.currentText()
                            )
                        )
                    )
            return combo, combo
        if kind == "json":
            edit = QTextEdit()
            edit.setAcceptRichText(False)
            edit.setMaximumHeight(160)
            edit.setPlainText(json.dumps(value if isinstance(value, dict) else {}, indent=2))
            return edit, edit
        edit = QLineEdit(str(value or ""))
        return edit, edit

    def _create_inline_counter(self, combo: QComboBox) -> None:
        if combo.currentData() != "__create__" or self.counter_service is None:
            return
        dialog = CounterDefinitionDialog(self.counter_service, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            combo.setCurrentIndex(0)
            return
        if self._publication is not None:
            definition = dialog.values()
            service = self.counter_service

            def release() -> None:
                self._pending_counter = False
                self.setEnabled(True)

            def failed(message: str) -> None:
                release()
                combo.setCurrentIndex(0)
                QMessageBox.warning(self, "Could Not Create Counter", message)

            def completed(changed: bool) -> None:
                if not changed:
                    failed("The Counter was not saved.")
                    return
                release()
                service.notify_saved_counter(definition.counter_id)
                combo.insertItem(combo.count() - 1, definition.display_name, definition.counter_id)
                combo.setCurrentIndex(combo.findData(definition.counter_id))

            if self._publication.start(lambda: service.store.reserve_create(definition, apply_now=True), completed, failed):
                self._pending_counter = True
                self.setEnabled(False)
            else:
                failed("Another profile change is still in progress.")
            return
        try:
            definition = self.counter_service.create_counter(dialog.values())
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Could Not Create Counter", str(error))
            combo.setCurrentIndex(0)
            return
        combo.insertItem(combo.count() - 1, definition.display_name, definition.counter_id)
        combo.setCurrentIndex(combo.findData(definition.counter_id))

    def reject(self) -> None:
        if not self._pending_counter:
            super().reject()

    def _update_page(self) -> None:
        has_obs_discovery = self.task_type in self.OBS_PRIMARY_DISCOVERY
        self.refresh_obs_choices_button.setVisible(has_obs_discovery)
        self.obs_choices_status.setVisible(has_obs_discovery)
        if not has_obs_discovery:
            self.obs_choices_status.clear()
        if self.task_type == "core.run_python_script":
            fields = self.field_widgets[self.task_type]
            wait = fields["wait_for_completion"]
            dependent = (
                fields["timeout_seconds"],
                fields["capture_output"],
                fields["stop_on_failure"],
            )

            def update_script_mode(checked: bool) -> None:
                for widget in dependent:
                    widget.setEnabled(checked)

            wait.toggled.connect(update_script_mode)
            update_script_mode(wait.isChecked())
        if self.task_type == "core.play_audio":
            fields = self.field_widgets[self.task_type]
            wait = fields["wait_for_completion"]

            def update_audio_mode(checked: bool) -> None:
                fields["timeout_seconds"].setEnabled(checked)

            wait.toggled.connect(update_audio_mode)
            update_audio_mode(wait.isChecked())
        if self.task_type == "core.logic_random_number":
            fields = self.field_widgets[self.task_type]
            mode = fields["mode"]

            def update_random_mode(_index: int = 0) -> None:
                integer_mode = mode.currentData() == "integer"
                fields["minimum"].setEnabled(integer_mode)
                fields["maximum"].setEnabled(integer_mode)

            mode.currentIndexChanged.connect(update_random_mode)
            update_random_mode()
        if self.task_type == "obs.take_screenshot":
            target_type = self.field_widgets[self.task_type]["target_type"]
            if isinstance(target_type, QComboBox):
                target_type.currentIndexChanged.connect(self._refresh_obs_choices)
        if self.task_type == "core.logic_while":
            fields = self.field_widgets[self.task_type]
            operator = fields["operator"]

            def update_condition(_value: object = None) -> None:
                fields["right"].setEnabled(
                    str(operator.currentData()) not in UNARY_OPERATORS
                )

            def update_condition_type(_text: str = "") -> None:
                selected = operator.currentData()
                data_type = None
                if self.variable_registry is not None:
                    value = fields["left"].text().strip()
                    definition = (
                        self.variable_registry.definition(value)
                        if value.startswith("{") and value.endswith("}")
                        else None
                    )
                    if definition is None and value.startswith("{") and value.endswith("}"):
                        name = value[1:-1].strip().casefold()
                        definition = next(
                            (
                                item for item in self._output_definitions
                                if item.name == name
                            ),
                            None,
                        )
                    data_type = definition.data_type if definition is not None else None
                choices = comparison_choices_for_type(data_type)
                operator.blockSignals(True)
                operator.clear()
                for label, value in choices:
                    operator.addItem(label, value)
                if operator.findData(selected) < 0 and selected:
                    saved_label = next(
                        (
                            label
                            for label, value in COMPARISON_CHOICES
                            if value == selected
                        ),
                        str(selected),
                    )
                    operator.addItem(f"{saved_label} (saved)", selected)
                operator.setCurrentIndex(max(0, operator.findData(selected)))
                operator.blockSignals(False)
                update_condition()

            operator.currentIndexChanged.connect(update_condition)
            fields["left"].textChanged.connect(update_condition_type)
            update_condition_type()
        if self.task is None:
            label = self.LABELS.get(self.task_type, self.task_type)
            self.name_edit.setText(label.partition("—")[2].strip() or label)

    def _test_audio(self) -> None:
        fields = self.field_widgets["core.play_audio"]
        config = {
            "file": fields["file"].text().strip(),
            "volume": fields["volume"].value(),
            "wait_for_completion": False,
        }
        self._audio_preview.stop_all()
        result = self._audio_preview.execute(
            TaskDefinition(
                task_id="audio-preview",
                task_type="core.play_audio",
                name="Audio preview",
                config=config,
            ),
            TriggerEvent(
                trigger_id="audio-preview",
                service="core",
                trigger_type="preview",
                context=self.variables,
            ),
        )
        self.audio_test_status.setText(result.detail)
        self.audio_test_status.setProperty(
            "state", "success" if result.succeeded else "error"
        )
        self.audio_test_status.style().unpolish(self.audio_test_status)
        self.audio_test_status.style().polish(self.audio_test_status)

    def _choose_file(
        self, edit: QLineEdit, file_filter: str = "All Files (*)"
    ) -> None:
        filename, _filter = QFileDialog.getOpenFileName(
            self, "Choose File", edit.text(), file_filter
        )
        if filename:
            edit.setText(filename)

    def _choose_screenshot_file(self, edit: QLineEdit) -> None:
        original_path = edit.text().strip()
        suggested_path = original_path or "screenshot.png"
        selected_filter = _screenshot_filter_for_path(suggested_path)
        filename, chosen_filter = QFileDialog.getSaveFileName(
            self,
            "Save OBS Screenshot",
            suggested_path,
            OBS_SCREENSHOT_FILE_FILTER,
            selected_filter,
        )
        if not filename:
            return
        edit.setText(
            _normalize_screenshot_save_path(
                filename,
                chosen_filter or selected_filter,
                suggested_path,
            )
        )

    def _choose_folder(self, edit: QLineEdit) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose Folder", edit.text())
        if folder:
            edit.setText(folder)

    def _refresh_obs_choices(self) -> None:
        kind = self.OBS_PRIMARY_DISCOVERY.get(self.task_type, "")
        if not kind:
            self.obs_choices_status.clear()
            return
        if not self._obs_discovery_available():
            return
        if self.task_type in {
            "obs.set_scene_item_enabled",
            "obs.set_source_transform",
        }:
            self._populate_obs_choices("obs_source", [])
        elif self.task_type in {
            "obs.set_source_filter_state",
            "obs.set_scene_filter_state",
        }:
            self._populate_obs_choices("obs_filter", [])

        if kind == "obs_screenshot_target":
            target_type = self.field_widgets[self.task_type].get("target_type")
            scene_target = (
                isinstance(target_type, QComboBox)
                and target_type.currentData() == "scene"
            )
            self._request_obs_choices(
                "GetSceneList" if scene_target else "GetInputList",
                kind="obs_screenshot_target",
                collection_key="scenes" if scene_target else "inputs",
                value_key="sceneName" if scene_target else "inputName",
                loading_text=(
                    "Loading OBS scenes…" if scene_target else "Loading OBS inputs…"
                ),
                empty_text=(
                    "No OBS scenes found." if scene_target else "No OBS inputs found."
                ),
            )
        elif kind == "obs_scene":
            self._request_obs_choices(
                "GetSceneList",
                kind="obs_scene",
                collection_key="scenes",
                value_key="sceneName",
                loading_text="Loading OBS scenes…",
                on_loaded=self._refresh_selected_obs_dependency,
            )
        elif kind == "obs_input":
            self._request_obs_choices(
                "GetInputList",
                kind="obs_input",
                collection_key="inputs",
                value_key="inputName",
                loading_text="Loading OBS inputs…",
                on_loaded=self._refresh_selected_obs_dependency,
            )
        elif kind == "obs_hotkey":
            self._request_obs_choices(
                "GetHotkeyList",
                kind="obs_hotkey",
                collection_key="hotkeys",
                loading_text="Loading OBS hotkeys…",
            )
        elif kind == "obs_transition":
            self._request_obs_choices(
                "GetSceneTransitionList",
                kind="obs_transition",
                collection_key="transitions",
                value_key="transitionName",
                loading_text="Loading OBS transitions…",
                empty_text="No OBS transitions found.",
            )

    def _refresh_obs_sources(self, scene: str) -> None:
        clean_scene = scene.strip()
        self._populate_obs_choices("obs_source", [])
        if not clean_scene:
            self._invalidate_obs_request()
            self.obs_choices_status.setText("Select an OBS scene to load sources.")
            return
        if not self._obs_discovery_available():
            return
        self._request_obs_choices(
            "GetSceneItemList",
            {"sceneName": clean_scene},
            kind="obs_source",
            collection_key="sceneItems",
            value_key="sourceName",
            loading_text="Loading OBS sources…",
            empty_text="No OBS sources found.",
        )

    def _refresh_obs_filters(self, source_name: str) -> None:
        clean_source = source_name.strip()
        self._populate_obs_choices("obs_filter", [])
        if not clean_source:
            self._invalidate_obs_request()
            owner = "scene" if self.task_type == "obs.set_scene_filter_state" else "source"
            self.obs_choices_status.setText(
                f"Select an OBS {owner} to load filters."
            )
            return
        if not self._obs_discovery_available():
            return
        self._request_obs_choices(
            "GetSourceFilterList",
            {"sourceName": clean_source},
            kind="obs_filter",
            collection_key="filters",
            value_key="filterName",
            loading_text="Loading OBS filters…",
            empty_text="No OBS filters found.",
        )

    def _refresh_obs_dependent_choices(self, kind: str, value: str) -> None:
        if self.task_type in {
            "obs.set_scene_item_enabled",
            "obs.set_source_transform",
        } and kind == "obs_scene":
            self._refresh_obs_sources(value)
        elif self.task_type == "obs.set_scene_filter_state" and kind == "obs_scene":
            self._refresh_obs_filters(value)
        elif self.task_type == "obs.set_source_filter_state" and kind == "obs_input":
            self._refresh_obs_filters(value)

    def _refresh_selected_obs_dependency(self, _values: list[str]) -> None:
        fields = self.field_widgets.get(self.task_type, {})
        if self.task_type in {
            "obs.set_scene_item_enabled",
            "obs.set_source_transform",
        }:
            parent = fields.get("scene")
            if isinstance(parent, QComboBox):
                self._refresh_obs_sources(parent.currentText())
        elif self.task_type == "obs.set_scene_filter_state":
            parent = fields.get("scene")
            if isinstance(parent, QComboBox):
                self._refresh_obs_filters(parent.currentText())
        elif self.task_type == "obs.set_source_filter_state":
            parent = fields.get("source")
            if isinstance(parent, QComboBox):
                self._refresh_obs_filters(parent.currentText())

    def _request_obs_choices(
        self,
        request_type: str,
        request_data: dict[str, object] | None = None,
        *,
        kind: str,
        collection_key: str,
        loading_text: str,
        value_key: str = "",
        empty_text: str = "",
        on_loaded: Callable[[list[str]], None] | None = None,
    ) -> None:
        service = self.obs_service
        if service is None or not service.connected:
            self._obs_discovery_available()
            return
        generation = self._invalidate_obs_request()
        self.obs_choices_status.setText(loading_text)

        def completed(result: object) -> None:
            if generation != self._obs_request_generation:
                return
            if not bool(getattr(result, "succeeded", False)):
                comment = str(getattr(result, "comment", "")).strip()
                self.obs_choices_status.setText(
                    f"OBS discovery failed: {comment or request_type}."
                )
                return
            response_data = getattr(result, "response_data", {})
            raw_values = (
                response_data.get(collection_key, [])
                if isinstance(response_data, dict)
                else []
            )
            values: list[str] = []
            if isinstance(raw_values, list):
                for item in raw_values:
                    if value_key and isinstance(item, dict):
                        values.append(str(item.get(value_key, "")))
                    elif not value_key:
                        values.append(str(item))
            clean_values = sorted(
                {value.strip() for value in values if value.strip()},
                key=str.casefold,
            )
            self._populate_obs_choices(kind, clean_values)
            self.obs_choices_status.setText(
                empty_text if empty_text and not clean_values else ""
            )
            if on_loaded is not None:
                on_loaded(clean_values)

        try:
            service.send_request(
                request_type,
                request_data,
                callback=completed,
            )
        except ValueError as error:
            if generation == self._obs_request_generation:
                self.obs_choices_status.setText(str(error))

    def _obs_discovery_available(self) -> bool:
        if self.obs_service is not None and self.obs_service.connected:
            return True
        self._invalidate_obs_request()
        self.obs_choices_status.setText(
            "OBS is disconnected; saved values remain editable."
        )
        return False

    def _obs_state_changed(self, _state: object, _detail: str) -> None:
        if self.task_type not in self.OBS_PRIMARY_DISCOVERY:
            return
        if self.obs_service is not None and self.obs_service.connected:
            self._schedule_obs_refresh()
            return
        self._obs_discovery_available()

    def _schedule_obs_refresh(self) -> None:
        if self._obs_refresh_scheduled:
            return
        self._obs_refresh_scheduled = True
        QTimer.singleShot(0, self, self._run_scheduled_obs_refresh)

    def _run_scheduled_obs_refresh(self) -> None:
        self._obs_refresh_scheduled = False
        self._refresh_obs_choices()

    def _invalidate_obs_request(self) -> int:
        self._obs_request_generation += 1
        return self._obs_request_generation

    def _populate_obs_choices(self, kind: str, values: list[str]) -> None:
        clean_values = sorted({value for value in values if value}, key=str.casefold)
        for fields in self.field_widgets.values():
            for widget in fields.values():
                if isinstance(widget, QComboBox) and widget.property("obs_choice_kind") == kind:
                    current = widget.currentText()
                    widget.blockSignals(True)
                    widget.clear()
                    widget.addItems(clean_values)
                    widget.setCurrentText(current)
                    widget.blockSignals(False)

    def accept(self) -> None:
        try:
            self.values()
        except (TypeError, ValueError) as error:
            QMessageBox.warning(self, "Invalid Task", str(error))
            return
        super().accept()

    def values(self) -> dict[str, object]:
        task_type = self.task_type
        if task_type == "core.if":
            name = self.name_edit.text().strip()
            if not name:
                raise ValueError("Task name is required.")
            config = self.condition_builder.value()
            if self.task is not None and self.task.config.get("branch_role"):
                config["branch_role"] = self.task.config["branch_role"]
            return {
                "task_type": task_type,
                "name": name,
                "config": config,
                "enabled": self.enabled_check.isChecked(),
            }
        config: dict[str, object] = {}
        fields = self.field_widgets.get(task_type, {})
        for spec in self.SCHEMAS.get(task_type, ()):
            key, kind = str(spec["key"]), str(spec["kind"])
            widget = fields[key]
            if isinstance(widget, QLineEdit):
                value: object = widget.text().strip()
            elif isinstance(widget, QKeySequenceEdit):
                value = widget.keySequence().toString(QKeySequence.PortableText)
            elif isinstance(widget, QTextEdit):
                raw_text = widget.toPlainText()
                text = (
                    raw_text
                    if spec.get("preserve_whitespace")
                    else raw_text.strip()
                )
                if kind == "json":
                    value = json.loads(text or "{}")
                    if not isinstance(value, dict):
                        raise ValueError(f"{spec.get('label', key)} must be a JSON object.")
                else:
                    value = text
            elif isinstance(widget, QCheckBox):
                value = widget.isChecked()
            elif isinstance(widget, CounterScopesEditor):
                value = widget.value()
            elif isinstance(widget, QDoubleSpinBox):
                value = widget.value()
            elif isinstance(widget, QComboBox):
                value = widget.currentText().strip() if kind.startswith("obs_") else widget.currentData()
            elif isinstance(widget, SwitchCasesEditor):
                value = widget.value()
            elif isinstance(widget, RandomChoicesEditor):
                value = widget.value()
            else:
                value = ""
            membership_condition = (
                task_type == "core.if"
                and fields.get("operator") is not None
                and fields["operator"].currentData() == "user_in_group"
            )
            if spec.get("required") and not str(value).strip() and not (
                membership_condition and key == "left"
            ):
                raise ValueError(f"{spec.get('label', key)} is required.")
            config[key] = value
        if task_type in ENGAGEMENT_TASKS:
            if config.get("mode") == "id" and not config.get("identifier"):
                raise ValueError("Enter a specific Twitch ID or a Variable.")
            if config.get("channel_points_voting_enabled") and not config.get("channel_points_per_vote"):
                raise ValueError("Enter the cost per extra vote or a Variable.")
        if task_type == "core.logic_random_choice" and not config.get("choices"):
            raise ValueError("Add at least one weighted choice and select its routine.")
        if (
            task_type == "core.random_delay"
            and float(config.get("minimum_seconds", 0))
            > float(config.get("maximum_seconds", 0))
        ):
            raise ValueError("Minimum delay cannot be greater than maximum delay.")
        if task_type == SendTwitchChatMessageTask.task_type:
            SendTwitchChatMessageTask.validate_template(
                str(config.get("message", "")),
                self.variables,
                registry=self.variable_registry,
                extra_definitions=self._output_definitions,
            )
        if task_type == "obs.take_screenshot":
            output_path = str(config.get("file", "")).strip()
            check_path = PLACEHOLDER_PATTERN.sub("variable", output_path)
            suffix = Path(check_path).suffix.casefold()
            if suffix not in OBS_SCREENSHOT_EXTENSIONS and not (
                not suffix and PLACEHOLDER_PATTERN.search(output_path)
            ):
                raise ValueError(
                    "Screenshot output must use a PNG, JPG, or JPEG extension."
                )
        if task_type.startswith("counter."):
            if config.get("counter_id") == "__create__":
                raise ValueError("Choose or create a counter.")
            definition = self.counter_service.get_counter(str(config.get("counter_id", ""))) if self.counter_service is not None else None
            if definition is None:
                raise ValueError("Missing Counter: choose an existing counter.")
            scopes = config.get("scopes", [])
            if not isinstance(scopes, list) or not scopes:
                raise ValueError("Select at least one counter scope.")
            unavailable = [scope for scope in scopes if not definition.tracks(str(scope))]
            if unavailable:
                raise ValueError(
                    f"The counter does not track {str(unavailable[0]).replace('_', ' ')}."
                )
        if task_type == "core.http_request":
            validate_http_config(config)
        elif task_type == "core.keyboard_press":
            shortcut_keys(str(config["shortcut"]))
        variable_key = output_config_key(task_type)
        if variable_key and (task_type != "core.http_request" or config.get(variable_key)):
            config[variable_key] = output_id(str(config.get(variable_key, "")))
        if task_type in {"core.delete_variable", "core.adjust_variable", "core.toggle_variable"}:
            config["name"] = validate_variable_name(str(config.get("name", "")))
        name = self.name_edit.text().strip()
        if not name:
            raise ValueError("Task name is required.")
        values = {
            "task_type": task_type,
            "name": name,
            "config": config,
            "enabled": self.enabled_check.isChecked(),
        }
        return values


class TaskTestDialog(QDialog):
    def __init__(
        self,
        task: TaskDefinition,
        context: dict[str, str],
        external_effect: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Test Selected Task")
        self.setMinimumSize(620, 460)
        layout = QVBoxLayout(self)
        title = QLabel(f"Test: {task.name}")
        title_font = title.font()
        title_font.setBold(True)
        title.setFont(title_font)
        layout.addWidget(title)
        notice = QLabel(
            f"External action: {external_effect}"
            if external_effect
            else "No external side effect was detected for this task."
        )
        notice.setWordWrap(True)
        layout.addWidget(notice)
        instructions = QLabel(
            "Edit the sample trigger values below. The selected task will run "
            "once using this context; other routine tasks will not run."
        )
        instructions.setWordWrap(True)
        layout.addWidget(instructions)
        self.context_table = QTableWidget(0, 2)
        self.context_table.setHorizontalHeaderLabels(("Variable", "Test value"))
        self.context_table.horizontalHeader().setStretchLastSection(True)
        for row, (key, value) in enumerate(context.items()):
            self.context_table.insertRow(row)
            key_item = QTableWidgetItem(key)
            key_item.setFlags(key_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.context_table.setItem(row, 0, key_item)
            self.context_table.setItem(row, 1, QTableWidgetItem(value))
        layout.addWidget(self.context_table, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Run Task")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, str]:
        return {
            self.context_table.item(row, 0).text(): self.context_table.item(row, 1).text()
            for row in range(self.context_table.rowCount())
        }


class RoutineTreeWidget(QTreeWidget):
    """Routine/group drag and drop that preserves the two-level tree."""

    routine_dropped = Signal(str, str, int)
    group_dropped = Signal(str, int)
    KIND_ROLE = int(Qt.ItemDataRole.UserRole) + 1

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._drop_line = QFrame(self.viewport())
        self._drop_line.setObjectName("automationCardDropIndicator")
        self._drop_line.setFixedHeight(3)
        self._drop_line.setStyleSheet(
            "background:#bf94ff; border:none; border-radius:1px;"
        )
        self._drop_line.hide()

    def startDrag(self, supported_actions) -> None:  # noqa: N802 - Qt API
        item = self.currentItem()
        if item is None or item.data(0, self.KIND_ROLE) != "routine":
            super().startDrag(supported_actions)
            return
        card = self.itemWidget(item, 0)
        if card is None:
            super().startDrag(supported_actions)
            return
        drag = QDrag(self)
        drag.setMimeData(self.model().mimeData(self.selectedIndexes()))
        pixmap = card.grab()
        drag.setPixmap(pixmap)
        drag.setHotSpot(QPoint(pixmap.width() // 2, pixmap.height() // 2))
        indicator_was_shown = self.showDropIndicator()
        self.setDropIndicatorShown(False)
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self.setDropIndicatorShown(indicator_was_shown)
            self._clear_drop_indicator()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().dragMoveEvent(event)
        selected = self.selectedItems()
        source = selected[0] if selected else None
        if source is None or source.data(0, self.KIND_ROLE) != "routine":
            self._clear_drop_indicator()
            return
        point = event.position().toPoint()
        target = self._drop_target(point)
        destination = self._routine_drop_destination(target, point.y())
        if destination is None:
            self._clear_drop_indicator()
            event.ignore()
            return
        group_item, destination_index, _before = destination
        self._show_routine_drop_indicator(group_item, destination_index)
        event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._clear_drop_indicator()
        super().dragLeaveEvent(event)

    def _schedule_routine_drop(
        self,
        routine_id: str,
        group_id: str,
        destination_index: int,
    ) -> None:
        """Persist the move after Qt has finished processing the active drop."""
        QTimer.singleShot(
            0,
            self,
            lambda: self.routine_dropped.emit(
                routine_id,
                group_id,
                destination_index,
            ),
        )

    def _schedule_group_drop(self, group_id: str, destination_index: int) -> None:
        """Persist group presentation order after Qt finishes the active drop."""
        QTimer.singleShot(
            0,
            self,
            lambda: self.group_dropped.emit(group_id, destination_index),
        )

    def dropEvent(self, event) -> None:
        self._clear_drop_indicator()
        if not bool(self.property("routine_reorder_enabled")):
            event.ignore()
            return
        selected = self.selectedItems()
        source = selected[0] if selected else None
        point = event.position().toPoint()
        target = self._drop_target(point)
        if source is None or target is None or source is target:
            event.ignore()
            return
        if source.data(0, self.KIND_ROLE) == "group":
            self._drop_group(source, target, event)
            return
        if source.data(0, self.KIND_ROLE) != "routine":
            event.ignore()
            return
        drop_destination = self._routine_drop_destination(target, point.y())
        if drop_destination is None:
            event.ignore()
            return
        destination, destination_index, _before = drop_destination

        source_parent = source.parent()
        if source_parent is None:
            event.ignore()
            return
        source_index = source_parent.indexOfChild(source)
        source_parent.takeChild(source_index)
        if source_parent is destination and source_index < destination_index:
            destination_index -= 1
        destination_index = max(0, min(destination_index, destination.childCount()))
        destination.insertChild(destination_index, source)
        self.setCurrentItem(source)
        self._schedule_routine_drop(
            str(source.data(0, Qt.ItemDataRole.UserRole) or ""),
            str(destination.data(0, Qt.ItemDataRole.UserRole) or ""),
            destination_index,
        )
        event.acceptProposedAction()

    def _drop_target(self, point: QPoint) -> QTreeWidgetItem | None:
        target = self.itemAt(point)
        if target is not None:
            return target
        visible_items: list[QTreeWidgetItem] = []
        for group_index in range(self.topLevelItemCount()):
            group = self.topLevelItem(group_index)
            if group.isExpanded() and group.childCount():
                visible_items.extend(
                    group.child(child_index)
                    for child_index in range(group.childCount())
                )
            else:
                visible_items.append(group)
        if not visible_items:
            return None
        return min(
            visible_items,
            key=lambda item: abs(self.visualItemRect(item).center().y() - point.y()),
        )

    def _routine_drop_destination(
        self,
        target: QTreeWidgetItem | None,
        pointer_y: int,
    ) -> tuple[QTreeWidgetItem, int, bool] | None:
        if target is None:
            return None
        target_kind = target.data(0, self.KIND_ROLE)
        if target_kind == "group":
            return target, target.childCount(), False
        if target_kind != "routine" or target.parent() is None:
            return None
        destination = target.parent()
        before = pointer_y < self.visualItemRect(target).center().y()
        destination_index = destination.indexOfChild(target) + (0 if before else 1)
        return destination, destination_index, before

    def _show_routine_drop_indicator(
        self,
        group_item: QTreeWidgetItem,
        destination_index: int,
    ) -> None:
        if group_item.childCount():
            if destination_index <= 0:
                reference = group_item.child(0)
                reference_rect = self.visualItemRect(reference)
                y = reference_rect.top()
            else:
                reference = group_item.child(
                    min(destination_index - 1, group_item.childCount() - 1)
                )
                reference_rect = self.visualItemRect(reference)
                y = reference_rect.bottom() + 1
        else:
            reference_rect = self.visualItemRect(group_item)
            y = self.visualItemRect(group_item).bottom() + 1
        x = max(reference_rect.left(), 0)
        self._drop_line.setGeometry(x, y - 1, max(self.viewport().width() - x, 1), 3)
        self._drop_line.show()
        self._drop_line.raise_()

    def _clear_drop_indicator(self) -> None:
        self._drop_line.hide()

    def _drop_group(
        self,
        source: QTreeWidgetItem,
        target: QTreeWidgetItem,
        event,
    ) -> None:
        group_id = str(source.data(0, Qt.ItemDataRole.UserRole) or "")
        if not group_id or source.parent() is not None:
            event.ignore()
            return
        if target.data(0, self.KIND_ROLE) == "routine":
            target = target.parent()
        if target is None or target.data(0, self.KIND_ROLE) != "group":
            event.ignore()
            return

        source_index = self.indexOfTopLevelItem(source)
        target_index = self.indexOfTopLevelItem(target)
        if source_index < 1 or target_index < 0:
            event.ignore()
            return
        # Ungrouped is a fixed inbox at row zero. Dropping on it puts the
        # custom group first without allowing anything above it.
        if target_index == 0:
            destination_tree_index = 1
        else:
            destination_tree_index = target_index
            if (
                self.dropIndicatorPosition()
                != QAbstractItemView.DropIndicatorPosition.AboveItem
            ):
                destination_tree_index += 1
        moved = self.takeTopLevelItem(source_index)
        if source_index < destination_tree_index:
            destination_tree_index -= 1
        destination_tree_index = max(
            1,
            min(destination_tree_index, self.topLevelItemCount()),
        )
        self.insertTopLevelItem(destination_tree_index, moved)
        self.setCurrentItem(moved)
        self._schedule_group_drop(group_id, destination_tree_index - 1)
        event.acceptProposedAction()


class TaskCardListWidget(QListWidget):
    """Full-card task reordering with a card-based drag preview."""

    MIME_TYPE = "application/x-streamhouse-automation-task"
    task_moved = Signal(str, str, str, str, str, str, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._drop_line = QFrame(self.viewport())
        self._drop_line.setObjectName("automationCardDropIndicator")
        self._drop_line.setFixedHeight(3)
        self._drop_line.setStyleSheet(
            "background:#bf94ff; border:none; border-radius:1px;"
        )
        self._drop_line.hide()

    def configure_location(
        self,
        routine_id: str,
        parent_task_id: str = "",
        branch: str = "root",
    ) -> None:
        self.setProperty("routine_id", routine_id)
        self.setProperty("parent_task_id", parent_task_id)
        self.setProperty("branch", branch)

    def startDrag(self, supported_actions) -> None:  # noqa: N802 - Qt API
        item = self.currentItem()
        card = self.itemWidget(item) if item is not None else None
        if item is None or card is None:
            super().startDrag(supported_actions)
            return
        drag = QDrag(self)
        mime = self.model().mimeData(self.selectedIndexes())
        payload = {
            "routine_id": str(self.property("routine_id") or ""),
            "task_id": str(item.data(Qt.ItemDataRole.UserRole) or ""),
            "parent_task_id": str(self.property("parent_task_id") or ""),
            "branch": str(self.property("branch") or "root"),
            "index": self.row(item),
        }
        mime.setData(self.MIME_TYPE, QByteArray(json.dumps(payload).encode("utf-8")))
        drag.setMimeData(mime)
        pixmap = card.grab()
        drag.setPixmap(pixmap)
        drag.setHotSpot(QPoint(pixmap.width() // 2, pixmap.height() // 2))
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self._clear_drop_indicator()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        payload = self._drag_payload(event.mimeData())
        if payload is None:
            super().dragMoveEvent(event)
            self._clear_drop_indicator()
            return
        point = event.position().toPoint()
        target = self._drop_target(point)
        if target is None:
            if self.count():
                self._clear_drop_indicator()
                event.ignore()
                return
            self._show_drop_indicator(1)
            event.acceptProposedAction()
            return
        _destination_index, before = self._drop_destination(target, point.y())
        rect = self.visualItemRect(target)
        y = rect.top() if before else rect.bottom() + 1
        self._show_drop_indicator(y)
        event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._clear_drop_indicator()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._clear_drop_indicator()
        payload = self._drag_payload(event.mimeData())
        if payload is None:
            super().dropEvent(event)
            return
        point = event.position().toPoint()
        target = self._drop_target(point)
        destination_index = (
            self._drop_destination(target, point.y())[0]
            if target is not None
            else 0
        )
        destination_index = max(0, min(destination_index, self.count()))
        task_id = str(payload.get("task_id", ""))
        routine_id = str(self.property("routine_id") or "")
        if not routine_id or not task_id:
            event.ignore()
            return
        source_parent = str(payload.get("parent_task_id", ""))
        source_branch = str(payload.get("branch", "root"))
        destination_parent = str(self.property("parent_task_id") or "")
        destination_branch = str(self.property("branch") or "root")
        QTimer.singleShot(
            0,
            self,
            lambda: self.task_moved.emit(
                routine_id,
                task_id,
                source_parent,
                source_branch,
                destination_parent,
                destination_branch,
                destination_index,
            ),
        )
        event.acceptProposedAction()

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self._drag_payload(event.mimeData()) is not None:
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    @classmethod
    def _drag_payload(cls, mime: QMimeData) -> dict[str, object] | None:
        if not mime.hasFormat(cls.MIME_TYPE):
            return None
        try:
            value = json.loads(bytes(mime.data(cls.MIME_TYPE)).decode("utf-8"))
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def _drop_target(self, point: QPoint) -> QListWidgetItem | None:
        target = self.itemAt(point)
        if target is not None:
            return target
        if not self.count():
            return None
        return min(
            (self.item(index) for index in range(self.count())),
            key=lambda item: abs(self.visualItemRect(item).center().y() - point.y()),
        )

    def _drop_destination(
        self,
        target: QListWidgetItem,
        pointer_y: int,
    ) -> tuple[int, bool]:
        before = pointer_y < self.visualItemRect(target).center().y()
        return self.row(target) + (0 if before else 1), before

    def _show_drop_indicator(self, y: int) -> None:
        self._drop_line.setGeometry(0, y - 1, max(self.viewport().width(), 1), 3)
        self._drop_line.show()
        self._drop_line.raise_()

    def _clear_drop_indicator(self) -> None:
        self._drop_line.hide()


class QueueEditorDialog(QDialog):
    def __init__(
        self,
        queue: AutomationQueueDefinition | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Queue" if queue else "New Queue")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit(queue.name if queue else "")
        self.name_edit.setPlaceholderText("Soundboard")
        if queue is not None and queue.queue_id == DEFAULT_AUTOMATION_QUEUE_ID:
            self.name_edit.setReadOnly(True)
        self.max_length_spin = QSpinBox()
        self.max_length_spin.setRange(1, 10_000)
        self.max_length_spin.setValue(queue.max_length if queue else DEFAULT_PENDING_LIMIT)
        self.overflow_combo = QComboBox()
        for value, label in OVERFLOW_POLICIES.items():
            self.overflow_combo.addItem(label, value)
        if queue:
            self.overflow_combo.setCurrentIndex(self.overflow_combo.findData(queue.overflow_policy))
        self.duplicate_combo = QComboBox()
        self.duplicate_combo.addItem("Allow every trigger", "allow")
        self.duplicate_combo.addItem("Ignore if already queued or running", "ignore")
        self.duplicate_combo.addItem("Replace the older pending copy", "replace")
        if queue:
            self.duplicate_combo.setCurrentIndex(
                max(self.duplicate_combo.findData(queue.duplicate_policy), 0)
            )
        self.delay_spin = QDoubleSpinBox()
        self.delay_spin.setRange(0, 3600)
        self.delay_spin.setDecimals(2)
        self.delay_spin.setSuffix(" seconds")
        self.delay_spin.setValue(queue.delay_seconds if queue else 0)
        form.addRow("Name", self.name_edit)
        form.addRow("Maximum pending", self.max_length_spin)
        form.addRow("When full", self.overflow_combo)
        form.addRow("Duplicate triggers", self.duplicate_combo)
        form.addRow("Delay between routines", self.delay_spin)
        layout.addLayout(form)
        note = QLabel(
            "Queues execute one routine at a time. Nested routines remain part "
            "of their parent and do not create another queue item."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept_values)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _accept_values(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, "Queue Name Required", "Enter a queue name.")
            return
        self.accept()

    def values(self) -> dict[str, object]:
        return {
            "name": self.name_edit.text().strip(),
            "max_length": self.max_length_spin.value(),
            "duplicate_policy": str(self.duplicate_combo.currentData()),
            "delay_seconds": self.delay_spin.value(),
            "overflow_policy": str(self.overflow_combo.currentData()),
        }


class RunHistoryDetailsDialog(QDialog):
    """A read-only snapshot of one completed routine execution."""

    def __init__(
        self,
        entry: dict[str, object],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Run Details — {entry.get('routine', 'Routine')}")
        self.setObjectName("runHistoryDetailsDialog")
        self.resize(820, 620)
        layout = QVBoxLayout(self)

        summary = QGroupBox("Summary")
        summary_form = QFormLayout(summary)
        summary_values = (
            ("Routine", entry.get("routine", "")),
            ("Routine ID", entry.get("routine_id", "")),
            ("Trigger", entry.get("trigger", "")),
            ("Trigger source", entry.get("trigger_source", "")),
            ("Trigger ID", entry.get("trigger_id", "")),
            ("Execution ID", entry.get("execution_id", "")),
            ("Queue", entry.get("queue", "")),
            ("Queue ID", entry.get("queue_id", "")),
            ("Started", entry.get("started", "Not recorded")),
            ("Finished", entry.get("finished", "Not recorded")),
            ("Duration", entry.get("duration", "Not recorded")),
            ("Final status", entry.get("result", "")),
        )
        self.summary_labels: dict[str, QLabel] = {}
        for title, value in summary_values:
            label = QLabel(str(value) or "Not recorded")
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            label.setWordWrap(True)
            summary_form.addRow(title, label)
            self.summary_labels[title] = label
        failure = redact_sensitive_text(entry.get("failure_reason", "")).strip()
        if failure:
            label = QLabel(failure)
            label.setObjectName("runHistoryFailureReason")
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            summary_form.addRow("Failure reason", label)
            self.summary_labels["Failure reason"] = label
        layout.addWidget(summary)

        tabs = QTabWidget()
        timeline_page = QWidget()
        timeline_layout = QVBoxLayout(timeline_page)
        self.task_tree = QTreeWidget()
        self.task_tree.setObjectName("runHistoryTaskTimeline")
        self.task_tree.setHeaderLabels(("Task", "Status", "Duration", "Result"))
        self.task_tree.header().setStretchLastSection(True)
        timeline_layout.addWidget(self.task_tree)
        for task_entry in entry.get("task_entries", ()):
            self._add_task_entry(None, task_entry)
        if not self.task_tree.topLevelItemCount():
            empty = QTreeWidgetItem(("No task results were recorded.", "", "", ""))
            self.task_tree.addTopLevelItem(empty)
        self.task_tree.expandAll()
        tabs.addTab(timeline_page, "Task Timeline")

        self.variable_inspector = RunHistoryVariableInspector(
            entry.get("initial_variables"), entry.get("final_variables"),
            historical_values=AutomationService.safe_execution_context(
                dict(entry["context_values"])
            ) if entry.get("context_values") and entry.get("final_variables") is None else (),
        )
        self.context_table = self.variable_inspector.table
        tabs.addTab(self.variable_inspector, "Variables")
        layout.addWidget(tabs)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _add_task_entry(self, parent, entry: dict[str, object]) -> None:
        item = QTreeWidgetItem(
            (
                str(entry.get("name", "Task")),
                str(entry.get("status", "")),
                str(entry.get("duration", "")),
                redact_sensitive_text(entry.get("detail", "")),
            )
        )
        if parent is None:
            self.task_tree.addTopLevelItem(item)
        else:
            parent.addChild(item)
        for nested in entry.get("nested", ()):
            nested_item = QTreeWidgetItem(
                (
                    str(nested.get("routine", "Nested routine")),
                    str(nested.get("status", "")),
                    str(nested.get("duration", "")),
                    redact_sensitive_text(nested.get("detail", "")),
                )
            )
            item.addChild(nested_item)
            for child in nested.get("tasks", ()):
                self._add_task_entry(nested_item, child)
        children = tuple(entry.get("children", ()))
        if children or entry.get("branch"):
            branch = str(entry.get("branch", "Branch")).title()
            branch_item = QTreeWidgetItem(
                (f"{branch} branch", "Selected", "", "")
            )
            item.addChild(branch_item)
            for child in children:
                self._add_task_entry(branch_item, child)


class AutomationPage(QWidget):
    KIND_ROLE = int(Qt.ItemDataRole.UserRole) + 1
    hotkey_recording_changed = Signal(bool)

    def __init__(
        self,
        routine_store: RoutineStore,
        trigger_store: TwitchCommandTriggerStore,
        event_trigger_store: TwitchEventTriggerStore,
        core_trigger_store: CoreTriggerStore,
        music_trigger_store: MusicTriggerStore,
        task_registry: TaskRegistry,
        automation_service: AutomationService,
        *,
        trigger_provider_registry: TriggerProviderRegistry,
        trigger_options: Callable[[str], tuple[tuple[str, str], ...]] | None = None,
        automation_subpages: AutomationSubpageRegistry | None = None,
        twitch_service: TwitchService | None = None,
        twitch_auth: TwitchAuthService | None = None,
        commands_changed: Callable[[], None] | None = None,
        queue_store: AutomationQueueStore | None = None,
        queue_manager: AutomationQueueManager | None = None,
        counter_service: CounterService | None = None,
        variable_registry: VariableRegistry | None = None,
        soundboard_store: SoundboardStore | None = None,
        user_groups=None,
        parent: QWidget | None = None,
        publication=None,
    ) -> None:
        super().__init__(parent)
        self.routine_store = routine_store
        self.trigger_store = trigger_store
        self.event_trigger_store = event_trigger_store
        self.core_trigger_store = core_trigger_store
        self.trigger_provider_registry = trigger_provider_registry
        self.trigger_options = trigger_options or (lambda _routine_id: ())
        self.automation_subpages = automation_subpages or AutomationSubpageRegistry()
        obs_provider = trigger_provider_registry.get("obs.automation")
        if obs_provider is None or not isinstance(obs_provider.store, ObsTriggerStore):
            raise ValueError("The OBS trigger provider catalog is unavailable.")
        self.obs_provider = obs_provider
        self.obs_trigger_store = obs_provider.store
        self.music_trigger_store = music_trigger_store
        self.task_registry = task_registry
        self.automation_service = automation_service
        self.obs_service = (
            obs_provider.editor_service
            if isinstance(obs_provider.editor_service, ObsWebSocketService)
            else None
        )
        self.twitch_service = twitch_service
        self.twitch_auth = twitch_auth
        self.commands_changed = commands_changed or (lambda: None)
        self.queue_store = queue_store or AutomationQueueStore(
            routine_store.path.with_name("queues.json")
        )
        self.queue_manager = queue_manager or AutomationQueueManager(self.queue_store)
        self.counter_service = counter_service
        self.variable_registry = variable_registry or VariableRegistry()
        self.soundboard_store = soundboard_store
        self.user_groups = user_groups
        self._publication = publication
        self.history: list[dict[str, object]] = []
        self._pending_history_rows: list[dict[str, object]] = []
        self._history_render_scheduled = False
        self._history_sequence = 0
        self._routine_history_sequence = 0
        self._selected_routine_id = ""
        self._selected_task_id = ""
        self._task_items_by_id: dict[
            str, tuple[TaskCardListWidget, QListWidgetItem]
        ] = {}
        self._collapsed_if_task_ids: set[str] = set()
        self._group_expansion_state: dict[str, bool] = {}
        self.setObjectName("automationPage")
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 12)
        self.page_header = PageHeader(
            "Automation",
            "Manage routines, triggers, tasks, queues, timers, and run history.",
            self,
        )
        root.addWidget(self.page_header)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("automationTabs")
        root.addWidget(self.tabs)
        self._build_routines_tab()
        self._build_queues_tab()
        self._build_variables_tab()
        self._build_contributed_subpages()
        self._build_history_tab()
        self.queue_timer = QTimer(self)
        self.queue_timer.setInterval(100)
        self.queue_timer.timeout.connect(self._poll_queues)
        self.queue_timer.start()

    def _build_contributed_subpages(self) -> None:
        self.contributed_pages: dict[str, QWidget] = {}
        for contribution in self.automation_subpages.contributions():
            page = contribution.factory(self.tabs)
            if not isinstance(page, QWidget):
                raise TypeError(
                    f'Automation page "{contribution.page_id}" did not create a QWidget.'
                )
            availability = contribution.current_availability()
            page.setProperty("provider_available", availability.available)
            page.setToolTip(availability.detail)
            self.tabs.addTab(page, contribution.label)
            self.contributed_pages[contribution.page_id] = page

    def set_responsive_orientation(self, portrait: bool) -> None:
        orientation = (
            Qt.Orientation.Vertical
            if portrait
            else Qt.Orientation.Horizontal
        )
        for splitter in self.findChildren(QSplitter):
            splitter.setOrientation(orientation)
            if splitter.count() == 2:
                splitter.setStretchFactor(0, 1)
                splitter.setStretchFactor(1, 1)
                splitter.setSizes([1, 1])

    def _build_routines_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.routines_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.routines_splitter.setObjectName("automationSplitter")
        self.routines_splitter.setChildrenCollapsible(False)
        layout.addWidget(self.routines_splitter)

        browser = QWidget()
        browser.setMinimumWidth(230)
        browser_layout = QVBoxLayout(browser)
        toolbar = QHBoxLayout()
        self.new_routine_button = QPushButton("+ New Routine")
        self.new_group_button = QPushButton("+ Group")
        self.import_routine_button = QPushButton("Import")
        self.export_routine_button = QPushButton("Export")
        self.sort_routines_button = QPushButton("Sort A-Z")
        self.sort_routines_button.setObjectName("automationRoutineSortButton")
        self.sort_routines_button.setCheckable(True)
        self.sort_routines_button.setToolTip(
            "Show groups and routines alphabetically. Ungrouped always stays first."
        )
        toolbar.addWidget(self.new_routine_button)
        toolbar.addWidget(self.new_group_button)
        browser_layout.addLayout(toolbar)
        transfer_toolbar = QHBoxLayout()
        transfer_toolbar.addWidget(self.import_routine_button)
        transfer_toolbar.addWidget(self.export_routine_button)
        transfer_toolbar.addStretch()
        transfer_toolbar.addWidget(self.sort_routines_button)
        browser_layout.addLayout(transfer_toolbar)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search routines…")
        self.search_edit.setClearButtonEnabled(True)
        browser_layout.addWidget(self.search_edit)
        self.routine_tree = RoutineTreeWidget()
        self.routine_tree.setHeaderHidden(True)
        self.routine_tree.setAlternatingRowColors(False)
        self.routine_tree.setIndentation(16)
        self.routine_tree.setStyleSheet(
            "QTreeWidget { background:transparent; border:1px solid #34343a; }"
            "QTreeWidget::item { border:none; padding:2px 0; }"
            "QTreeWidget::item:selected { background:transparent; }"
            "QTreeWidget::item:hover { background:transparent; }"
        )
        self.routine_tree.setDragEnabled(True)
        self.routine_tree.setAcceptDrops(True)
        self.routine_tree.setDropIndicatorShown(True)
        self.routine_tree.setAutoScroll(True)
        self.routine_tree.setAutoScrollMargin(40)
        self.routine_tree.setDragDropMode(
            QAbstractItemView.DragDropMode.InternalMove
        )
        self.routine_tree.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.routine_tree.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        browser_layout.addWidget(self.routine_tree, 1)
        self.routine_count_label = QLabel()
        browser_layout.addWidget(self.routine_count_label)
        self.routines_splitter.addWidget(browser)

        editor = QWidget()
        editor_layout = QVBoxLayout(editor)
        header = QHBoxLayout()
        self.routine_title_label = QLabel("Select a routine")
        title_font = self.routine_title_label.font()
        title_font.setPointSize(14)
        title_font.setBold(True)
        self.routine_title_label.setFont(title_font)
        self.routine_enabled_check = QCheckBox("Enabled")
        self.test_routine_button = QPushButton("Test Run")
        header.addWidget(self.routine_title_label)
        header.addStretch()
        header.addWidget(self.routine_enabled_check)
        header.addWidget(self.test_routine_button)
        editor_layout.addLayout(header)
        self.routine_summary_label = QLabel(
            "Choose a routine from the grouped list to edit it."
        )
        editor_layout.addWidget(self.routine_summary_label)
        self.editor_tabs = QTabWidget()
        self.editor_tabs.setObjectName("automationEditorTabs")
        editor_layout.addWidget(self.editor_tabs, 1)
        self._build_trigger_editor()
        self._build_task_editor()
        self._build_settings_editor()
        self._build_routine_history()
        self.editor_tabs.setCurrentIndex(1)
        self.routines_splitter.addWidget(editor)
        self.routines_splitter.setStretchFactor(0, 1)
        self.routines_splitter.setStretchFactor(1, 1)
        self.routines_splitter.setSizes([600, 600])
        self.tabs.addTab(page, "Routines")

        self.new_routine_button.clicked.connect(self._new_routine)
        self.new_group_button.clicked.connect(self._new_group)
        self.import_routine_button.clicked.connect(self._import_routine)
        self.export_routine_button.clicked.connect(self._export_routine)
        self.sort_routines_button.toggled.connect(lambda _checked: self.refresh())
        self.search_edit.textChanged.connect(lambda _text: self.refresh())
        self.routine_tree.currentItemChanged.connect(self._routine_selected)
        self.routine_tree.customContextMenuRequested.connect(
            self._routine_context_menu
        )
        self.routine_tree.itemCollapsed.connect(
            lambda item: self._set_group_collapsed(item, True)
        )
        self.routine_tree.itemExpanded.connect(
            lambda item: self._set_group_collapsed(item, False)
        )
        self.routine_tree.routine_dropped.connect(self._routine_dropped)
        self.routine_tree.group_dropped.connect(self._group_dropped)
        self.routine_enabled_check.toggled.connect(self._toggle_selected_routine)
        self.test_routine_button.clicked.connect(self._test_selected_routine)
        self._install_routine_shortcuts()

    def _build_queues_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        intro = QLabel(
            "Every routine runs through a sequential queue. Routines use Default "
            "Queue unless another queue is selected."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        layout.addWidget(splitter, 1)

        browser = QWidget()
        browser_layout = QVBoxLayout(browser)
        queue_toolbar = QHBoxLayout()
        self.add_queue_button = QPushButton("+ New Queue")
        self.edit_queue_button = QPushButton("Edit")
        self.delete_queue_button = QPushButton("Delete")
        queue_toolbar.addWidget(self.add_queue_button)
        queue_toolbar.addWidget(self.edit_queue_button)
        queue_toolbar.addWidget(self.delete_queue_button)
        browser_layout.addLayout(queue_toolbar)
        self.queue_list = QListWidget()
        self.queue_list.setAlternatingRowColors(False)
        self.queue_list.setSpacing(5)
        self.queue_list.setStyleSheet(
            "QListWidget { background:transparent; border:none; outline:none; }"
            "QListWidget::item { background:transparent; border:none; padding:0; }"
            "QListWidget::item:selected { background:transparent; }"
            "QListWidget::item:hover { border:1px solid #52525a; border-radius:7px; }"
        )
        browser_layout.addWidget(self.queue_list, 1)
        splitter.addWidget(browser)

        details = QWidget()
        details_layout = QVBoxLayout(details)
        header = QHBoxLayout()
        self.queue_title_label = QLabel("Select a queue")
        title_font = self.queue_title_label.font()
        title_font.setBold(True)
        title_font.setPointSize(13)
        self.queue_title_label.setFont(title_font)
        self.pause_queue_button = QPushButton("Pause")
        self.stop_current_routine_button = QPushButton("Stop Current Routine")
        self.clear_pending_button = QPushButton("Clear Pending")
        self.stop_queue_button = QPushButton("Stop All")
        self.stop_queue_button.setToolTip(
            "Clear this queue and request cancellation of its current routine. "
            "Tasks that cannot cancel safely finish first."
        )
        header.addWidget(self.queue_title_label)
        header.addStretch()
        header.addWidget(self.pause_queue_button)
        header.addWidget(self.stop_current_routine_button)
        header.addWidget(self.clear_pending_button)
        header.addWidget(self.stop_queue_button)
        details_layout.addLayout(header)
        self.queue_status_label = QLabel("Choose a custom queue to inspect it.")
        self.queue_status_label.setWordWrap(True)
        details_layout.addWidget(self.queue_status_label)
        self.queue_feedback_label = QLabel()
        details_layout.addWidget(self.queue_feedback_label)
        details_layout.addWidget(QLabel("Pending routines — drag to reorder"))
        self.pending_queue_list = QListWidget()
        self.pending_queue_list.setAlternatingRowColors(True)
        self.pending_queue_list.setDragEnabled(True)
        self.pending_queue_list.setAcceptDrops(True)
        self.pending_queue_list.setDropIndicatorShown(True)
        self.pending_queue_list.setDragDropMode(
            QAbstractItemView.DragDropMode.InternalMove
        )
        self.pending_queue_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        details_layout.addWidget(self.pending_queue_list, 1)
        self.remove_queue_item_button = QPushButton("Remove Selected")
        details_layout.addWidget(self.remove_queue_item_button)
        splitter.addWidget(details)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([300, 850])
        self.tabs.addTab(page, "Queues")

        self.add_queue_button.clicked.connect(self._add_queue)
        self.edit_queue_button.clicked.connect(self._edit_queue)
        self.delete_queue_button.clicked.connect(self._delete_queue)
        self.pause_queue_button.clicked.connect(self._toggle_queue_pause)
        self.stop_current_routine_button.clicked.connect(
            self._stop_current_routine
        )
        self.stop_queue_button.clicked.connect(self._stop_queue)
        self.clear_pending_button.clicked.connect(self._clear_pending)
        self.remove_queue_item_button.clicked.connect(self._remove_queue_item)
        self.queue_list.itemSelectionChanged.connect(self._queue_selected)
        self.pending_queue_list.model().rowsMoved.connect(
            lambda *_args: QTimer.singleShot(
                0, self, self._persist_queue_order
            )
        )
        self._queue_state_snapshot: tuple = ()
        self._reported_queue_counts: dict[str, tuple[int, int]] = {}

    def _selected_queue_id(self) -> str:
        item = self.queue_list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""

    def _selected_queue(self) -> AutomationQueueDefinition | None:
        return self.queue_store.get(self._selected_queue_id())

    def _queue_snapshot(self) -> tuple:
        values = []
        for queue in self.queue_store.queues:
            current, pending = self.queue_manager.state(queue.queue_id)
            values.append(
                (
                    queue.queue_id,
                    queue.name,
                    queue.paused,
                    queue.max_length,
                    queue.duplicate_policy,
                    queue.delay_seconds,
                    queue.overflow_policy,
                    self.queue_manager.outcome_counts(queue.queue_id),
                    getattr(current, "item_id", ""),
                    self.queue_manager.current_cancelled(queue.queue_id),
                    tuple(item.item_id for item in pending),
                )
            )
        return tuple(values)

    def _refresh_queues(self, selected_queue_id: str = "") -> None:
        selected_queue_id = selected_queue_id or self._selected_queue_id()
        self.queue_list.blockSignals(True)
        self.queue_list.clear()
        selected_item = None
        for queue in self.queue_store.queues:
            pending = self.queue_manager.count(queue.queue_id)
            current, _pending_items = self.queue_manager.state(queue.queue_id)
            content = QueueCardContent(
                name=queue.name,
                is_default=queue.queue_id == DEFAULT_AUTOMATION_QUEUE_ID,
                paused=queue.paused,
                active=current is not None,
                pending=pending,
            )
            state = []
            if content.is_default:
                state.append("Default")
            if content.paused:
                state.append("Paused")
            elif content.active:
                state.append("Active")
            if content.pending:
                state.append(f"{content.pending} pending")
            item = QListWidgetItem(
                f"{content.name} {' '.join(state)}".strip()
            )
            item.setData(Qt.ItemDataRole.UserRole, queue.queue_id)
            self.queue_list.addItem(item)
            card = QueueCardWidget(content, self.queue_list)
            self.queue_list.setItemWidget(item, card)
            item.setToolTip(card.toolTip())
            card.adjustSize()
            item.setSizeHint(card.sizeHint())
            if queue.queue_id == selected_queue_id:
                selected_item = item
        self.queue_list.blockSignals(False)
        if selected_item is not None:
            self.queue_list.setCurrentItem(selected_item)
        elif self.queue_list.count():
            self.queue_list.setCurrentRow(0)
        else:
            self._show_queue(None)
        self._queue_state_snapshot = self._queue_snapshot()

    def _queue_selected(self) -> None:
        current = self.queue_list.currentItem()
        for index in range(self.queue_list.count()):
            item = self.queue_list.item(index)
            card = self.queue_list.itemWidget(item)
            if isinstance(card, QueueCardWidget):
                card.set_selected(item is current)
        self._show_queue(self._selected_queue())

    def _show_queue(self, queue: AutomationQueueDefinition | None) -> None:
        enabled = queue is not None
        self.edit_queue_button.setEnabled(enabled)
        self.delete_queue_button.setEnabled(
            enabled and queue.queue_id != DEFAULT_AUTOMATION_QUEUE_ID
        )
        self.pause_queue_button.setEnabled(enabled)
        self.stop_current_routine_button.setEnabled(False)
        self.stop_queue_button.setEnabled(False)
        self.clear_pending_button.setEnabled(False)
        self.remove_queue_item_button.setEnabled(False)
        self.pending_queue_list.clear()
        if queue is None:
            self.queue_title_label.setText("Select a queue")
            self.queue_status_label.setText(
                "Create a queue, then assign routines from their Settings tab."
            )
            return
        self.queue_title_label.setText(queue.name)
        self.pause_queue_button.setText("Resume" if queue.paused else "Pause")
        current, pending = self.queue_manager.state(queue.queue_id)
        current_cancelled = self.queue_manager.current_cancelled(queue.queue_id)
        rejected, cancelled = self.queue_manager.outcome_counts(queue.queue_id)
        self.clear_pending_button.setEnabled(bool(pending))
        self.stop_current_routine_button.setEnabled(
            current is not None and not current_cancelled
        )
        self.stop_queue_button.setEnabled(
            bool(pending) or (current is not None and not current_cancelled)
        )
        self.queue_status_label.setText(
            f"{'Paused' if queue.paused else 'Running' if current else 'Ready'}"
            f"  •  Active: {int(current is not None)}  •  Pending: {len(pending)}"
            f"  •  Rejected: {rejected}  •  Cancelled: {cancelled}\n"
            f"Current: {current.routine_name if current else 'None'}"
            f"{' (cancelling)' if current_cancelled else ''}  •  "
            f"Limit: {queue.max_length} ({OVERFLOW_POLICIES[queue.overflow_policy]})  •  "
            f"Duplicates: {queue.duplicate_policy.title()}  •  "
            f"Delay: {queue.delay_seconds:g}s"
        )
        for item in pending:
            row = QListWidgetItem(item.routine_name)
            row.setData(Qt.ItemDataRole.UserRole, item.item_id)
            row.setToolTip(
                f"Trigger: {item.trigger.trigger_id}\nEvent: {item.trigger.event_id}"
            )
            self.pending_queue_list.addItem(row)
        self.remove_queue_item_button.setEnabled(bool(pending))

    def _add_queue(self) -> None:
        dialog = QueueEditorDialog(parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            queue = self.queue_store.add(**dialog.values())
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Create Queue", error)
            return
        self._refresh_queues(queue.queue_id)
        self.refresh(self._selected_routine_id)

    def _edit_queue(self) -> None:
        queue = self._selected_queue()
        if queue is None:
            return
        dialog = QueueEditorDialog(queue, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.queue_store.update(queue.queue_id, **dialog.values())
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Update Queue", error)
            return
        self._refresh_queues(queue.queue_id)
        self.refresh(self._selected_routine_id)

    def _delete_queue(self) -> None:
        queue = self._selected_queue()
        if queue is None or queue.queue_id == DEFAULT_AUTOMATION_QUEUE_ID:
            return
        if QMessageBox.question(
            self,
            "Delete Queue",
            f'Delete "{queue.name}"? Assigned routines will use Default Queue.',
        ) != QMessageBox.StandardButton.Yes:
            return
        if self._publication is not None:
            queue_id, routine_path = queue.queue_id, self.routine_store.path
            # The worker constructs fresh store owners; it never edits Qt-owned caches.
            worker_store = AutomationQueueStore(self.queue_store.path)

            def committed(result) -> None:
                queues, routines = result
                self.queue_store.adopt_loaded(queues)
                self.routine_store.adopt_loaded(routines)
                self.queue_manager.clear(queue_id)
                self._refresh_queues()
                self.refresh(self._selected_routine_id)

            self._publish_automation_edit(
                "Could Not Delete Queue", lambda: worker_store.delete_and_read(queue_id, routine_path), committed,
            )
            return
        try:
            for routine in tuple(self.routine_store.routines):
                if routine.queue_id == queue.queue_id:
                    self.routine_store.update(
                        routine.routine_id,
                        queue_id=DEFAULT_AUTOMATION_QUEUE_ID,
                    )
            self.queue_manager.clear(queue.queue_id)
            self.queue_store.delete(queue.queue_id)
        except (OSError, ValueError) as error:
            self._error("Could Not Delete Queue", error)
            return
        self._refresh_queues()
        self.refresh(self._selected_routine_id)

    def _publish_automation_edit(self, title, operation, completed, *, adopt=None) -> None:
        def fail(message: str) -> None:
            self.setEnabled(True)
            self._error(title, message)

        def finish(result) -> None:
            try:
                completed(result)
            finally:
                self.setEnabled(True)

        if self._publication.start(operation, finish, fail, adopt=adopt):
            self.setEnabled(False)
        else:
            self._error(title, "Another profile change is still in progress.")

    def _toggle_queue_pause(self) -> None:
        queue = self._selected_queue()
        if queue is None:
            return
        try:
            self.queue_store.update(queue.queue_id, paused=not queue.paused)
        except (OSError, ValueError) as error:
            self._error("Could Not Update Queue", error)
            return
        self._refresh_queues(queue.queue_id)

    def _stop_current_routine(self) -> None:
        queue = self._selected_queue()
        if queue is None:
            return
        self.queue_manager.cancel_current(
            queue.queue_id,
            "Cancelled by user.",
        )
        self._refresh_queues(queue.queue_id)

    def _stop_queue(self) -> None:
        queue = self._selected_queue()
        if queue is None:
            return
        cancelling, cleared = self.queue_manager.stop(
            queue.queue_id,
            "Queue stopped by user.",
        )
        self.queue_feedback_label.setText(
            f"Cleared {cleared} pending execution(s)."
            + (" Cancellation requested for the active execution." if cancelling else "")
        )
        self._refresh_queues(queue.queue_id)

    def _clear_pending(self) -> None:
        queue = self._selected_queue()
        if queue is None:
            return
        count = self.queue_manager.clear(queue.queue_id, "Pending executions cleared by user.")
        self.queue_feedback_label.setText(f"Cleared {count} pending execution(s).")
        self._refresh_queues(queue.queue_id)

    def _remove_queue_item(self) -> None:
        queue = self._selected_queue()
        item = self.pending_queue_list.currentItem()
        if queue is None or item is None:
            return
        self.queue_manager.remove(
            queue.queue_id,
            str(item.data(Qt.ItemDataRole.UserRole) or ""),
        )
        self._refresh_queues(queue.queue_id)

    def _persist_queue_order(self) -> None:
        queue = self._selected_queue()
        if queue is None:
            return
        try:
            self.queue_manager.reorder(
                queue.queue_id,
                [
                    str(self.pending_queue_list.item(index).data(Qt.ItemDataRole.UserRole) or "")
                    for index in range(self.pending_queue_list.count())
                ],
            )
        except ValueError as error:
            self._error("Could Not Reorder Queue", error)
        self._refresh_queues(queue.queue_id)

    def _poll_queues(self) -> None:
        if self._publication is not None and self._publication.busy:
            return
        rejected = cancelled = 0
        for queue in self.queue_store.queues:
            counts = self.queue_manager.outcome_counts(queue.queue_id)
            previous = self._reported_queue_counts.get(queue.queue_id, (0, 0))
            rejected += counts[0] - previous[0]
            cancelled += counts[1] - previous[1]
            self._reported_queue_counts[queue.queue_id] = counts
        if rejected or cancelled:
            Logger.info(
                f"Automation queues: {rejected} rejected or ignored, {cancelled} cancelled or superseded.",
                source="AUTOMATION",
            )
        for disposition in self.queue_manager.drain_dispositions():
            self.record_execution(
                AutomationExecutionResult(disposition.event_id, disposition.trigger_id, (
                    RoutineExecutionResult(
                        disposition.routine_id, False, detail=disposition.reason,
                        queue_id=disposition.queue_id, trigger_service=disposition.trigger_service,
                        trigger_type=disposition.trigger_type, queue_outcome=disposition.status,
                    ),
                )),
                "Queue disposition", defer_render=True,
            )
        self.automation_service.process_queues(max_items=1, on_completed=self._record_queue_completion)
        if self._queue_snapshot() != self._queue_state_snapshot:
            self._refresh_queues(self._selected_queue_id())

    def _record_queue_completion(self, execution: AutomationExecutionResult) -> None:
        routine = self.routine_store.get(execution.routine_results[0].routine_id)
        self.record_execution(
            execution,
            f"Queued — {routine.name if routine else execution.trigger_id}",
            defer_render=True,
        )

    def _add_shortcut(self, sequence: str, parent: QWidget, callback: Callable) -> None:
        shortcut = QShortcut(QKeySequence(sequence), parent)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(callback)
        if not hasattr(self, "_shortcuts"):
            self._shortcuts = []
        self._shortcuts.append(shortcut)

    def _install_routine_shortcuts(self) -> None:
        self._add_shortcut("Return", self.routine_tree, self._edit_selected_routine)
        self._add_shortcut("Ctrl+D", self.routine_tree, self._duplicate_routine)
        self._add_shortcut("Space", self.routine_tree, lambda: self._toggle_selected_routine(None))
        self._add_shortcut("Delete", self.routine_tree, self._delete_routine)
        self._add_shortcut("Ctrl+Up", self.routine_tree, lambda: self._move_selected_routine(-1))
        self._add_shortcut("Ctrl+Down", self.routine_tree, lambda: self._move_selected_routine(1))

    def _install_task_shortcuts(self) -> None:
        self._add_shortcut("Return", self.task_list, self._edit_task)
        self._add_shortcut("Ctrl+C", self.task_list, self._copy_task)
        self._add_shortcut("Ctrl+V", self.task_list, self._paste_task)
        self._add_shortcut("Ctrl+D", self.task_list, self._duplicate_task)
        self._add_shortcut("Space", self.task_list, self._toggle_task)
        self._add_shortcut("Delete", self.task_list, self._delete_task)
        self._add_shortcut("Ctrl+Up", self.task_list, lambda: self._move_task(-1))
        self._add_shortcut("Ctrl+Down", self.task_list, lambda: self._move_task(1))

    def _build_trigger_editor(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.trigger_list = QListWidget()
        self.trigger_list.setAlternatingRowColors(False)
        self.trigger_list.setSpacing(5)
        self.trigger_list.setStyleSheet(
            "QListWidget { background:transparent; border:none; outline:none; }"
            "QListWidget::item { background:transparent; border:none; padding:0; }"
            "QListWidget::item:selected { background:transparent; }"
            "QListWidget::item:hover { border:1px solid #52525a; border-radius:7px; }"
        )
        self.trigger_list.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        layout.addWidget(self.trigger_list, 1)
        actions = QHBoxLayout()
        self.add_trigger_button = QPushButton("+ Add Trigger")
        self.edit_trigger_button = QPushButton("Edit Trigger")
        self.remove_trigger_button = QPushButton("Remove Trigger")
        actions.addWidget(self.add_trigger_button)
        actions.addWidget(self.edit_trigger_button)
        actions.addWidget(self.remove_trigger_button)
        actions.addStretch()
        layout.addLayout(actions)
        self.editor_tabs.addTab(tab, "Triggers")
        self.add_trigger_button.clicked.connect(self._show_add_trigger_menu)
        self.edit_trigger_button.clicked.connect(self._edit_trigger)
        self.remove_trigger_button.clicked.connect(self._remove_trigger)
        self.trigger_list.itemSelectionChanged.connect(
            self._trigger_selection_changed
        )
        self.trigger_list.itemDoubleClicked.connect(
            self._edit_trigger_item
        )
        self.trigger_list.customContextMenuRequested.connect(
            self._trigger_context_menu
        )

    def _build_task_editor(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        toolbar = QHBoxLayout()
        toolbar.addStretch()
        self.test_task_button = QPushButton("Test Selected")
        self.test_task_button.setEnabled(False)
        self.add_task_button = QPushButton("+ Add Task")
        toolbar.addWidget(self.test_task_button)
        toolbar.addWidget(self.add_task_button)
        layout.addLayout(toolbar)
        self.task_list = TaskCardListWidget()
        self.task_list.setAlternatingRowColors(False)
        self.task_list.setSpacing(5)
        self.task_list.setStyleSheet(
            "QListWidget { background:transparent; border:none; outline:none; }"
            "QListWidget::item { background:transparent; border:none; padding:0; }"
            "QListWidget::item:selected { background:transparent; }"
        )
        self.task_list.setDragEnabled(True)
        self.task_list.setAcceptDrops(True)
        self.task_list.setDropIndicatorShown(False)
        self.task_list.setDragDropOverwriteMode(False)
        self.task_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.task_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.task_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        layout.addWidget(self.task_list, 1)
        self.task_hint_label = QLabel(
            "No tasks yet. Use + Add Task or right-click here to build the routine."
        )
        self.task_hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.task_hint_label)
        self.editor_tabs.addTab(tab, "Tasks")
        self.add_task_button.clicked.connect(self._show_add_task_button_menu)
        self.test_task_button.clicked.connect(self._test_selected_task)
        self.task_list.itemDoubleClicked.connect(lambda _item: self._edit_task())
        self.task_list.itemSelectionChanged.connect(self._task_selection_changed)
        self.task_list.customContextMenuRequested.connect(self._task_context_menu)
        self.task_list.task_moved.connect(self._task_moved)
        self._install_task_shortcuts()

    def _task_selection_changed(self, source: TaskCardListWidget | None = None) -> None:
        source = source or self.task_list
        current = source.currentItem()
        if current is not None:
            self._selected_task_id = str(
                current.data(Qt.ItemDataRole.UserRole) or ""
            )
        self.test_task_button.setEnabled(self._selected_task() is not None)
        for task_id, (task_list, item) in self._task_items_by_id.items():
            widget = task_list.itemWidget(item)
            if hasattr(widget, "set_selected"):
                widget.set_selected(task_id == self._selected_task_id)

    def _build_settings_editor(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        group = QGroupBox("Routine")
        form = QFormLayout(group)
        self.settings_name_edit = QLineEdit()
        self.settings_group_combo = QComboBox()
        self.settings_queue_combo = QComboBox()
        self.settings_description_edit = QLineEdit()
        self.settings_enabled_check = QCheckBox("Enabled")
        form.addRow("Name", self.settings_name_edit)
        form.addRow("Group", self.settings_group_combo)
        form.addRow("Execution queue", self.settings_queue_combo)
        form.addRow("Description", self.settings_description_edit)
        form.addRow("", self.settings_enabled_check)
        layout.addWidget(group)
        self.save_settings_button = QPushButton("Save Routine Settings")
        layout.addWidget(self.save_settings_button)
        layout.addStretch()
        self.editor_tabs.addTab(tab, "Settings")
        self.save_settings_button.clicked.connect(self._save_routine_settings)

    def _build_routine_history(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.routine_history_table = QTableWidget(0, 4)
        self.routine_history_table.setHorizontalHeaderLabels(
            ("When", "Trigger", "Result", "Tasks")
        )
        configure_semantic_columns(
            self.routine_history_table,
            stretch=(1,),
            compact=(0, 2, 3),
        )
        self.routine_history_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        layout.addWidget(self.routine_history_table)
        self.routine_history_details = QTextEdit()
        self.routine_history_details.setReadOnly(True)
        self.routine_history_details.setMaximumHeight(150)
        self.routine_history_details.setPlaceholderText(
            "Select a run to inspect each task result."
        )
        layout.addWidget(self.routine_history_details)
        self.routine_history_table.itemSelectionChanged.connect(
            lambda: self._show_history_details(
                self.routine_history_table,
                self.routine_history_details,
            )
        )
        self.routine_history_table.cellDoubleClicked.connect(
            lambda _row, _column: self._open_history_details(
                self.routine_history_table
            )
        )
        self.editor_tabs.addTab(tab, "History")

    def _build_history_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.history_table = QTableWidget(0, 5)
        self.history_table.setHorizontalHeaderLabels(
            ("When", "Routine", "Trigger", "Result", "Tasks")
        )
        configure_semantic_columns(
            self.history_table,
            stretch=(1, 2),
            compact=(0, 3, 4),
        )
        self.history_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.history_table)
        actions = QHBoxLayout()
        actions.addStretch()
        self.open_history_details_button = QPushButton("Open Details")
        self.open_history_details_button.setEnabled(False)
        actions.addWidget(self.open_history_details_button)
        layout.addLayout(actions)
        self.history_details = QTextEdit()
        self.history_details.setReadOnly(True)
        self.history_details.setMaximumHeight(180)
        self.history_details.setPlaceholderText(
            "Select a run to inspect each task result."
        )
        layout.addWidget(self.history_details)
        self.history_table.itemSelectionChanged.connect(
            self._history_selection_changed
        )
        self.history_table.cellDoubleClicked.connect(
            lambda _row, _column: self._open_history_details(self.history_table)
        )
        self.open_history_details_button.clicked.connect(
            lambda: self._open_history_details(self.history_table)
        )
        self.tabs.addTab(page, "Run History")

    def _build_variables_tab(self) -> None:
        self.variables_page = VariablesPage(
            self.variable_registry,
            self.automation_service.variable_store,
            self.routine_store,
            self.tabs,
        )
        self.variables_page.variables_changed.connect(self.refresh)
        self.tabs.addTab(self.variables_page, "Variables")

    def refresh(self, selected_routine_id: str = "") -> None:
        if hasattr(self, "variables_page"):
            self.variables_page.refresh_values()
        selected_routine_id = selected_routine_id or self._selected_routine_id
        self._capture_group_expansion_state()
        query = self.search_edit.text().strip().casefold()
        alphabetical = self.sort_routines_button.isChecked()
        reorder_enabled = not query and not alphabetical
        self.routine_tree.setProperty("routine_reorder_enabled", reorder_enabled)
        self.routine_tree.setDragEnabled(reorder_enabled)
        self.routine_tree.setAcceptDrops(reorder_enabled)
        self.routine_tree.blockSignals(True)
        self.routine_tree.clear()
        selected_item = None
        # Ungrouped is the inbox for new/manual routines, so keep it visible
        # above the user's explicitly ordered custom groups.
        custom_groups = list(self.routine_store.groups)
        if alphabetical:
            custom_groups.sort(key=lambda group: group.name.casefold())
        groups = [None, *custom_groups]
        current_group_ids = {
            group.group_id if group is not None else "" for group in groups
        }
        self._group_expansion_state = {
            group_id: expanded
            for group_id, expanded in self._group_expansion_state.items()
            if group_id in current_group_ids
        }
        visible_count = 0
        for group in groups:
            group_id = group.group_id if group else ""
            routines = [
                routine
                for routine in self.routine_store.grouped(group_id)
                if not query
                or query in routine.name.casefold()
                or query in routine.description.casefold()
            ]
            if alphabetical:
                routines.sort(key=lambda routine: routine.name.casefold())
            if query and not routines:
                continue
            title = group.name if group else "Ungrouped"
            group_item = QTreeWidgetItem((f"{title} ({len(routines)})",))
            group_item.setData(0, Qt.ItemDataRole.UserRole, group_id)
            group_item.setData(0, self.KIND_ROLE, "group")
            group_flags = group_item.flags() | Qt.ItemFlag.ItemIsDropEnabled
            if group_id:
                group_flags |= Qt.ItemFlag.ItemIsDragEnabled
            else:
                group_flags &= ~Qt.ItemFlag.ItemIsDragEnabled
            group_item.setFlags(group_flags)
            self.routine_tree.addTopLevelItem(group_item)
            expanded = self._group_expansion_state.get(
                group_id,
                not group.collapsed if group else True,
            )
            group_item.setExpanded(expanded)
            self._group_expansion_state[group_id] = expanded
            for routine in routines:
                issues = self._routine_issues(routine)
                card_content = self._routine_card_content(routine, issues)
                item = QTreeWidgetItem((routine.name,))
                item.setData(0, Qt.ItemDataRole.UserRole, routine.routine_id)
                item.setData(0, self.KIND_ROLE, "routine")
                item.setFlags(
                    item.flags()
                    | Qt.ItemFlag.ItemIsDragEnabled
                    | Qt.ItemFlag.ItemIsDropEnabled
                )
                group_item.addChild(item)
                card = RoutineCardWidget(card_content, self.routine_tree)
                self.routine_tree.setItemWidget(item, 0, card)
                item.setToolTip(0, card.toolTip())
                card.adjustSize()
                item.setSizeHint(0, card.sizeHint())
                visible_count += 1
                if routine.routine_id == selected_routine_id:
                    selected_item = item
        self.routine_tree.blockSignals(False)
        if alphabetical:
            order_hint = "alphabetical view • turn off sorting to drag"
        elif query:
            order_hint = "clear search to drag or regroup"
        else:
            order_hint = "drag to reorder or regroup"
        self.routine_count_label.setText(f"{visible_count} routine(s) • {order_hint}")
        if selected_item is not None:
            self.routine_tree.setCurrentItem(selected_item)
        elif selected_routine_id:
            self._selected_routine_id = ""
            self.setProperty("selectedRoutineId", "")
            self._show_routine(None)
        self._refresh_queues(self._selected_queue_id())

    def _capture_group_expansion_state(self) -> None:
        for index in range(self.routine_tree.topLevelItemCount()):
            item = self.routine_tree.topLevelItem(index)
            if item.data(0, self.KIND_ROLE) != "group":
                continue
            group_id = str(item.data(0, Qt.ItemDataRole.UserRole) or "")
            self._group_expansion_state[group_id] = item.isExpanded()

    def select_routine(self, routine_id: str, *, reveal: bool = False) -> bool:
        routine = self.routine_store.get(routine_id)
        if routine is None:
            return False
        self.tabs.setCurrentIndex(0)
        self.search_edit.clear()
        if reveal:
            self._group_expansion_state[routine.group_id] = True
        self._selected_routine_id = routine_id
        self.refresh(routine_id)
        item = self._routine_item_for_id(routine_id)
        if item is None:
            return False
        self.routine_tree.setCurrentItem(item)
        if reveal:
            group_item = item.parent()
            if group_item is not None:
                group_item.setExpanded(True)
            self.routine_tree.scrollToItem(
                item,
                QAbstractItemView.ScrollHint.PositionAtCenter,
            )
        return True

    def _routine_item_for_id(self, routine_id: str) -> QTreeWidgetItem | None:
        for group_index in range(self.routine_tree.topLevelItemCount()):
            group_item = self.routine_tree.topLevelItem(group_index)
            for routine_index in range(group_item.childCount()):
                item = group_item.child(routine_index)
                if (
                    item.data(0, self.KIND_ROLE) == "routine"
                    and str(item.data(0, Qt.ItemDataRole.UserRole) or "")
                    == routine_id
                ):
                    return item
        return None

    def _routine_selected(
        self,
        current: QTreeWidgetItem | None,
        _previous: QTreeWidgetItem | None,
    ) -> None:
        for item, selected in ((_previous, False), (current, True)):
            if item is None:
                continue
            card = self.routine_tree.itemWidget(item, 0)
            if isinstance(card, RoutineCardWidget):
                card.set_selected(selected)
        routine_id = ""
        if current is not None and current.data(0, self.KIND_ROLE) == "routine":
            routine_id = str(current.data(0, Qt.ItemDataRole.UserRole) or "")
        self._selected_routine_id = routine_id
        self.setProperty("selectedRoutineId", routine_id)
        self._show_routine(self.routine_store.get(routine_id) if routine_id else None)

    def _routine_trigger_links(self, routine):
        """Resolve saved references without mutating either side of the link."""
        routine_id = routine.routine_id
        command = self.trigger_store.for_routine(routine_id)
        definitions = {command.trigger_id: ("command", command)} if command else {}
        for kind, store in (
            ("event", self.event_trigger_store),
            ("core", self.core_trigger_store),
            ("obs", self.obs_trigger_store),
            ("music", self.music_trigger_store),
        ):
            for trigger in store.for_routine(routine_id):
                trigger_kind = kind
                if kind == "event" and trigger.event_type == KEYWORD_PHRASE_EVENT_TYPE:
                    trigger_kind = "keyword"
                definitions[trigger.trigger_id] = (trigger_kind, trigger)
        return [
            (trigger_id, *definitions.get(trigger_id, ("unresolved", None)))
            for trigger_id in routine.trigger_ids
        ]

    def _trigger_provider_issue(self, kind: str) -> str:
        provider_id = {
            "command": "twitch.automation", "keyword": "twitch.automation",
            "event": "twitch.automation", "obs": "obs.automation",
        }.get(kind)
        provider = self.trigger_provider_registry.get(provider_id) if provider_id else None
        if provider is None:
            return ""
        availability = provider.current_availability()
        return "" if availability.available else (
            availability.detail or f"The {provider.display_name} provider is unavailable."
        )

    def _routine_card_content(self, routine, issues: list[str]) -> RoutineCardContent:
        families: set[str] = set()
        command = self.trigger_store.for_routine(routine.routine_id)
        if command is not None:
            families.add("Twitch")
        for trigger in self.event_trigger_store.for_routine(routine.routine_id):
            families.add("Twitch")
        for trigger in self.core_trigger_store.for_routine(routine.routine_id):
            if trigger.event_type == "timer":
                family = "Timer"
            else:
                family = "Core"
            families.add(family)
        if self.obs_trigger_store.for_routine(routine.routine_id):
            families.add("OBS")
        if self.music_trigger_store.for_routine(routine.routine_id):
            families.add("Music")
        if self.soundboard_store is not None:
            for page in self.soundboard_store.snapshot():
                for button in page.buttons:
                    if button.routine_id != routine.routine_id:
                        continue
                    families.add("Soundboard")

        if not families:
            families.add("Manual")
        family = next(iter(families)) if len(families) == 1 else "Other"
        queue = self.queue_store.resolve(routine.queue_id)
        return RoutineCardContent(
            routine_name=routine.name,
            trigger_family=family,
            queue_name=queue.name,
            enabled=routine.enabled,
            issues=tuple(issues),
        )

    def _task_issues(self, task: TaskDefinition) -> list[str]:
        issues: list[str] = []
        if task.task_type not in self.task_registry.registered_types():
            issues.append(f'Provider "{task.task_type}" is unavailable')
        else:
            available, detail = self.task_registry.availability(task.task_type)
            if not available:
                issues.append(detail or "The task provider is unavailable.")
        if (
            task.task_type.startswith("counter.")
            and self.counter_service is not None
            and self.counter_service.get_counter(
                str(task.config.get("counter_id", ""))
            ) is None
        ):
            issues.append(
                "Missing Counter: the referenced counter was deleted or is unavailable"
            )
        for spec in (
            ()
            if task.task_type == "core.if"
            else TaskEditorDialog.SCHEMAS.get(task.task_type, ())
        ):
            if not spec.get("required"):
                continue
            key = str(spec["key"])
            if (
                task.task_type == "core.if"
                and task.config.get("operator") == "user_in_group"
                and key == "left"
            ):
                continue
            if not str(task.config.get(key, "")).strip():
                issues.append(f'{spec.get("label", key)} is required')
        if task.task_type == "core.if":
            for condition in condition_definitions(task.config):
                if condition.operator != "user_in_group" and not condition.left:
                    issues.append("Condition value or Variable is required")
                if (
                    condition.operator == "user_in_group"
                    and (
                        self.user_groups is None
                        or self.user_groups.get_group(condition.group_id) is None
                    )
                ):
                    issues.append(
                        "Missing Group: the referenced user group was deleted or is unavailable"
                    )
        if (
            task.task_type == "core.run_routine"
            and str(task.config.get("routine_id", "")).strip()
            and self.routine_store.get(str(task.config["routine_id"])) is None
        ):
            issues.append("Nested routine no longer exists")
        routine_reference_keys = {
            "core.logic_switch": ("default_routine_id",),
            "core.logic_while": ("routine_id",),
        }
        for key in routine_reference_keys.get(task.task_type, ()):
            routine_id = str(task.config.get(key, "")).strip()
            if routine_id and self.routine_store.get(routine_id) is None:
                issues.append(f"Referenced routine for {key.replace('_', ' ')} no longer exists")
        if task.task_type == "core.logic_switch":
            cases = task.config.get("cases", {})
            if isinstance(cases, dict):
                for case, routine_id in cases.items():
                    if routine_id and self.routine_store.get(str(routine_id)) is None:
                        issues.append(f'Switch case "{case}" references a missing routine')
        if task.task_type == "core.logic_random_choice":
            choices = task.config.get("choices", [])
            if not isinstance(choices, list) or not choices:
                issues.append("Random choice has no choices")
            else:
                for index, choice in enumerate(choices, start=1):
                    if not isinstance(choice, dict):
                        issues.append(f"Random choice {index} is invalid")
                        continue
                    routine_id = str(choice.get("routine_id", "")).strip()
                    if not routine_id:
                        issues.append(f"Random choice {index} has no routine")
                    elif self.routine_store.get(routine_id) is None:
                        issues.append(f"Random choice {index} references a missing routine")
                    try:
                        if float(choice.get("weight", 0)) <= 0:
                            issues.append(f"Random choice {index} needs a positive weight")
                    except (TypeError, ValueError):
                        issues.append(f"Random choice {index} has an invalid weight")
        if task.task_type == "core.if":
            for branch_name, children in (
                ("Then", task.then_tasks),
                ("Else", task.else_tasks),
            ):
                for child in children:
                    issues.extend(
                        f"{branch_name} / {child.name}: {issue}"
                        for issue in self._task_issues(child)
                    )
        return issues

    def _task_reference_name(self, kind: str, reference_id: str) -> str:
        if kind == "routine":
            routine = self.routine_store.get(reference_id)
            return routine.name if routine is not None else reference_id
        if kind == "counter" and self.counter_service is not None:
            counter = self.counter_service.get_counter(reference_id)
            return counter.display_name if counter is not None else reference_id
        if kind == "user_group" and self.user_groups is not None:
            group = self.user_groups.get_group(reference_id)
            return group.name if group is not None else "Missing Group"
        return reference_id

    def _task_card_content(self, task: TaskDefinition) -> TaskCardContent:
        metadata = self.task_registry.metadata(task.task_type)
        provider = TaskEditorDialog.LABELS.get(task.task_type, task.task_type)
        category, _separator, fallback_name = provider.partition(" — ")
        task_name = metadata.label if metadata is not None else (fallback_name or provider)
        def reference_name(kind: str, reference_id: str) -> str:
            if kind == "trigger":
                options = self.trigger_options(str(task.config.get("routine_id", "")))
                return next((label for label, ref in options if ref == reference_id), "Unavailable trigger")
            return self._task_reference_name(kind, reference_id)

        summary = (
            metadata.format_card_summary(task.config, reference_name)
            if metadata is not None
            else ""
        )
        issues = tuple(self._task_issues(task))
        states = []
        if not task.enabled:
            states.append("Disabled")
        if task.managed_key:
            states.append("Trigger task")
        if issues:
            states.append("Needs attention")
        return TaskCardContent(
            category=metadata.category if metadata is not None else category,
            task_name=task_name,
            summary=summary,
            instance_name=task.name,
            status=" · ".join(states),
            issues=issues,
        )

    def _task_card_widget(
        self,
        task: TaskDefinition,
        *,
        nested: bool = False,
        parent_list: TaskCardListWidget | None = None,
    ) -> QWidget:
        content = self._task_card_content(task)
        if task.task_type != "core.if":
            return TaskCardWidget(
                content,
                nested=nested,
                parent=parent_list or self.task_list,
            )
        branches = self._if_branch_widgets(task)
        child_count = self._if_child_task_count(task)
        card = IfTaskCardWidget(
            content,
            task.task_id,
            branches,
            expanded=task.task_id not in self._collapsed_if_task_ids,
            branch_count=len(branches),
            child_task_count=child_count,
            parent=parent_list or self.task_list,
        )
        card.selected_requested.connect(self._select_task)
        card.edit_requested.connect(self._edit_task_by_id)
        card.collapse_requested.connect(self._toggle_if_collapsed)
        card.add_else_if_requested.connect(self._add_else_if)
        return card

    @classmethod
    def _if_child_task_count(cls, task: TaskDefinition) -> int:
        count = 0
        for child in task.child_tasks:
            if child.config.get("branch_role") != "else_if":
                count += 1
            count += cls._if_child_task_count(child)
        return count

    def _if_branch_widgets(self, root: TaskDefinition) -> tuple[QWidget, ...]:
        branches: list[QWidget] = []
        current = root
        label = "IF"
        while True:
            branches.append(
                self._if_branch_widget(
                    label,
                    current,
                    "then",
                    current.then_tasks,
                    condition_task=current,
                )
            )
            if (
                len(current.else_tasks) == 1
                and current.else_tasks[0].task_type == "core.if"
                and current.else_tasks[0].config.get("branch_role") == "else_if"
            ):
                current = current.else_tasks[0]
                label = "ELSE IF"
                continue
            branches.append(
                self._if_branch_widget(
                    "ELSE",
                    current,
                    "else",
                    current.else_tasks,
                )
            )
            return tuple(branches)

    def _if_branch_widget(
        self,
        label: str,
        owner: TaskDefinition,
        branch: str,
        tasks: list[TaskDefinition],
        *,
        condition_task: TaskDefinition | None = None,
    ) -> QWidget:
        panel = QFrame(self.task_list)
        panel.setObjectName("automationIfBranch")
        panel.setStyleSheet(
            "QFrame#automationIfBranch { background:#1d1d20; border:1px solid #38383e; "
            "border-radius:5px; } QLabel { border:none; background:transparent; }"
        )
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 6, 8, 7)
        layout.setSpacing(5)
        header = QHBoxLayout()
        title = QLabel(label, panel)
        title.setObjectName("automationIfBranchLabel")
        title.setStyleSheet("color:#bf94ff; font-weight:750;")
        header.addWidget(title)
        if condition_task is not None:
            summary = QLabel(self._task_card_content(condition_task).summary, panel)
            summary.setObjectName("automationIfBranchCondition")
            summary.setStyleSheet("color:#adadb8;")
            header.addWidget(summary, 1)
            if condition_task.config.get("branch_role") == "else_if":
                edit_condition = QPushButton("Edit Condition", panel)
                edit_condition.setObjectName("automationElseIfEditCondition")
                edit_condition.clicked.connect(
                    lambda _checked=False, task_id=condition_task.task_id: (
                        self._edit_task_by_id(task_id)
                    )
                )
                header.addWidget(edit_condition)
                remove_condition = QPushButton("Remove Branch", panel)
                remove_condition.setObjectName("automationElseIfRemoveBranch")
                remove_condition.clicked.connect(
                    lambda _checked=False, task_id=condition_task.task_id: (
                        self._remove_else_if(task_id)
                    )
                )
                header.addWidget(remove_condition)
        else:
            header.addStretch(1)
        add_button = QPushButton("+ Add Task", panel)
        add_button.setObjectName("automationIfBranchAddTask")
        add_button.clicked.connect(
            lambda _checked=False, button=add_button, parent_id=owner.task_id,
            branch_name=branch: self._show_add_branch_task_menu(
                button, parent_id, branch_name
            )
        )
        header.addWidget(add_button)
        layout.addLayout(header)

        task_list = TaskCardListWidget(panel)
        task_list.setObjectName("automationIfBranchTaskList")
        task_list.configure_location(
            self._selected_routine_id,
            owner.task_id,
            branch,
        )
        task_list.setDragEnabled(True)
        task_list.setAcceptDrops(True)
        task_list.setDropIndicatorShown(False)
        task_list.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        task_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        task_list.setSpacing(4)
        task_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        task_list.setStyleSheet(
            "QListWidget { background:transparent; border:none; outline:none; }"
            "QListWidget::item { background:transparent; border:none; padding:0; }"
            "QListWidget::item:selected { background:transparent; }"
        )
        task_list.itemDoubleClicked.connect(lambda _item: self._edit_task())
        task_list.itemSelectionChanged.connect(
            lambda current_list=task_list: self._task_selection_changed(current_list)
        )
        task_list.customContextMenuRequested.connect(
            lambda position, current_list=task_list: self._task_context_menu_for_list(
                current_list,
                position,
            )
        )
        task_list.task_moved.connect(self._task_moved)
        self._populate_task_list(task_list, tasks, nested=True)
        task_list.setMinimumHeight(34)
        task_list.setFixedHeight(self._nested_list_height(task_list))
        layout.addWidget(task_list)
        return panel

    @staticmethod
    def _nested_list_height(task_list: TaskCardListWidget) -> int:
        if not task_list.count():
            return 34
        return max(
            34,
            sum(task_list.sizeHintForRow(index) for index in range(task_list.count()))
            + (task_list.spacing() * max(task_list.count() - 1, 0))
            + 4,
        )

    def _routine_issues(self, routine, links=None) -> list[str]:
        issues: list[str] = []
        links = self._routine_trigger_links(routine) if links is None else links
        missing = sum(kind == "unresolved" for _, kind, _ in links)
        if missing:
            issues.append(f"{missing} unresolved trigger link{'s' if missing != 1 else ''}")
        elif routine.managed_by and not links:
            issues.append(
                "Owning trigger no longer exists; assign a new trigger or delete this routine"
            )
        for _, kind, _ in links:
            issue = self._trigger_provider_issue(kind)
            if issue and issue not in issues:
                issues.append(issue)
        if not routine.tasks:
            issues.append("Routine has no tasks")
        elif not any(task.enabled for task in routine.tasks):
            issues.append("Every task is disabled")
        for task in routine.tasks:
            issues.extend(f"{task.name}: {issue}" for issue in self._task_issues(task))
        return issues

    def _routine_dropped(
        self,
        routine_id: str,
        group_id: str,
        index: int,
    ) -> None:
        try:
            moved = self.routine_store.move_routine(routine_id, group_id, index)
        except (OSError, ValueError) as error:
            self._error("Could Not Move Routine", error)
            self.refresh(routine_id)
            return
        self.select_routine(moved.routine_id)

    def _group_dropped(self, group_id: str, index: int) -> None:
        try:
            self.routine_store.reorder_group(group_id, index)
        except (OSError, ValueError) as error:
            self._error("Could Not Move Group", error)
            self.refresh()
            return
        self.refresh()
        item = self._routine_group_item(group_id)
        if item is not None:
            self.routine_tree.setCurrentItem(item)

    def _routine_group_item(self, group_id: str) -> QTreeWidgetItem | None:
        for index in range(self.routine_tree.topLevelItemCount()):
            item = self.routine_tree.topLevelItem(index)
            if (
                item.data(0, self.KIND_ROLE) == "group"
                and str(item.data(0, Qt.ItemDataRole.UserRole) or "") == group_id
            ):
                return item
        return None

    def _show_routine(self, routine) -> None:
        enabled = routine is not None
        self.editor_tabs.setEnabled(enabled)
        self.routine_enabled_check.setEnabled(enabled)
        self.export_routine_button.setEnabled(enabled)
        self.test_routine_button.setEnabled(enabled and bool(routine.tasks if routine else []))
        if routine is None:
            self.routine_title_label.setText("Select a routine")
            self.routine_summary_label.setText(
                "Choose a routine from the grouped list to edit it."
            )
            self.task_list.clear()
            self.task_list.setProperty("routine_id", "")
            self.test_task_button.setEnabled(False)
            return
        links = self._routine_trigger_links(routine)
        self.routine_title_label.setText(routine.name)
        trigger_count = len(links)
        group = self.routine_store.get_group(routine.group_id)
        queue = self.queue_store.resolve(routine.queue_id)
        issues = self._routine_issues(routine, links)
        self.routine_summary_label.setText(
            f"{group.name if group else 'Ungrouped'}  •  {trigger_count} trigger(s)"
            f"  •  {len(routine.tasks)} task(s)"
            f"  •  {queue.name}"
            + (f"  •  Warning: {issues[0]}" if issues else "  •  Ready")
        )
        self.routine_summary_label.setToolTip("\n".join(issues))
        self.routine_enabled_check.blockSignals(True)
        self.routine_enabled_check.setChecked(routine.enabled)
        self.routine_enabled_check.blockSignals(False)
        self._refresh_trigger(links)
        self._refresh_tasks(routine)
        self._refresh_settings(routine)
        self._refresh_routine_history()

    def _refresh_trigger(self, links) -> None:
        self.trigger_list.blockSignals(True)
        self.trigger_list.clear()
        builders = {
            "command": self._command_trigger_card_content,
            "event": self._event_trigger_card_content,
            "keyword": self._event_trigger_card_content,
            "core": self._core_trigger_card_content,
            "obs": self._obs_trigger_card_content,
            "music": self._music_trigger_card_content,
        }
        for trigger_id, kind, trigger in links:
            if kind == "unresolved":
                content = TriggerCardContent(
                    title="Unresolved trigger",
                    summary=f"Saved reference: {trigger_id}",
                    family="Other",
                    status="No definition",
                    issues=("No matching trigger definition is loaded for this routine. "
                            "Hub cannot identify its provider from the saved ID.",),
                )
            else:
                content = builders[kind](trigger)
                # The OBS builder supplies its own availability status.
                provider_issue = "" if kind == "obs" else self._trigger_provider_issue(kind)
                if provider_issue:
                    content = replace(
                        content, issues=(*content.issues, provider_issue),
                        status="Unavailable" if content.enabled else "Disabled",
                    )
            self._add_trigger_card(trigger_id, kind, content)
        self.trigger_list.blockSignals(False)
        self.editor_tabs.setTabText(0, f"Triggers ({self.trigger_list.count()})")
        if self.trigger_list.count() == 0:
            self.edit_trigger_button.setEnabled(False)
            self.remove_trigger_button.setEnabled(False)
            return
        self.trigger_list.setCurrentRow(0)

    def _add_trigger_card(
        self,
        trigger_id: str,
        kind: str,
        content: TriggerCardContent,
    ) -> None:
        item = QListWidgetItem(f"{content.title} {content.summary}".strip())
        item.setData(Qt.ItemDataRole.UserRole, trigger_id)
        item.setData(Qt.ItemDataRole.UserRole + 1, kind)
        self.trigger_list.addItem(item)
        card = TriggerCardWidget(content, self.trigger_list)
        self.trigger_list.setItemWidget(item, card)
        item.setToolTip(card.toolTip())
        card.adjustSize()
        item.setSizeHint(card.sizeHint())

    @staticmethod
    def _command_trigger_card_content(command) -> TriggerCardContent:
        issues = () if command.name.strip() else ("Command is not configured.",)
        summary_parts = [
            f"!{command.name}" if command.name.strip() else "Missing command",
            command.permission.replace("_", " ").title(),
        ]
        if command.aliases:
            summary_parts.append(
                f"{len(command.aliases)} "
                f"{'alias' if len(command.aliases) == 1 else 'aliases'}"
            )
        cooldowns = []
        if command.global_cooldown_seconds:
            cooldowns.append(f"{command.global_cooldown_seconds}s global")
        if command.user_cooldown_seconds:
            cooldowns.append(f"{command.user_cooldown_seconds}s viewer")
        if cooldowns:
            summary_parts.append(" / ".join(cooldowns))
        return TriggerCardContent(
            title="Twitch — Command",
            summary=" · ".join(summary_parts),
            family="Twitch",
            enabled=command.enabled,
            issues=issues,
        )

    def _event_trigger_card_content(
        self,
        trigger: TwitchEventAutomationTrigger,
    ) -> TriggerCardContent:
        event_type = trigger.event_type
        issues: tuple[str, ...] = ()
        if event_type == KEYWORD_PHRASE_EVENT_TYPE:
            phrase = trigger.filters.get("phrase", "").strip()
            match = KEYWORD_MATCH_TYPES.get(
                trigger.filters.get("match_type", "contains"),
                "Contains",
            )
            summary_parts = [f'{match} “{phrase}”' if phrase else "Missing phrase"]
            if trigger.filters.get("ignore_case", "true") == "true":
                summary_parts.append("Ignore case")
            if trigger.filters.get("whole_word", "true") == "true":
                summary_parts.append("Whole word")
            summary = " · ".join(summary_parts)
            if not phrase:
                issues = ("Keyword or phrase is not configured.",)
            title = "Keyword / Phrase"
        elif event_type in REDEMPTION_EVENT_TYPES:
            title = f"Twitch — {twitch_trigger_display_name(event_type)}"
            if trigger.reward_title:
                summary = trigger.reward_title
            elif trigger.reward_id:
                summary = "Specific reward"
                issues = ("The saved reward name is unavailable.",)
            else:
                summary = "Any Custom Reward"
            if event_type == REDEMPTION_UPDATED_EVENT_TYPE and trigger.filters.get("status"):
                summary += f" · {trigger.filters['status'].title()}"
        elif event_type in ADS_TRIGGER_TYPES:
            title = f"Twitch — {ADS_TRIGGER_TYPES[event_type]}"
            summary = "When this ad event occurs"
        else:
            display = twitch_trigger_display_name(event_type)
            title = f"Twitch — {display}"
            defaults = {
                "channel.chat.first_message": "First message of stream",
                "channel.raid": "Any raid",
                OUTGOING_RAID_STARTED_EVENT_TYPE: (
                    "After Twitch accepts the outgoing raid"
                ),
                "channel.raid.outgoing": "After Twitch confirms the outgoing raid",
                "channel.follow": "Any follow",
                "channel.subscribe": "Any direct subscription",
                "channel.subscription.message": "Any resubscription",
                "channel.subscription.gift": "Any gift",
                "channel.cheer": "Any cheer",
                "stream.online": "When the stream goes online",
                "stream.offline": "When the stream goes offline",
            }
            summary = defaults.get(event_type, "Any matching event")
            if trigger.filters:
                summary = self._filter_summary(trigger.filters, summary)
        return TriggerCardContent(
            title=title,
            summary=summary,
            family="Twitch",
            enabled=trigger.enabled,
            issues=issues,
        )

    def _core_trigger_card_content(
        self,
        trigger: CoreAutomationTrigger,
    ) -> TriggerCardContent:
        if trigger.event_type == "timer":
            description = self.core_trigger_store.timer_description(trigger)
            return TriggerCardContent(
                title="Timer",
                summary=description,
                family="Timer",
                enabled=trigger.enabled,
            )
        if trigger.event_type == "if":
            return TriggerCardContent(
                title="Core — If",
                summary=self.core_trigger_store.if_description(trigger),
                family="Core",
                enabled=trigger.enabled,
            )
        label = CORE_TRIGGER_TYPES.get(trigger.event_type, "Program Event")
        summary = trigger.event_name if trigger.event_type == "custom_event" else "When this Hub event occurs"
        if trigger.event_type in SYSTEM_TRIGGER_TYPES:
            summary = system_trigger_summary(trigger.event_type, trigger.system_config)
        return TriggerCardContent(
            title=f"Core — {label}",
            summary=summary,
            family="Core",
            enabled=trigger.enabled,
        )

    def _obs_trigger_card_content(
        self,
        trigger: ObsAutomationTrigger,
    ) -> TriggerCardContent:
        display = OBS_TRIGGER_TYPES.get(trigger.event_type, "OBS Event")
        defaults = {
            "ConnectionOpened": "When OBS connects",
            "ConnectionClosed": "When OBS disconnects",
            "CurrentProgramSceneChanged": "Any scene",
            "CurrentPreviewSceneChanged": "Any preview scene",
            "SceneItemEnableStateChanged": "Any source",
            "InputMuteStateChanged": "Any input",
            "InputVolumeChanged": "Any input",
            "MediaInputPlaybackStarted": "Any media source",
            "MediaInputPlaybackEnded": "Any media source",
        }
        summary = self._filter_summary(
            trigger.filters,
            defaults.get(trigger.event_type, "Any matching event"),
        )
        provider_issue = self._trigger_provider_issue("obs")
        return TriggerCardContent(
            title=f"OBS — {display}",
            summary=summary,
            family="OBS",
            enabled=trigger.enabled,
            issues=(provider_issue,) if provider_issue else (),
            status="Unavailable" if provider_issue and trigger.enabled else "",
        )

    @staticmethod
    def _music_trigger_card_content(trigger: MusicAutomationTrigger) -> TriggerCardContent:
        label = MUSIC_TRIGGER_TYPES.get(trigger.event_type, trigger.event_type)
        return TriggerCardContent(
            title=f"Music — {label}",
            summary="When the local player reports this transition",
            family="Music",
            enabled=trigger.enabled,
        )

    @staticmethod
    def _filter_summary(filters: dict[str, str], fallback: str) -> str:
        if not filters:
            return fallback
        labels = {
            "sceneName": "Scene",
            "sourceName": "Source",
            "inputName": "Input",
            "from_broadcaster_user_login": "From",
            "to_broadcaster_user_login": "To",
        }
        parts = [
            f"{labels[key]} {('@' if key.endswith('_login') else '')}{value}"
            for key, value in filters.items()
            if key in labels and value
        ]
        return " · ".join(parts[:2]) or "Filtered event"

    def _refresh_tasks(self, routine) -> None:
        self.task_list.blockSignals(True)
        self.task_list.clear()
        self._task_items_by_id = {}
        self._selected_task_id = ""
        self.task_list.configure_location(routine.routine_id)
        self._populate_task_list(self.task_list, routine.tasks)
        self.task_list.blockSignals(False)
        self.test_task_button.setEnabled(False)
        self.editor_tabs.setTabText(1, f"Tasks ({len(routine.tasks)})")
        self.task_hint_label.setText(
            "No tasks yet. Use + Add Task or right-click here to build the routine."
        )
        self.task_hint_label.setVisible(not routine.tasks)

    def _populate_task_list(
        self,
        task_list: TaskCardListWidget,
        tasks: list[TaskDefinition],
        *,
        nested: bool = False,
    ) -> None:
        for task in tasks:
            content = self._task_card_content(task)
            item = QListWidgetItem(
                f"{content.category} — {content.task_name} "
                f"{content.summary} {content.instance_name} {content.status}"
            )
            item.setData(Qt.ItemDataRole.UserRole, task.task_id)
            item.setToolTip(
                "\n".join(
                    value
                    for value in (
                        content.instance_name,
                        content.summary,
                        *content.issues,
                    )
                    if value
                )
                or "Ready"
            )
            task_list.addItem(item)
            card = self._task_card_widget(
                task,
                nested=nested,
                parent_list=task_list,
            )
            task_list.setItemWidget(item, card)
            card.adjustSize()
            item.setSizeHint(card.sizeHint())
            self._task_items_by_id[task.task_id] = (task_list, item)

    def _refresh_settings(self, routine) -> None:
        self.settings_name_edit.setText(routine.name)
        self.settings_description_edit.setText(routine.description)
        self.settings_enabled_check.setChecked(routine.enabled)
        self.settings_group_combo.clear()
        self.settings_group_combo.addItem("Ungrouped", "")
        for group in self.routine_store.groups:
            self.settings_group_combo.addItem(group.name, group.group_id)
        index = self.settings_group_combo.findData(routine.group_id)
        self.settings_group_combo.setCurrentIndex(max(index, 0))
        self.settings_queue_combo.clear()
        for queue in self.queue_store.queues:
            self.settings_queue_combo.addItem(queue.name, queue.queue_id)
        queue_index = self.settings_queue_combo.findData(
            self.queue_store.resolve(routine.queue_id).queue_id
        )
        self.settings_queue_combo.setCurrentIndex(max(queue_index, 0))

    def _resolve_group(self, name: str, group_id: str = "") -> str:
        clean = name.strip()
        if not clean or clean.casefold() == "ungrouped":
            return ""
        if group_id and self.routine_store.get_group(group_id):
            return group_id
        existing = next(
            (
                group
                for group in self.routine_store.groups
                if group.name.casefold() == clean.casefold()
            ),
            None,
        )
        return existing.group_id if existing else self.routine_store.add_group(clean).group_id

    def _new_routine(self) -> None:
        self.create_routine()

    def create_routine(self) -> RoutineDefinition | None:
        """Run the existing Routine creation flow for another management view."""
        dialog = NewRoutineDialog(
            self.routine_store,
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        values = dialog.values()
        try:
            group_id = self._resolve_group(
                str(values["group_name"]), str(values["group_id"])
            )
            routine = self.routine_store.add(
                str(values["name"]),
                group_id=group_id,
                description=str(values["description"]),
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Create Routine", error)
            return None
        self.select_routine(routine.routine_id)
        return routine

    def _new_group(self) -> None:
        name, accepted = QInputDialog.getText(self, "New Group", "Group name")
        if not accepted:
            return
        try:
            group = self.routine_store.add_group(name)
        except (OSError, ValueError) as error:
            self._error("Could Not Create Group", error)
            return
        self._group_expansion_state[group.group_id] = True
        self.refresh()

    def _set_group_collapsed(self, item: QTreeWidgetItem, collapsed: bool) -> None:
        if item.data(0, self.KIND_ROLE) != "group":
            return
        group_id = str(item.data(0, Qt.ItemDataRole.UserRole) or "")
        self._group_expansion_state[group_id] = not collapsed
        if not group_id:
            return
        try:
            self.routine_store.update_group(group_id, collapsed=collapsed)
        except (OSError, ValueError):
            pass

    def _routine_context_menu(self, position) -> None:
        item = self.routine_tree.itemAt(position)
        menu = self._build_routine_context_menu(item)
        menu.exec(self.routine_tree.viewport().mapToGlobal(position))

    def _build_routine_context_menu(
        self,
        item: QTreeWidgetItem | None,
    ) -> QMenu:
        menu = QMenu(self)
        if item is None:
            menu.addAction("New Routine", self._new_routine)
            menu.addAction("New Group", self._new_group)
        elif item.data(0, self.KIND_ROLE) == "group":
            group_id = str(item.data(0, Qt.ItemDataRole.UserRole) or "")
            menu.addAction("New Routine", self._new_routine)
            if group_id:
                menu.addAction("Rename Group", lambda: self._rename_group(group_id))
                menu.addAction("Move Group Up", lambda: self._move_group(group_id, -1))
                menu.addAction(
                    "Move Group Down", lambda: self._move_group(group_id, 1)
                )
                menu.addAction("Delete Group", lambda: self._delete_group(group_id))
        else:
            self.routine_tree.setCurrentItem(item)
            routine_id = str(item.data(0, Qt.ItemDataRole.UserRole) or "")
            routine = self.routine_store.get(routine_id)
            menu.addAction("Edit Routine", self._edit_selected_routine)
            test_action = menu.addAction(
                "Test Routine",
                lambda checked=False, rid=routine_id: self._test_routine(rid),
            )
            test_action.setEnabled(bool(routine and routine.tasks))
            menu.addAction("Duplicate Routine", self._duplicate_routine)
            menu.addAction("Export Routine…", self._export_routine)
            menu.addAction(
                "Disable Routine" if routine and routine.enabled else "Enable Routine",
                lambda: self._toggle_selected_routine(None),
            )
            menu.addSeparator()
            menu.addAction("Move Up", lambda: self._move_selected_routine(-1))
            menu.addAction("Move Down", lambda: self._move_selected_routine(1))
            move_menu = menu.addMenu("Move to Group")
            move_menu.addAction(
                "Ungrouped", lambda: self._move_routine_to_group(routine_id, "")
            )
            for group in self.routine_store.groups:
                move_menu.addAction(
                    group.name,
                    lambda checked=False, gid=group.group_id: self._move_routine_to_group(
                        routine_id, gid
                    ),
                )
            menu.addSeparator()
            menu.addAction("Delete Routine", self._delete_routine)
        return menu

    def _export_routine(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", routine.name).strip("-")
        filename, _selected_filter = QFileDialog.getSaveFileName(
            self,
            "Export Routine",
            f"{safe_name or 'streamhouse-routine'}.streamhouse-routine.json",
            "Streamhouse routine files (*.streamhouse-routine.json);;JSON files (*.json)",
        )
        if not filename:
            return
        payload = export_routine(
            routine,
            routine_store=self.routine_store,
            command_store=self.trigger_store,
            event_store=self.event_trigger_store,
            core_store=self.core_trigger_store,
            obs_store=self.obs_trigger_store,
            music_store=self.music_trigger_store,
        )
        try:
            Path(filename).write_text(
                json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        except OSError as error:
            self._error("Could Not Export Routine", error)

    def _import_routine(self) -> None:
        filename, _selected_filter = QFileDialog.getOpenFileName(
            self,
            "Import Routine",
            "",
            "Streamhouse routine files (*.streamhouse-routine.json);;JSON files (*.json)",
        )
        if not filename:
            return
        if self._publication is not None:
            root = self.routine_store.path.parent.parent
            registry = self.task_registry

            def transfer():
                payload = json.loads(Path(filename).read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("The selected file does not contain a routine object.")
                values = payload.get("routine", {})
                group = str(values.get("group", "")) if isinstance(values, dict) else ""
                return publish_automation_edit(root, lambda: reserve_routine_import(
                    payload, profile_root=root, task_registry=registry, group_name=group, apply_now=True,
                ), ("command_store", "event_store", "core_store", "obs_store", "music_store"))

            def imported(routine):
                self.commands_changed()
                self.select_routine(routine.routine_id)

            self._publish_automation_edit("Could Not Import Routine", transfer, imported, adopt=self._adopt_automation_edit)
            return
        try:
            payload = json.loads(Path(filename).read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("The selected file does not contain a routine object.")
            routine_values = payload.get("routine", {})
            validate_import(
                payload,
                task_registry=self.task_registry,
                command_store=self.trigger_store,
            )
            group_name = (
                str(routine_values.get("group", ""))
                if isinstance(routine_values, dict)
                else ""
            )
            group_id = self._resolve_group(group_name)
            routine = import_routine(
                payload,
                group_id=group_id,
                routine_store=self.routine_store,
                task_registry=self.task_registry,
                command_store=self.trigger_store,
                event_store=self.event_trigger_store,
                core_store=self.core_trigger_store,
                obs_store=self.obs_trigger_store,
                music_store=self.music_trigger_store,
            )
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as error:
            self._error("Could Not Import Routine", error)
            return
        self.commands_changed()
        self.select_routine(routine.routine_id)

    def _adopt_automation_edit(self, snapshot):
        return snapshot.adopt(
            self.routine_store, command_store=self.trigger_store,
            event_store=self.event_trigger_store, core_store=self.core_trigger_store,
            obs_store=self.obs_trigger_store, music_store=self.music_trigger_store,
        )

    def _publish_provider_edit(self, routine_id, kind, action, *args, **kwargs) -> bool:
        if self._publication is None:
            return False
        provider, key = {
            "keyword": ("twitch", "event_store"), "event": ("twitch", "event_store"),
            "command": ("commands", "command_store"), "core": ("core", "core_store"),
            "obs": ("obs", "obs_store"), "music": ("music", "music_store"),
        }[kind]
        root = self.routine_store.path.parent.parent
        source = {
            "command_store": self.trigger_store, "event_store": self.event_trigger_store,
            "core_store": self.core_trigger_store, "obs_store": self.obs_trigger_store,
            "music_store": self.music_trigger_store,
        }[key]
        expected = {store.path.relative_to(root).as_posix(): store._storage.loaded_generation()
                    for store in (source, self.routine_store)}
        definitions = self.variable_registry.definitions() if kind == "command" else None

        def completed(trigger) -> None:
            if kind == "command":
                self.commands_changed()
            self.select_routine(routine_id)
            if getattr(trigger, "trigger_id", None):
                self._select_trigger(kind, trigger.trigger_id)

        self._publish_automation_edit("Could Not Save Trigger Change", lambda: publish_automation_edit(
            root, lambda: reserve_provider_edit(
                root, provider, action, *args, apply_now=True, editor_generations=expected,
                variable_definitions=definitions, **kwargs,
            ), (key,),
        ), completed, adopt=self._adopt_automation_edit)
        return True

    def _edit_selected_routine(self) -> None:
        if self.routine_store.get(self._selected_routine_id) is not None:
            self.editor_tabs.setCurrentIndex(2)

    def _move_selected_routine(self, offset: int) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        siblings = list(self.routine_store.grouped(routine.group_id))
        index = siblings.index(routine)
        destination = max(0, min(index + offset, len(siblings) - 1))
        if destination == index:
            return
        try:
            moved = self.routine_store.move_routine(
                routine.routine_id,
                routine.group_id,
                destination,
            )
        except (OSError, ValueError) as error:
            self._error("Could Not Move Routine", error)
            return
        self.select_routine(moved.routine_id)

    def _rename_group(self, group_id: str) -> None:
        group = self.routine_store.get_group(group_id)
        if group is None:
            return
        name, accepted = QInputDialog.getText(
            self, "Rename Group", "Group name", text=group.name
        )
        if not accepted:
            return
        try:
            self.routine_store.update_group(group_id, name=name)
        except (OSError, ValueError) as error:
            self._error("Could Not Rename Group", error)
            return
        self.refresh()

    def _delete_group(self, group_id: str) -> None:
        group = self.routine_store.get_group(group_id)
        if group is None:
            return
        if QMessageBox.question(
            self,
            "Delete Routine Group",
            f'Delete "{group.name}"? Its routines will move to Ungrouped.',
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.routine_store.delete_group(group_id)
        except OSError as error:
            self._error("Could Not Delete Group", error)
            return
        self._group_expansion_state.pop(group_id, None)
        self.refresh()

    def _move_group(self, group_id: str, offset: int) -> None:
        group = self.routine_store.get_group(group_id)
        if group is None:
            return
        index = self.routine_store.groups.index(group)
        try:
            self.routine_store.reorder_group(group_id, index + offset)
        except (OSError, ValueError) as error:
            self._error("Could Not Move Group", error)
            return
        self.refresh()

    def _duplicate_routine(self) -> None:
        if not self._selected_routine_id:
            return
        try:
            routine = self.routine_store.duplicate(self._selected_routine_id)
        except (OSError, ValueError) as error:
            self._error("Could Not Duplicate Routine", error)
            return
        self.select_routine(routine.routine_id)

    def _delete_routine(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        visible_routine_ids: list[str] = []
        for group_index in range(self.routine_tree.topLevelItemCount()):
            group_item = self.routine_tree.topLevelItem(group_index)
            for routine_index in range(group_item.childCount()):
                item = group_item.child(routine_index)
                if item.data(0, self.KIND_ROLE) == "routine":
                    visible_routine_ids.append(
                        str(item.data(0, Qt.ItemDataRole.UserRole) or "")
                    )
        try:
            deleted_index = visible_routine_ids.index(routine.routine_id)
        except ValueError:
            nearby_routine_id = ""
        else:
            remaining_ids = [
                routine_id
                for routine_id in visible_routine_ids
                if routine_id != routine.routine_id
            ]
            nearby_routine_id = (
                remaining_ids[min(deleted_index, len(remaining_ids) - 1)]
                if remaining_ids
                else ""
            )
        previous_scroll = self.routine_tree.verticalScrollBar().value()
        root = self.routine_store.path.parent.parent
        expected = {store.path.relative_to(root).as_posix(): store._storage.loaded_generation()
                    for store in (self.routine_store, self.trigger_store, self.event_trigger_store,
                                  self.core_trigger_store, self.obs_trigger_store, self.music_trigger_store)
                    } if self._publication is not None else {}
        command = self.trigger_store.for_routine(routine.routine_id)
        event_triggers = self.event_trigger_store.for_routine(routine.routine_id)
        core_triggers = self.core_trigger_store.for_routine(routine.routine_id)
        obs_triggers = self.obs_trigger_store.for_routine(routine.routine_id)
        music_triggers = self.music_trigger_store.for_routine(routine.routine_id)
        detail = (
            "Its Twitch command trigger and all tasks will also be deleted."
            if command
            else "All tasks in the routine will also be deleted."
        )
        if QMessageBox.question(
            self,
            "Delete Routine",
            f'Delete "{routine.name}"?\n\n{detail}',
        ) != QMessageBox.StandardButton.Yes:
            return
        if self._publication is not None:
            routine_id = routine.routine_id

            def completed(_result) -> None:
                self.commands_changed()
                self._select_after_routine_removal(nearby_routine_id, previous_scroll)

            self._publish_automation_edit("Could Not Delete Routine", lambda: publish_routine_deletion(
                root, routine_id, editor_generations=expected,
            ), completed, adopt=self._adopt_automation_edit)
            return
        try:
            for event_trigger in event_triggers:
                self.event_trigger_store.delete(event_trigger.trigger_id)
            for core_trigger in core_triggers:
                self.core_trigger_store.delete(core_trigger.trigger_id)
            for obs_trigger in obs_triggers:
                self.obs_trigger_store.delete(obs_trigger.trigger_id)
            for music_trigger in music_triggers:
                self.music_trigger_store.delete(music_trigger.trigger_id)
            if command:
                self.trigger_store.delete(command.trigger_id)
                self.commands_changed()
            else:
                self.routine_store.delete(
                    routine.routine_id,
                    allow_managed=(
                        routine.managed_by == TwitchCommandTriggerStore.MANAGED_BY
                        and self.trigger_store.for_routine(routine.routine_id) is None
                    ),
                )
        except (OSError, ValueError) as error:
            self._error("Could Not Delete Routine", error)
            return
        self._select_after_routine_removal(nearby_routine_id, previous_scroll)

    def _select_after_routine_removal(self, nearby_routine_id: str, previous_scroll: int) -> None:
        self._selected_routine_id = nearby_routine_id
        self.refresh(nearby_routine_id)
        scroll_bar = self.routine_tree.verticalScrollBar()
        scroll_bar.setValue(min(previous_scroll, scroll_bar.maximum()))
        if not nearby_routine_id:
            self._show_routine(None)

    def _move_routine_to_group(self, routine_id: str, group_id: str) -> None:
        try:
            self.routine_store.update(routine_id, group_id=group_id)
        except (OSError, ValueError) as error:
            self._error("Could Not Move Routine", error)
            return
        self.select_routine(routine_id)

    def _toggle_selected_routine(self, checked: bool | None = None) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        enabled = bool(checked) if isinstance(checked, bool) else not routine.enabled
        try:
            self.routine_store.update(routine.routine_id, enabled=enabled)
        except (OSError, ValueError) as error:
            self._error("Could Not Update Routine", error)
            return
        self.select_routine(routine.routine_id)

    def _save_routine_settings(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        try:
            updated = self.routine_store.update(
                routine.routine_id,
                name=self.settings_name_edit.text(),
                group_id=str(self.settings_group_combo.currentData() or ""),
                description=self.settings_description_edit.text(),
                enabled=self.settings_enabled_check.isChecked(),
                queue_id=str(self.settings_queue_combo.currentData() or ""),
            )
        except (OSError, ValueError) as error:
            self._error("Could Not Save Routine", error)
            return
        self.select_routine(updated.routine_id)

    def _show_add_trigger_menu(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        menu = QMenu(self)
        self._add_trigger_submenu(menu, direct_services=True)
        menu.exec(
            self.add_trigger_button.mapToGlobal(
                self.add_trigger_button.rect().bottomLeft()
            )
        )

    def _trigger_context_menu(self, position) -> None:
        item = self.trigger_list.itemAt(position)
        if item is not None:
            self.trigger_list.setCurrentItem(item)
        kind, trigger_id = self._selected_trigger() if item is not None else ("", "")
        menu = QMenu(self)
        self._add_trigger_submenu(menu)
        if trigger_id:
            menu.addSeparator()
            if kind != "unresolved":
                menu.addAction("Edit", self._edit_trigger)
            menu.addAction("Remove", self._remove_trigger)
        try:
            menu.exec(self.trigger_list.viewport().mapToGlobal(position))
        finally:
            menu.deleteLater()

    @staticmethod
    def _context_add_menu(menu: QMenu) -> QMenu:
        # Assign both Qt ownership and a Python reference for the popup's lifetime.
        # The string addMenu overload can leave an invalid native Add submenu.
        add_menu = QMenu("Add", menu)
        menu.addMenu(add_menu)
        menu._streamhouse_add_submenu = add_menu
        return add_menu

    def _add_trigger_submenu(
        self, menu: QMenu, *, direct_services: bool = False
    ) -> QMenu:
        add_menu = menu if direct_services else self._context_add_menu(menu)
        add_menu._streamhouse_trigger_submenus = []
        routine = self.routine_store.get(self._selected_routine_id)

        core_menu = QMenu("Core", add_menu)
        program_event_menu = QMenu("Program Event", core_menu)
        for event_type, label in CORE_TRIGGER_TYPES.items():
            if event_type in {"timer", "if", "custom_event", *SYSTEM_TRIGGER_TYPES}:
                continue
            program_event_menu.addAction(
                label,
                lambda checked=False, value=event_type: self._add_core_trigger(value),
            )
        core_menu.addMenu(program_event_menu)
        timer_action = core_menu.addAction("Timer…", self._add_timer_trigger)
        timer_action.setEnabled(routine is not None)
        if_action = core_menu.addAction("If…", self._add_if_trigger)
        if_action.setEnabled(routine is not None)
        custom_event_action = core_menu.addAction(
            "Custom Event…", lambda: self._edit_custom_event_trigger()
        )
        custom_event_action.setEnabled(routine is not None)
        for event_type, label in SYSTEM_TRIGGER_TYPES.items():
            action = core_menu.addAction(
                f"{label}…", lambda checked=False, value=event_type: self._edit_system_trigger(value)
            )
            action.setEnabled(routine is not None)
        core_menu._streamhouse_trigger_submenus = [program_event_menu]
        add_menu.addMenu(core_menu)
        add_menu._streamhouse_trigger_submenus.append(core_menu)

        obs_menu = QMenu("OBS", add_menu)
        for event_type, label in OBS_TRIGGER_TYPES.items():
            obs_menu.addAction(
                label,
                lambda checked=False, value=event_type: self._add_obs_trigger(value),
            )
        add_menu.addMenu(obs_menu)
        add_menu._streamhouse_trigger_submenus.append(obs_menu)

        music_menu = QMenu("Music", add_menu)
        for event_type, label in MUSIC_TRIGGER_TYPES.items():
            music_menu.addAction(
                label,
                lambda checked=False, value=event_type: self._add_music_trigger(value),
            )
        add_menu.addMenu(music_menu)
        add_menu._streamhouse_trigger_submenus.append(music_menu)

        twitch_menu = QMenu("Twitch", add_menu)
        chat_menu = QMenu("Chat", twitch_menu)
        command_action = chat_menu.addAction(
            "Chat Command…", self._open_command_manager
        )
        command_action.setEnabled(routine is not None)
        keyword_action = chat_menu.addAction(
            "Keyword / Phrase…", self._add_keyword_phrase_trigger
        )
        keyword_action.setEnabled(routine is not None)
        chat_menu.addAction(
            twitch_trigger_display_name("channel.chat.first_message", menu=True),
            lambda checked=False: self._add_event_trigger(
                "channel.chat.first_message"
            ),
        )
        twitch_menu.addMenu(chat_menu)

        ads_menu = QMenu("Ads", twitch_menu)
        for event_type, label in ADS_TRIGGER_TYPES.items():
            ads_menu.addAction(
                label,
                lambda checked=False, value=event_type: self._add_event_trigger(value),
            )
        twitch_menu.addMenu(ads_menu)

        redemption_action = twitch_menu.addAction(
            "Channel Point Redemption…",
            lambda checked=False: self._add_channel_point_redemption_trigger(),
        )
        redemption_action.setEnabled(routine is not None)

        event_menu = QMenu("Events", twitch_menu)
        for event_type in TWITCH_EVENT_AUTOMATION_TYPES:
            if event_type in {
                "channel.chat.first_message",
                CHANNEL_POINT_REDEMPTION_EVENT_TYPE,
            }:
                continue
            event_menu.addAction(
                twitch_trigger_display_name(event_type, menu=True),
                lambda checked=False, value=event_type: (
                    self._add_channel_point_redemption_trigger(value)
                    if value == REDEMPTION_UPDATED_EVENT_TYPE else self._add_event_trigger(value)
                ),
            )
        twitch_menu.addMenu(event_menu)
        twitch_menu._streamhouse_trigger_submenus = [chat_menu, ads_menu, event_menu]
        add_menu.addMenu(twitch_menu)
        add_menu._streamhouse_trigger_submenus.append(twitch_menu)
        return add_menu

    def _open_command_manager(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        dialog = TwitchCommandManagerDialog(
            self.trigger_store,
            routine.routine_id,
            self,
            self.commands_changed,
            publication=self._publication,
        )
        dialog.exec()
        target_routine_id = dialog.selected_routine_id or routine.routine_id
        self.select_routine(target_routine_id)
        target_trigger_id = dialog.selected_trigger_id or dialog.created_trigger_id
        if target_trigger_id:
            self._select_trigger("command", target_trigger_id)

    def _add_event_trigger(self, event_type: str | None = None) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        if event_type is None:
            dialog = TwitchEventTriggerDialog(
                self,
                raid_suppression_enabled=(
                    self.event_trigger_store.first_message_raid_suppression_enabled
                ),
                raid_suppression_minutes=(
                    self.event_trigger_store.first_message_raid_suppression_minutes
                ),
            )
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            values = dialog.values()
        else:
            values = {"event_type": event_type, "filters": {}, "enabled": True}
        if self._publish_provider_edit(routine.routine_id, "event", "add", routine.routine_id, **values):
            return
        try:
            trigger = self.event_trigger_store.add(
                routine.routine_id, **values
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Add Trigger", error)
            return
        self.select_routine(routine.routine_id)
        self._select_trigger("event", trigger.trigger_id)

    def _add_keyword_phrase_trigger(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        dialog = KeywordPhraseTriggerDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_provider_edit(routine.routine_id, "keyword", "add_keyword_phrase", routine.routine_id, **dialog.values()):
            return
        try:
            trigger = self.event_trigger_store.add_keyword_phrase(
                routine.routine_id, **dialog.values()
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Add Trigger", error)
            return
        self.select_routine(routine.routine_id)
        self._select_trigger("keyword", trigger.trigger_id)

    def _add_channel_point_redemption_trigger(
        self, event_type: str = CHANNEL_POINT_REDEMPTION_EVENT_TYPE
    ) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        dialog = ChannelPointRedemptionTriggerDialog(
            self.twitch_service, self.twitch_auth, self, event_type=event_type
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_provider_edit(routine.routine_id, "event", "add", routine.routine_id, event_type, **dialog.values()):
            return
        try:
            trigger = self.event_trigger_store.add(
                routine.routine_id, event_type, **dialog.values()
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Add Trigger", error)
            return
        self.select_routine(routine.routine_id)
        self._select_trigger("event", trigger.trigger_id)

    def _add_core_trigger(self, event_type: str | None = None) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        if event_type is None:
            dialog = CoreTriggerDialog(self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            values = dialog.values()
        else:
            values = {"event_type": event_type, "enabled": True}
        if self._publish_provider_edit(routine.routine_id, "core", "add", routine.routine_id, **values):
            return
        try:
            trigger = self.core_trigger_store.add(
                routine.routine_id, **values
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Add Trigger", error)
            return
        self.select_routine(routine.routine_id)
        self._select_trigger("core", trigger.trigger_id)

    def _add_timer_trigger(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        dialog = TimerTriggerDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_provider_edit(routine.routine_id, "core", "add_timer", routine.routine_id, **dialog.values()):
            return
        try:
            trigger = self.core_trigger_store.add_timer(
                routine.routine_id, **dialog.values()
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Add Timer", error)
            return
        self.select_routine(routine.routine_id)
        self._select_trigger("core", trigger.trigger_id)

    def _add_if_trigger(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        dialog = IfTriggerDialog(self.variable_registry, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_provider_edit(routine.routine_id, "core", "add_if", routine.routine_id, **dialog.values()):
            return
        try:
            trigger = self.core_trigger_store.add_if(
                routine.routine_id, **dialog.values()
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Add If Trigger", error)
            return
        self.select_routine(routine.routine_id)
        self._select_trigger("core", trigger.trigger_id)

    def _add_obs_trigger(self, event_type: str | None = None) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        dialog = ObsTriggerDialog(
            self,
            obs_service=self.obs_service,
            initial_event_type=event_type or "",
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        if self._publish_provider_edit(routine.routine_id, "obs", "add", routine.routine_id, **values):
            return
        try:
            trigger = self.obs_trigger_store.add(routine.routine_id, **values)
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Add Trigger", error)
            return
        self.select_routine(routine.routine_id)
        self._select_trigger("obs", trigger.trigger_id)

    def _add_music_trigger(self, event_type: str | None = None) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        if event_type is None:
            dialog = MusicTriggerDialog(self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            values = dialog.values()
        else:
            values = {"event_type": event_type, "enabled": True}
        if self._publish_provider_edit(routine.routine_id, "music", "add", routine.routine_id, **values):
            return
        try:
            trigger = self.music_trigger_store.add(routine.routine_id, **values)
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Add Trigger", error)
            return
        self.select_routine(routine.routine_id)
        self._select_trigger("music", trigger.trigger_id)

    def _selected_trigger(self) -> tuple[str, str]:
        item = self.trigger_list.currentItem()
        if item is None:
            return "", ""
        return (
            str(item.data(Qt.ItemDataRole.UserRole + 1) or ""),
            str(item.data(Qt.ItemDataRole.UserRole) or ""),
        )

    def _select_trigger(self, kind: str, trigger_id: str) -> None:
        for index in range(self.trigger_list.count()):
            item = self.trigger_list.item(index)
            if (
                item.data(Qt.ItemDataRole.UserRole + 1) == kind
                and item.data(Qt.ItemDataRole.UserRole) == trigger_id
            ):
                self.trigger_list.setCurrentItem(item)
                break

    def _trigger_selection_changed(self) -> None:
        kind, trigger_id = self._selected_trigger()
        current = self.trigger_list.currentItem()
        for index in range(self.trigger_list.count()):
            item = self.trigger_list.item(index)
            card = self.trigger_list.itemWidget(item)
            if isinstance(card, TriggerCardWidget):
                card.set_selected(item is current)
        self.edit_trigger_button.setEnabled(bool(trigger_id) and kind != "unresolved")
        self.remove_trigger_button.setEnabled(bool(trigger_id))

    def _edit_trigger_item(self, item: QListWidgetItem | None) -> None:
        if item is None:
            return
        self.trigger_list.setCurrentItem(item)
        self._edit_trigger()

    def _edit_trigger(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        kind, trigger_id = self._selected_trigger()
        if routine is None or not trigger_id or kind == "unresolved":
            return
        if kind == "event":
            trigger = self.event_trigger_store.get(trigger_id)
            if trigger is not None:
                if trigger.event_type in ADS_TRIGGER_TYPES:
                    self._edit_ads_trigger(routine.routine_id, trigger)
                elif trigger.event_type in REDEMPTION_EVENT_TYPES:
                    self._edit_channel_point_redemption_trigger(
                        routine.routine_id, trigger
                    )
                else:
                    self._edit_event_trigger(routine.routine_id, trigger)
            return
        if kind == "keyword":
            trigger = self.event_trigger_store.get(trigger_id)
            if trigger is not None:
                self._edit_keyword_phrase_trigger(routine.routine_id, trigger)
            return
        if kind == "core":
            trigger = self.core_trigger_store.get(trigger_id)
            if trigger is not None:
                if trigger.event_type == "timer":
                    self._edit_timer_trigger(routine.routine_id, trigger)
                elif trigger.event_type == "if":
                    self._edit_if_trigger(routine.routine_id, trigger)
                elif trigger.event_type == "custom_event":
                    self._edit_custom_event_trigger(trigger)
                elif trigger.event_type in SYSTEM_TRIGGER_TYPES:
                    self._edit_system_trigger(trigger.event_type, trigger)
                else:
                    self._edit_core_trigger(routine.routine_id, trigger)
            return
        if kind == "obs":
            trigger = self.obs_trigger_store.get(trigger_id)
            if trigger is not None:
                self._edit_obs_trigger(routine.routine_id, trigger)
            return
        if kind == "music":
            trigger = self.music_trigger_store.get(trigger_id)
            if trigger is not None:
                self._edit_music_trigger(routine.routine_id, trigger)
            return
        command = self.trigger_store.get(trigger_id)
        if command is None:
            return
        dialog = TwitchCommandDialog(self, command, self.trigger_store.response_for(command))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_provider_edit(routine.routine_id, "command", "update", command.trigger_id, **dialog.values()):
            return
        try:
            self.trigger_store.update(command.trigger_id, **dialog.values())
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Update Trigger", error)
            return
        self.commands_changed()
        self.select_routine(routine.routine_id)
        self._select_trigger("command", command.trigger_id)

    def _edit_event_trigger(
        self, routine_id: str, trigger: TwitchEventAutomationTrigger
    ) -> None:
        dialog = TwitchEventTriggerDialog(
            self,
            trigger,
            self.event_trigger_store.first_message_raid_suppression_enabled,
            self.event_trigger_store.first_message_raid_suppression_minutes,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_provider_edit(routine_id, "event", "update", trigger.trigger_id, **dialog.values()):
            return
        try:
            updated = self.event_trigger_store.update(
                trigger.trigger_id, **dialog.values()
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Update Trigger", error)
            return
        self.select_routine(routine_id)
        self._select_trigger("event", updated.trigger_id)

    def _edit_keyword_phrase_trigger(
        self, routine_id: str, trigger: TwitchEventAutomationTrigger
    ) -> None:
        dialog = KeywordPhraseTriggerDialog(self, trigger)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_provider_edit(routine_id, "keyword", "update_keyword_phrase", trigger.trigger_id, **dialog.values()):
            return
        try:
            updated = self.event_trigger_store.update_keyword_phrase(
                trigger.trigger_id, **dialog.values()
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Update Trigger", error)
            return
        self.select_routine(routine_id)
        self._select_trigger("keyword", updated.trigger_id)

    def _edit_channel_point_redemption_trigger(
        self, routine_id: str, trigger: TwitchEventAutomationTrigger
    ) -> None:
        dialog = ChannelPointRedemptionTriggerDialog(
            self.twitch_service, self.twitch_auth, self, trigger
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_provider_edit(routine_id, "event", "update", trigger.trigger_id, event_type=trigger.event_type, **dialog.values()):
            return
        try:
            updated = self.event_trigger_store.update(
                trigger.trigger_id, event_type=trigger.event_type, **dialog.values()
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Update Trigger", error)
            return
        self.select_routine(routine_id)
        self._select_trigger("event", updated.trigger_id)

    def _edit_ads_trigger(
        self, routine_id: str, trigger: TwitchEventAutomationTrigger
    ) -> None:
        dialog = AdsTriggerDialog(trigger, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_provider_edit(routine_id, "event", "update", trigger.trigger_id, event_type=trigger.event_type, filters={}, enabled=dialog.enabled()):
            return
        try:
            updated = self.event_trigger_store.update(
                trigger.trigger_id,
                event_type=trigger.event_type,
                filters={},
                enabled=dialog.enabled(),
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Update Trigger", error)
            return
        self.select_routine(routine_id)
        self._select_trigger("event", updated.trigger_id)

    def _edit_custom_event_trigger(self, trigger: CoreAutomationTrigger | None = None) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None or (trigger is not None and trigger.routine_id != routine.routine_id):
            return
        dialog = CustomEventTriggerDialog(self, trigger)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        action = "add" if trigger is None else "update"
        target = routine.routine_id if trigger is None else trigger.trigger_id
        if self._publish_provider_edit(routine.routine_id, "core", action, target, event_type="custom_event", **dialog.values()):
            return
        try:
            if trigger is None:
                updated = self.core_trigger_store.add(
                    routine.routine_id, "custom_event", **dialog.values()
                )
            else:
                updated = self.core_trigger_store.update(
                    trigger.trigger_id, event_type="custom_event", **dialog.values()
                )
        except (OSError, ValueError) as error:
            self._error("Could Not Save Custom Event", error)
            return
        self.select_routine(routine.routine_id)
        self._select_trigger("core", updated.trigger_id)

    def _edit_system_trigger(self, event_type: str, trigger: CoreAutomationTrigger | None = None) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None or (trigger is not None and trigger.routine_id != routine.routine_id):
            return
        dialog = SystemTriggerDialog(event_type, trigger, self)
        recording = event_type == "hotkey"
        if recording:
            self.hotkey_recording_changed.emit(True)
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            values = dialog.values()
            action = "add" if trigger is None else "update"
            target = routine.routine_id if trigger is None else trigger.trigger_id
            if self._publish_provider_edit(routine.routine_id, "core", action, target, event_type=event_type, **values):
                return
            if trigger is None:
                updated = self.core_trigger_store.add(routine.routine_id, event_type, **values)
            else:
                updated = self.core_trigger_store.update(trigger.trigger_id, event_type=event_type, **values)
        except (OSError, ValueError) as error:
            self._error("Could Not Save Trigger", error)
            return
        finally:
            if recording:
                self.hotkey_recording_changed.emit(False)
        self.select_routine(routine.routine_id)
        self._select_trigger("core", updated.trigger_id)

    def _edit_core_trigger(
        self, routine_id: str, trigger: CoreAutomationTrigger
    ) -> None:
        dialog = CoreTriggerDialog(self, trigger)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_provider_edit(routine_id, "core", "update", trigger.trigger_id, **dialog.values()):
            return
        try:
            updated = self.core_trigger_store.update(
                trigger.trigger_id, **dialog.values()
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Update Trigger", error)
            return
        self.select_routine(routine_id)
        self._select_trigger("core", updated.trigger_id)

    def _edit_timer_trigger(
        self, routine_id: str, trigger: CoreAutomationTrigger
    ) -> None:
        dialog = TimerTriggerDialog(self, trigger)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_provider_edit(routine_id, "core", "update_timer", trigger.trigger_id, **dialog.values()):
            return
        try:
            updated = self.core_trigger_store.update_timer(
                trigger.trigger_id, **dialog.values()
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Update Timer", error)
            return
        self.select_routine(routine_id)
        self._select_trigger("core", updated.trigger_id)

    def _edit_if_trigger(
        self, routine_id: str, trigger: CoreAutomationTrigger
    ) -> None:
        dialog = IfTriggerDialog(self.variable_registry, self, trigger)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_provider_edit(routine_id, "core", "update_if", trigger.trigger_id, **dialog.values()):
            return
        try:
            updated = self.core_trigger_store.update_if(
                trigger.trigger_id, **dialog.values()
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Update If Trigger", error)
            return
        self.select_routine(routine_id)
        self._select_trigger("core", updated.trigger_id)

    def _edit_obs_trigger(
        self, routine_id: str, trigger: ObsAutomationTrigger
    ) -> None:
        dialog = ObsTriggerDialog(self, trigger, self.obs_service)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_provider_edit(routine_id, "obs", "update", trigger.trigger_id, **dialog.values()):
            return
        try:
            updated = self.obs_trigger_store.update(trigger.trigger_id, **dialog.values())
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Update Trigger", error)
            return
        self.select_routine(routine_id)
        self._select_trigger("obs", updated.trigger_id)

    def _edit_music_trigger(
        self, routine_id: str, trigger: MusicAutomationTrigger
    ) -> None:
        dialog = MusicTriggerDialog(self, trigger)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self._publish_provider_edit(routine_id, "music", "update", trigger.trigger_id, **dialog.values()):
            return
        try:
            updated = self.music_trigger_store.update(trigger.trigger_id, **dialog.values())
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Update Trigger", error)
            return
        self.select_routine(routine_id)
        self._select_trigger("music", updated.trigger_id)

    def _remove_trigger(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        kind, trigger_id = self._selected_trigger()
        if routine is None or not trigger_id:
            return
        if kind == "unresolved":
            prompt = f"Remove the unresolved trigger reference {trigger_id}? The routine and its tasks will be kept."
        elif kind == "keyword":
            trigger = self.event_trigger_store.get(trigger_id)
            detail = trigger.filters.get("phrase", "") if trigger else "this match"
            prompt = f'Remove the Keyword / Phrase trigger "{detail}" but keep the routine?'
        elif kind == "event":
            trigger = self.event_trigger_store.get(trigger_id)
            detail = trigger.event_type if trigger else "this event"
            prompt = f"Remove the {detail} trigger but keep the routine?"
        elif kind == "core":
            trigger = self.core_trigger_store.get(trigger_id)
            detail = (
                CORE_TRIGGER_TYPES.get(trigger.event_type, trigger.event_type)
                if trigger
                else "Core program event"
            )
            prompt = f"Remove the {detail} trigger but keep the routine?"
        elif kind == "obs":
            trigger = self.obs_trigger_store.get(trigger_id)
            detail = OBS_TRIGGER_TYPES.get(trigger.event_type, trigger.event_type) if trigger else "OBS event"
            prompt = f"Remove the {detail} trigger but keep the routine?"
        elif kind == "music":
            trigger = self.music_trigger_store.get(trigger_id)
            detail = MUSIC_TRIGGER_TYPES.get(trigger.event_type, trigger.event_type) if trigger else "Music event"
            prompt = f"Remove the {detail} trigger but keep the routine?"
        else:
            command = self.trigger_store.get(trigger_id)
            if command is None:
                return
            prompt = f"Remove !{command.name} but keep this routine and all of its tasks?"
        if QMessageBox.question(
            self,
            "Remove Trigger",
            prompt,
        ) != QMessageBox.StandardButton.Yes:
            return
        if kind != "unresolved":
            options = {"delete_routine": False} if kind == "command" else {}
            if self._publish_provider_edit(routine.routine_id, kind, "delete", trigger_id, **options):
                return
        try:
            if kind == "unresolved":
                current = self.routine_store.get(routine.routine_id)
                if current is None or (trigger_id, "unresolved", None) not in self._routine_trigger_links(current):
                    self.select_routine(routine.routine_id)
                    return
                self.routine_store.unlink_trigger(routine.routine_id, trigger_id)
            elif kind in {"event", "keyword"}:
                self.event_trigger_store.delete(trigger_id)
            elif kind == "core":
                self.core_trigger_store.delete(trigger_id)
            elif kind == "obs":
                self.obs_trigger_store.delete(trigger_id)
            elif kind == "music":
                self.music_trigger_store.delete(trigger_id)
            else:
                self.trigger_store.delete(trigger_id, delete_routine=False)
        except (OSError, ValueError) as error:
            self._error("Could Not Remove Trigger", error)
            return
        if kind == "command":
            self.commands_changed()
        self.select_routine(routine.routine_id)

    def _selected_task(self) -> TaskDefinition | None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None or not self._selected_task_id:
            return None
        return self.routine_store.get_task(
            routine.routine_id,
            self._selected_task_id,
        )

    def _add_task(self, task_type: str = "") -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None or not task_type:
            return
        dialog = TaskEditorDialog(
            task_type,
            self,
            obs_service=self.obs_service,
            variables=self._current_variable_values(),
            routine_store=self.routine_store,
            queue_store=self.queue_store,
            counter_service=self.counter_service,
            variable_registry=self.variable_registry,
            output_definitions=self._output_definitions_before(routine),
            user_groups=self.user_groups,
            trigger_options=self.trigger_options,
            publication=self._publication,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            task = self.routine_store.add_task(routine.routine_id, **dialog.values())
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Add Task", error)
            return
        self.select_routine(routine.routine_id)
        self._select_task(task.task_id)

    def _add_configured_task(
        self,
        task_type: str,
        name: str,
        config: dict[str, object],
    ) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        try:
            task = self.routine_store.add_task(
                routine.routine_id,
                task_type=task_type,
                name=name,
                config=config,
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Add Task", error)
            return
        self.select_routine(routine.routine_id)
        self._select_task(task.task_id)

    def _show_add_branch_task_menu(
        self,
        button: QPushButton,
        parent_task_id: str,
        branch: str,
    ) -> None:
        menu = QMenu(self)
        self._add_task_submenu(
            menu,
            direct_services=True,
            add_task=lambda task_type: self._add_task_to_branch(
                parent_task_id,
                branch,
                task_type,
            ),
            add_configured_task=lambda task_type, name, config: (
                self._add_configured_task_to_branch(
                    parent_task_id,
                    branch,
                    task_type,
                    name,
                    config,
                )
            ),
        )
        menu.exec(button.mapToGlobal(button.rect().bottomLeft()))

    def _add_task_to_branch(
        self,
        parent_task_id: str,
        branch: str,
        task_type: str,
    ) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None or not task_type:
            return
        dialog = TaskEditorDialog(
            task_type,
            self,
            obs_service=self.obs_service,
            variables=self._current_variable_values(),
            routine_store=self.routine_store,
            queue_store=self.queue_store,
            counter_service=self.counter_service,
            variable_registry=self.variable_registry,
            output_definitions=self._output_definitions_before(routine),
            user_groups=self.user_groups,
            trigger_options=self.trigger_options,
            publication=self._publication,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            task = self.routine_store.add_task_to_branch(
                routine.routine_id,
                parent_task_id,
                branch,
                **dialog.values(),
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Add Task", error)
            return
        self.select_routine(routine.routine_id)
        self._select_task(task.task_id)

    def _add_configured_task_to_branch(
        self,
        parent_task_id: str,
        branch: str,
        task_type: str,
        name: str,
        config: dict[str, object],
    ) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        try:
            task = self.routine_store.add_task_to_branch(
                routine.routine_id,
                parent_task_id,
                branch,
                task_type=task_type,
                name=name,
                config=config,
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Add Task", error)
            return
        self.select_routine(routine.routine_id)
        self._select_task(task.task_id)

    def _edit_task(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        task = self._selected_task()
        if routine is None or task is None:
            return
        dialog = TaskEditorDialog(
            task.task_type,
            self,
            task,
            self.obs_service,
            self._current_variable_values(),
            self.routine_store,
            self.queue_store,
            self.counter_service,
            self.variable_registry,
            self._output_definitions_before(routine, task.task_id),
            self.user_groups,
            fixed_condition_subject=(
                primary_condition_subject(task.config)
                if task.config.get("branch_role") == "else_if"
                else ""
            ),
            trigger_options=self.trigger_options,
            publication=self._publication,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            updated = self.routine_store.update_task(
                routine.routine_id, task.task_id, **dialog.values()
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Edit Task", error)
            return
        self.select_routine(routine.routine_id)
        self._select_task(updated.task_id)

    def _edit_task_by_id(self, task_id: str) -> None:
        self._selected_task_id = task_id
        self._edit_task()

    def _toggle_if_collapsed(self, task_id: str, was_expanded: bool) -> None:
        if was_expanded:
            self._collapsed_if_task_ids.add(task_id)
        else:
            self._collapsed_if_task_ids.discard(task_id)
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is not None:
            self._refresh_tasks(routine)
            self._select_task(task_id)

    def _add_else_if(self, task_id: str) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        if routine is None:
            return
        try:
            branch = self.routine_store.add_else_if_branch(
                routine.routine_id,
                task_id,
            )
        except (OSError, ValueError) as error:
            self._error("Could Not Add Else If", error)
            return
        self.select_routine(routine.routine_id)
        self._edit_task_by_id(branch.task_id)

    def _remove_else_if(self, task_id: str) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        branch = (
            self.routine_store.get_task(routine.routine_id, task_id)
            if routine is not None
            else None
        )
        if routine is None or branch is None:
            return
        if QMessageBox.question(
            self,
            "Remove Else If Branch",
            "Remove this Else If branch and its child tasks? "
            "The following Else/Else If branches will be preserved.",
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.routine_store.delete_else_if_branch(routine.routine_id, task_id)
        except (OSError, ValueError) as error:
            self._error("Could Not Remove Else If", error)
            return
        self.select_routine(routine.routine_id)

    def _duplicate_task(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        task = self._selected_task()
        if routine is None or task is None:
            return
        try:
            copied = self.routine_store.duplicate_task(routine.routine_id, task.task_id)
        except (OSError, ValueError) as error:
            self._error("Could Not Duplicate Task", error)
            return
        self.select_routine(routine.routine_id)
        self._select_task(copied.task_id)

    def _toggle_task(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        task = self._selected_task()
        if routine is None or task is None:
            return
        try:
            self.routine_store.update_task(
                routine.routine_id, task.task_id, enabled=not task.enabled
            )
        except (OSError, ValueError) as error:
            self._error("Could Not Update Task", error)
            return
        self.select_routine(routine.routine_id)

    def _delete_task(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        task = self._selected_task()
        if routine is None or task is None:
            return
        if QMessageBox.question(
            self, "Delete Task", f'Delete "{task.name}" from this routine?'
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.routine_store.delete_task(routine.routine_id, task.task_id)
        except (OSError, ValueError) as error:
            self._error("Could Not Delete Task", error)
            return
        self.select_routine(routine.routine_id)

    def _move_task(self, offset: int) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        task = self._selected_task()
        if routine is None or task is None:
            return
        target = self._task_items_by_id.get(task.task_id)
        if target is None:
            return
        task_list, item = target
        index = task_list.row(item)
        destination_index = index + offset + (1 if offset > 0 else 0)
        try:
            self.routine_store.move_task_to_branch(
                routine.routine_id,
                task.task_id,
                str(task_list.property("parent_task_id") or ""),
                str(task_list.property("branch") or "root"),
                destination_index,
            )
        except (OSError, ValueError) as error:
            self._error("Could Not Move Task", error)
            return
        self.select_routine(routine.routine_id)
        self._select_task(task.task_id)

    def _task_moved(
        self,
        routine_id: str,
        task_id: str,
        _source_parent: str,
        _source_branch: str,
        destination_parent: str,
        destination_branch: str,
        destination_index: int,
    ) -> None:
        routine = self.routine_store.get(routine_id)
        if routine is None:
            return
        try:
            moved = self.routine_store.move_task_to_branch(
                routine.routine_id,
                task_id,
                destination_parent,
                destination_branch,
                destination_index,
            )
        except (OSError, ValueError) as error:
            self._error("Could Not Reorder Tasks", error)
            self.select_routine(routine.routine_id)
            return
        self.select_routine(routine.routine_id)
        self._select_task(moved.task_id)

    def _task_context_menu(self, position) -> None:
        self._task_context_menu_for_list(self.task_list, position)

    def _task_context_menu_for_list(
        self,
        task_list: TaskCardListWidget,
        position,
    ) -> None:
        item = task_list.itemAt(position)
        if item is not None:
            task_list.setCurrentItem(item)
            self._task_selection_changed(task_list)
        task = self._selected_task() if item is not None else None
        menu = QMenu(self)
        parent_task_id = str(task_list.property("parent_task_id") or "")
        branch = str(task_list.property("branch") or "root")
        if parent_task_id:
            self._add_task_submenu(
                menu,
                add_task=lambda task_type: self._add_task_to_branch(
                    parent_task_id,
                    branch,
                    task_type,
                ),
                add_configured_task=lambda task_type, name, config: (
                    self._add_configured_task_to_branch(
                        parent_task_id,
                        branch,
                        task_type,
                        name,
                        config,
                    )
                ),
            )
        else:
            self._add_task_submenu(menu)
        if task is not None:
            menu.addSeparator()
            menu.addAction("Edit", self._edit_task)
            menu.addAction("Test Task…", self._test_selected_task)
            menu.addAction("Duplicate", self._duplicate_task)
            menu.addAction("Copy", self._copy_task)
            if not parent_task_id:
                paste_action = menu.addAction("Paste Task", self._paste_task)
                paste_action.setEnabled(self._clipboard_task_payload() is not None)
            menu.addAction("Disable Task" if task.enabled else "Enable Task", self._toggle_task)
            menu.addSeparator()
            menu.addAction("Move Up", lambda: self._move_task(-1))
            menu.addAction("Move Down", lambda: self._move_task(1))
            menu.addSeparator()
            menu.addAction("Remove", self._delete_task)
        else:
            if not parent_task_id:
                menu.addSeparator()
                paste_action = menu.addAction("Paste Task", self._paste_task)
                paste_action.setEnabled(self._clipboard_task_payload() is not None)
        try:
            menu.exec(task_list.viewport().mapToGlobal(position))
        finally:
            menu.deleteLater()

    @staticmethod
    def _clipboard_task_payload() -> dict[str, object] | None:
        try:
            payload = json.loads(QApplication.clipboard().text())
        except (TypeError, json.JSONDecodeError):
            return None
        if (
            not isinstance(payload, dict)
            or payload.get("format") != "streamhouse.automation.task"
            or int(payload.get("version", 0)) != 2
            or not isinstance(payload.get("task"), dict)
        ):
            return None
        return payload

    def _copy_task(self) -> None:
        task = self._selected_task()
        if task is None:
            return
        QApplication.clipboard().setText(
            json.dumps(
                {
                    "format": "streamhouse.automation.task",
                    "version": 2,
                    "task": self._clipboard_task_values(task),
                },
                indent=2,
            )
        )

    def _paste_task(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        payload = self._clipboard_task_payload()
        if routine is None or payload is None:
            return
        values = payload["task"]
        task_type = str(values.get("task_type", ""))
        if task_type not in self.task_registry.registered_types():
            self._error(
                "Could Not Paste Task",
                ValueError(f"Task provider is unavailable: {task_type}"),
            )
            return
        definition = TaskDefinition.from_dict(values)
        if not isinstance(values.get("config", {}), dict):
            self._error("Could Not Paste Task", ValueError("Task configuration is invalid."))
            return
        try:
            copied = self.routine_store.add_task(
                routine.routine_id,
                task_type=definition.task_type,
                name=definition.name or "Copied task",
                config=definition.config,
                enabled=definition.enabled,
                then_tasks=definition.then_tasks,
                else_tasks=definition.else_tasks,
            )
        except (OSError, TypeError, ValueError) as error:
            self._error("Could Not Paste Task", error)
            return
        self.select_routine(routine.routine_id)
        self._select_task(copied.task_id)

    @classmethod
    def _clipboard_task_values(cls, task: TaskDefinition) -> dict[str, object]:
        return {
            "task_type": task.task_type,
            "name": task.name,
            "config": task.config,
            "enabled": task.enabled,
            "then_tasks": [cls._clipboard_task_values(child) for child in task.then_tasks],
            "else_tasks": [cls._clipboard_task_values(child) for child in task.else_tasks],
        }

    def _show_add_task_button_menu(self) -> None:
        menu = QMenu(self)
        self._add_task_submenu(menu, direct_services=True)
        menu.exec(
            self.add_task_button.mapToGlobal(
                self.add_task_button.rect().bottomLeft()
            )
        )

    def _add_task_submenu(
        self,
        menu: QMenu,
        *,
        direct_services: bool = False,
        add_task: Callable[[str], None] | None = None,
        add_configured_task: Callable[[str, str, dict[str, object]], None]
        | None = None,
    ) -> QMenu:
        add_task = add_task or self._add_task
        add_configured_task = add_configured_task or self._add_configured_task
        add_menu = menu if direct_services else self._context_add_menu(menu)
        available = set(self.task_registry.registered_types())
        services = (
            ("Core", CORE_TASK_LABELS),
            ("Counters", COUNTER_TASK_LABELS),
            ("Music", MUSIC_TASK_LABELS),
            ("OBS", OBS_TASK_LABELS),
            (
                "Twitch",
                TWITCH_TASK_LABELS,
            ),
        )
        # Keep Python wrappers alive for the lifetime of the cascading menu.
        # PySide may otherwise collect a submenu before QMenu.exec() opens it.
        add_menu._streamhouse_task_submenus = []
        for service_name, task_labels in services:
            service_menu = QMenu(service_name, add_menu)
            add_menu.addMenu(service_menu)
            add_menu._streamhouse_task_submenus.append(service_menu)
            service_menu._streamhouse_task_submenus = []
            scripts_menu = None
            variables_menu = None
            logic_menu = None
            files_menu = None
            twitch_menus = {}
            if service_name == "Twitch":
                for title in TWITCH_MENU_GROUPS:
                    submenu = QMenu(title, service_menu)
                    service_menu.addMenu(submenu)
                    service_menu._streamhouse_task_submenus.append(submenu)
                    twitch_menus[title] = submenu
            if service_name == "Core":
                scripts_menu = QMenu("Scripts", service_menu)
                service_menu.addMenu(scripts_menu)
                service_menu._streamhouse_task_submenus.append(scripts_menu)
                variables_menu = QMenu("Variables", service_menu)
                service_menu.addMenu(variables_menu)
                service_menu._streamhouse_task_submenus.append(variables_menu)
                logic_menu = QMenu("Logic", service_menu)
                service_menu.addMenu(logic_menu)
                service_menu._streamhouse_task_submenus.append(logic_menu)
                files_menu = QMenu("Files", service_menu)
                service_menu.addMenu(files_menu)
                service_menu._streamhouse_task_submenus.append(files_menu)
            for task_type, full_label in task_labels.items():
                label = full_label.partition("—")[2].strip() or full_label
                target_menu = (
                    scripts_menu
                    if task_type == "core.run_python_script"
                    and scripts_menu is not None
                    else (
                        variables_menu
                        if task_type in VARIABLE_MANAGEMENT_TASK_TYPES
                        and variables_menu is not None
                        else (
                            logic_menu
                            if task_type in LOGIC_TASK_LABELS
                            and logic_menu is not None
                            else (
                                files_menu
                                if task_type in FILE_TASK_TYPES
                                and files_menu is not None
                                else service_menu
                            )
                        )
                    )
                )
                if task_type in ENGAGEMENT_TASKS:
                    target_menu = twitch_menus[{"poll": "Polls", "prediction": "Predictions"}[ENGAGEMENT_TASKS[task_type][1]]]
                elif service_name == "Twitch":
                    target_menu = twitch_menus[GENERAL_MENU.get(task_type, "Utilities")]
                if task_type == "twitch.run_commercial":
                    duration_menu = QMenu(label, target_menu)
                    for seconds in (30, 60, 90, 180):
                        action = duration_menu.addAction(
                            f"{seconds} seconds",
                            lambda _checked=False, value=seconds: add_configured_task(
                                "twitch.run_commercial",
                                f"Run {value} second commercial",
                                {"length": value},
                            ),
                        )
                        action.setEnabled(task_type in available)
                    duration_menu.addSeparator()
                    customize_action = duration_menu.addAction(
                        "Customize…",
                        lambda _checked=False: add_task(
                            "twitch.run_commercial"
                        ),
                    )
                    customize_action.setEnabled(task_type in available)
                    target_menu.addMenu(duration_menu)
                    service_menu._streamhouse_task_submenus.append(duration_menu)
                    continue
                action = target_menu.addAction(
                    label,
                    lambda _checked=False, selected=task_type: add_task(selected),
                )
                action.setEnabled(task_type in available)
        return add_menu

    def _select_task(self, task_id: str) -> None:
        target = self._task_items_by_id.get(task_id)
        if target is None:
            return
        self._selected_task_id = task_id
        for task_list, item in self._task_items_by_id.values():
            task_list.blockSignals(True)
            item.setSelected(False)
            task_list.blockSignals(False)
        task_list, item = target
        task_list.setCurrentItem(item)
        item.setSelected(True)
        self._task_selection_changed(task_list)

    def _output_definitions_before(
        self,
        routine,
        task_id: str = "",
    ) -> tuple[VariableDefinition, ...]:
        definitions: dict[str, VariableDefinition] = {}
        for task in routine.tasks:
            if task_id and task.task_id == task_id:
                break
            source = TaskEditorDialog.LABELS.get(task.task_type, task.name)
            for definition in task_output_definitions(task, source=source):
                definitions[definition.name] = definition
        return tuple(definitions.values())

    def _current_variable_values(self) -> dict[str, str]:
        """Return only values that providers can resolve from current Hub state."""
        return self.variable_registry.context_values({})

    def _test_selected_task(self) -> None:
        routine = self.routine_store.get(self._selected_routine_id)
        task = self._selected_task()
        if routine is None or task is None:
            return
        dialog = TaskTestDialog(
            task,
            self._current_variable_values(),
            self._task_external_effect(task),
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            execution = self.automation_service.run_task(
                routine.routine_id,
                task.task_id,
                dialog.values(),
            )
        except (OSError, ValueError) as error:
            self._error("Task Test Failed", error)
            return
        self.record_execution(execution, f"Task test: {task.name}")
        result = execution.routine_results[0].task_results[0]
        QMessageBox.information(
            self,
            "Task Test",
            f"{task.name} completed successfully.\n\n{result.detail}"
            if result.succeeded
            else f"{task.name} failed.\n\n{result.detail}",
        )

    def _test_selected_routine(self) -> None:
        self._test_routine(self._selected_routine_id)

    def _test_routine(self, routine_id: str) -> None:
        routine = self.routine_store.get(routine_id)
        if routine is None or not routine.tasks:
            return
        enabled_tasks = [task for task in routine.tasks if task.enabled]
        risks = [
            self._task_external_effect(task)
            for task in enabled_tasks
            if self._task_external_effect(task)
        ]
        preview = "\n".join(
            f"{index}. {task.name}"
            for index, task in enumerate(enabled_tasks, start=1)
        ) or "No enabled tasks"
        warning = (
            "\n\nExternal actions:\n- " + "\n- ".join(dict.fromkeys(risks))
            if risks
            else "\n\nNo external side effects were detected."
        )
        if QMessageBox.question(
            self,
            "Test Routine",
            f'Run "{routine.name}" now?\n\nTasks:\n{preview}{warning}\n\n'
            "This is a live test; enabled tasks perform their real actions.",
        ) != QMessageBox.StandardButton.Yes:
            return
        context = {
            "user": "TestViewer",
            "channel": "test-channel",
            "uptime": "00:00:00",
            "followers": "--",
            "game": "--",
            "title": "Automation test",
            "command": "manual",
            "command_data": "",
            "target": "--",
            "uses": "1",
        }
        try:
            execution = self.automation_service.run_routine(
                routine.routine_id, context
            )
        except (OSError, ValueError) as error:
            self._error("Routine Test Failed", error)
            return
        self.record_execution(execution, "Manual test")
        result = execution.routine_results[0]
        QMessageBox.information(
            self,
            "Routine Test",
            "Routine completed successfully."
            if result.succeeded
            else f"Routine failed: {result.detail}",
        )

    @staticmethod
    def _task_external_effect(task: TaskDefinition) -> str:
        effects = {
            "twitch.send_chat_message": "Sends a Twitch chat message",
            "twitch.send_pinned_message": "Sends and pins a Twitch chat message",
            "twitch.shoutout_user": "Sends a Twitch shoutout to the selected user",
            "twitch.run_commercial": "Starts a Twitch commercial",
            "twitch.snooze_ad": "Changes the Twitch ad schedule",
            "twitch.update_stream_title": "Changes the Twitch stream title",
            "twitch.update_stream_category": "Changes the Twitch stream category",
            "twitch.moderate_user": "Performs a Twitch moderation action",
            "twitch.update_redemption": "Fulfills or refunds a redemption",
            "twitch.create_poll": "Creates a Twitch poll",
            "twitch.end_poll": "Ends or archives a Twitch poll",
            "twitch.create_prediction": "Creates a Twitch prediction",
            "twitch.lock_prediction": "Closes entries for a Twitch prediction",
            "twitch.resolve_prediction": "Settles a Twitch prediction and distributes Channel Points",
            "twitch.cancel_prediction": "Cancels a Twitch prediction and returns Channel Points",
            "twitch.send_announcement": "Sends a Twitch chat announcement; it may appear in Shared Chat",
            "twitch.update_chat_settings": "Changes selected settings in the Twitch chat room",
            "twitch.clear_chat": "Clears messages from the connected Twitch channel's chat",
            "twitch.update_stream_tags": "Replaces all custom tags on the Twitch channel",
            "twitch.update_stream_language": "Changes the Twitch stream language",
            "twitch.update_content_classification": "Changes a Twitch content classification label",
            "twitch.manage_moderator": "Adds or removes a Twitch moderator",
            "twitch.manage_vip": "Adds or removes a Twitch VIP",
            "twitch.set_shield_mode": "Enables or disables Twitch Shield Mode",
            "twitch.set_reward_enabled": "Enables or disables a Twitch Channel Point reward",
            "twitch.set_reward_paused": "Pauses or resumes a Twitch Channel Point reward",
            "twitch.start_raid": "Starts a Twitch raid countdown that can send viewers to another channel",
            "twitch.cancel_raid": "Cancels a pending Twitch raid",
            "twitch.create_clip": "Requests a Twitch clip that Twitch may publish",
            "twitch.resolve_user": "Retrieves a Twitch user's public account information",
            "twitch.get_stream_information": "Reads the broadcaster's current live-stream information",
            "twitch.get_follow_relationship": "Checks whether a user follows the broadcaster",
            "twitch.build_command_list": "Builds a concise list of enabled commands",
            "twitch.build_social_links_message": "Builds a concise message from checked, valid social links",
            "core.format_duration": "Formats dates or seconds as a readable duration",
            "core.select_text": "Selects response text from a value-to-text map",
            "core.launch_application": "Launches an application",
            "core.close_application": "Closes an application",
            "core.open_target": "Opens a file, folder, or URL",
            "core.show_notification": "Shows a desktop notification",
            "core.run_python_script": "Runs trusted Python code on this computer",
            "core.play_audio": "Plays an audio file",
            "core.http_request": "Sends an HTTP request to the configured destination",
            "core.keyboard_press": "Sends a shortcut to the foreground application",
            "core.stop_audio": "Stops all Hub routine audio",
            "core.run_routine": "Runs another routine and all its enabled tasks",
            "core.create_global_variable": "Changes saved automation data",
            "core.file_write": "Writes data to a local text file",
            "core.logic_get_input": "Opens an interactive input window",
            "core.logic_random_choice": "Runs one randomly selected routine",
            "core.if": "Runs nested Then or Else tasks",
            "core.logic_switch": "May run another routine",
            "core.logic_while": "May run another routine repeatedly",
        }
        if task.task_type.startswith("obs."):
            return "Controls OBS Studio"
        return effects.get(task.task_type, "")

    def record_execution(
        self, execution: AutomationExecutionResult, trigger_label: str = "", *,
        defer_render: bool = False,
    ) -> None:
        added = []
        for result in execution.routine_results:
            # Queue acceptance is not a completed run. The claimed queue item
            # is recorded later with its actual execution result.
            if result.succeeded and not result.task_results and not result.started_at:
                continue
            routine = self.routine_store.get(result.routine_id)
            details = self._format_execution_details(routine, result)
            queue_id = result.queue_id or (routine.queue_id if routine else "")
            queue = self.queue_store.resolve(queue_id)
            task_entries = self._history_task_entries(result)
            self._history_sequence += 1
            status = (
                result.queue_outcome
                or ("Cancelled"
                if result.cancelled
                else "Completed Early"
                if result.succeeded and result.flow_action == END_ROUTINE_ACTION
                else "Completed"
                if result.succeeded
                else "Failed")
            )
            added.append(
                {
                    "history_sequence": self._history_sequence,
                    "when": self._history_time(result.started_at),
                    "routine_id": result.routine_id,
                    "routine": routine.name if routine else result.routine_id,
                    "trigger": trigger_label or execution.trigger_id,
                    "trigger_id": execution.trigger_id,
                    "event_id": execution.event_id,
                    "execution_id": result.execution_id,
                    "trigger_service": result.trigger_service,
                    "trigger_type": result.trigger_type,
                    "trigger_source": " / ".join(
                        value
                        for value in (result.trigger_service, result.trigger_type)
                        if value
                    ),
                    "queue": queue.name,
                    "queue_id": queue_id or queue.queue_id,
                    "started": self._history_timestamp(result.started_at),
                    "finished": self._history_timestamp(result.finished_at),
                    "duration": self._history_duration(result.duration_ms),
                    "result": status,
                    "failure_reason": (
                        redact_sensitive_text(result.detail)
                        if not result.succeeded
                        else ""
                    ),
                    "tasks": str(len(result.task_results)),
                    "details": details,
                    "task_entries": task_entries,
                    "context_values": self.automation_service.safe_execution_context(
                        dict(result.context_values)
                    ) if result.final_variables is None and result.context_values else (),
                    "initial_variables": result.initial_variables,
                    "final_variables": result.final_variables,
                },
            )
        if not added:
            return
        self.history[0:0] = reversed(added)
        del self.history[200:]
        self._pending_history_rows.extend(added)
        del self._pending_history_rows[:-200]
        if defer_render or any(result.queue_outcome for result in execution.routine_results):
            if not self._history_render_scheduled:
                self._history_render_scheduled = True
                QTimer.singleShot(0, self, self._flush_history_rows)
            return
        self._flush_history_rows()

    def _flush_history_rows(self) -> None:
        self._history_render_scheduled = False
        entries, self._pending_history_rows = self._pending_history_rows[-200:], []
        if not entries:
            return
        self._prepend_history_rows(
            self.history_table, entries, ("when", "routine", "trigger", "result", "tasks"), len(self.history)
        )
        # A selection refresh may already have rendered some or all of the batch.
        selected = self._selected_routine_id
        matching_rows = [
            entry for entry in entries
            if entry["routine_id"] == selected and entry["history_sequence"] > self._routine_history_sequence
        ]
        self._prepend_history_rows(
            self.routine_history_table, matching_rows, ("when", "trigger", "result", "tasks"),
            sum(entry["routine_id"] == selected for entry in self.history),
        )
        self._routine_history_sequence = self._history_sequence
        if matching_rows:
            self.routine_history_table.selectRow(0)
        if self.history_table.rowCount():
            self.history_table.selectRow(0)

    @staticmethod
    def _prepend_history_rows(table, entries, keys, count: int) -> None:
        table.setUpdatesEnabled(False)
        table.blockSignals(True)
        try:
            for entry in entries:
                table.insertRow(0)
                for column, key in enumerate(keys):
                    item = QTableWidgetItem(str(entry[key]))
                    if column == 0:
                        item.setData(Qt.ItemDataRole.UserRole, entry)
                    table.setItem(0, column, item)
            table.setRowCount(count)
        finally:
            table.blockSignals(False)
            table.setUpdatesEnabled(True)

    @staticmethod
    def _history_time(value: str) -> str:
        if not value:
            return datetime.now().astimezone().strftime("%H:%M:%S")
        try:
            return datetime.fromisoformat(value).astimezone().strftime("%H:%M:%S")
        except ValueError:
            return value

    @staticmethod
    def _history_timestamp(value: str) -> str:
        if not value:
            return "Not recorded"
        try:
            return datetime.fromisoformat(value).astimezone().strftime(
                "%Y-%m-%d %H:%M:%S %Z"
            )
        except ValueError:
            return value

    @staticmethod
    def _history_duration(duration_ms: int) -> str:
        if duration_ms < 1000:
            return f"{duration_ms} ms"
        return f"{duration_ms / 1000:g} sec"

    def _history_task_entries(self, result) -> tuple[dict[str, object], ...]:
        routine = self.routine_store.get(result.routine_id)
        tasks_by_id = {
            task.task_id: task
            for task in (routine.tasks if routine is not None else ())
        }
        return tuple(
            self._history_task_entry(task_result, tasks_by_id.get(task_result.task_id))
            for task_result in result.task_results
        )

    def _history_task_entry(
        self,
        task_result: TaskExecutionResult,
        task: TaskDefinition | None,
    ) -> dict[str, object]:
        child_definitions = {
            child.task_id: child
            for child in (task.child_tasks if task is not None else ())
        }
        return {
            "name": task.name if task is not None else task_result.task_type,
            "task_type": task_result.task_type,
            "status": (
                "Cancelled"
                if task_result.cancelled
                else "Skipped"
                if task_result.skipped
                else "Completed"
                if task_result.succeeded
                else "Failed"
            ),
            "duration": self._history_duration(task_result.duration_ms),
            "detail": redact_sensitive_text(task_result.detail),
            "branch": task_result.selected_branch,
            "children": tuple(
                self._history_task_entry(
                    child_result,
                    child_definitions.get(child_result.task_id),
                )
                for child_result in task_result.child_results
            ),
            "nested": tuple(
                self._nested_history_entry(nested)
                for nested in task_result.nested_results
            ),
        }

    def _nested_history_entry(self, result) -> dict[str, object]:
        routine = self.routine_store.get(result.routine_id)
        return {
            "routine": routine.name if routine is not None else result.routine_id,
            "routine_id": result.routine_id,
            "status": (
                "Cancelled"
                if result.cancelled
                else "Completed Early"
                if result.succeeded and result.flow_action == END_ROUTINE_ACTION
                else "Completed"
                if result.succeeded
                else "Failed"
            ),
            "duration": self._history_duration(result.duration_ms),
            "detail": redact_sensitive_text(result.detail),
            "tasks": self._history_task_entries(result),
        }

    @staticmethod
    def _format_execution_details(routine, result) -> str:
        tasks_by_id = {
            task.task_id: task
            for task in (routine.tasks if routine is not None else [])
        }
        lines = [result.detail] if result.detail else []
        for index, task_result in enumerate(result.task_results, start=1):
            task = tasks_by_id.get(task_result.task_id)
            name = task.name if task is not None else task_result.task_type
            state = (
                "Cancelled"
                if task_result.cancelled
                else "Skipped"
                if task_result.skipped
                else "Completed"
                if task_result.succeeded
                else "Failed"
            )
            lines.append(
                f"{index}. {name} — {state} ({task_result.duration_ms} ms)"
            )
            if task_result.detail:
                lines.append(f"   {task_result.detail}")
        return "\n".join(lines) or "No task results were recorded."

    def _refresh_routine_history(self) -> None:
        self._routine_history_sequence = self._history_sequence
        entries = [
            entry
            for entry in self.history
            if entry["routine_id"] == self._selected_routine_id
        ]
        self.routine_history_table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            for column, key in enumerate(("when", "trigger", "result", "tasks")):
                item = QTableWidgetItem(str(entry[key]))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, entry)
                self.routine_history_table.setItem(row, column, item)
        if entries:
            self.routine_history_table.selectRow(0)
        else:
            self.routine_history_details.clear()

    @staticmethod
    def _show_history_details(table: QTableWidget, output: QTextEdit) -> None:
        row = table.currentRow()
        item = table.item(row, 0) if row >= 0 else None
        entry = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        output.setPlainText(
            str(entry.get("details", "")) if isinstance(entry, dict) else ""
        )

    def _history_selection_changed(self) -> None:
        self._show_history_details(self.history_table, self.history_details)
        self.open_history_details_button.setEnabled(
            self._selected_history_entry(self.history_table) is not None
        )

    @staticmethod
    def _selected_history_entry(
        table: QTableWidget,
    ) -> dict[str, object] | None:
        row = table.currentRow()
        item = table.item(row, 0) if row >= 0 else None
        entry = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return entry if isinstance(entry, dict) else None

    def _open_history_details(self, table: QTableWidget) -> None:
        entry = self._selected_history_entry(table)
        if entry is None:
            return
        RunHistoryDetailsDialog(entry, self).exec()

    @staticmethod
    def _error_title(error: Exception) -> str:
        return str(error) or error.__class__.__name__

    def _error(self, title: str, error: Exception) -> None:
        QMessageBox.warning(self, title, self._error_title(error))
