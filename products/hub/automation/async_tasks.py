"""Owner-thread continuation of Automation tasks with worker-only I/O."""
from __future__ import annotations

from collections import deque
from collections.abc import Callable
from contextvars import copy_context
from dataclasses import dataclass
from inspect import isawaitable
from itertools import count

from PySide6.QtCore import QEventLoop, QObject, QRunnable, QThread, QThreadPool, Qt, Signal, Slot

from products.hub.automation.cancellation import current_cancellation


class TaskOperationCancelled(Exception):
    """No task result should be applied for this operation."""


@dataclass(frozen=True)
class TaskOperation:
    """Only work runs off-thread; it must not touch Qt or the execution context."""

    work: Callable[[], object]

    def __await__(self):
        return (yield self)


async def task_result(value):
    """Accept a synchronous result or the same executor's resumable result."""
    return await value if isawaitable(value) else value


class _Completion(QObject):
    arrived = Signal(int, object, object)


class _Worker(QRunnable):
    def __init__(self, ticket, operation, cancellation):
        super().__init__()
        self.ticket = ticket
        self.operation = operation
        self.cancellation = cancellation
        self.completion = _Completion()

    def run(self):
        value = error = None
        try:
            if self.cancellation is not None and self.cancellation.cancelled:
                raise TaskOperationCancelled()
            value = self.operation.work()
        except Exception as exc:
            error = exc
        self.completion.arrived.emit(self.ticket, value, error)


class TaskDispatcher(QObject):
    """Own operation tickets and resume continuations on the Qt GUI thread."""

    cancellation_requested = Signal(int)

    def __init__(self, parent=None, *, worker_limit=2, defer_delivery: Callable[[], bool] | None = None):
        if not QThread.isMainThread():
            raise RuntimeError("Automation task dispatchers must be created on the Qt GUI thread.")
        super().__init__(parent)
        self._limit = worker_limit
        self._tickets = count(1)
        self._pending = deque()
        self._active = set()
        self._waiting = {}
        self._parked = {}
        self._defer_delivery = defer_delivery or (lambda: False)
        self._stopped = False
        self.cancellation_requested.connect(self._cancel, Qt.ConnectionType.QueuedConnection)

    def is_owner(self):
        # Ask Qt directly instead of creating Python wrappers for its borrowed
        # thread objects. Collecting such a wrapper has destroyed the live GUI
        # QThread on Windows, leaving later event loops with no thread object.
        return QThread.isMainThread()

    def begin(self, execution, finish):
        if not self.is_owner():
            execution.close()
            raise RuntimeError("Automation continuations must start on the dispatcher owner thread.")
        context = copy_context()

        def advance(value=None, error=None):
            try:
                operation = context.run(execution.throw, error) if error is not None else context.run(execution.send, value)
            except StopIteration as done:
                finish(done.value, None)
                return
            except Exception as exc:
                finish(None, exc)
                return
            cancellation = context.run(current_cancellation)
            self._submit(operation, cancellation, advance)

        advance()

    def _submit(self, operation, cancellation, resume):
        if self._stopped or (cancellation is not None and cancellation.cancelled):
            resume(None, TaskOperationCancelled())
            return
        ticket = next(self._tickets)
        remove = None
        if cancellation is not None:
            remove = cancellation.add_callback(lambda _: self.cancellation_requested.emit(ticket))
        self._waiting[ticket] = (resume, remove, cancellation)
        self._pending.append((ticket, operation))
        self._pump()

    def _pump(self):
        while (self._pending and not self._stopped and not self._defer_delivery()
               and len(self._active) < self._limit):
            ticket, operation = self._pending.popleft()
            waiting = self._waiting.get(ticket)
            if waiting is None:
                continue
            if waiting[2] is not None and waiting[2].cancelled:
                self._cancel(ticket)
                continue
            self._active.add(ticket)
            worker = _Worker(ticket, operation, waiting[2])
            worker.completion.arrived.connect(self._finish, Qt.ConnectionType.QueuedConnection)
            QThreadPool.globalInstance().start(worker)

    def _deliver(self, ticket, value, error):
        if ticket in self._waiting and not self._stopped and self._defer_delivery():
            # Advancing the coroutine can immediately run a store-backed task.
            # Retain its result, not a GUI-thread wait on the profile worker.
            self._parked[ticket] = (value, error)
            return
        self._parked.pop(ticket, None)
        waiting = self._waiting.pop(ticket, None)
        if waiting is None:
            return
        resume, remove, cancellation = waiting
        if remove is not None:
            remove()
        if self._stopped or (cancellation is not None and cancellation.cancelled):
            value, error = None, TaskOperationCancelled()
        resume(value, error)

    def resume_delivery(self):
        """Called on the owner after publication and its cache handoff settle."""
        for ticket in tuple(self._parked):
            result = self._parked.get(ticket)
            if result is not None:
                self._deliver(ticket, *result)
        self._pump()

    @Slot(int)
    def _cancel(self, ticket):
        self._pending = deque(entry for entry in self._pending if entry[0] != ticket)
        self._deliver(ticket, None, TaskOperationCancelled())

    @Slot(int, object, object)
    def _finish(self, ticket, value, error):
        if ticket not in self._active:
            return
        self._active.remove(ticket)
        self._deliver(ticket, value, error)
        self._pump()

    def retire_waiters(self):
        """Cancel existing continuations without releasing in-flight worker slots."""
        self._pending.clear()
        for ticket in tuple(self._waiting):
            self._cancel(ticket)

    def shutdown(self):
        self._stopped = True
        self.retire_waiters()


def run_task_execution(execution, dispatcher=None):
    """Retain the immediate-result contract for legacy callers and non-Qt tests."""
    if dispatcher is not None and dispatcher.is_owner():
        response = []
        loop = QEventLoop()

        def finish(value, error):
            response.append((value, error))
            loop.quit()

        dispatcher.begin(execution, finish)
        if not response:
            loop.exec()
        if not response:
            raise TaskOperationCancelled()
        value, error = response[0]
        if error is not None:
            raise error
        return value

    value = error = None
    while True:
        try:
            operation = execution.throw(error) if error is not None else execution.send(value)
        except StopIteration as done:
            return done.value
        try:
            cancellation = current_cancellation()
            if cancellation is not None and cancellation.cancelled:
                raise TaskOperationCancelled()
            value, error = operation.work(), None
        except Exception as exc:
            value, error = None, exc
