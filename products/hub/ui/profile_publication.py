from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QThreadPool, QTimer, Qt, Signal, Slot

from products.hub.ui.backup_dialogs import BackupJob


class ProfilePublication(QObject):
    """Own one durable UI job and defer window close until it has settled."""

    busy_changed = Signal(bool)
    worker_failed = Signal()

    def __init__(self, close_window: Callable[[], None], parent: QObject) -> None:
        super().__init__(parent)
        self._close_window = close_window
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._job: BackupJob | None = None
        self._closing = False
        self._settling = False

    @property
    def busy(self) -> bool:
        return self._job is not None or self._settling

    def start(self, operation, completed, failed, *, adopt=None) -> bool:
        if self.busy or self._closing:
            return False
        self._completed = completed
        self._failed = failed
        self._adopt = adopt
        job = self._job = BackupJob(operation)
        job.signals.completed.connect(self._succeeded, Qt.ConnectionType.QueuedConnection)
        job.signals.failed.connect(self._failure, Qt.ConnectionType.QueuedConnection)
        self.busy_changed.emit(True)
        self._pool.start(job)
        return True

    def defer_close(self) -> bool:
        if not self.busy:
            return False
        self._closing = True
        return True

    def finish_after_event_loop(self) -> None:
        """Keep ownership if the application quits without a window close event."""
        self._pool.waitForDone()
        if self._job is not None:
            # The worker is done but Qt may not have delivered its result.
            # Apply the matching cache handoff, without UI completion actions.
            self._closing = True
            QCoreApplication.sendPostedEvents(self, QEvent.Type.MetaCall)

    @Slot(object)
    def _succeeded(self, result) -> None:
        if self._adopt is not None:
            try:
                result = self._adopt(result)
            except Exception as error:
                self._failure(str(error) or type(error).__name__)
                return
        self._finish(self._completed, result)

    @Slot(str)
    def _failure(self, message: str) -> None:
        self.worker_failed.emit()
        self._finish(self._failed, message)

    def _finish(self, callback, result) -> None:
        self._job = None
        self._completed = self._failed = None
        self._adopt = None
        self._settling = True
        try:
            # No modal dialog or widget refresh is needed on a deferred close.
            if not self._closing:
                callback(result)
        finally:
            self._settling = False
            if self._closing:
                QTimer.singleShot(0, self, self._close_window)
            else:
                self.busy_changed.emit(False)
