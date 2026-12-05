from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QFontMetrics, QResizeEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)


TASK_CATEGORY_ACCENTS = {
    "Core": "#bf94ff",
    "Core / Control": "#e39a4b",
    "Core / Files": "#55c7a5",
    "Core / Logic": "#e66a8d",
    "Core / Scripts": "#65a8e8",
    "Core / Variables": "#d9b957",
    "Twitch": "#a970ff",
    "OBS": "#4aa8ff",
    "Counters": "#f0a34a",
    "Audio": "#e879b2",
    "Soundboard": "#e879b2",
}
DEFAULT_TASK_ACCENT = "#8f8f9d"

ROUTINE_TRIGGER_ACCENTS = {
    "Twitch": TASK_CATEGORY_ACCENTS["Twitch"],
    "OBS": TASK_CATEGORY_ACCENTS["OBS"],
    "Core": TASK_CATEGORY_ACCENTS["Core"],
    "Timer": "#d9b957",
    "Soundboard": TASK_CATEGORY_ACCENTS["Soundboard"],
    "Manual": DEFAULT_TASK_ACCENT,
    "Other": DEFAULT_TASK_ACCENT,
}


def task_category_accent(category: str) -> str:
    """Return the one authoritative accent color for a task category."""

    return TASK_CATEGORY_ACCENTS.get(category, DEFAULT_TASK_ACCENT)


def task_category_display(category: str) -> str:
    root = category.partition(" / ")[0]
    return "Counter" if root == "Counters" else root


class ElidingLabel(QLabel):
    """One-line label that keeps its full text available to assistive UI."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = ""
        self.setText(text)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)

    @property
    def full_text(self) -> str:
        return self._full_text

    def setText(self, text: str) -> None:  # noqa: N802 - Qt API name
        self._full_text = str(text)
        self.setToolTip(self._full_text)
        QLabel.setText(self, self._full_text)
        self.updateGeometry()
        if self.isVisible():
            self._apply_elision()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API name
        hint = super().sizeHint()
        margins = self.contentsMargins()
        hint.setWidth(
            QFontMetrics(self.font()).horizontalAdvance(self._full_text)
            + margins.left()
            + margins.right()
            + (self.margin() * 2)
        )
        return hint

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt API name
        hint = super().minimumSizeHint()
        hint.setWidth(0)
        return hint

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 - Qt API name
        super().resizeEvent(event)
        self._apply_elision()

    def _apply_elision(self) -> None:
        width = max(self.contentsRect().width(), 0)
        elided = QFontMetrics(self.font()).elidedText(
            self._full_text,
            Qt.TextElideMode.ElideRight,
            width,
        )
        QLabel.setText(self, elided)


@dataclass(frozen=True, slots=True)
class TaskCardContent:
    category: str
    task_name: str
    summary: str
    instance_name: str = ""
    status: str = ""
    issues: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RoutineCardContent:
    routine_name: str
    trigger_family: str
    queue_name: str
    enabled: bool = True
    issues: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TriggerCardContent:
    title: str
    summary: str
    family: str
    enabled: bool = True
    issues: tuple[str, ...] = ()
    status: str = ""


@dataclass(frozen=True, slots=True)
class QueueCardContent:
    name: str
    is_default: bool = False
    paused: bool = False
    active: bool = False
    pending: int = 0


def _card_style(object_name: str, *, supports_disabled: bool = False) -> str:
    disabled = (
        f'QFrame#{object_name}[enabledState="false"] {{'
        "background-color:#202023; border-color:#34343a;"
        "}"
        f'QFrame#{object_name}[selected="true"][enabledState="false"] {{'
        "background-color:#29272d; border-color:#9f7dce;"
        "}"
        if supports_disabled
        else ""
    )
    return (
        f"QFrame#{object_name} {{"
        "background-color:#242427; border:1px solid #3c3c42; border-radius:6px;"
        "}"
        f'QFrame#{object_name}[selected="true"] {{'
        "background-color:#2b2930; border-color:#bf94ff;"
        "}"
        f"{disabled}"
        "QLabel { border:none; background:transparent; }"
    )


def _set_selected(card: QFrame, selected: bool) -> None:
    card.setProperty("selected", selected)
    card.style().unpolish(card)
    card.style().polish(card)


class TriggerCardWidget(QFrame):
    """Compact human-readable presentation for an attached routine trigger."""

    def __init__(
        self,
        content: TriggerCardContent,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.content = content
        self.setObjectName("automationTriggerCard")
        self.setProperty("selected", False)
        self.setProperty("enabledState", content.enabled)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setStyleSheet(_card_style(self.objectName(), supports_disabled=True))

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        accent = ROUTINE_TRIGGER_ACCENTS.get(
            content.family,
            ROUTINE_TRIGGER_ACCENTS["Other"],
        )
        self.accent_bar = QFrame(self)
        self.accent_bar.setObjectName("automationTriggerAccent")
        self.accent_bar.setFixedWidth(4)
        self.accent_bar.setStyleSheet(
            f"background-color:{accent}; border:none;"
            "border-top-left-radius:5px; border-bottom-left-radius:5px;"
        )
        outer.addWidget(self.accent_bar)

        row = QHBoxLayout()
        row.setContentsMargins(9, 5, 9, 5)
        row.setSpacing(8)
        self.title_label = ElidingLabel(content.title, self)
        self.title_label.setObjectName("automationTriggerTitle")
        self.title_label.setStyleSheet(
            "font-weight:650; color:#efeff1;"
            if content.enabled
            else "font-weight:650; color:#9999a3;"
        )
        self.title_label.setMinimumWidth(120)
        self.title_label.setMaximumWidth(245)
        row.addWidget(self.title_label)
        self.summary_label = ElidingLabel(content.summary, self)
        self.summary_label.setObjectName("automationTriggerSummary")
        self.summary_label.setStyleSheet(
            "color:#adadb8;" if content.enabled else "color:#777780;"
        )
        self.summary_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.summary_label.setMinimumWidth(20)
        row.addWidget(self.summary_label, 1)
        self.warning_label = QLabel("!", self)
        self.warning_label.setObjectName("automationTriggerWarning")
        self.warning_label.setStyleSheet(
            "color:#d9b957; font-size:10px; font-weight:700;"
        )
        self.warning_label.setToolTip("\n".join(content.issues))
        self.warning_label.setVisible(bool(content.issues))
        row.addWidget(self.warning_label)
        status = content.status or ("" if content.enabled else "Disabled")
        self.state_label = QLabel(status, self)
        self.state_label.setObjectName("automationTriggerState")
        self.state_label.setStyleSheet("color:#85858f; font-size:10px;")
        self.state_label.setVisible(bool(status))
        row.addWidget(self.state_label)
        outer.addLayout(row, 1)

        details = [content.summary, *content.issues]
        if not content.enabled:
            details.append("Disabled")
        self.setToolTip("\n".join(value for value in details if value) or "Ready")
        state = status.lower() or "enabled"
        attention = ", needs attention" if content.issues else ""
        self.setAccessibleName(
            f"{content.title}, {content.summary}, {state}{attention}"
        )
        self.setMinimumHeight(38)

    def set_selected(self, selected: bool) -> None:
        _set_selected(self, selected)


class QueueCardWidget(QFrame):
    """Dense queue identity row with only meaningful runtime state."""

    def __init__(
        self,
        content: QueueCardContent,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.content = content
        self.setObjectName("automationQueueCard")
        self.setProperty("selected", False)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setStyleSheet(_card_style(self.objectName()))

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        accent = (
            ROUTINE_TRIGGER_ACCENTS["Core"]
            if content.is_default
            else TASK_CATEGORY_ACCENTS["Core / Scripts"]
        )
        self.accent_bar = QFrame(self)
        self.accent_bar.setObjectName("automationQueueAccent")
        self.accent_bar.setFixedWidth(4)
        self.accent_bar.setStyleSheet(
            f"background-color:{accent}; border:none;"
            "border-top-left-radius:5px; border-bottom-left-radius:5px;"
        )
        outer.addWidget(self.accent_bar)

        row = QHBoxLayout()
        row.setContentsMargins(9, 3, 9, 3)
        row.setSpacing(8)
        self.name_label = ElidingLabel(content.name, self)
        self.name_label.setObjectName("automationQueueName")
        self.name_label.setStyleSheet("font-weight:650; color:#efeff1;")
        self.name_label.setMinimumWidth(0)
        row.addWidget(self.name_label, 1)
        states = []
        if content.is_default:
            states.append("Default")
        if content.paused:
            states.append("Paused")
        elif content.active:
            states.append("Active")
        if content.pending:
            states.append(f"{content.pending} pending")
        self.state_label = ElidingLabel(" · ".join(states), self)
        self.state_label.setObjectName("automationQueueState")
        self.state_label.setStyleSheet(
            "color:#d9b957; font-size:10px;"
            if content.paused
            else "color:#85858f; font-size:10px;"
        )
        self.state_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.state_label.setMaximumWidth(145)
        self.state_label.setVisible(bool(states))
        row.addWidget(self.state_label)
        outer.addLayout(row, 1)

        self.setToolTip(" · ".join(states) or "Ready")
        accessible_state = ", ".join(states) if states else "ready"
        self.setAccessibleName(f"{content.name}, {accessible_state}")
        self.setMinimumHeight(32)

    def set_selected(self, selected: bool) -> None:
        _set_selected(self, selected)


class RoutineCardWidget(QFrame):
    """Compact card presentation for one routine in the grouped tree."""

    def __init__(
        self,
        content: RoutineCardContent,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.content = content
        self.setObjectName("automationRoutineCard")
        self.setProperty("selected", False)
        self.setProperty("enabledState", content.enabled)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        accent = ROUTINE_TRIGGER_ACCENTS.get(
            content.trigger_family,
            ROUTINE_TRIGGER_ACCENTS["Other"],
        )
        self.setStyleSheet(_card_style(self.objectName(), supports_disabled=True))

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.accent_bar = QFrame(self)
        self.accent_bar.setObjectName("automationRoutineAccent")
        self.accent_bar.setFixedWidth(4)
        self.accent_bar.setStyleSheet(
            f"background-color:{accent}; border:none;"
            "border-top-left-radius:5px; border-bottom-left-radius:5px;"
        )
        outer.addWidget(self.accent_bar)

        body = QHBoxLayout()
        body.setContentsMargins(9, 3, 9, 3)
        body.setSpacing(8)
        self.name_label = ElidingLabel(content.routine_name, self)
        self.name_label.setObjectName("automationRoutineName")
        self.name_label.setStyleSheet(
            "font-weight:650; color:#efeff1;"
            if content.enabled
            else "font-weight:650; color:#9999a3;"
        )
        self.name_label.setMinimumWidth(0)
        self.name_label.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Preferred,
        )
        body.addWidget(self.name_label, 1)
        self.warning_label = QLabel("!", self)
        self.warning_label.setObjectName("automationRoutineWarning")
        self.warning_label.setStyleSheet(
            "color:#d9b957; font-size:10px; font-weight:700;"
        )
        self.warning_label.setToolTip("\n".join(content.issues))
        self.warning_label.setVisible(bool(content.issues))
        body.addWidget(self.warning_label)
        self.queue_label = ElidingLabel(content.queue_name, self)
        self.queue_label.setObjectName("automationRoutineQueue")
        self.queue_label.setStyleSheet("color:#85858f; font-size:10px;")
        self.queue_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.queue_label.setMinimumWidth(0)
        self.queue_label.setMaximumWidth(130)
        self.queue_label.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Preferred,
        )
        body.addWidget(self.queue_label)
        outer.addLayout(body, 1)

        state_details = [] if content.enabled else ["Disabled"]
        state_details.extend(content.issues)
        self.setToolTip(
            "\n".join(state_details) or "Ready. Drag to reorder or regroup."
        )
        state = "disabled" if not content.enabled else "enabled"
        attention = ", needs attention" if content.issues else ""
        self.setAccessibleName(
            f"{content.routine_name}, {content.queue_name}, {state}{attention}"
        )
        self.setMinimumHeight(32)

    def set_selected(self, selected: bool) -> None:
        _set_selected(self, selected)


class TaskCardWidget(QFrame):
    """Dense Activity Feed-inspired presentation for one action task."""

    def __init__(
        self,
        content: TaskCardContent,
        *,
        nested: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.content = content
        self.setObjectName("automationTaskCard")
        self.setProperty("selected", False)
        self.setProperty("nested", nested)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        accent = task_category_accent(content.category)
        self.setStyleSheet(_card_style(self.objectName()))

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.accent_bar = QFrame(self)
        self.accent_bar.setObjectName("automationTaskAccent")
        self.accent_bar.setFixedWidth(4)
        self.accent_bar.setStyleSheet(
            f"background-color:{accent}; border:none;"
            "border-top-left-radius:5px; border-bottom-left-radius:5px;"
        )
        outer.addWidget(self.accent_bar)

        row = QHBoxLayout()
        row.setContentsMargins(9 if not nested else 7, 5, 9, 5)
        row.setSpacing(8)
        category = task_category_display(content.category)
        title = f"{category} — {content.task_name}"
        self.name_label = ElidingLabel(parent=self)
        self.name_label.setObjectName("automationTaskName")
        self.name_label.setStyleSheet("font-weight:650; color:#efeff1;")
        self.name_label.setMinimumWidth(120)
        self.name_label.setText(title)
        row.addWidget(self.name_label)

        self.summary_label = ElidingLabel(content.summary, self)
        self.summary_label.setObjectName("automationTaskSummary")
        self.summary_label.setStyleSheet("color:#adadb8;")
        self.summary_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.summary_label.setMinimumWidth(20)
        row.addWidget(self.summary_label, 1)

        self.status_label = QLabel(content.status, self)
        self.status_label.setObjectName("automationTaskStatus")
        self.status_label.setStyleSheet(
            "color:#d9b957; font-size:10px; font-weight:600;"
        )
        self.status_label.setVisible(bool(content.status))
        row.addWidget(self.status_label)
        outer.addLayout(row, 1)

        details = [
            value
            for value in (
                content.instance_name,
                content.summary,
                *content.issues,
            )
            if value
        ]
        self.setToolTip("\n".join(details) or "Ready")
        accessible = f"{category}, {content.task_name}"
        if content.summary:
            accessible += f", {content.summary}"
        if content.status:
            accessible += f", {content.status}"
        self.setAccessibleName(accessible)
        self.setMinimumHeight(34 if nested else 38)

    def set_selected(self, selected: bool) -> None:
        _set_selected(self, selected)


class _IfHeaderFrame(QFrame):
    clicked = Signal()
    double_clicked = Signal()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        self.clicked.emit()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt API
        self.double_clicked.emit()
        super().mouseDoubleClickEvent(event)


class IfTaskCardWidget(QFrame):
    """Expandable native-looking container for one persisted If subtree."""

    selected_requested = Signal(str)
    edit_requested = Signal(str)
    collapse_requested = Signal(str, bool)
    add_else_if_requested = Signal(str)

    def __init__(
        self,
        content: TaskCardContent,
        task_id: str,
        branches: tuple[QWidget, ...],
        *,
        expanded: bool = True,
        branch_count: int = 0,
        child_task_count: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.content = content
        self.task_id = task_id
        self.branches = branches
        self.expanded = expanded
        self.setObjectName("automationIfCard")
        self.setProperty("selected", False)

        accent = task_category_accent("Core / Logic")
        self.setStyleSheet(
            "QFrame#automationIfCard {"
            "background-color:#222225; border:1px solid #4a4149; border-radius:7px;"
            "}"
            "QFrame#automationIfCard[selected=\"true\"] {"
            "background-color:#2b2930; border-color:#bf94ff;"
            "}"
            "QLabel { border:none; background:transparent; }"
        )
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.accent_bar = QFrame(self)
        self.accent_bar.setFixedWidth(4)
        self.accent_bar.setStyleSheet(
            f"background-color:{accent}; border:none;"
            "border-top-left-radius:6px; border-bottom-left-radius:6px;"
        )
        outer.addWidget(self.accent_bar)

        body = QVBoxLayout()
        body.setContentsMargins(10, 7, 9, 9)
        body.setSpacing(6)
        self.header_frame = _IfHeaderFrame(self)
        self.header_frame.setStyleSheet("border:none; background:transparent;")
        header = QHBoxLayout(self.header_frame)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        self.expand_button = QToolButton(self.header_frame)
        self.expand_button.setText("▾" if expanded else "▸")
        self.expand_button.setToolTip("Collapse If" if expanded else "Expand If")
        self.expand_button.clicked.connect(
            lambda: self.collapse_requested.emit(self.task_id, self.expanded)
        )
        header.addWidget(self.expand_button)
        self.name_label = QLabel("Core — IF", self)
        self.name_label.setStyleSheet("font-weight:750; color:#efeff1;")
        self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        header.addWidget(self.name_label)
        self.summary_label = ElidingLabel(content.summary, self)
        self.summary_label.setStyleSheet("color:#d6d6dc; font-weight:600;")
        self.summary_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        header.addWidget(self.summary_label, 1)
        self.tree_summary_label = QLabel(
            f"{branch_count} {'branch' if branch_count == 1 else 'branches'} · "
            f"{child_task_count} {'task' if child_task_count == 1 else 'tasks'}",
            self.header_frame,
        )
        self.tree_summary_label.setStyleSheet("color:#85858f; font-size:10px;")
        self.tree_summary_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        header.addWidget(self.tree_summary_label)
        self.status_label = QLabel(content.status, self)
        self.status_label.setStyleSheet("color:#d9b957; font-size:10px;")
        self.status_label.setVisible(bool(content.status))
        self.status_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        header.addWidget(self.status_label)
        self.add_else_if_button = QToolButton(self.header_frame)
        self.add_else_if_button.setText("+ ELSE IF")
        self.add_else_if_button.setToolTip(
            "Add another value or state for the same IF subject"
        )
        self.add_else_if_button.setVisible(expanded)
        self.add_else_if_button.clicked.connect(
            lambda: self.add_else_if_requested.emit(self.task_id)
        )
        header.addWidget(self.add_else_if_button)
        body.addWidget(self.header_frame)

        self.branch_container = QWidget(self)
        branch_layout = QVBoxLayout(self.branch_container)
        branch_layout.setContentsMargins(14, 0, 0, 0)
        branch_layout.setSpacing(7)
        self.branch_container.setStyleSheet(
            "border-left:2px solid #4a4149; background:transparent;"
        )
        for branch in branches:
            branch_layout.addWidget(branch)
        self.branch_container.setVisible(expanded)
        body.addWidget(self.branch_container)
        outer.addLayout(body, 1)

        self.header_frame.clicked.connect(
            lambda: self.selected_requested.emit(self.task_id)
        )
        self.header_frame.double_clicked.connect(
            lambda: self.edit_requested.emit(self.task_id)
        )

        self.setToolTip(
            "\n".join(
                value
                for value in (content.instance_name, content.summary, *content.issues)
                if value
            )
            or "Ready"
        )
        self.setAccessibleName(f"Core Logic, If {content.summary}")

    def set_selected(self, selected: bool) -> None:
        _set_selected(self, selected)
