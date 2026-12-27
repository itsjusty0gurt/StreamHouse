import subprocess
import sys
from threading import Event
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEventLoop, QThread, QTimer
from PySide6.QtWidgets import QApplication

from products.hub.automation.async_tasks import TaskDispatcher
from products.hub.automation.core_tasks import CloseApplicationTask, LaunchApplicationTask, PythonScriptTask
from products.hub.automation.custom_variables import CustomVariableStore
from products.hub.automation.file_tasks import register_file_tasks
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
from shared.streamhouse_runtime.paths import bind_data_profile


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


@pytest.mark.parametrize("retire", [False, True])
def test_external_file_work_yields_and_only_publishes_on_the_owner(runtime, monkeypatch, tmp_path, retire):
    _, dispatcher, queues, store, manager, registry, service = runtime
    register_file_tasks(registry)
    started, release = Event(), Event()
    outcomes, observed, ticks = [], [], []
    queue = queues.add("File I/O")
    routine = store.add("Read", trigger_id="fixture", queue_id=queue.queue_id)
    store.add_task(
        routine.routine_id, task_type="core.file_read", name="Read",
        config={"path": str(tmp_path / "outside.txt"), "variable": "value"},
    )

    class Inspect:
        task_type = "test.inspect_file"

        def execute(self, task, trigger):
            observed.append((trigger.context["automation.value"], QThread.isMainThread()))
            return TaskExecutionResult(task.task_id, task.task_type, True, "")

    registry.register(Inspect())
    store.add_task(routine.routine_id, task_type=Inspect.task_type, name="Inspect output")

    def read(path):
        assert not QThread.isMainThread()
        assert path == tmp_path / "outside.txt"
        started.set()
        assert release.wait(3)
        return "hello {automation.previous}"

    monkeypatch.setattr("products.hub.automation.file_tasks._read_text", read)
    try:
        service.publish_trigger(
            TriggerEvent("fixture", "test", "fixture", {"automation.previous": "viewer"}),
            defer=True,
        )
        service.process_queues(on_completed=outcomes.append)
        until(started.is_set)
        QTimer.singleShot(0, lambda: ticks.append(True))
        until(lambda: ticks == [True])
        assert not observed and not outcomes
        if retire:
            manager.cancel_current(queue.queue_id)
            until(lambda: len(outcomes) == 1)
        release.set()
        until(lambda: len(outcomes) == 1 and not dispatcher._active)
        assert observed == ([] if retire else [("hello viewer", True)])
        assert outcomes[0].routine_results[0].cancelled == retire
    finally:
        release.set()


def test_file_access_inside_profile_stays_on_owner_after_publication(runtime, monkeypatch, tmp_path):
    _, dispatcher, _, _, _, registry, _ = runtime
    register_file_tasks(registry)
    blocked, resolved, done = [False], Event(), []
    profile = tmp_path / "profile"
    profile.mkdir()
    target = profile / "profile-file.txt"
    target.write_text("original", encoding="utf-8")
    original_resolve = type(target).resolve

    def resolve(path, *args, **kwargs):
        result = original_resolve(path, *args, **kwargs)
        if path == target:
            assert not QThread.isMainThread()
            resolved.set()
        return result

    monkeypatch.setattr(type(target), "resolve", resolve)
    with bind_data_profile(profile):
        dispatcher._defer_delivery = lambda: blocked[0]
        task = TaskDefinition("file", "core.file_write", "File", {
            "path": str(target), "text": "new", "mode": "overwrite", "add_newline": False,
        })
        event = TriggerEvent("fixture", "test", "fixture", {})

        def publish(status, error):
            assert QThread.isMainThread()
            done.append((status, error))

        try:
            dispatcher.begin(registry.execute_resumable(task, event), publish)
            # The worker may queue its result, but no owner callbacks have run.
            blocked[0] = True
            until(lambda: resolved.is_set() and not dispatcher._active)
            assert target.read_text(encoding="utf-8") == "original"
            assert not done
        finally:
            blocked[0] = False
            dispatcher.resume_delivery()
        assert len(done) == 1 and done[0][0].succeeded and done[0][1] is None
        assert target.read_text(encoding="utf-8") == "new"


@pytest.mark.parametrize("retire", [False, True])
def test_python_start_and_cleanup_do_not_block_qt(runtime, monkeypatch, tmp_path, retire):
    _, dispatcher, queues, store, manager, registry, service = runtime
    registry.register(PythonScriptTask())
    queue, independent = queues.add("Script"), queues.add("Independent")
    capture = Capture()
    registry.register(capture)
    started, release = Event(), Event()
    calls, outcomes = [], []
    script = tmp_path / "fixture.py"
    script.write_text("pass", encoding="utf-8")
    routine = store.add("Script", trigger_id="script", queue_id=queue.queue_id)
    store.add_task(routine.routine_id, task_type=PythonScriptTask.task_type, name="Python", config={
        "script": str(script), "python_executable": sys.executable, "timeout_seconds": 5,
    })
    other = store.add("Other", trigger_id="other", queue_id=independent.queue_id)
    store.add_task(other.routine_id, task_type=capture.task_type, name="Other")
    real_popen = subprocess.Popen

    class Child:
        returncode = None

        def poll(self):
            return self.returncode

        def kill(self):
            assert not QThread.isMainThread()
            calls.append("kill")
            self.returncode = 1

        def wait(self, timeout):
            assert not QThread.isMainThread()
            assert timeout == 1
            calls.append("reap")
            return self.returncode

    def spawn(*args, **kwargs):
        assert not QThread.isMainThread()
        started.set()
        assert release.wait(3)
        return Child() if retire else real_popen(*args, **kwargs)

    monkeypatch.setattr("products.hub.automation.core_tasks.subprocess.Popen", spawn)

    def fire(trigger_id):
        service.publish_trigger(TriggerEvent(trigger_id, "test", "fixture", {}), defer=True)
        service.process_queues(on_completed=outcomes.append)

    try:
        fire("script")
        until(started.is_set)
        fire("other")
        assert capture.results == [("Other", None, True)]
        assert len(outcomes) == 1
        if retire:
            manager.cancel_current(queue.queue_id)
            until(lambda: len(outcomes) == 2)
        release.set()
        until(lambda: len(outcomes) == 2 and not dispatcher._active)
        assert calls == (["kill", "reap"] if retire else [])
        assert outcomes[-1].routine_results[0].cancelled == retire
        assert outcomes[-1].succeeded != retire
    finally:
        release.set()


@pytest.mark.parametrize("phase", ["launch", "check", "close"])
def test_external_process_operations_do_not_block_gui_or_another_queue(runtime, monkeypatch, phase):
    _, _, queues, store, manager, registry, service = runtime
    queue, other = queues.add("Application"), queues.add("Independent")
    started, release = Event(), Event()
    outcomes, ticks = [], []
    capture = Capture()
    registry.register(capture)

    def wait_in_worker():
        assert not QThread.isMainThread()
        started.set()
        assert release.wait(3)

    def run(command, **options):
        wait_in_worker()
        assert options["timeout"] == 10
        return subprocess.CompletedProcess(command, 0, "", "")

    def start(*args, **kwargs):
        assert not QThread.isMainThread()
        if phase == "launch":
            wait_in_worker()

    monkeypatch.setattr("products.hub.automation.core_tasks.subprocess.run", run)
    launch = Mock(side_effect=start)
    monkeypatch.setattr("products.hub.automation.core_tasks.start_external_process", launch)
    handler = CloseApplicationTask() if phase == "close" else LaunchApplicationTask()
    registry.register(handler)
    routine = store.add("Application", trigger_id="process", queue_id=queue.queue_id)
    store.add_task(
        routine.routine_id, task_type=handler.task_type, name="Process",
        config={"executable": "fixture.exe", "process_name": "fixture.exe",
                "only_if_not_running": phase == "check"},
    )
    store.add_task(routine.routine_id, task_type=capture.task_type, name="After process")
    independent = store.add("Independent", trigger_id="independent", queue_id=other.queue_id)
    store.add_task(independent.routine_id, task_type=capture.task_type, name="Independent")

    def fire(trigger_id):
        service.publish_trigger(TriggerEvent(trigger_id, "test", "fixture", {}), defer=True)
        service.process_queues(on_completed=outcomes.append)

    try:
        fire("process")
        until(started.is_set)
        QTimer.singleShot(0, lambda: ticks.append(True))
        fire("independent")
        until(lambda: bool(ticks))
        assert capture.results == [("Independent", None, True)]
        assert queue.queue_id in manager.current and len(outcomes) == 1
        release.set()
        until(lambda: len(outcomes) == 2)
        assert outcomes[-1].succeeded
        assert capture.results[-1] == ("After process", None, True)
        assert launch.call_count == (0 if phase == "close" else 1)
    finally:
        release.set()


@pytest.mark.parametrize("retire", ["cancel", "shutdown"])
def test_retired_application_check_cannot_start_a_process(runtime, monkeypatch, retire):
    _, dispatcher, queues, store, manager, registry, service = runtime
    queue = queues.add("Application")
    registry.register(LaunchApplicationTask())
    started, release = Event(), Event()
    outcomes = []

    def run(command, **options):
        started.set()
        assert release.wait(3)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("products.hub.automation.core_tasks.subprocess.run", run)
    launch = Mock()
    monkeypatch.setattr("products.hub.automation.core_tasks.start_external_process", launch)
    routine = store.add("Application", trigger_id="process", queue_id=queue.queue_id)
    store.add_task(
        routine.routine_id, task_type=LaunchApplicationTask.task_type, name="Launch",
        config={"executable": "fixture.exe", "only_if_not_running": True},
    )
    try:
        service.publish_trigger(TriggerEvent("process", "test", "fixture", {}), defer=True)
        service.process_queues(on_completed=outcomes.append)
        until(started.is_set)
        if retire == "cancel":
            manager.cancel_current(queue.queue_id)
        else:
            dispatcher.shutdown()
        until(lambda: len(outcomes) == 1)
        release.set()
        until(lambda: not dispatcher._active)
        assert outcomes[0].routine_results[0].cancelled
        assert len(outcomes) == 1
        launch.assert_not_called()
    finally:
        release.set()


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
