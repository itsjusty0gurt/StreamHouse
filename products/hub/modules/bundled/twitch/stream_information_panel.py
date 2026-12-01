"""Twitch's Live dock; Core owns only its placement and visibility."""
from functools import partial

from PySide6.QtCore import QObject, QRunnable, QSignalBlocker, QThreadPool, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from products.hub.automation.cancellation import AutomationCancellation
from products.hub.twitch.auth import TwitchAuthState
from products.hub.twitch.general_actions import TwitchActionError
from products.hub.twitch.general_catalog import LANGUAGES
from products.hub.twitch.models import TwitchEventTransport
from products.hub.twitch.stream_information import (
    Category, FIELD_NAMES, LABEL_NAMES, MANAGE_SCOPE, StreamEdit, normalize_stream_edit,
)
from products.hub.ui.page_header import PageHeader
from shared.streamhouse_runtime.logger import Logger


class _Signals(QObject):
    completed = Signal(int, object, str)


class _Job(QRunnable):
    def __init__(self, serial, operation):
        super().__init__()
        self.serial, self.operation = serial, operation
        self.signals = _Signals()

    def run(self):
        try:
            value = self.operation()
        except TwitchActionError as error:
            self.signals.completed.emit(self.serial, None, str(error))
        except Exception as error:
            Logger.warning(f"Twitch stream information worker failed ({type(error).__name__}).", source="TWITCH")
            self.signals.completed.emit(self.serial, None, "Could not verify the Twitch request. Refresh before trying again.")
        else:
            self.signals.completed.emit(self.serial, value, "")


def _label(text=""):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def _names(keys):
    return ", ".join(FIELD_NAMES[key] for key in keys)


class TwitchStreamInformationPanel(QWidget):
    def __init__(self, twitch, parent=None, *, thread_pool=None):
        super().__init__(parent)
        self._twitch = twitch
        self._service = twitch.stream_information
        self._pool = thread_pool if thread_pool is not None else QThreadPool.globalInstance()
        self._token = None
        self._serial = 0
        self._epoch = 0
        self._revision = 0
        self._jobs = {}
        self._state_request = None
        self._search_request = None
        self._refresh_again = False
        self._verification = None
        self._applying = set()
        self._closed = False
        self._transport_connected = False
        self._drafts = {}
        self._published = None
        self._fresh = False
        self._feedback = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)
        header = PageHeader("Twitch Stream Information", "Edit the broadcaster’s published stream settings.", content)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh)
        header.add_action(self.refresh_button)
        layout.addWidget(header)
        self.status = _label()
        self.feedback = _label()
        self.published_summary = _label()
        self.draft_summary = _label()
        for label in (self.status, self.feedback, self.published_summary, self.draft_summary):
            layout.addWidget(label)

        self.editor = QWidget()
        form = QFormLayout(self.editor)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.title_edit = QLineEdit()
        self.title_edit.setMaxLength(140)
        self.title_edit.textEdited.connect(partial(self._edit, "title"))
        form.addRow("Title", self.title_edit)

        category_layout = QVBoxLayout()
        self.category = _label()
        category_layout.addWidget(self.category)
        self.query = QLineEdit()
        self.query.setMaxLength(100)
        self.query.setPlaceholderText("Search Twitch categories")
        self.query.textChanged.connect(self._query_changed)
        self.query.returnPressed.connect(self.search)
        self.search_button = QPushButton("Search")
        self.search_button.clicked.connect(self.search)
        category_layout.addWidget(self.query)
        category_layout.addWidget(self.search_button)
        self.search_results = QComboBox()
        self.search_results.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.search_results.setAccessibleName("Category search results")
        self.search_results.currentIndexChanged.connect(self._category_buttons)
        self.search_status = _label()
        category_layout.addWidget(self.search_status)
        category_layout.addWidget(self.search_results)
        category_actions = QHBoxLayout()
        self.use_category = QPushButton("Use Selected")
        self.use_category.clicked.connect(self._choose_category)
        self.clear_category = QPushButton("Clear Category")
        self.clear_category.clicked.connect(lambda: self._edit("game_id", Category("", "")))
        category_actions.addWidget(self.use_category)
        category_actions.addWidget(self.clear_category)
        category_layout.addLayout(category_actions)
        form.addRow("Category", category_layout)

        self.tags_edit = QPlainTextEdit()
        self.tags_edit.setPlaceholderText("One tag per line (up to 10)")
        self.tags_edit.setMaximumHeight(100)
        self.tags_edit.textChanged.connect(lambda: self._edit("tags", self.tags_edit.toPlainText()))
        form.addRow("Tags", self.tags_edit)

        self.language = QComboBox()
        self.language.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.language.addItem("Select a language…", "")
        for code, name in sorted(LANGUAGES.items(), key=lambda item: item[1]):
            self.language.addItem(name, code)
        self.language.activated.connect(lambda index: self._edit("broadcaster_language", self.language.itemData(index)))
        form.addRow("Language", self.language)

        labels_layout = QVBoxLayout()
        self.label_checks = {}
        for key, name in LABEL_NAMES.items():
            # Checkbox captions are fixed, not sourced from Twitch.
            check = self.label_checks[key] = QCheckBox(name)
            check.toggled.connect(partial(self._edit, key))
            labels_layout.addWidget(check)
        labels_layout.addWidget(_label("Mature-Rated Games is assigned by Twitch."))
        form.addRow("Classification", labels_layout)
        layout.addWidget(self.editor)
        actions = QHBoxLayout()
        self.apply_button = QPushButton("Apply Changes")
        self.apply_button.clicked.connect(self.apply)
        self.discard_button = QPushButton("Discard Draft")
        self.discard_button.clicked.connect(self.discard)
        actions.addWidget(self.apply_button)
        actions.addWidget(self.discard_button)
        layout.addLayout(actions)
        layout.addStretch()
        scroll.setWidget(content)
        root.addWidget(scroll)
        self._render()

    def _current_token(self):
        auth = self._twitch.auth
        if auth is not None and auth.state is TwitchAuthState.SIGNED_IN:
            token = self._twitch.engagement_token()
            if token is not None and token.user_id and token.access_token:
                return token
        return None

    def _draft(self):
        return self._drafts.setdefault(self._token.user_id, {}) if self._token is not None else {}

    def session_changed(self):
        if self._closed:
            return
        token = self._current_token()
        if token is self._token:
            return
        for _job, _kind, _epoch, _stamp, cancel, _owner in self._jobs.values():
            if cancel is not None:
                cancel.cancel("The broadcaster session changed.")
        self._token = token
        self._epoch += 1
        self._state_request = self._search_request = self._verification = None
        self._refresh_again = False
        self._published = None
        self._fresh = False
        self._feedback = ""
        self.query.clear()
        self._query_changed()
        self._render()
        if self.isVisible():
            self._read()

    def connection_changed(self, connected):
        self._transport_connected = connected
        self.session_changed()
        if connected and self.isVisible() and self._state_request is None:
            self._read()
        self._render_status()

    def showEvent(self, event):
        super().showEvent(event)
        self.session_changed()
        if self._state_request is None:
            self._read()

    def shutdown(self):
        self._closed = True
        for _, _, _, _, cancel, _ in self._jobs.values():
            if cancel is not None:
                cancel.cancel("Hub is shutting down.")

    def observe_event(self, event):
        if self._closed or event.subscription_type != "channel.update" or event.version != "2" or event.transport is not TwitchEventTransport.WEBSOCKET:
            return
        self.session_changed()
        if self._token is None or event.broadcaster_user_id != self._token.user_id:
            return
        payload = event.payload.get("event")
        if not isinstance(payload, dict) or payload.get("broadcaster_user_id") != self._token.user_id:
            return
        self._revision += 1
        self._fresh = False
        if self.isVisible():
            self._read()
        self._render_status()

    def _start(self, kind, operation, cancel=None):
        self._serial += 1
        serial = self._serial
        job = _Job(serial, operation)
        owner = self._token.user_id
        self._jobs[serial] = (job, kind, self._epoch, self._revision, cancel, owner)
        if kind == "search":
            self._search_request = serial
        else:
            self._state_request = serial
            if kind == "apply":
                self._applying.add(owner)
        job.signals.completed.connect(self._completed, Qt.ConnectionType.QueuedConnection)
        self._render_status()
        self._pool.start(job)

    @Slot()
    def refresh(self):
        self.session_changed()
        if self._state_request is None:
            self._read()

    def _read(self):
        if self._closed or self._token is None:
            return
        if self._state_request is not None:
            self._refresh_again = True
            return
        self._start("read", partial(self._service.read, self._token))

    @Slot()
    def search(self):
        self.session_changed()
        if self._closed or self._token is None or not self.editor.isEnabled() or not self.query.text().strip():
            return
        if self._search_request is not None:
            return
        self.search_results.clear()
        self.search_status.setText("Searching Twitch…")
        self._start("search", partial(self._service.search, self._token, self.query.text()))

    @Slot()
    def _query_changed(self):
        self._search_request = None
        self.search_results.clear()
        self.search_status.clear()
        self._category_buttons()

    @Slot()
    def _category_buttons(self):
        self.use_category.setEnabled(isinstance(self.search_results.currentData(), Category))
        self.search_button.setEnabled(self._search_request is None and bool(self.query.text().strip()))

    @Slot()
    def _choose_category(self):
        if isinstance(value := self.search_results.currentData(), Category):
            self._edit("game_id", value)

    @Slot()
    def apply(self):
        self.session_changed()
        if not self._can_apply():
            return
        edits = dict(self._draft())
        try:
            for key, edit in edits.items():
                normalize_stream_edit(key, edit.desired)
        except TwitchActionError as error:
            self._feedback = str(error)
            self._render_status()
            return
        cancel = AutomationCancellation()
        self._feedback = ""
        self._start("apply", partial(self._service.apply, self._token, edits, cancellation=cancel), cancel)

    @Slot()
    def discard(self):
        self.session_changed()
        if self._token is not None and self._token.user_id not in self._applying:
            self._draft().clear()
            self._feedback = ""
            self._render()

    def _edit(self, key, value):
        self.session_changed()
        if self._closed or self._published is None or not self.editor.isEnabled():
            return
        draft = self._draft()
        base = self._published.value(key)
        try:
            matches = normalize_stream_edit(key, value) == base
        except TwitchActionError:
            matches = False
        if matches:
            draft.pop(key, None)
        else:
            draft[key] = StreamEdit(draft[key].baseline if key in draft else base, value)
        self._feedback = ""
        if key == "game_id":
            self._show_category()
        self._render_status()

    @Slot(int, object, str)
    def _completed(self, serial, value, error):
        _, kind, epoch, revision, _, owner = self._jobs.pop(serial)
        if kind == "apply":
            self._applying.discard(owner)
        if self._closed:
            return
        self.session_changed()
        if epoch != self._epoch:
            if kind == "apply" and self._token is not None and self._token.user_id == owner:
                self._fresh = False
                if self.isVisible():
                    self._read()
                self._render_status()
            return
        if kind == "search":
            if self._search_request != serial:
                return
            self._search_request = None
            self.search_results.clear()
            if value:
                self.search_results.addItem("Choose a result…", None)
                for category in value:
                    self.search_results.addItem(category.name, category)
            self.search_status.setText(error or ("" if value else "No matching categories."))
            self._category_buttons()
            return
        if self._state_request != serial:
            return
        self._state_request = None
        if kind == "apply":
            self._verification = value
        if revision != self._revision:
            self._fresh = False
            if error:
                self._feedback = error
        else:
            snapshot = value.published if kind == "apply" and value is not None else value
            if snapshot is None:
                self._fresh = False
                issue = " ".join(part for part in (value.issue, value.read_issue) if part) if kind == "apply" and value is not None else ""
                self._feedback = error or issue or "Could not verify the published stream information."
                self._verification = None
            else:
                self._published = snapshot
                self._fresh = True
                self._prune_verified_edits()
                if self._verification is not None:
                    self._feedback = self._verify(self._verification, snapshot)
                    self._verification = None
                elif kind == "read":
                    self._feedback = ""
        if self._refresh_again or revision != self._revision:
            self._refresh_again = False
            if self.isVisible():
                self._read()
        self._render()

    def _prune_verified_edits(self):
        draft = self._draft()
        for key, edit in list(draft.items()):
            try:
                if normalize_stream_edit(key, edit.desired) == self._published.value(key):
                    del draft[key]
            except TwitchActionError:
                pass  # Keep invalid local input visible so it can be corrected.

    @staticmethod
    def _verify(outcome, snapshot):
        if outcome.conflicts:
            return f"Not applied: Twitch changed {_names(outcome.conflicts)} while you were editing. Compare published values, then discard and re-enter those edits."
        matched = [key for key, value in outcome.expected.items() if snapshot.value(key) == value]
        unmatched = [key for key in outcome.expected if key not in matched]
        confirmed = f"Verified on Twitch: {_names(matched)}." if matched else ""
        pending = f"Not verified: {_names(unmatched)}. Draft retained." if unmatched else ""
        return " ".join(part for part in (outcome.issue, confirmed, pending) if part)

    def _can_apply(self):
        return (
            not self._closed and self._token is not None and MANAGE_SCOPE in self._token.scopes
            and self._fresh and self._state_request is None and self._token.user_id not in self._applying
            and bool(self._draft())
        )

    def _value(self, key):
        draft = self._draft()
        return draft[key].desired if key in draft else self._published.value(key)

    def _show_category(self):
        label = self._value("game_id").name if self._published is not None else ""
        self.category.setText(label or "No category")

    def _render(self):
        data = self._published
        with QSignalBlocker(self.title_edit), QSignalBlocker(self.tags_edit), QSignalBlocker(self.language):
            title = self._value("title") if data else ""
            tags = self._value("tags") if data else ()
            tags = tags if isinstance(tags, str) else "\n".join(tags)
            if self.title_edit.text() != title:
                self.title_edit.setText(title)
            if self.tags_edit.toPlainText() != tags:
                self.tags_edit.setPlainText(tags)
            code = self._value("broadcaster_language") if data else ""
            index = self.language.findData(code)
            if index < 0:
                self.language.addItem(f"Published language ({code})", code)
                index = self.language.count() - 1
                self.language.model().item(index).setEnabled(False)
            self.language.setCurrentIndex(index)
        for key, box in self.label_checks.items():
            with QSignalBlocker(box):
                box.setChecked(bool(data and self._value(key)))
        self._show_category()
        self._render_status()

    def _render_status(self):
        draft, data = self._draft(), self._published
        managing = self._token is not None and MANAGE_SCOPE in self._token.scopes
        applying = self._token is not None and self._token.user_id in self._applying
        if self._closed or self._token is None:
            status = "Disconnected — sign in with the broadcaster in Twitch → Account."
        elif applying:
            status = "Applying changes and checking the published result…"
        elif self._state_request is not None:
            status = "Loading published stream information…"
        elif not managing:
            status = "Read-only — reauthorize the broadcaster in Twitch → Account to edit."
        elif not self._fresh:
            status = "Published information unavailable or out of date. Refresh before applying."
        else:
            status = "Connected to Twitch." if self._transport_connected else "Live updates disconnected. Use Refresh for the latest published values."
        self.status.setText(status)
        self.feedback.setText(self._feedback)
        if data:
            label_lookup = {key.removeprefix("label:"): name for key, name in LABEL_NAMES.items()}
            labels = ", ".join(label_lookup.get(key, "Mature-Rated Games" if key == "MatureGame" else key)
                               for key in sorted(data.labels))
            prefix = "Published on Twitch" if self._fresh else "Last verified on Twitch"
            self.published_summary.setText(
                f"{prefix}\nTitle: {data.title or '—'}\nCategory: {data.category.name or '—'}"
                f"\nTags: {', '.join(data.tags) or '—'}\nLanguage: {LANGUAGES.get(data.language, data.language) or '—'}"
                f"\nClassification: {labels or 'None'}"
            )
        else:
            self.published_summary.clear()
        self.draft_summary.setText(f"Unsaved draft: {_names(draft)}" if draft else "No unsaved changes.")
        self.editor.setEnabled(not self._closed and managing and data is not None and not applying)
        self.refresh_button.setEnabled(not self._closed and self._token is not None and self._state_request is None)
        self.apply_button.setEnabled(self._can_apply())
        self.discard_button.setEnabled(not self._closed and bool(draft) and not applying)
        self._category_buttons()
