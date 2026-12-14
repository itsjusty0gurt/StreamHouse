from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from products.hub.automation.routines import RoutineStore
from products.hub.automation.transfer import publish_channel_information
from products.hub.twitch.channel_information import (
    SOCIAL_SERVICES,
    ChannelInformationStore,
    SocialLink,
    normalize_multiline_text,
    normalize_social_url,
)
from products.hub.twitch.commands import TwitchCommandTriggerStore
from products.hub.ui.page_header import PageHeader
from shared.streamhouse_shared.responsive import responsive_grid_columns


class ChannelInformationPage(QWidget):
    saved = Signal()

    _SOCIAL_CARD_MIN_WIDTH = 500
    _SOCIAL_CARD_COMPACT_WIDTH = 520
    _SOCIAL_GRID_GAP = 20
    _LAYOUT_HYSTERESIS = 32

    def __init__(
        self,
        store: ChannelInformationStore,
        command_store: TwitchCommandTriggerStore | None = None,
        parent: QWidget | None = None,
        *,
        publication=None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.command_store = command_store
        self._publication = publication
        self.social_rows: dict[
            str, tuple[QCheckBox, QLineEdit, QPushButton, QLabel]
        ] = {}
        self._social_labels: dict[str, QLabel] = {}
        self._social_entries: dict[str, QWidget] = {}
        self._social_entry_layouts: dict[str, QGridLayout] = {}
        self._other_headings: dict[str, QLabel] = {}
        self._compact_layout = False
        self._social_columns = 0
        self._enable_default_id = ""
        self._loading = False
        self._build_ui()
        self.load_values()

    def _build_ui(self) -> None:
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        self.scroll_area = QScrollArea(self)
        self.scroll_area.setObjectName("channelInformationScrollArea")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        outer_layout.addWidget(self.scroll_area)

        self.content_widget = QWidget(self.scroll_area)
        self.content_widget.setObjectName("channelInformationContent")
        self.scroll_area.setWidget(self.content_widget)
        layout = QVBoxLayout(self.content_widget)
        self.page_header = PageHeader(
            "Channel Information",
            "Reusable channel details for Twitch commands and automation routines. "
            "Links remain saved even when they are not included in !socials.",
            self.content_widget,
        )
        layout.addWidget(self.page_header)

        self.social_group = QGroupBox("Social Links")
        self.social_layout = QVBoxLayout(self.social_group)
        social_help = QLabel("Update each row to save its link and command setup. Include controls !socials only.")
        social_help.setWordWrap(True)
        self.social_layout.addWidget(social_help)
        self.social_grid = QGridLayout()
        self.social_grid.setHorizontalSpacing(self._SOCIAL_GRID_GAP)
        self.social_grid.setVerticalSpacing(10)
        for service_id, label in SOCIAL_SERVICES:
            include = QCheckBox()
            include.setObjectName(f"channelInformationInclude{service_id.title()}")
            include.setToolTip("Include in !socials")
            edit = QLineEdit()
            edit.setObjectName(f"channelInformation{service_id.title()}Url")
            edit.setPlaceholderText("https://")
            edit.setMinimumWidth(320)
            edit.setMaximumWidth(400)
            edit.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Fixed,
            )
            update = QPushButton("Update")
            update.setObjectName(f"channelInformationUpdate{service_id.title()}")
            error = QLabel()
            error.setObjectName(f"channelInformation{service_id.title()}Error")
            error.setStyleSheet("color: #e5a84b;")
            error.setWordWrap(True)
            error.hide()
            service_label = QLabel(label)
            service_label.setWordWrap(True)
            entry = QWidget(self.social_group)
            entry.setObjectName(f"channelInformation{service_id.title()}Entry")
            entry.setMaximumWidth(600)
            entry_layout = QGridLayout(entry)
            entry_layout.setContentsMargins(0, 0, 0, 0)
            entry_layout.setHorizontalSpacing(8)
            entry_layout.setVerticalSpacing(4)
            self._social_labels[service_id] = service_label
            self._social_entries[service_id] = entry
            self._social_entry_layouts[service_id] = entry_layout
            self.social_rows[service_id] = include, edit, update, error
            include.toggled.connect(lambda _value, key=service_id: self._social_changed(key))
            edit.textChanged.connect(lambda _value, key=service_id: self._social_changed(key))
            update.clicked.connect(lambda _checked=False, key=service_id: self.update_social(key))
        self.social_layout.addLayout(self.social_grid)
        preview_title = QLabel("!socials preview")
        preview_title.setStyleSheet("font-weight: 600;")
        self.social_layout.addWidget(preview_title)
        self.socials_preview_label = QLabel()
        self.socials_preview_label.setObjectName("channelInformationSocialsPreview")
        self.socials_preview_label.setWordWrap(True)
        self.social_layout.addWidget(self.socials_preview_label)
        layout.addWidget(self.social_group)

        other_group = QGroupBox("Other Channel Information")
        self.other_layout = QGridLayout(other_group)
        self.schedule_edit = self._multiline_editor(
            "channelInformationSchedule", "Stream times or a schedule URL"
        )
        self.rules_edit = self._multiline_editor(
            "channelInformationRules", "Channel rules or a rules URL"
        )
        self.server_info_edit = self._multiline_editor(
            "channelInformationServer", "Server name, address, or joining instructions"
        )
        for row, (field_id, label, editor, dependency) in enumerate(
            (
                ("schedule", "Schedule", self.schedule_edit, "Used by !schedule"),
                ("rules", "Rules", self.rules_edit, "Used by !rules"),
                ("server_info", "Server Information", self.server_info_edit, "Used by !server"),
            )
        ):
            heading = QLabel(f"{label}\n{dependency}")
            heading.setWordWrap(True)
            self._other_headings[field_id] = heading
            editor.textChanged.connect(self._values_changed)
        layout.addWidget(other_group)

        self.enable_after_saving_check = QCheckBox()
        self.enable_after_saving_check.setObjectName(
            "channelInformationEnableAfterSaving"
        )
        self.enable_after_saving_check.hide()
        layout.addWidget(self.enable_after_saving_check)
        actions = QHBoxLayout()
        self.save_button = QPushButton("Save Other Information")
        self.save_button.setObjectName("channelInformationSave")
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        actions.addWidget(self.save_button)
        actions.addWidget(self.status_label, 1)
        layout.addLayout(actions)
        layout.addStretch()
        self.save_button.clicked.connect(self.save_values)
        self._apply_responsive_layout(columns=1, compact=True)
        self.scroll_area.viewport().installEventFilter(self)
        self._apply_social_tab_order()

    @staticmethod
    def _multiline_editor(object_name: str, placeholder: str) -> QTextEdit:
        editor = QTextEdit()
        editor.setObjectName(object_name)
        editor.setAcceptRichText(False)
        editor.setPlaceholderText(placeholder)
        editor.setMinimumHeight(72)
        editor.setMaximumHeight(120)
        editor.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        return editor

    @staticmethod
    def _clear_grid(layout: QGridLayout) -> None:
        while layout.count():
            layout.takeAt(0)

    def _apply_social_tab_order(self) -> None:
        """Set traversal only after every control shares the page window."""
        previous_update: QPushButton | None = None
        for service_id, _label in SOCIAL_SERVICES:
            include, edit, update, _error = self.social_rows[service_id]
            if previous_update is not None:
                QWidget.setTabOrder(previous_update, edit)
            QWidget.setTabOrder(edit, include)
            QWidget.setTabOrder(include, update)
            previous_update = update

    def _apply_responsive_layout(self, *, columns: int, compact: bool) -> None:
        columns = max(1, columns)
        if (
            compact == self._compact_layout
            and columns == self._social_columns
            and self.social_grid.count()
        ):
            return
        previous_columns = self._social_columns
        self._compact_layout = compact
        self._social_columns = columns
        self.setProperty("compactLayout", compact)
        self._clear_grid(self.social_grid)
        self._clear_grid(self.other_layout)
        for entry_layout in self._social_entry_layouts.values():
            self._clear_grid(entry_layout)

        for column in range(max(previous_columns, columns)):
            self.social_grid.setColumnStretch(column, 0)
        for column in range(columns):
            self.social_grid.setColumnStretch(column, 1)

        if compact:
            for row, (service_id, _label) in enumerate(SOCIAL_SERVICES):
                include, edit, update, error = self.social_rows[service_id]
                entry = self._social_entries[service_id]
                entry_layout = self._social_entry_layouts[service_id]
                include.setText("Include in !socials")
                entry_layout.addWidget(self._social_labels[service_id], 0, 0, 1, 2)
                entry_layout.addWidget(edit, 1, 0, 1, 2)
                entry_layout.addWidget(include, 2, 0)
                entry_layout.addWidget(update, 2, 1, Qt.AlignmentFlag.AlignRight)
                entry_layout.addWidget(error, 3, 0, 1, 2)
                entry_layout.setColumnStretch(0, 1)
                entry_layout.setColumnStretch(1, 0)
                self.social_grid.addWidget(entry, row // columns, row % columns)

            for row, (field_id, editor) in enumerate(
                (
                    ("schedule", self.schedule_edit),
                    ("rules", self.rules_edit),
                    ("server_info", self.server_info_edit),
                )
            ):
                base_row = row * 2
                self.other_layout.addWidget(
                    self._other_headings[field_id], base_row, 0, 1, 2
                )
                self.other_layout.addWidget(editor, base_row + 1, 0, 1, 2)
            self.other_layout.setColumnStretch(0, 1)
            self.other_layout.setColumnStretch(1, 0)
            self.content_widget.layout().activate()
            return

        for index, (service_id, _label) in enumerate(SOCIAL_SERVICES):
            include, edit, update, error = self.social_rows[service_id]
            entry = self._social_entries[service_id]
            entry_layout = self._social_entry_layouts[service_id]
            include.setText("Include")
            entry_layout.addWidget(self._social_labels[service_id], 0, 0, 1, 3)
            entry_layout.addWidget(edit, 1, 0)
            entry_layout.addWidget(include, 1, 1)
            entry_layout.addWidget(update, 1, 2)
            entry_layout.addWidget(error, 2, 0, 1, 3)
            entry_layout.setColumnStretch(0, 1)
            entry_layout.setColumnStretch(1, 0)
            entry_layout.setColumnStretch(2, 0)
            self.social_grid.addWidget(
                entry,
                index // columns,
                index % columns,
            )

        for row, (field_id, editor) in enumerate(
            (
                ("schedule", self.schedule_edit),
                ("rules", self.rules_edit),
                ("server_info", self.server_info_edit),
            )
        ):
            self.other_layout.addWidget(self._other_headings[field_id], row, 0)
            self.other_layout.addWidget(editor, row, 1)
        self.other_layout.setColumnStretch(0, 0)
        self.other_layout.setColumnStretch(1, 1)
        self.other_layout.setColumnStretch(2, 0)
        self.content_widget.layout().activate()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_responsive_layout()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if (
            watched is self.scroll_area.viewport()
            and event.type() == QEvent.Type.Resize
        ):
            self._update_responsive_layout()
        return super().eventFilter(watched, event)

    def _update_responsive_layout(self) -> None:
        viewport_width = self.scroll_area.viewport().width()
        width = self._social_grid_available_width()
        columns = responsive_grid_columns(
            width,
            self._SOCIAL_CARD_MIN_WIDTH,
            self._SOCIAL_GRID_GAP,
            current=self._social_columns,
            hysteresis=self._LAYOUT_HYSTERESIS,
        )
        cell_width = max(
            0,
            (width - self._SOCIAL_GRID_GAP * (columns - 1)) // columns,
        )
        compact = cell_width < self._SOCIAL_CARD_COMPACT_WIDTH
        self._apply_responsive_layout(columns=columns, compact=compact)
        if compact and self.content_widget.width() > viewport_width:
            self.content_widget.resize(
                viewport_width,
                self.content_widget.height(),
            )

    def _social_grid_available_width(self) -> int:
        width = self.scroll_area.viewport().width()
        for current_layout in (self.content_widget.layout(), self.social_layout):
            margins = current_layout.contentsMargins()
            width -= margins.left() + margins.right()
        return max(width, 0)

    def load_values(self) -> None:
        self._loading = True
        information = self.store.snapshot()
        for service_id, (include, edit, update, error) in self.social_rows.items():
            link = information.social_links[service_id]
            include.setChecked(link.enabled_in_socials)
            edit.setText(link.url)
            update.setEnabled(False)
            error.clear()
        self.schedule_edit.setPlainText(information.schedule)
        self.rules_edit.setPlainText(information.rules)
        self.server_info_edit.setPlainText(information.server_info)
        self._loading = False
        self.save_button.setEnabled(False)
        self.status_label.clear()
        self._refresh_preview()

    def _social_changed(self, service_id: str) -> None:
        if self._loading:
            return
        include, edit, update, error = self.social_rows[service_id]
        committed = self.store.snapshot().social_links[service_id]
        update.setEnabled(
            edit.text() != committed.url
            or include.isChecked() != committed.enabled_in_socials
        )
        error.clear()
        error.hide()

    def update_social(self, service_id: str) -> None:
        include, edit, update, error = self.social_rows[service_id]
        try:
            url = normalize_social_url(edit.text())
            if self._publication is not None and self.command_store is not None:
                commands = TwitchCommandTriggerStore(self.command_store.path, RoutineStore(self.command_store.routine_store.path))
                path, checked = self.store.path, include.isChecked()
                expected = self.store._storage.loaded_generation()

                def failed(message: str) -> None:
                    self.setEnabled(True)
                    error.setText(f"Could not update: {message}")
                    error.show()
                    update.setEnabled(True)

                def completed(result) -> None:
                    information, command_snapshot = result
                    self.command_store.adopt_loaded_links(command_snapshot)
                    self.store.adopt_loaded(information)
                    self.setEnabled(True)
                    self._social_saved(service_id)

                if self._publication.start(lambda: commands.publish_social(
                    path, service_id, url, checked, expected=expected,
                ), completed, failed):
                    self.setEnabled(False)
                else:
                    failed("Another profile change is still in progress.")
                return
            if self.command_store is not None:
                self.command_store.commit_social(
                    self.store, service_id, url, include.isChecked()
                )
            else:
                candidate = self.store.snapshot()
                candidate.social_links[service_id] = SocialLink(include.isChecked(), url)
                self.store.save(candidate)
        except (OSError, ValueError) as failure:
            error.setText(f"Could not update: {failure}")
            error.show()
            update.setEnabled(True)
            return
        self._social_saved(service_id)

    def _social_saved(self, service_id: str) -> None:
        _include, edit, update, error = self.social_rows[service_id]
        # Only refresh this row: other social and multiline drafts must survive.
        edit.setText(self.store.snapshot().social_links[service_id].url)
        update.setEnabled(False)
        error.clear()
        error.hide()
        self._refresh_preview()
        self.status_label.setText("Social link updated.")
        self.saved.emit()

    def _values_changed(self, *_args) -> None:
        if self._loading:
            return
        committed = self.store.snapshot()
        self.save_button.setEnabled(any(
            editor.toPlainText() != getattr(committed, field_id)
            for field_id, editor in self._other_editors()
        ))
        self.status_label.setText("Unsaved other information" if self.save_button.isEnabled() else "")

    def _other_editors(self):
        return (
            ("schedule", self.schedule_edit),
            ("rules", self.rules_edit),
            ("server_info", self.server_info_edit),
        )

    def _refresh_preview(self) -> None:
        self.socials_preview_label.setText(
            self.store.build_social_links_message()
            or "Setup Required — update at least one included social link."
        )

    def save_values(self) -> None:
        candidate = self.store.snapshot()
        for field_id, editor in self._other_editors():
            setattr(candidate, field_id, normalize_multiline_text(editor.toPlainText()))
        if (self._publication is not None and self.command_store is not None
                and self._enable_default_id and self.enable_after_saving_check.isChecked()):
            root, default_id = self.store.path.parent.parent, self._enable_default_id
            expected = self.store._storage.loaded_generation()

            def failed(message: str) -> None:
                self.setEnabled(True)
                self.status_label.setText(f"Could not save Channel Information: {message}")

            def completed(result) -> None:
                snapshot, information = result
                enabled = snapshot.adopt(self.command_store.routine_store, command_store=self.command_store)
                self.store.adopt_loaded(information)
                self.setEnabled(True)
                self._finish_save_values(candidate, enabled)

            if self._publication.start(lambda: publish_channel_information(
                root, candidate, default_id, expected=expected,
            ), completed, failed):
                self.setEnabled(False)
            else:
                failed("Another profile change is still in progress.")
            return
        try:
            self.store.save(candidate)
        except (OSError, ValueError) as error:
            self.status_label.setText(f"Could not save Channel Information: {error}")
            return
        enabled = False
        if (
            self._enable_default_id
            and self.enable_after_saving_check.isChecked()
            and self.command_store is not None
        ):
            requirement = self.command_store.setup_requirement(self._enable_default_id)
            if self.store.field_available(requirement):
                try:
                    command = self.command_store.configure_default(self._enable_default_id)
                    self.command_store.set_enabled(command.trigger_id, True)
                    enabled = True
                except (OSError, ValueError) as error:
                    self.status_label.setText(f"Information saved; could not enable command: {error}")
                    self.saved.emit()
                    return
        self._finish_save_values(candidate, enabled)

    def _finish_save_values(self, candidate, enabled: bool) -> None:
        self._loading = True
        for field_id, editor in self._other_editors():
            editor.setPlainText(getattr(candidate, field_id))
        self._loading = False
        self.save_button.setEnabled(False)
        self.status_label.setText(
            "Other information saved and command enabled." if enabled else "Other information saved."
        )
        self.saved.emit()

    def focus_for_command(self, default_id: str) -> None:
        requirement = TwitchCommandTriggerStore.setup_requirement(default_id)
        social_requirement = requirement in {"discord_url", "youtube_url", "socials"}
        self._enable_default_id = default_id if requirement and not social_requirement else ""
        command = self.command_store.default(default_id) if self.command_store else None
        self.enable_after_saving_check.setVisible(
            bool(self._enable_default_id and (command is None or not command.enabled))
        )
        self.enable_after_saving_check.setChecked(False)
        self.enable_after_saving_check.setText(
            f"Configure and enable !{default_id} after saving"
            if command is None
            else f"Enable !{command.name} after saving"
        )
        if requirement.removesuffix("_url") in self.social_rows:
            self.social_rows[requirement.removesuffix("_url")][1].setFocus()
        elif requirement == "socials":
            self.social_rows["discord"][1].setFocus()
        elif requirement == "schedule":
            self.schedule_edit.setFocus()
        elif requirement == "rules":
            self.rules_edit.setFocus()
        elif requirement == "server_info":
            self.server_info_edit.setFocus()
