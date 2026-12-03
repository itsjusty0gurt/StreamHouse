from __future__ import annotations

import re
from collections import deque
from threading import Event
from typing import TYPE_CHECKING, Callable, Iterable

from PySide6.QtCore import QEvent, QObject, QRunnable, QThreadPool, Qt, Signal, Slot
from PySide6.QtWidgets import QBoxLayout, QHBoxLayout, QLineEdit, QSizePolicy, QWidget

from products.hub.automation.variable_registry import (
    VariableAvailability,
    VariableDefinition,
    VariableRegistry,
)
from products.hub.twitch.slash_commands import (
    TWITCH_SLASH_COMMANDS,
    TWITCH_SLASH_COMMANDS_BY_NAME,
    TwitchSlashRequest,
    parse_twitch_slash_request,
)
from products.hub.twitch.chat_helper import (
    TwitchUserSuggestion, matching_chat_commands, matching_chat_users,
)
from products.hub.twitch.commands import TwitchCommandTriggerStore
from products.hub.ui.variable_autocomplete import (
    TextCompletions, TextSuggestion, VariableAutocomplete,
)
from products.hub.ui.variable_picker import VariablePickerButton
from shared.streamhouse_runtime.redaction import redact_secret_text

if TYPE_CHECKING:
    from products.hub.twitch.service import ManualChatSend, TwitchService


def is_chat_variable(definition: VariableDefinition) -> bool:
    """Return whether a Variable is meaningful outside Automation context."""

    return definition.availability is VariableAvailability.GLOBAL


def render_chat_message(registry: VariableRegistry, template: str) -> str:
    """Resolve current global/provider values without trigger context."""

    return registry.render(template, {})


def is_twitch_action_message(text: str) -> bool:
    """Return whether text is Twitch's ordinary /me chat action syntax."""

    clean = text.lstrip().casefold()
    return clean == "/me" or clean.startswith("/me ")


def install_chat_variable_picker(
    registry: VariableRegistry,
    edit: QLineEdit,
    layout: QBoxLayout,
    parent: QWidget,
) -> VariablePickerButton:
    """Install the shared global Variable Picker beside a chat editor."""

    picker = VariablePickerButton(
        registry,
        edit,
        parent=parent,
        definition_filter=is_chat_variable,
    )
    picker.setObjectName("twitchChatVariablePickerButton")
    picker.setText("{x}")
    picker.setAccessibleName("Choose a chat Variable")
    layout.insertWidget(1, picker)
    return picker


class TwitchChatComposer(QWidget):
    """Keep the same editor and controls when the Chat dock changes width."""

    def __init__(self, edit: QLineEdit, controls: tuple[QWidget, ...], parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._row = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(4)
        self._row.addWidget(edit)
        self._controls = QHBoxLayout()
        self._controls.setSpacing(4)
        for control in controls:
            self._controls.addWidget(control)
        self._row.addLayout(self._controls)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Reserve room for a useful editor instead of letting the buttons
        # squeeze it down to its minimum size in the horizontal layout.
        inline_width = 144 + self._row.spacing() + self._controls.sizeHint().width()
        direction = (
            QBoxLayout.Direction.TopToBottom
            if event.size().width() < inline_width
            else QBoxLayout.Direction.LeftToRight
        )
        if self._row.direction() != direction:
            self._row.setDirection(direction)
            self._row.setStretch(0, int(direction == QBoxLayout.Direction.LeftToRight))
            self.updateGeometry()


_SLASH = re.compile(r"^\s*/([a-z]*)\Z", re.IGNORECASE | re.ASCII)
_SLASH_USER = re.compile(r"^\s*/([a-z]+) +(@?)([a-z0-9_]*)\Z", re.IGNORECASE | re.ASCII)
_CHAT_TOKEN = re.compile(
    r"(?<![\w@!/])(?:@(?P<login>[a-zA-Z0-9_]*)|!(?P<command>[a-zA-Z0-9_-]*))\Z"
)
_SLASH_SUFFIX = re.compile(r"[a-zA-Z]*")
_LOGIN_SUFFIX = re.compile(r"[a-zA-Z0-9_]*")
_COMMAND_SUFFIX = re.compile(r"[a-zA-Z0-9_-]*")


class TwitchChatInputController(QObject):
    """Contribute Twitch suggestions to the shared popup and own sent history."""

    def __init__(
        self,
        edit: QLineEdit,
        known_users: Callable[[], Iterable[TwitchUserSuggestion]],
        *,
        command_store: TwitchCommandTriggerStore | None = None,
        autocomplete: VariableAutocomplete | None = None,
        history_limit: int = 100,
    ) -> None:
        super().__init__(edit)
        self.edit = edit
        self.known_users = known_users
        self.command_store = command_store
        self.autocomplete = autocomplete or VariableAutocomplete(edit, None)
        self.autocomplete.completion_provider = self._completions
        self.history: deque[str] = deque(maxlen=max(1, history_limit))
        self._history_index: int | None = None
        self._history_draft = ""
        self._setting_text = False
        edit.installEventFilter(self)
        edit.textEdited.connect(self._text_edited)

    @property
    def helper_visible(self) -> bool:
        popup = self.autocomplete.popup
        return popup is not None and popup.isVisible()

    def record_sent(self, message: str, *, keep_editing: bool = False) -> None:
        clean = message.strip()
        if clean and (not self.history or self.history[-1] != clean):
            self.history.append(clean)
        if not keep_editing:
            self.autocomplete.dismiss()
            self._leave_history()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            watched is self.edit and event.type() == QEvent.Type.KeyPress
            and not self.helper_visible
            and event.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier)
        ):
            if event.key() == Qt.Key.Key_Up:
                return self._history_previous()
            if event.key() == Qt.Key.Key_Down:
                return self._history_next()
        return super().eventFilter(watched, event)

    def _text_edited(self, _text: str) -> None:
        if not self._setting_text:
            self._leave_history()

    def _completions(self, before: str, after: str) -> TextCompletions | None:
        def with_space(text: str, suffix: int) -> str:
            remaining = after[suffix:]
            if not remaining or remaining[0].isalnum():
                return text + " "
            return text

        match = _SLASH.fullmatch(before)
        if match is not None:
            query = match[1].casefold()
            suffix = len(_SLASH_SUFFIX.match(after)[0])
            suggestions = [
                TextSuggestion(
                    with_space(f"/{command.name}", suffix),
                    f"{command.syntax} — {command.description}",
                    f"Requires {command.required_scope}.",
                    follow_up=command.requires_user,
                )
                for command in TWITCH_SLASH_COMMANDS if command.name.startswith(query)
            ]
            if "me".startswith(query):
                suggestions.append(TextSuggestion(
                    with_space("/me", suffix), "/me <message> — Send a chat action"
                ))
            return TextCompletions(1 + len(match[1]), suffix, tuple(suggestions))

        target = _SLASH_USER.fullmatch(before)
        if target is not None:
            command = TWITCH_SLASH_COMMANDS_BY_NAME.get(target[1].casefold())
            if command is not None and command.requires_user:
                return self._user_completions(target[2], target[3], after)

        match = _CHAT_TOKEN.search(before)
        if match is None:
            return None
        if match["login"] is not None:
            return self._user_completions("@", match["login"], after)
        if self.command_store is None:
            return None
        suffix = len(_COMMAND_SUFFIX.match(after)[0])
        return TextCompletions(len(match[0]), suffix, tuple(
            TextSuggestion(
                with_space(f"!{command.name}", suffix),
                f"!{command.name} — {command.source}",
                command.description,
            )
            for command in matching_chat_commands(self.command_store, match["command"].casefold())
        ))

    def _user_completions(self, prefix: str, fragment: str, after: str) -> TextCompletions:
        suffix = len(_LOGIN_SUFFIX.match(after)[0])
        space = " " if not after[suffix:] else ""
        return TextCompletions(len(prefix) + len(fragment), suffix, tuple(
            TextSuggestion(
                f"{prefix}{user.login}{space}",
                f"@{user.login}" + (
                    f" — {user.display_name}"
                    if user.display_name.casefold() not in ("", user.login) else ""
                ),
            )
            for user in matching_chat_users(self.known_users(), fragment.casefold())
        ))

    def _history_previous(self) -> bool:
        if not self.history:
            return False
        if self._history_index is None:
            if self.edit.text():
                return False
            self._history_draft = self.edit.text()
            self._history_index = len(self.history) - 1
        elif self._history_index > 0:
            self._history_index -= 1
        self._set_text(self.history[self._history_index])
        return True

    def _history_next(self) -> bool:
        if self._history_index is None:
            return False
        if self._history_index < len(self.history) - 1:
            self._history_index += 1
            self._set_text(self.history[self._history_index])
        else:
            self._set_text(self._history_draft)
            self._leave_history()
        return True

    def _set_text(self, text: str) -> None:
        self._setting_text = True
        self.edit.setText(text)
        self._setting_text = False

    def _leave_history(self) -> None:
        self._history_index = None
        self._history_draft = ""


class _ManualSendSignals(QObject):
    finished = Signal(object, bool, str)


class _ManualSendWorker(QRunnable):
    def __init__(self, service: TwitchService, request: ManualChatSend) -> None:
        super().__init__()
        self.service = service
        self.request = request
        self.cancelled = Event()
        self.signals = _ManualSendSignals()

    def run(self) -> None:
        try:
            sent, error = self.service.send_manual_chat(self.request, self.cancelled)
        except Exception as exc:
            sent, error = False, redact_secret_text(f"Could not send Twitch message: {exc}")
        self.signals.finished.emit(self, sent, error)


class TwitchManualChatSender(QObject):
    """One composer submission at a time, with Qt-owned completion and draft state."""

    busy_changed = Signal(bool)
    failed = Signal(str)

    def __init__(
        self, service: TwitchService, edit: QLineEdit, chat_input: TwitchChatInputController,
    ) -> None:
        super().__init__(edit)
        self._service = service
        self._edit = edit
        self._chat_input = chat_input
        self._worker: _ManualSendWorker | None = None
        self._started = False
        self._stopped = False
        self._revision = 0
        self._draft_revision = 0
        self._authored = ""
        edit.textChanged.connect(self._draft_changed)

    @property
    def busy(self) -> bool:
        return self._worker is not None

    @Slot(str)
    def _draft_changed(self, _text: str) -> None:
        self._revision += 1

    def submit(self, authored: str, rendered: str, *, defer: bool = False) -> None:
        if self.busy or self._stopped:
            return
        try:
            request = self._service.prepare_manual_chat_send(rendered)
        except ValueError as error:
            self.failed.emit(str(error))
            return
        worker = _ManualSendWorker(self._service, request)
        worker.signals.finished.connect(self._finish, Qt.ConnectionType.QueuedConnection)
        self._worker = worker
        self._started = False
        self._authored = authored
        self._draft_revision = self._revision
        self.busy_changed.emit(True)
        if not defer:
            self.start_pending()

    def start_pending(self) -> None:
        if self._stopped or self._worker is None or self._started:
            return
        self._started = True
        # The existing global pool keeps a running HTTP request independent of
        # the widget lifetime; closing Hub does not join it on the GUI thread.
        QThreadPool.globalInstance().start(self._worker)

    @Slot(object, bool, str)
    def _finish(self, worker: _ManualSendWorker, sent: bool, error: str) -> None:
        if self._stopped or worker is not self._worker:
            return
        self._worker = None
        if self._service.manual_chat_send_is_current(worker.request):
            if sent:
                unchanged = self._revision == self._draft_revision
                self._chat_input.record_sent(self._authored, keep_editing=not unchanged)
                if unchanged:
                    self._edit.clear()
            elif error:
                self.failed.emit(error)
        self._authored = ""
        self.busy_changed.emit(False)

    def shutdown(self) -> None:
        self._stopped = True
        if self._worker is not None:
            self._worker.cancelled.set()
            self._worker = None
        self._authored = ""


class _SlashWorkerSignals(QObject):
    finished = Signal(object, object, bool, str, str)


class TwitchSlashActionWorker(QRunnable):
    """Execute one API-backed Twitch chat action away from the Qt UI thread."""

    def __init__(self, service, request: TwitchSlashRequest) -> None:
        super().__init__()
        self.service = service
        self.request = request
        self.signals = _SlashWorkerSignals()

    def run(self) -> None:
        try:
            success, target = self.service.execute_slash_action(self.request)
            self.signals.finished.emit(
                self,
                self.request,
                success,
                target,
                "",
            )
        except Exception as error:
            self.signals.finished.emit(
                self,
                self.request,
                False,
                self.request.user_reference,
                str(error),
            )
