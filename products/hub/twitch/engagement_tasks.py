"""Automation adapters for Twitch's poll and prediction service."""
from __future__ import annotations

from functools import partial

from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, QRunnable, QThread, QThreadPool, Qt, Signal

from products.hub.automation.cancellation import current_cancellation
from products.hub.automation.models import TaskExecutionResult
from products.hub.automation.variable_registry import PLACEHOLDER_PATTERN, render_placeholders
from products.hub.twitch.engagement import ENGAGEMENT_OUTPUTS, ENGAGEMENT_TASKS, EngagementError, engagement_outputs


class _Completion(QObject):
    finished = Signal(object)


class _EngagementWorker(QRunnable):
    def __init__(self, operation):
        super().__init__()
        self.operation = operation
        self.completion = _Completion()

    def run(self):
        try:
            result = self.operation()
        except Exception as error:
            result = error
        self.completion.finished.emit(result)


def _off_gui(operation):
    application = QCoreApplication.instance()
    if application is None or application.thread() != QThread.currentThread():
        return operation()
    loop = QEventLoop()
    worker = _EngagementWorker(operation)
    response = []

    def finish(value):
        response.append(value)
        loop.quit()

    worker.completion.finished.connect(finish, Qt.ConnectionType.QueuedConnection)
    QThreadPool.globalInstance().start(worker)
    loop.exec()
    if not response:
        raise EngagementError("Twitch request completion could not be verified. Check Twitch before retrying.", "unknown")
    if isinstance(response[0], Exception):
        raise response[0]
    return response[0]


class TwitchEngagementTask:
    def __init__(self, service, task_type, variable_resolver):
        self.service = service
        self.task_type = task_type
        self.variable_resolver = variable_resolver

    def _resolve(self, template, context):
        values = dict(context)
        if self.variable_resolver is not None:
            values.update(self.variable_resolver(template, context))
        value = render_placeholders(template, values).strip()
        if PLACEHOLDER_PATTERN.search(value) or value in {"—", "--"}:
            raise EngagementError("A Twitch task input contains an unavailable Variable.")
        return value

    def _inputs(self, family, action, task, context):
        values = dict(task.config)
        if action == "create":
            list_key = "choices" if family == "poll" else "outcomes"
            configured = values.get(list_key, "")
            lines = configured.splitlines() if isinstance(configured, str) else configured
            if not isinstance(lines, (list, tuple)) or any(not isinstance(line, str) for line in lines):
                raise EngagementError("Enter an ordered list with one title per line.")
            values[list_key] = [self._resolve(line, context) for line in lines if line.strip()]
            keys = ["title", "duration" if family == "poll" else "prediction_window"]
            if family == "poll" and values.get("channel_points_voting_enabled") is True:
                keys.append("channel_points_per_vote")
        else:
            keys = ["identifier"] if values.get("mode") == "id" else []
            if action == "resolve":
                keys.append("winner")
        for key in keys:
            if key in values:
                values[key] = self._resolve(str(values[key]), context)
        return values

    def execute(self, task, trigger):
        label, family, action = ENGAGEMENT_TASKS[self.task_type]
        context = trigger.context
        if not isinstance(context, dict):
            return TaskExecutionResult(task.task_id, task.task_type, False, "Twitch task requires a routine execution context.")
        input_context = dict(context)
        for name in ENGAGEMENT_OUTPUTS[self.task_type]:
            context.pop(f"automation.{name}", None)
        status_key = f"automation.{family}_lookup_status"
        cancellation = current_cancellation()
        try:
            values = self._inputs(family, action, task, input_context)
            record = _off_gui(partial(self.service.engagement.execute, family, action, values, cancellation=cancellation))
            outputs = engagement_outputs(family, record)
        except EngagementError as error:
            context[status_key] = error.status
            return TaskExecutionResult(task.task_id, task.task_type, False, str(error))
        except (AttributeError, KeyError, TypeError, ValueError, RuntimeError):
            context[status_key] = "error"
            return TaskExecutionResult(task.task_id, task.task_type, False, "Twitch task could not verify its result. Check Twitch before retrying a write.")
        context.update({f"automation.{family}_{key}": value for key, value in outputs.items()})
        return TaskExecutionResult(task.task_id, task.task_type, True, f"{label}: {record['status']}.")
