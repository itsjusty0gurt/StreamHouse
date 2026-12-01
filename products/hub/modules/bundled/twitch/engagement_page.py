"""Twitch-owned, transient engagement workspace."""
from datetime import datetime, timezone
from functools import partial
from math import ceil

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGridLayout, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
    QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from products.hub.automation.cancellation import AutomationCancellation
from products.hub.twitch.auth import TwitchAuthState
from products.hub.twitch.engagement import EngagementError
from products.hub.twitch.engagement_view import (
    ENGAGEMENT_EVENTS, FAMILIES, apply_engagement_event, engagement_view,
)
from products.hub.twitch.general_actions import TwitchActionError
from products.hub.twitch.models import TwitchEventTransport
from products.hub.ui.page_header import PageHeader
from shared.streamhouse_runtime.logger import Logger


_TITLES = {"poll": "Polls", "prediction": "Predictions", "hype_train": "Hype Train"}
_CONTROLS = {
    "poll": (("create", "Create Poll"), ("end", "End Poll"), ("archive", "Archive Poll")),
    "prediction": (
        ("create", "Create Prediction"), ("lock", "Lock"),
        ("resolve", "Resolve…"), ("cancel", "Cancel Prediction"),
    ),
    "hype_train": (),
}


def _load(service, family, token):
    if family == "hype_train":
        return service.general_actions.hype_train_snapshot(token.user_id, token)
    # Helix sorts both lists by descending start time and allows only one ongoing item.
    try:
        return service.engagement.execute(family, "get", {"mode": "latest"}, expected_token=token)
    except EngagementError as error:
        if error.status == "not_found":
            return None
        raise


class _JobSignals(QObject):
    completed = Signal(int, object, object)


class _Job(QRunnable):
    def __init__(self, number, operation):
        super().__init__()
        self.number, self.operation = number, operation
        self.signals = _JobSignals()

    @Slot()
    def run(self):
        try:
            result = self.operation()
        except (EngagementError, TwitchActionError) as error:
            self.signals.completed.emit(self.number, None, error)
        except Exception as error:
            Logger.warning(f"Twitch engagement worker failed ({type(error).__name__}).", source="TWITCH")
            self.signals.completed.emit(
                self.number, None,
                EngagementError("Could not verify the Twitch request. Check Twitch before retrying.", "unknown"),
            )
        else:
            self.signals.completed.emit(self.number, result, None)


def _label(text=""):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def _amount(value):
    return f"{value:,}" if value is not None else "—"


class _Section(QWidget):
    def __init__(self, family, parent):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.addWidget(_label(_TITLES[family]))
        self.status = _label()
        self.notice = _label()
        self.title = _label()
        self.clock = _label()
        self.results = _label()
        self.results.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        for widget in (self.status, self.notice, self.title, self.clock, self.progress, self.results):
            layout.addWidget(widget)
        self.winner = QComboBox()
        self.winner_options = None
        self.winner.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.winner.setAccessibleName("Winning outcome")
        self.winner.setVisible(family == "prediction")
        layout.addWidget(self.winner)
        actions = QGridLayout()
        self.buttons = {}
        for index, (action, title) in enumerate(_CONTROLS[family]):
            button = self.buttons[action] = QPushButton(title)
            actions.addWidget(button, index // 2, index % 2)
        layout.addLayout(actions)
        layout.addStretch()


class _CreateDialog(QDialog):
    def __init__(self, family, parent):
        super().__init__(parent)
        poll = self.poll = family == "poll"
        self.setWindowTitle("Create Poll" if poll else "Create Prediction")
        form = QFormLayout(self)
        self.title = QLineEdit()
        self.title.setMaxLength(60 if poll else 45)
        self.options = QPlainTextEdit()
        self.options.setPlaceholderText("One choice per line" if poll else "One outcome per line")
        self.duration = QSpinBox()
        self.duration.setRange(15 if poll else 1, 1800)
        self.duration.setValue(60)
        self.duration.setSuffix(" seconds")
        form.addRow("Title", self.title)
        form.addRow("Choices (2–5)" if poll else "Outcomes (2–10)", self.options)
        form.addRow("Voting duration" if poll else "Prediction window", self.duration)
        if poll:
            self.points = QSpinBox()
            self.points.setRange(0, 1_000_000)
            self.points.setSpecialValueText("Disabled")
            form.addRow("Channel Points per extra vote", self.points)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Create on Twitch")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def values(self):
        lines = [line.strip() for line in self.options.toPlainText().splitlines() if line.strip()]
        if self.poll:
            return dict(
                title=self.title.text(), choices=lines, duration=self.duration.value(),
                channel_points_voting_enabled=self.points.value() > 0,
                channel_points_per_vote=self.points.value(),
            )
        return dict(title=self.title.text(), outcomes=lines, prediction_window=self.duration.value())


class TwitchEngagementPage(QWidget):
    def __init__(self, service, auth, parent=None, *, thread_pool=None, now=None):
        super().__init__(parent)
        self._service, self._auth = service, auth
        self._pool = thread_pool if thread_pool is not None else QThreadPool.globalInstance()
        self._now = now or partial(datetime.now, timezone.utc)
        self._closed = False
        self._token = None
        self._generation = 0
        self._serial = 0
        self._jobs = {}
        self._requests = {}
        self._writes = set()
        self._uncertain = set()
        self._queued_refresh = set()
        self._views = {}
        self._messages = {}
        self._ready = set()
        self._revision = dict.fromkeys(FAMILIES, 0)
        self._expired = {}
        layout = QVBoxLayout(self)
        header = PageHeader("Engagement", "Manage polls and predictions, and follow Hype Train progress.", self)
        self.refresh_button = QPushButton("Refresh from Twitch")
        self.refresh_button.clicked.connect(self.refresh)
        header.add_action(self.refresh_button)
        layout.addWidget(header)
        self.tabs = QTabWidget()
        self.sections = {}
        for family in FAMILIES:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            section = self.sections[family] = _Section(family, scroll)
            for action, button in section.buttons.items():
                button.clicked.connect(partial(self._clicked, family, action))
            if family == "prediction":
                section.winner.currentIndexChanged.connect(self._update_prediction_controls)
            scroll.setWidget(section)
            self.tabs.addTab(scroll, _TITLES[family])
        layout.addWidget(self.tabs)
        self._clock = QTimer(self)
        self._clock.setInterval(1000)
        self._clock.timeout.connect(self._tick)
        self.session_changed()
        for family in FAMILIES:
            self._render(family)

    def _current_token(self):
        if self._auth.state is TwitchAuthState.SIGNED_IN:
            token = self._service.engagement_token()
            if token is not None and token.user_id and token.access_token:
                return token
        return None

    def _access(self, family, write=False):
        if self._token is None:
            return False
        scopes = self._token.scopes
        if family == "hype_train":
            return not write and "channel:read:hype_train" in scopes
        return f"channel:manage:{family}s" in scopes or (not write and f"channel:read:{family}s" in scopes)

    def session_changed(self):
        if self._closed:
            return
        token = self._current_token()
        if token is not self._token:
            for _, _, _, cancel in self._jobs.values():
                if cancel is not None:
                    cancel.cancel("The broadcaster session changed.")
            self._token = token
            self._generation += 1
            self._requests.clear()
            self._queued_refresh.clear()
            self._views.clear()
            self._ready.clear()
            self._messages.clear()
            self._expired.clear()
            for family in FAMILIES:
                self._render(family)
            if self.isVisible():
                self._reconcile()

    def connection_changed(self, connected):
        if self._closed:
            return
        self.session_changed()
        if connected and self.isVisible():
            self._reconcile()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._closed:
            self.session_changed()
            self._reconcile()
            self._clock.start()

    def hideEvent(self, event):
        self._clock.stop()
        super().hideEvent(event)

    def shutdown(self):
        self._closed = True
        self._clock.stop()
        for _, _, _, cancel in self._jobs.values():
            if cancel is not None:
                cancel.cancel("Hub is shutting down.")

    @Slot()
    def refresh(self):
        self.session_changed()
        for family in FAMILIES:
            self._read(family, manual=True)

    def _reconcile(self):
        for family in FAMILIES:
            self._read(family)

    def _read(self, family, *, manual=False):
        if self._closed or not self._access(family):
            return
        if family in self._requests:
            if manual:
                self._queued_refresh.add(family)
            return
        self._start(family, partial(_load, self._service, family, self._token), manual=manual)

    def _start(self, family, operation, *, cancel=None, manual=False):
        self._serial += 1
        number = self._serial
        key = (self._token.user_id, family)
        job = _Job(number, operation)
        self._jobs[number] = (job, (key, self._generation, self._revision[family]), manual, cancel)
        self._requests[family] = number
        if cancel is not None:
            self._writes.add(key)
        self._messages.pop(family, None)
        job.signals.completed.connect(self._completed, Qt.ConnectionType.QueuedConnection)
        self._render(family)
        self._pool.start(job)

    @Slot(int, object, object)
    def _completed(self, number, raw, error):
        _, (key, generation, revision), manual, cancel = self._jobs.pop(number)
        _, family = key
        if cancel is not None:
            self._writes.discard(key)
            if error is not None and error.status in {"unknown", "invalid_response"}:
                self._uncertain.add(key)
        if self._closed:
            return
        self.session_changed()
        if generation != self._generation or self._requests.get(family) != number:
            if cancel is not None and self._token is not None and self._token.user_id == key[0]:
                self._render(family)
                self._read(family)
            return
        self._requests.pop(family)
        newer_event = revision != self._revision[family]
        view = engagement_view(family, raw)
        if raw is not None and view is None:
            error = EngagementError("Twitch returned unusable engagement data.", "invalid_response")
            if cancel is not None:
                self._uncertain.add(key)
        if error is not None:
            self._messages[family] = str(error)
            if cancel is None and not newer_event:
                self._ready.discard(family)
        elif not newer_event:
            previous = self._views.get(family)
            if raw is None and family == "hype_train" and previous and previous.status == "ENDED":
                view = previous
            if previous and view and (previous.identifier == view.identifier or (
                cancel is None and previous.started is not None and view.started is not None
            )):
                view = apply_engagement_event(previous, view)
            self._views[family] = view
            self._ready.add(family)
        if error is None and manual:
            self._uncertain.discard(key)
        self._render(family)
        queued = family in self._queued_refresh
        if queued:
            self._queued_refresh.discard(family)
        if queued or (newer_event and cancel is not None and error is None):
            self._read(family, manual=queued)

    def observe_event(self, event):
        if self._closed or event.transport is not TwitchEventTransport.WEBSOCKET:
            return
        kind = ENGAGEMENT_EVENTS.get(event.subscription_type)
        if kind is None:
            return
        self.session_changed()
        family, phase = kind
        if not self._access(family) or event.broadcaster_user_id != self._token.user_id:
            return
        raw = event.payload.get("event")
        if not isinstance(raw, dict) or raw.get("broadcaster_user_id") != self._token.user_id:
            return
        update = engagement_view(family, raw, phase)
        if update is None:
            if self.isVisible() and phase != "progress":
                self._read(family)
            return
        previous = self._views.get(family)
        view = apply_engagement_event(previous, update)
        if view != previous:
            self._views[family] = view
            self._revision[family] += 1
            self._ready.add(family)
            if (self._token.user_id, family) not in self._uncertain:
                self._messages.pop(family, None)
            self._render(family)

    def _can(self, family, action):
        if (
            self._closed or self._token is None or self._current_token() is not self._token
            or not self._access(family, write=True)
            or family not in self._ready or family in self._requests
            or (self._token.user_id, family) in self._writes | self._uncertain
        ):
            return False
        view = self._views.get(family)
        state = view.status if view else ""
        if action == "create":
            return state not in {"ACTIVE", "LOCKED"}
        return state in {
            "end": {"ACTIVE"}, "archive": {"ACTIVE", "COMPLETED", "TERMINATED"},
            "lock": {"ACTIVE"}, "resolve": {"ACTIVE", "LOCKED"}, "cancel": {"ACTIVE", "LOCKED"},
        }.get(action, set())

    @Slot()
    def _update_prediction_controls(self):
        section = self.sections["prediction"]
        section.buttons["resolve"].setEnabled(self._can("prediction", "resolve") and bool(section.winner.currentData()))

    def _clicked(self, family, action):
        self.session_changed()
        if not self._can(family, action):
            return
        token, view = self._token, self._views.get(family)
        if action == "create":
            dialog = _CreateDialog(family, self)
            try:
                if dialog.exec() != QDialog.DialogCode.Accepted:
                    return
                values = dialog.values()
            finally:
                dialog.deleteLater()
        else:
            if view is None:
                return
            values = {"mode": "id", "identifier": view.identifier}
            title = view.title
            verb = self.sections[family].buttons[action].text().rstrip("…")
            if action == "resolve":
                winner = self.sections[family].winner.currentData()
                if not winner:
                    return
                values["winner"] = winner
                title += f" — winning outcome: {self.sections[family].winner.currentText()}"
            if action == "archive":
                values["end_status"] = "ARCHIVED"
            confirm = QMessageBox(QMessageBox.Icon.Question, "Confirm Twitch action", "", parent=self)
            confirm.setTextFormat(Qt.TextFormat.PlainText)
            confirm.setText(f"{verb}: {title}\n\nThis changes the live state on Twitch.")
            confirm.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            confirm.setDefaultButton(QMessageBox.StandardButton.No)
            try:
                if confirm.exec() != QMessageBox.StandardButton.Yes:
                    return
            finally:
                confirm.deleteLater()
        current = self._views.get(family)
        if (
            token is not self._token or not self._can(family, action)
            or (current.identifier if current else "") != (view.identifier if view else "")
            or (action == "resolve" and not any(row.identifier == values["winner"] for row in current.rows))
        ):
            return
        cancel = AutomationCancellation()
        operation = partial(
            self._service.engagement.execute, family, "end" if action == "archive" else action,
            values, cancellation=cancel, expected_token=token,
        )
        self._start(family, operation, cancel=cancel)

    def _tick(self):
        self.session_changed()
        for family in FAMILIES:
            self._update_clock(family, reconcile=True)

    def _update_clock(self, family, *, reconcile=False):
        section = self.sections[family]
        view = self._views.get(family)
        if not view or view.status != "ACTIVE":
            section.clock.clear()
            return
        if view.deadline is None:
            section.clock.setText("Time remaining unavailable.")
            return
        remaining = max(0, ceil((view.deadline - self._now()).total_seconds()))
        label = "Locks in" if family == "prediction" else "Time remaining"
        section.clock.setText(f"{label}: {remaining // 60}:{remaining % 60:02d}" if remaining
                              else "Scheduled time elapsed; awaiting Twitch confirmation.")
        if reconcile and not remaining:
            key = (view.identifier, view.deadline)
            if self._expired.get(family) != key:
                self._expired[family] = key
                self._read(family)

    def _render(self, family):
        section = self.sections[family]
        self.refresh_button.setEnabled(any(self._access(kind) for kind in FAMILIES))
        view = self._views.get(family)
        if not self._access(family):
            status = "Sign in with the Twitch broadcaster account." if self._token is None else (
                f"Unavailable: authorize {_TITLES[family]} access in Twitch → Account."
            )
        elif family in self._requests:
            status = "Working with Twitch…"
        elif family not in self._ready:
            status = "Twitch state unavailable. Refresh to check again."
        elif view is None:
            status = f"No {'active Hype Train' if family == 'hype_train' else family + ' found'}."
        else:
            status = view.status.replace("_", " ").title()
        section.status.setText(status)
        uncertain = self._token is not None and (self._token.user_id, family) in self._uncertain
        notice = self._messages.get(family, "")
        if uncertain:
            notice += " Check Twitch and select Refresh before trying another action."
        elif self._access(family) and family != "hype_train" and not self._access(family, write=True):
            notice += " Read-only: management permission is not granted."
        section.notice.setText(notice.strip())
        section.notice.setVisible(bool(notice.strip()))
        section.title.setText(view.title if view else "")
        section.progress.hide()
        rows = []
        if view and family == "hype_train":
            rows.append(f"Level {_amount(view.level)} · Progress {_amount(view.progress)} / {_amount(view.goal)} · Total {_amount(view.total)}")
            if view.progress is not None and view.goal:
                section.progress.setValue(min(100, view.progress * 100 // view.goal))
                section.progress.show()
            rows.extend(f"{row.title}: {_amount(row.count)} contributed" for row in view.rows)
        elif view:
            counts_known = all(row.count is not None for row in view.rows)
            total = sum(row.count for row in view.rows) if counts_known else 0
            if family == "poll":
                rows.append(f"Total votes: {_amount(total if counts_known else None)}")
                for row in view.rows:
                    share = f" ({row.count * 100 / total:.0f}%)" if counts_known and total else ""
                    rows.append(f"{row.title}: {_amount(row.count)} votes{share} · {_amount(row.points)} Channel Point votes")
                if counts_known and total and view.status in {"COMPLETED", "TERMINATED", "ARCHIVED"}:
                    highest = max(row.count for row in view.rows)
                    leaders = [row.title for row in view.rows if row.count == highest]
                    rows.append(("Winner: " if len(leaders) == 1 else "Tie: ") + ", ".join(leaders))
            else:
                if all(row.points is not None for row in view.rows):
                    rows.append(f"Total Channel Points: {_amount(sum(row.points for row in view.rows))}")
                rows.extend(f"{row.title}: {_amount(row.points)} Channel Points · {_amount(row.count)} participants"
                            for row in view.rows)
                winner = next((row.title for row in view.rows if row.identifier == view.winner), "")
                if view.status == "RESOLVED":
                    rows.append(f"Winner: {winner or 'Not supplied by Twitch'}")
                elif view.status == "CANCELED":
                    rows.append("Twitch cancelled this prediction.")
        section.results.setText("\n".join(rows))
        if family == "prediction":
            options = tuple((row.title, row.identifier) for row in view.rows) if view else ()
            key = (view.identifier if view else "", options)
            if section.winner_options != key:
                section.winner.clear()
                section.winner.addItem("Choose winning outcome…", "")
                for title, identifier in options:
                    section.winner.addItem(title, identifier)
                section.winner_options = key
            section.winner.setEnabled(self._can(family, "resolve"))
        for action, button in section.buttons.items():
            button.setEnabled(self._can(family, action) and (
                action != "resolve" or bool(section.winner.currentData())
            ))
        self._update_clock(family)
