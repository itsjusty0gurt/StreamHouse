from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from time import perf_counter

from products.hub.automation.async_tasks import TaskOperationCancelled, run_task_execution, task_result as await_result
from products.hub.automation.cancellation import (
    AutomationCancellation,
    cancellation_scope,
    current_cancellation,
)
from products.hub.automation.history_variables import ExecutionContext, VariableHistoryView
from products.hub.automation.models import (
    END_ROUTINE_ACTION,
    AutomationExecutionResult,
    RoutineDefinition,
    RoutineExecutionResult,
    TaskDefinition,
    TaskExecutionResult,
    TriggerEvent,
)
from products.hub.automation.routines import RoutineStore
from products.hub.automation.tasks import TaskRegistry
from products.hub.automation.custom_variables import CustomVariableStore
from products.hub.automation.queues import (
    AutomationQueueManager,
    AutomationQueueStore,
    QueuedRoutine,
)
from products.hub.automation.variable_registry import VariableRegistry
from products.hub.core.events import Events
from shared.streamhouse_runtime.logger import Logger


_active_routine: ContextVar[RoutineDefinition | None] = ContextVar(
    "automation_active_routine",
    default=None,
)


def active_routine() -> RoutineDefinition | None:
    return _active_routine.get()


class AutomationService:
    """Publish service triggers and execute their registered routines."""

    def __init__(
        self,
        routine_store: RoutineStore,
        task_registry: TaskRegistry,
        variable_store: CustomVariableStore | None = None,
        queue_manager: AutomationQueueManager | None = None,
        variable_registry: VariableRegistry | None = None,
        *,
        task_dispatcher=None,
        defer_profile_reads: Callable[[], bool] | None = None,
    ) -> None:
        self.routine_store = routine_store
        self.task_registry = task_registry
        self.variable_store = variable_store or CustomVariableStore()
        self.queue_manager = queue_manager or AutomationQueueManager(
            AutomationQueueStore()
        )
        self.variable_registry = variable_registry
        self.task_dispatcher = task_dispatcher
        self._defer_profile_reads = defer_profile_reads or (lambda: False)
        self.max_routine_depth = 10
        self._next_queue_index = 0
        self._reported_queue_fallbacks: set[tuple[str, str]] = set()

    def publish_trigger(
        self, trigger: TriggerEvent, *, defer: bool = False
    ) -> AutomationExecutionResult:
        source_trigger = trigger
        publishing = self._defer_profile_reads()
        trigger = (replace(source_trigger, context=dict(source_trigger.context))
                   if publishing else self._prepare_trigger(source_trigger))
        Events.emit("trigger_fired", trigger=trigger)
        Events.emit(
            f"trigger_fired.{trigger.service}.{trigger.trigger_type}",
            trigger=trigger,
        )
        results: list[RoutineExecutionResult] = []
        for routine in self.routine_store.matching(trigger.trigger_id):
            if routine.routine_id in trigger.routine_ancestry:
                continue
            prepared = trigger if publishing else self._prepare_trigger(source_trigger)
            routine_result = self._publish_routine(
                routine, prepared, defer=defer or publishing, capture_at_execution=publishing,
            )
            results.append(routine_result)
        return AutomationExecutionResult(
            event_id=trigger.event_id,
            trigger_id=trigger.trigger_id,
            routine_results=tuple(results),
        )

    def _publish_routine(
        self, routine: RoutineDefinition, trigger: TriggerEvent, *, defer: bool = False,
        capture_at_execution: bool = False,
    ) -> RoutineExecutionResult:
        queue = self.queue_manager.store.resolve(routine.queue_id)
        if routine.queue_id and queue.queue_id != routine.queue_id:
            key = (routine.routine_id, routine.queue_id)
            if key not in self._reported_queue_fallbacks:
                self._reported_queue_fallbacks.add(key)
                Logger.warning("Routine queue unavailable; using Default Queue.", source="AUTOMATION")
        args = (queue.queue_id, routine.routine_id, routine.name, trigger)
        if defer:
            queued, ready = self.queue_manager.enqueue(*args, capture_at_execution=capture_at_execution), None
        else:
            queued, ready = self.queue_manager.submit(*args)
        if not defer:
            Events.emit("automation_queue_changed", queue_id=queue.queue_id)
        if not queued.accepted:
            ignored = queued.detail.startswith("Ignored duplicate")
            return RoutineExecutionResult(
                routine_id=routine.routine_id,
                succeeded=ignored,
                detail=queued.detail,
                queue_id=queue.queue_id,
                trigger_service=trigger.service,
                trigger_type=trigger.trigger_type,
                queue_outcome=queued.outcome,
            )
        if ready is None:
            return RoutineExecutionResult(
                routine_id=routine.routine_id,
                succeeded=True,
                detail=queued.detail,
            )
        result = self._execute_queued_item(ready)
        return result

    def _execute_queued_item(self, item: QueuedRoutine) -> RoutineExecutionResult:
        return run_task_execution(self._execute_queued_item_resumable(item), self.task_dispatcher)

    async def _execute_queued_item_resumable(self, item: QueuedRoutine) -> RoutineExecutionResult:
        try:
            routine = self.routine_store.get(item.routine_id)
            if routine is None:
                return RoutineExecutionResult(
                    routine_id=item.routine_id,
                    succeeded=False,
                    detail="The queued routine no longer exists.",
                )
            if not routine.enabled:
                return RoutineExecutionResult(
                    routine_id=item.routine_id,
                    succeeded=False,
                    detail=f'Queued routine "{routine.name}" is disabled.',
                )
            Events.emit("automation_queue_item_started", item=item)
            result = await self._execute_routine(
                routine,
                self._prepare_trigger(item.trigger) if item.capture_at_execution else item.trigger,
                self.queue_manager.cancellation_for(item),
            )
            if result.cancelled:
                self.queue_manager.record_active_cancelled(item.queue_id)
            return result
        finally:
            self.queue_manager.complete(item.queue_id)
            Events.emit("automation_queue_changed", queue_id=item.queue_id)

    def process_queues(self, *, max_items: int | None = None, on_completed=None) -> tuple[AutomationExecutionResult, ...]:
        """Run at most one ready item per queue.

        The UI calls this periodically on Qt's main thread so Qt-based tasks
        remain thread-safe while paused and delayed queues can build a backlog.
        """
        if self._defer_profile_reads():
            return ()
        executions: list[AutomationExecutionResult] = []
        started = 0
        queues = tuple(self.queue_manager.store.queues)
        indices = range(len(queues))
        if max_items is not None and queues:
            first = self._next_queue_index % len(queues)
            indices = (*range(first, len(queues)), *range(first))
        for index in indices:
            queue = queues[index]
            item = self.queue_manager.take_ready(queue.queue_id)
            if item is None:
                continue
            if max_items is not None:
                self._next_queue_index = (index + 1) % len(queues)
            def finish(result, error, current=item):
                if error is not None:
                    Logger.error(f"Queued Automation execution failed ({type(error).__name__}).", source="AUTOMATION")
                    result = RoutineExecutionResult(
                        current.routine_id, False, detail=f"Execution failed ({type(error).__name__}).",
                    )
                execution = AutomationExecutionResult(
                    event_id=current.trigger.event_id, trigger_id=current.trigger.trigger_id,
                    routine_results=(result,),
                )
                Events.emit("automation_queue_execution_completed", execution=execution, item=current)
                if on_completed is None:
                    executions.append(execution)
                else:
                    on_completed(execution)

            if on_completed is not None and self.task_dispatcher is not None:
                self.task_dispatcher.begin(self._execute_queued_item_resumable(item), finish)
            else:
                finish(self._execute_queued_item(item), None)
            started += 1
            if max_items is not None and started >= max_items:
                break
        return tuple(executions)

    def run_routine(
        self,
        routine_id: str,
        context: dict[str, str] | None = None,
    ) -> AutomationExecutionResult:
        return self._run_routine_from_source(
            routine_id,
            service="streamhouse",
            trigger_type="manual",
            context=context,
        )

    def run_integration_routine(
        self,
        routine_id: str,
        integration_source: str,
    ) -> AutomationExecutionResult:
        """Submit an external request through the routine's normal queue."""
        return self._run_routine_from_source(
            routine_id,
            service="integration",
            trigger_type=integration_source,
            context=None,
        )

    def _run_routine_from_source(
        self,
        routine_id: str,
        *,
        service: str,
        trigger_type: str,
        context: dict[str, str] | None,
    ) -> AutomationExecutionResult:
        routine = self.routine_store.get(routine_id)
        if routine is None:
            raise ValueError("The selected routine no longer exists.")
        trigger = TriggerEvent(
            trigger_id=routine.trigger_id or f"manual.{routine.routine_id}",
            service=service,
            trigger_type=trigger_type,
            context=context or {},
        )
        publishing = self._defer_profile_reads()
        trigger = replace(trigger, context=dict(trigger.context)) if publishing else self._prepare_trigger(trigger)
        Events.emit("trigger_fired", trigger=trigger)
        Events.emit(f"trigger_fired.{service}.{trigger_type}", trigger=trigger)
        result = self._publish_routine(routine, trigger, defer=publishing, capture_at_execution=publishing)
        return AutomationExecutionResult(
            event_id=trigger.event_id,
            trigger_id=trigger.trigger_id,
            routine_results=(result,),
        )

    def run_task(
        self,
        routine_id: str,
        task_id: str,
        context: dict[str, str] | None = None,
    ) -> AutomationExecutionResult:
        return run_task_execution(self._run_task(routine_id, task_id, context), self.task_dispatcher)

    async def _run_task(self, routine_id, task_id, context):
        routine = self.routine_store.get(routine_id)
        if routine is None:
            raise ValueError("The selected routine no longer exists.")
        routine = deepcopy(routine)
        task = next((value for value in routine.tasks if value.task_id == task_id), None)
        if task is None:
            raise ValueError("The selected task no longer exists.")
        trigger = TriggerEvent(
            trigger_id=f"manual.task.{task.task_id}",
            service="streamhouse",
            trigger_type="task_test",
            context=context or {},
        )
        trigger = self._prepare_trigger(trigger)
        Events.emit("trigger_fired", trigger=trigger)
        Events.emit("trigger_fired.streamhouse.task_test", trigger=trigger)
        started_at = datetime.now(timezone.utc)
        started_clock = perf_counter()
        execution = AutomationCancellation(queue_id=routine.queue_id)
        initial = self._capture_variables(trigger)
        with cancellation_scope(execution):
            routine_token = _active_routine.set(routine)
            try:
                task_result = await self._execute_task(routine, task, trigger)
            finally:
                _active_routine.reset(routine_token)
        final = self._capture_variables(trigger)
        routine_result = RoutineExecutionResult(
            routine_id=routine.routine_id,
            succeeded=task_result.succeeded,
            task_results=(task_result,),
            detail=(task_result.detail if task_result.cancelled else
                    "" if task_result.succeeded else "Selected task test failed."),
            cancelled=task_result.cancelled,
            queue_id=routine.queue_id,
            started_at=started_at.isoformat(),
            finished_at=datetime.now(timezone.utc).isoformat(),
            duration_ms=max(int((perf_counter() - started_clock) * 1000), 0),
            trigger_service=trigger.service,
            trigger_type=trigger.trigger_type,
            trigger_occurred_at=trigger.occurred_at,
            context_values=self.safe_execution_context(trigger.context, view=final),
            execution_id=trigger.event_id,
            initial_variables=initial,
            final_variables=final,
        )
        return AutomationExecutionResult(
            event_id=trigger.event_id,
            trigger_id=trigger.trigger_id,
            routine_results=(routine_result,),
        )

    def run_nested_routine(
        self,
        routine_id: str,
        trigger: TriggerEvent,
    ) -> RoutineExecutionResult:
        return run_task_execution(self.run_nested_resumable(routine_id, trigger), self.task_dispatcher)

    async def run_nested_resumable(self, routine_id, trigger):
        routine = self.routine_store.get(routine_id)
        if routine is None:
            return RoutineExecutionResult(
                routine_id=routine_id,
                succeeded=False,
                detail="The selected nested routine no longer exists.",
            )
        if not routine.enabled:
            return RoutineExecutionResult(
                routine_id=routine_id,
                succeeded=False,
                detail=f'Nested routine "{routine.name}" is disabled.',
            )
        return await self._execute_routine(routine, trigger)

    def routine_name(self, routine_id: str) -> str:
        routine = self.routine_store.get(routine_id)
        return routine.name if routine is not None else ""

    def _prepare_trigger(self, trigger: TriggerEvent) -> TriggerEvent:
        context = ExecutionContext(trigger.context)
        if self.variable_registry is not None:
            context.materialize(self.variable_registry.snapshots(context))
        return replace(trigger, context=context)

    @staticmethod
    def _capture_variables(trigger: TriggerEvent) -> VariableHistoryView:
        context = trigger.context
        return (context if isinstance(context, ExecutionContext) else ExecutionContext(context)).snapshot()

    async def _execute_routine(
        self,
        routine,
        trigger: TriggerEvent,
        cancellation: AutomationCancellation | None = None,
    ) -> RoutineExecutionResult:
        routine = deepcopy(routine)
        execution = cancellation or current_cancellation() or AutomationCancellation()
        started_at = datetime.now(timezone.utc)
        started_clock = perf_counter()
        routine_stack = execution.routine_stack
        if routine.routine_id in trigger.routine_ancestry:
            return RoutineExecutionResult(
                routine_id=routine.routine_id, succeeded=False,
                detail="Custom Event routine loop blocked.",
            )
        if routine.routine_id in routine_stack:
            chain = " -> ".join((*routine_stack, routine.routine_id))
            return RoutineExecutionResult(
                routine_id=routine.routine_id,
                succeeded=False,
                detail=f"Routine call loop blocked: {chain}.",
            )
        if len(routine_stack) >= self.max_routine_depth:
            return RoutineExecutionResult(
                routine_id=routine.routine_id,
                succeeded=False,
                detail=f"Routine nesting is limited to {self.max_routine_depth} levels.",
            )
        root = not routine_stack and (
            cancellation is not None or _active_routine.get() is None
        )
        initial = self._capture_variables(trigger) if root else None
        with cancellation_scope(execution):
            routine_stack.append(routine.routine_id)
            routine_token = _active_routine.set(routine)
            Events.emit("routine_started", trigger=trigger, routine=routine)
            try:
                task_results, flow_action = await self._execute_task_sequence(
                    routine,
                    tuple(routine.tasks),
                    trigger,
                    execution,
                )
                cancelled = execution.cancelled
                succeeded = (
                    not cancelled
                    and bool(task_results)
                    and all(result.succeeded for result in task_results)
                )
                final = self._capture_variables(trigger) if root else None
                routine_result = RoutineExecutionResult(
                    routine_id=routine.routine_id,
                    succeeded=succeeded,
                    task_results=tuple(task_results),
                    detail=(
                        execution.reason
                        if cancelled
                        else "Routine completed early because End Routine was reached."
                        if succeeded and flow_action == END_ROUTINE_ACTION
                        else ""
                        if succeeded
                        else "Routine stopped after a failed task."
                    ),
                    flow_action=flow_action,
                    cancelled=cancelled,
                    queue_id=execution.queue_id or routine.queue_id,
                    started_at=started_at.isoformat(),
                    finished_at=datetime.now(timezone.utc).isoformat(),
                    duration_ms=max(int((perf_counter() - started_clock) * 1000), 0),
                    trigger_service=trigger.service,
                    trigger_type=trigger.trigger_type,
                    trigger_occurred_at=trigger.occurred_at,
                    context_values=self.safe_execution_context(trigger.context, view=final) if root else (),
                    execution_id=(execution.item_id or trigger.event_id) if root else "",
                    initial_variables=initial,
                    final_variables=final,
                )
                Events.emit(
                    "routine_cancelled"
                    if cancelled
                    else "routine_completed"
                    if succeeded
                    else "routine_failed",
                    trigger=trigger,
                    routine=routine,
                    result=routine_result,
                )
                return routine_result
            finally:
                _active_routine.reset(routine_token)
                routine_stack.pop()

    def execute_child_tasks(
        self,
        tasks: tuple[TaskDefinition, ...],
        trigger: TriggerEvent,
    ) -> tuple[TaskExecutionResult, ...]:
        return run_task_execution(self.execute_children_resumable(tasks, trigger), self.task_dispatcher)

    async def execute_children_resumable(self, tasks, trigger):
        """Execute container-owned children in the current routine frame."""

        routine = _active_routine.get()
        execution = current_cancellation()
        if routine is None or execution is None:
            raise ValueError("Nested tasks require an active routine execution.")
        results, _flow_action = await self._execute_task_sequence(
            routine,
            tasks,
            trigger,
            execution,
        )
        return tuple(results)

    async def _execute_task_sequence(
        self,
        routine: RoutineDefinition,
        tasks: tuple[TaskDefinition, ...],
        trigger: TriggerEvent,
        execution: AutomationCancellation,
    ) -> tuple[list[TaskExecutionResult], str]:
        results: list[TaskExecutionResult] = []
        flow_action = ""
        for task in tasks:
            if execution.cancelled:
                break
            if not task.enabled:
                continue
            self._refresh_registry_values(trigger)
            task_result = await self._execute_task(routine, task, trigger)
            results.append(task_result)
            if execution.cancelled or not task_result.succeeded:
                break
            if task_result.flow_action:
                flow_action = task_result.flow_action
                break
        return results, flow_action

    @staticmethod
    def safe_execution_context(
        context, *, view: VariableHistoryView | None = None,
    ) -> tuple[tuple[str, str], ...]:
        """Capture useful routine metadata without retaining private content.

        Run History is intentionally an allowlist, not a dump of registry or
        task configuration state. Values are copied at execution time so the
        details window never substitutes a later live Variable value.
        """
        allowed_prefixes = (
            "user.",
            "chat.",
            "command.",
            "keyword.",
            "event.",
            "obs.",
            "music.",
            "ads.requester.",
            "subscription.",
            "raid.",
            "automation.",
        )
        view = view if view is not None else ExecutionContext(context).snapshot()
        return tuple(sorted(
            (name, value) for name, value in view.visible_values()
            if name.startswith(allowed_prefixes)
        ))

    def _refresh_registry_values(self, trigger: TriggerEvent) -> None:
        """Refresh global/contextual snapshots before each routine task.

        Domain tasks can mutate state that a later task reads through a normal
        registry variable. Refreshing here keeps composed routines on the same
        authoritative provider path without task-specific output variables.
        """
        if self.variable_registry is not None:
            context = trigger.context
            if isinstance(context, ExecutionContext):
                context.materialize(self.variable_registry.snapshots(context))
            elif isinstance(context, dict):
                context.update(self.variable_registry.context_values(context))

    async def _execute_task(self, routine, task, trigger: TriggerEvent) -> TaskExecutionResult:
        Events.emit(
            "task_started",
            trigger=trigger,
            routine=routine,
            task=task,
        )
        started_at = perf_counter()
        try:
            result = await await_result(self.task_registry.execute_resumable(task, trigger))
        except TaskOperationCancelled as error:
            cancellation = current_cancellation()
            reason = str(error) or "Hub is shutting down."
            if cancellation is not None:
                cancellation.cancel(reason)
            result = TaskExecutionResult(task.task_id, task.task_type, False, reason, cancelled=True)
        except Exception as error:
            Logger.exception(
                f'Task "{task.name}" failed unexpectedly.',
                source="AUTOMATION",
            )
            result = TaskExecutionResult(
                task_id=task.task_id,
                task_type=task.task_type,
                succeeded=False,
                detail=f"Task failed unexpectedly ({type(error).__name__}).",
            )
        task_result = replace(
            result,
            duration_ms=max(int((perf_counter() - started_at) * 1000), 0),
        )
        cancellation = current_cancellation()
        if cancellation is not None and cancellation.cancelled:
            task_result = replace(
                task_result,
                succeeded=False,
                detail=cancellation.reason,
                cancelled=True,
            )
        Events.emit(
            "task_cancelled"
            if task_result.cancelled
            else "task_completed"
            if task_result.succeeded
            else "task_failed",
            trigger=trigger,
            routine=routine,
            task=task,
            result=task_result,
        )
        return task_result
