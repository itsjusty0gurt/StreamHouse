"""Twitch's Live dock; Core owns only its placement and visibility."""
from functools import partial

from PySide6.QtCore import QEvent, QObject, QRunnable, QSignalBlocker, QThreadPool, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QBoxLayout, QCheckBox, QComboBox, QFrame, QHBoxLayout, QLineEdit,
    QPushButton, QScrollArea, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from products.hub.automation.cancellation import AutomationCancellation
from products.hub.twitch.auth import TwitchAuthState
from products.hub.twitch.general_actions import TwitchActionError
from products.hub.twitch.general_catalog import LANGUAGES
from products.hub.twitch.models import TwitchEventTransport
from products.hub.twitch.stream_information import (
    Category, FIELD_NAMES, LABEL_NAMES, MANAGE_SCOPE, StreamEdit, normalize_stream_edit,
)
from products.hub.modules.bundled.twitch.stream_information_widgets import (
    CategoryArtwork, CategoryAutocomplete, CategoryCover, PublishedInformationCard, TagCards,
    WrappingCheckCaption,
    category_art_url, plain_label as _label,
)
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


def _names(keys):
    return ", ".join(FIELD_NAMES[key] for key in keys)


def _section(parent_layout, title):
    frame = QFrame()
    frame.setProperty("streamEditSection", True)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(8, 6, 8, 6)
    layout.setSpacing(4)
    caption = _label(title)
    caption.setStyleSheet("font-weight:600;")
    layout.addWidget(caption)
    parent_layout.addWidget(frame)
    return layout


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
        self._search_generation = None
        self._next_search = None
        self._art_request = None
        self._art_id = ""
        self._art_url = ""
        self._selected_art_url = ""
        self._refresh_again = False
        self._verification = None
        self._applying = set()
        self._closed = False
        self._transport_connected = False
        self._drafts = {}
        self._published = None
        self._fresh = False
        self._feedback = ""
        self._artwork = CategoryArtwork(self)
        self._artwork.ready.connect(self._artwork_changed)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(self)
        scroll.setObjectName("streamInformationScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName("streamInformationContent")
        self.setStyleSheet("""
            QScrollArea#streamInformationScroll, QWidget#streamInformationContent {
                background: #18181b;
            }
            QFrame[streamEditSection="true"], QFrame#streamInformationSelectedCategory {
                background: #242427;
                border: 1px solid #3c3c42;
                border-radius: 6px;
            }
            QFrame#streamInformationSelectedCategory { background: #1f1f23; }
            QLabel { background: transparent; color: #efeff1; }
            QLabel:disabled { color: #adadb8; }
        """)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(8, 6, 8, 8)
        layout.setSpacing(7)
        header = QHBoxLayout()
        published_heading = _label("Published stream")
        published_heading.setStyleSheet("color:#adadb8; font-weight:600;")
        header.addWidget(published_heading, 1)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh)
        header.addWidget(self.refresh_button)
        layout.addLayout(header)
        self.status = _label()
        self.feedback = _label()
        self.published_card = PublishedInformationCard()
        self.draft_summary = _label()
        for label in (self.status, self.feedback, self.published_card, self.draft_summary):
            layout.addWidget(label)

        self.editor = QWidget()
        sections = QVBoxLayout(self.editor)
        sections.setContentsMargins(0, 0, 0, 0)
        sections.setSpacing(7)
        title_layout = _section(sections, "Title")
        self.title_edit = QLineEdit()
        self.title_edit.setAccessibleName("Stream title")
        self.title_edit.textEdited.connect(partial(self._edit, "title"))
        self.title_counter = _label()
        self.title_counter.setAccessibleName("Stream title character count")
        self.title_counter.setAlignment(Qt.AlignmentFlag.AlignRight)
        title_layout.addWidget(self.title_edit)
        title_layout.addWidget(self.title_counter)

        category_layout = _section(sections, "Category")
        self.category = _label()
        self.category.setStyleSheet("font-weight:600;")
        self.category_caption = _label()
        self.category_caption.setStyleSheet("color:#adadb8;")
        for label in (self.category, self.category_caption):
            policy = label.sizePolicy()
            policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
            label.setSizePolicy(policy)
        self.query = QLineEdit()
        self.query.setMaxLength(100)
        self.query.setPlaceholderText("Search Twitch categories")
        self.autocomplete = CategoryAutocomplete(self.query, self._artwork)
        self.autocomplete.search_requested.connect(self._queue_search)
        self.autocomplete.selected.connect(partial(self._edit, "game_id"))
        scroll.verticalScrollBar().valueChanged.connect(self.autocomplete.dismiss)
        scroll.horizontalScrollBar().valueChanged.connect(self.autocomplete.dismiss)
        category_layout.addWidget(self.query)
        self.category_card = QFrame()
        self.category_card.setObjectName("streamInformationSelectedCategory")
        category_actions = QHBoxLayout(self.category_card)
        category_actions.setContentsMargins(6, 4, 6, 4)
        category_actions.setSpacing(6)
        self.category_cover = CategoryCover()
        category_actions.addWidget(self.category_cover)
        category_text = QVBoxLayout()
        category_text.setSpacing(2)
        category_text.addWidget(self.category)
        category_text.addWidget(self.category_caption)
        category_actions.addLayout(category_text, 1)
        self.clear_category = QToolButton()
        self.clear_category.setText("×")
        self.clear_category.setAccessibleName("Clear Category")
        self.clear_category.setToolTip("Clear category in the draft")
        self.clear_category.clicked.connect(lambda: self._edit("game_id", Category("", "")))
        category_actions.addWidget(self.clear_category)
        category_layout.addWidget(self.category_card)

        tags_layout = _section(sections, "Tags")
        self.tag_count = _label()
        self.tag_cards = TagCards()
        self.tag_cards.removed.connect(self._remove_tag)
        self.tag_entry = QLineEdit()
        self.tag_entry.setPlaceholderText("New tag")
        self.tag_button = QPushButton("Add")
        self.tag_entry.textChanged.connect(self._tag_input_changed)
        self.tag_button.clicked.connect(self._add_tag)
        self.tag_feedback = _label()
        tags_input = QHBoxLayout()
        tags_input.addWidget(self.tag_entry, 1)
        tags_input.addWidget(self.tag_button)
        tags_layout.addWidget(self.tag_count)
        tags_layout.addWidget(self.tag_cards)
        tags_layout.addLayout(tags_input)
        tags_layout.addWidget(self.tag_feedback)
        language_layout = _section(sections, "Language")
        self.language = QComboBox()
        self.language.setAccessibleName("Broadcast language")
        self.language.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.language.addItem("Select a language…", "")
        for code, name in sorted(LANGUAGES.items(), key=lambda item: item[1]):
            self.language.addItem(name, code)
        self.language.activated.connect(lambda index: self._edit("broadcaster_language", self.language.itemData(index)))
        language_layout.addWidget(self.language)

        labels_layout = _section(sections, "Content Classification")
        self.label_checks = {}
        for key, name in LABEL_NAMES.items():
            # Checkbox captions are fixed, not sourced from Twitch.
            check = self.label_checks[key] = QCheckBox()
            check.setAccessibleName(name)
            check.toggled.connect(partial(self._edit, key))
            row = QHBoxLayout()
            row.addWidget(check, alignment=Qt.AlignmentFlag.AlignTop)
            row.addWidget(WrappingCheckCaption(name, check), 1)
            labels_layout.addLayout(row)
        labels_layout.addWidget(_label("Mature-Rated Games is assigned by Twitch."))
        layout.addWidget(self.editor)
        actions = self._actions = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self.apply_button = QPushButton("Apply Changes")
        self.apply_button.clicked.connect(self.apply)
        self.discard_button = QPushButton("Discard Draft")
        self.discard_button.clicked.connect(self.discard)
        actions.addWidget(self.apply_button)
        actions.addWidget(self.discard_button)
        layout.addLayout(actions)
        layout.addStretch()
        scroll.setWidget(content)
        self._viewport = scroll.viewport()
        self._viewport.installEventFilter(self)
        root.addWidget(scroll)
        self._render()

    def eventFilter(self, watched, event):
        if watched is self._viewport and event.type() == QEvent.Type.Resize:
            width = event.size().width()
            compact = width < max(
                380, self.apply_button.minimumSizeHint().width() + self.discard_button.minimumSizeHint().width() + 30,
            )
            self._actions.setDirection(
                QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight
            )
        return super().eventFilter(watched, event)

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
        self._next_search = self._art_request = None
        self._art_id = self._art_url = ""
        self._refresh_again = False
        self._published = None
        self._fresh = False
        self._feedback = ""
        self.autocomplete.dismiss()
        self.query.clear()
        self.tag_entry.clear()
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
        self.autocomplete.dismiss()
        self._artwork.shutdown()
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
        elif kind == "art":
            self._art_request = serial
        else:
            self._state_request = serial
            if kind == "apply":
                self._applying.add(owner)
        job.signals.completed.connect(self._completed, Qt.ConnectionType.QueuedConnection)
        if kind != "art":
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

    @Slot(int, str)
    def _queue_search(self, generation, query):
        self.session_changed()
        if self._closed or self._token is None or not self.autocomplete.accepts(generation):
            return
        if self._search_request is not None:
            self._next_search = (generation, query)
            return
        self._search_generation = generation
        self._start("search", partial(self._service.search, self._token, query))

    def _load_published_art(self):
        data = self._published
        category = data.category if data is not None else None
        identifier = category.identifier if category is not None else ""
        if identifier == self._art_id:
            return
        self._art_id = identifier
        self._art_url = ""
        self._art_request = None
        if identifier and self._token is not None:
            self._start("art", partial(self._service.category_art, self._token, identifier))

    @Slot(str)
    def _artwork_changed(self, url):
        if self._closed:
            return
        if self._published is not None and url == self._art_url:
            self.published_card.set_art(self._artwork.pixmap(url))
        if url == self._selected_art_url:
            self.category_cover.set_art(self._artwork.pixmap(url))

    def _tags(self):
        value = self._value("tags") if self._published is not None else ()
        return tuple(value.splitlines()) if isinstance(value, str) else value

    def _sync_tags(self):
        tags = self._tags()
        self.tag_cards.set_tags(tags)
        self.tag_count.setText(f"{len(tags)} / 10 tags")
        self.tag_button.setEnabled(len(tags) < 10 and bool(self.tag_entry.text().strip()))

    @Slot()
    def _tag_input_changed(self):
        self.tag_feedback.clear()
        self._sync_tags()

    @Slot()
    def _add_tag(self):
        if not self.editor.isEnabled() or not (tag := self.tag_entry.text().strip()):
            return
        try:
            if len(tag.splitlines()) != 1:
                raise TwitchActionError("Add one tag at a time.")
            tags = normalize_stream_edit("tags", "\n".join((*self._tags(), tag)))
        except TwitchActionError as error:
            self.tag_feedback.setText(str(error))
            return
        self._edit("tags", "\n".join(tags))
        self.tag_entry.clear()

    @Slot(str)
    def _remove_tag(self, tag):
        self.tag_feedback.clear()
        self._edit("tags", "\n".join(value for value in self._tags() if value != tag))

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
            self.tag_entry.clear()
            self.tag_feedback.clear()
            self._feedback = ""
            self._render()

    def _edit(self, key, value):
        self.session_changed()
        if self._closed or self._published is None or not self.editor.isEnabled():
            return
        draft = self._draft()
        base = self._published.value(key)
        try:
            matches = (key != "title" or len(value) <= 140) and normalize_stream_edit(key, value) == base
        except TwitchActionError:
            matches = False
        if matches:
            draft.pop(key, None)
        else:
            draft[key] = StreamEdit(draft[key].baseline if key in draft else base, value)
        self._feedback = ""
        if key == "game_id":
            self._show_category()
        if key == "tags":
            self._sync_tags()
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
            self.autocomplete.show_results(self._search_generation, value or (), error)
            pending, self._next_search = self._next_search, None
            if pending is not None:
                self._queue_search(*pending)
            return
        if kind == "art":
            if self._art_request == serial:
                self._art_request = None
                self._art_url = category_art_url(value or "")
                self._show_category()
                self._artwork_changed(self._art_url)
                self._artwork.request(self._art_url)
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
                if (key != "title" or len(edit.desired) <= 140) and normalize_stream_edit(key, edit.desired) == self._published.value(key):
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
            and bool(self._draft()) and not self._title_invalid()
        )

    def _title_invalid(self):
        if "title" not in self._draft():
            return False
        value = self.title_edit.text()
        return len(value) > 140 or not value.strip()

    def _value(self, key):
        draft = self._draft()
        return draft[key].desired if key in draft else self._published.value(key)

    def _show_category(self):
        data = self._published
        category = self._value("game_id") if data is not None else Category("", "")
        self.category_card.setVisible(data is not None)
        self.category.setText(category.name or "No category")
        self.category_caption.setText(
            "Selected draft category" if "game_id" in self._draft() else "Published category"
        )
        self.clear_category.setEnabled(bool(category.identifier))
        url = category_art_url(category.art_url)
        if url:
            self._artwork.request(url)
        elif category.identifier and category.identifier == self._art_id:
            url = self._art_url
        self._selected_art_url = url
        self.category_cover.set_art(self._artwork.pixmap(url))

    def _render(self):
        data = self._published
        with QSignalBlocker(self.title_edit), QSignalBlocker(self.language):
            title = self._value("title") if data else ""
            if self.title_edit.text() != title:
                self.title_edit.setText(title)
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
        self._render_status()
        self._load_published_art()
        self._show_category()
        self._artwork_changed(self._art_url)
        self._sync_tags()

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
            status = "" if self._transport_connected else "Live updates disconnected. Use Refresh for the latest published values."
        for label, text in ((self.status, status), (self.feedback, self._feedback),
                            (self.draft_summary, f"Unsaved draft: {_names(draft)}" if draft else "")):
            label.setText(text)
            label.setVisible(bool(text))
        if data:
            label_lookup = {key.removeprefix("label:"): name for key, name in LABEL_NAMES.items()}
            labels = ", ".join(label_lookup.get(key, "Mature-Rated Games" if key == "MatureGame" else key)
                               for key in sorted(data.labels))
            self.published_card.show_values(data, self._fresh, LANGUAGES.get(data.language, data.language), labels)
        else:
            self.published_card.show_values(None, False, "", "")
        invalid_title = self._title_invalid()
        self.title_counter.setText(
            f"{len(self.title_edit.text())} / 140" + (" — enter 1–140 characters" if invalid_title else "")
        )
        self.title_counter.setStyleSheet("color:#ff9b9b;" if invalid_title else "color:#adadb8;")
        self.editor.setEnabled(not self._closed and managing and data is not None and not applying)
        self.refresh_button.setEnabled(not self._closed and self._token is not None and self._state_request is None)
        self.apply_button.setEnabled(self._can_apply())
        self.discard_button.setEnabled(not self._closed and bool(draft) and not applying)
