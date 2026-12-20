from threading import Event
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEventLoop, QThread, QTimer
from PySide6.QtWidgets import QApplication

from products.hub.automation.async_tasks import TaskDispatcher
from products.hub.automation.custom_variables import CustomVariableStore
from products.hub.automation.logic_tasks import register_logic_tasks
from products.hub.automation.models import TaskDefinition, TaskExecutionResult, TriggerEvent
from products.hub.automation.queues import AutomationQueueManager, AutomationQueueStore
from products.hub.automation.routines import RoutineStore
from products.hub.automation.service import AutomationService
from products.hub.automation.tasks import TaskRegistry
from products.hub.automation.variable_tasks import RunRoutineTask
from products.hub.twitch.auth import TwitchToken
from products.hub.twitch.service import TwitchService
from products.hub.twitch.tasks import GetStreamInformationTask, TwitchUserReadTask


def until(predicate):
    if not predicate():
        loop = QEventLoop()
        check = QTimer()
        check.timeout.connect(lambda: loop.quit() if predicate() else None)
        check.start(5)
        deadline = QTimer()
        deadline.setSingleShot(True)
        deadline.timeout.connect(loop.quit)
        deadline.start(2000)
        loop.exec()
    assert predicate(), "Timed out waiting for an Automation transition"


@pytest.fixture
def runtime(tmp_path):
    app = QApplication.instance() or QApplication([])
    dispatcher = TaskDispatcher(worker_limit=1)
    queues = AutomationQueueStore(tmp_path / "queues.json")
    store = RoutineStore(tmp_path / "routines.json")
    manager = AutomationQueueManager(queues)
    registry = TaskRegistry()
    service = AutomationService(
        store, registry, CustomVariableStore(tmp_path / "variables.json"), manager,
        task_dispatcher=dispatcher,
    )
    register_logic_tasks(registry, service)
    registry.register(RunRoutineTask(service.run_nested_resumable))
    yield app, dispatcher, queues, store, manager, registry, service
    dispatcher.shutdown()
    until(lambda: not dispatcher._active)


class Capture:
    task_type = "test.capture"

    def __init__(self):
        self.results = []

    def execute(self, task, trigger):
        self.results.append((task.name, trigger.context.get("automation.stream_status"),
                             QThread.isMainThread()))
        return TaskExecutionResult(task.task_id, task.task_type, True, "")


@pytest.mark.parametrize("retire", [None, "cancel", "shutdown"])
def test_publication_holds_worker_results_until_owner_can_resume(runtime, retire):
    _, dispatcher, queues, store, manager, registry, service = runtime
    started, release = Event(), Event()
    busy = [False]
    dispatcher._defer_delivery = lambda: busy[0]
    outcomes = []
    capture = Capture()
    registry.register(capture)

    def read():
        started.set()
        assert release.wait(3)
        return {"id": "fixture"}

    registry.register(GetStreamInformationTask(Mock(prepare_stream_information=lambda: (read, lambda: True))))
    queue = queues.add("Read")
    routine = store.add("Read", trigger_id="fixture", queue_id=queue.queue_id)
    store.add_task(routine.routine_id, task_type="twitch.get_stream_information", name="Read")
    store.add_task(routine.routine_id, task_type=capture.task_type, name="After read")
    try:
        service.publish_trigger(TriggerEvent("fixture", "test", "fixture", {}), defer=True)
        service.process_queues(on_completed=outcomes.append)
        until(started.is_set)
        ticket, = dispatcher._active
        busy[0] = True
        if retire == "cancel":
            manager.cancel_current(queue.queue_id)
        release.set()
        until(lambda: not dispatcher._active)
        assert not capture.results and not outcomes
        assert queue.queue_id in manager.current
        busy[0] = False  # publication worker and owner-side cache adoption have settled
        if retire == "shutdown":
            dispatcher.shutdown()
        else:
            dispatcher.resume_delivery()
        assert len(outcomes) == 1
        assert outcomes[0].routine_results[0].cancelled == bool(retire)
        assert not manager.current
        assert capture.results == ([] if retire else [("After read", "live", True)])
        dispatcher._finish(ticket, {"id": "duplicate"}, None)
        dispatcher.resume_delivery()
        assert len(outcomes) == 1
    finally:
        busy[0] = False
        release.set()


def test_queue_resumes_same_routine_and_context_after_other_queue_and_edit(runtime):
    _, dispatcher, queues, store, manager, registry, service = runtime
    queue, other = queues.add("Read queue"), queues.add("Independent")
    started, release = Event(), Event()
    outcome = []
    capture = Capture()
    registry.register(capture)

    def read():
        assert not QThread.isMainThread()
        assert not dispatcher.is_owner()
        started.set()
        assert release.wait(3)
        return {"id": "fixture", "title": "Live"}

    registry.register(GetStreamInformationTask(Mock(prepare_stream_information=lambda: (read, lambda: True))))
    routine = store.add("Root", trigger_id="test.root", queue_id=queue.queue_id)
    nested = store.add("Read child")
    store.add_task(nested.routine_id, task_type="twitch.get_stream_information", name="Read")
    store.add_task(routine.routine_id, task_type="core.run_routine", name="Nested",
                   config={"routine_id": nested.routine_id})
    condition = store.add_task(
        routine.routine_id, task_type="core.if", name="Inspect",
        config={"left": "{automation.stream_status}", "operator": "equals", "right": "live"},
        then_tasks=[TaskDefinition("then", capture.task_type, "Original")],
        else_tasks=[TaskDefinition("else", capture.task_type, "Wrong branch")],
    )
    independent = store.add("Independent", trigger_id="test.other", queue_id=other.queue_id)
    store.add_task(independent.routine_id, task_type=capture.task_type, name="Independent")

    def fire(trigger_id):
        service.publish_trigger(TriggerEvent(trigger_id, "test", "fixture", {}), defer=True)

    try:
        assert dispatcher.is_owner()
        fire("test.root")
        service.process_queues(max_items=1, on_completed=outcome.append)
        until(started.is_set)
        tick = []
        QTimer.singleShot(0, lambda: tick.append(True))
        fire("test.root")
        fire("test.other")
        service.process_queues(on_completed=outcome.append)
        until(lambda: bool(tick))
        assert capture.results == [("Independent", None, True)]
        assert queue.queue_id in manager.current
        assert len(manager.pending[queue.queue_id]) == 1
        store.update_task(routine.routine_id, condition.task_id, enabled=False)
        release.set()
        until(lambda: len(outcome) == 2)
        assert capture.results[-1] == ("Original", "live", True)
        assert outcome[-1].succeeded
        assert queue.queue_id not in manager.current
        assert len(manager.pending[queue.queue_id]) == 1
    finally:
        release.set()


@pytest.mark.parametrize("retire", ["cancel", "shutdown", "account"])
def test_retired_stream_result_cannot_resume_or_complete_twice(runtime, retire):
    _, dispatcher, queues, store, manager, registry, service = runtime
    started, release = Event(), Event()
    session = ["original"]
    outcomes = []
    capture = Capture()
    registry.register(capture)

    def read():
        started.set()
        assert release.wait(3)
        return {"id": "obsolete"}

    registry.register(GetStreamInformationTask(Mock(
        prepare_stream_information=lambda: (read, lambda: session == ["original"]),
    )))
    queue, other = queues.add("First"), queues.add("Second")
    for selected in (queue, other):
        routine = store.add(selected.name, trigger_id=selected.queue_id, queue_id=selected.queue_id)
        store.add_task(routine.routine_id, task_type="twitch.get_stream_information", name="Read")
        store.add_task(routine.routine_id, task_type=capture.task_type, name="Must not run")

    try:
        service.publish_trigger(TriggerEvent(queue.queue_id, "test", "fixture", {}), defer=True)
        service.process_queues(on_completed=outcomes.append)
        until(started.is_set)
        service.publish_trigger(TriggerEvent(other.queue_id, "test", "fixture", {}), defer=True)
        service.process_queues(on_completed=outcomes.append)
        assert len(dispatcher._active) == 1
        assert len(dispatcher._pending) == 1
        manager.cancel_current(other.queue_id)  # never start a waiting operation
        if retire == "cancel":
            manager.cancel_current(queue.queue_id)
        elif retire == "shutdown":
            dispatcher.shutdown()
        else:
            session[:] = ["replacement"]
        until(lambda: len(outcomes) >= (1 if retire == "account" else 2))
        ticket, = dispatcher._active
        release.set()
        until(lambda: not dispatcher._active)
        dispatcher._finish(ticket, {"id": "repeated"}, None)
        assert len(outcomes) == 2
        assert all(result.routine_results[0].cancelled for result in outcomes)
        assert not manager.current
        assert not capture.results
    finally:
        release.set()


@pytest.mark.parametrize(
    ("task_type", "last_request", "payload"),
    [
        ("twitch.get_user_info", "get_channel_information", {"game_name": "Old channel"}),
        ("twitch.get_user_clip", "get_clips", [{"id": "old-clip"}]),
    ],
)
def test_compound_read_pins_identity_and_discards_a_replaced_sessions_result(
    runtime, task_type, last_request, payload,
):
    _, dispatcher, queues, store, manager, registry, service = runtime
    lookup_started, release = Event(), Event()
    original = TwitchToken("fixture-old", "", 999, [], user_id="100")
    replacement = TwitchToken("fixture-new", "", 999, [], user_id="200")
    auth = Mock(token=original, session_generation=1)
    helix = Mock()

    def lookup(*args):
        lookup_started.set()
        assert release.wait(3)
        return {"id": "42", "login": "target"}

    helix.get_user.side_effect = lookup
    finish_read = getattr(helix, last_request)
    finish_read.return_value = payload
    twitch = TwitchService(auth=auth, helix=helix)
    registry.register(TwitchUserReadTask(twitch, task_type))
    capture = Capture()
    registry.register(capture)
    queue = queues.add("Read")
    routine = store.add("Read user", trigger_id="fixture", queue_id=queue.queue_id)
    store.add_task(routine.routine_id, task_type=task_type, name="Lookup", config={"target": "target"})
    store.add_task(routine.routine_id, task_type=capture.task_type, name="Must not run")
    results = []
    try:
        service.publish_trigger(TriggerEvent("fixture", "test", "fixture", {}), defer=True)
        service.process_queues(on_completed=results.append)
        until(lookup_started.is_set)
        auth.session_generation += 1
        auth.token = replacement
        release.set()
        until(lambda: len(results) == 1 and not dispatcher._active)
        helix.get_user.assert_called_once_with("target", original)
        assert finish_read.call_args.args == ("42", original)
        assert results[0].routine_results[0].cancelled
        assert not capture.results
        assert not manager.current
    finally:
        release.set()
