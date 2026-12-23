from __future__ import annotations

from copy import deepcopy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from products.hub.automation.models import (
    TaskDefinition,
    TaskExecutionResult,
    TriggerEvent,
)
from products.hub.automation.routines import RoutineStore
from products.hub.automation.service import AutomationService
from products.hub.automation.task_catalog import BUILTIN_TASK_METADATA
from products.hub.automation.tasks import TaskMetadata, TaskRegistry
from products.hub.automation.core_tasks import CORE_TASK_LABELS
from products.hub.automation.music_tasks import MUSIC_TASK_LABELS
from products.hub.counters.tasks import COUNTER_TASK_LABELS
from products.hub.obs_service.tasks import OBS_TASK_LABELS
from products.hub.core.events import Events
from products.hub.twitch.tasks import SendTwitchChatMessageTask, TWITCH_TASK_LABELS


class ExampleTask:
    task_type = "test.example"

    def __init__(self, succeeded: bool = True) -> None:
        self.succeeded = succeeded
        self.calls: list[tuple[TaskDefinition, TriggerEvent]] = []

    def execute(
        self,
        task: TaskDefinition,
        trigger: TriggerEvent,
    ) -> TaskExecutionResult:
        self.calls.append((task, trigger))
        return TaskExecutionResult(
            task_id=task.task_id,
            task_type=task.task_type,
            succeeded=self.succeeded,
            detail="example",
        )


class AutomationServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        Events.clear()
        self.temporary = tempfile.TemporaryDirectory()
        self.store = RoutineStore(Path(self.temporary.name) / "routines.json")
        self.registry = TaskRegistry()

    def tearDown(self) -> None:
        Events.clear()
        self.temporary.cleanup()

    def test_trigger_runs_matching_routine_and_publishes_lifecycle_events(self) -> None:
        handler = ExampleTask()
        self.registry.register(handler)
        self.store.create_managed(
            trigger_id="trigger-1",
            name="Example routine",
            managed_by="test",
            task_type=handler.task_type,
            task_name="Example task",
            task_config={"value": 1},
        )
        observed: list[str] = []
        Events.subscribe(
            "trigger_fired",
            lambda trigger: observed.append(
                f"trigger:{trigger.service}.{trigger.trigger_type}"
            ),
        )
        Events.subscribe(
            "trigger_fired.twitch.command",
            lambda **_values: observed.append("trigger:typed"),
        )
        Events.subscribe(
            "task_completed",
            lambda **_values: observed.append("task:completed"),
        )
        trigger = TriggerEvent(
            trigger_id="trigger-1",
            service="twitch",
            trigger_type="command",
            context={"user": "Viewer"},
        )

        result = AutomationService(self.store, self.registry).publish_trigger(trigger)

        self.assertTrue(result.handled)
        self.assertTrue(result.succeeded)
        self.assertEqual(len(handler.calls), 1)
        self.assertEqual(
            observed,
            ["trigger:twitch.command", "trigger:typed", "task:completed"],
        )

    def test_missing_task_provider_fails_routine_without_crashing(self) -> None:
        self.store.create_managed(
            trigger_id="trigger-1",
            name="Missing provider",
            managed_by="test",
            task_type="missing.task",
            task_name="Unavailable task",
            task_config={},
        )

        result = AutomationService(self.store, self.registry).publish_trigger(
            TriggerEvent(
                trigger_id="trigger-1",
                service="test",
                trigger_type="example",
                context={},
            )
        )

        self.assertTrue(result.handled)
        self.assertFalse(result.succeeded)
        self.assertIn(
            "No task provider",
            result.routine_results[0].task_results[0].detail,
        )

    def test_builtin_visible_tasks_have_complete_reference_metadata(self) -> None:
        registry = TaskRegistry(BUILTIN_TASK_METADATA)
        expected = set().union(
            TWITCH_TASK_LABELS,
            COUNTER_TASK_LABELS,
            CORE_TASK_LABELS,
            OBS_TASK_LABELS,
            MUSIC_TASK_LABELS,
        )

        self.assertEqual(
            {metadata.task_type for metadata in registry.visible_metadata()},
            expected,
        )
        self.assertEqual(registry.missing_descriptions(), ())
        self.assertEqual(registry.missing_help(), ())
        self.assertEqual(len(registry.visible_metadata()), len(expected))

        shoutout = registry.metadata("twitch.shoutout_user")
        assert shoutout is not None
        self.assertEqual(shoutout.variable_inputs, ("target",))
        self.assertIn("cooldowns", " ".join(shoutout.notes).casefold())
        get_clip = registry.metadata("twitch.get_user_clip")
        assert get_clip is not None
        self.assertEqual(get_clip.variable_inputs, ("target",))
        self.assertIn("normalized embed url", get_clip.help_text.casefold())
        get_user_info = registry.metadata("twitch.get_user_info")
        assert get_user_info is not None
        self.assertEqual(get_user_info.variable_inputs, ("target",))
        self.assertIn("automation.user", get_user_info.help_text)
        self.assertIn("triggering user", " ".join(get_user_info.notes).casefold())
        self.assertIsNone(registry.metadata("twitch.get_channel_information"))

        wait = registry.metadata("core.wait")
        assert wait is not None
        self.assertIn("without freezing", wait.help_text)
        self.assertEqual(wait.variable_inputs, ("duration",))
        self.assertIn("How long", wait.input_description("duration"))

        obs = registry.metadata("obs.set_scene_item_enabled")
        assert obs is not None
        self.assertIn("OBS connection", obs.requirements[0])
        self.assertTrue(obs.examples)
        browser_url = registry.metadata("obs.set_browser_source_url")
        assert browser_url is not None
        self.assertEqual(browser_url.variable_inputs, ("url",))
        self.assertIn("only the url setting", browser_url.help_text.casefold())
        self.assertIn("automation.clip_embed_url", " ".join(browser_url.examples))

    def test_registry_rejects_incomplete_visible_help_metadata(self) -> None:
        registry = TaskRegistry()
        cases = (
            (
                TaskMetadata(
                    task_type="test.missing_description",
                    label="Missing description",
                    short_description="",
                    help_text="Detailed help is present.",
                    category="Tests",
                ),
                "short description",
            ),
            (
                TaskMetadata(
                    task_type="test.missing_help",
                    label="Missing help",
                    short_description="A short description is present.",
                    help_text="",
                    category="Tests",
                ),
                "detailed help",
            ),
        )
        for metadata, expected in cases:
            with self.subTest(task_type=metadata.task_type):
                with self.assertRaisesRegex(ValueError, expected):
                    registry.register_metadata(metadata)

        internal = TaskMetadata(
            task_type="test.internal",
            label="Internal task",
            short_description="",
            help_text="",
            category="Tests",
            visible=False,
        )
        registry.register_metadata(internal)
        self.assertIs(registry.metadata("test.internal"), internal)
        self.assertNotIn(internal, registry.visible_metadata())

    def test_manual_run_executes_one_selected_routine(self) -> None:
        handler = ExampleTask()
        self.registry.register(handler)
        routine = self.store.add("Manual")
        self.store.add_task(
            routine.routine_id,
            task_type=handler.task_type,
            name="Run manually",
        )

        result = AutomationService(self.store, self.registry).run_routine(
            routine.routine_id,
            {"user": "Tester"},
        )

        self.assertTrue(result.succeeded)
        self.assertEqual(len(handler.calls), 1)
        self.assertEqual(handler.calls[0][1].service, "streamhouse")
        self.assertEqual(handler.calls[0][1].context["user"], "Tester")
        self.assertGreaterEqual(result.routine_results[0].task_results[0].duration_ms, 0)

    def test_run_result_excludes_message_content_from_historical_context(self) -> None:
        handler = ExampleTask()
        self.registry.register(handler)
        routine = self.store.add("History snapshot")
        self.store.add_task(
            routine.routine_id,
            task_type=handler.task_type,
            name="Capture",
        )
        supplied = {
            "user.id": "viewer-1",
            "command.data": "coffee 0.5",
            "chat.message": "complete viewer message",
            "keyword.message": "message containing coffee",
            "keyword.match": "coffee",
            "keyword.before": "message containing",
            "keyword.after": "",
            "event.input": "private redemption input",
            "subscription.message": "private resub message",
            "subscription.is_prime": "true",
            "raid.direction": "outgoing",
            "automation.result": "done",
            "custom.private_note": "not historical context",
            "event.oauth_token": "do-not-record",
            "password": "do-not-record",
        }

        result = AutomationService(self.store, self.registry).run_routine(
            routine.routine_id,
            supplied,
        ).routine_results[0]
        snapshot = dict(result.context_values)
        supplied["command.data"] = "changed later"

        self.assertTrue(result.started_at)
        self.assertTrue(result.finished_at)
        self.assertGreaterEqual(result.duration_ms, 0)
        self.assertEqual(snapshot["user.id"], "viewer-1")
        self.assertNotIn("command.data", snapshot)
        self.assertNotIn("chat.message", snapshot)
        self.assertNotIn("keyword.message", snapshot)
        self.assertNotIn("keyword.match", snapshot)
        self.assertNotIn("keyword.before", snapshot)
        self.assertNotIn("keyword.after", snapshot)
        self.assertNotIn("event.input", snapshot)
        self.assertNotIn("subscription.message", snapshot)
        self.assertEqual(snapshot["subscription.is_prime"], "true")
        self.assertEqual(snapshot["raid.direction"], "outgoing")
        self.assertEqual(snapshot["automation.result"], "done")
        self.assertNotIn("custom.private_note", snapshot)
        self.assertNotIn("event.oauth_token", snapshot)
        self.assertNotIn("password", snapshot)

    def test_task_test_result_captures_failure_and_trigger_summary(self) -> None:
        handler = ExampleTask(succeeded=False)
        self.registry.register(handler)
        routine = self.store.add("Failed task test")
        task = self.store.add_task(
            routine.routine_id,
            task_type=handler.task_type,
            name="Fail",
        )

        result = AutomationService(self.store, self.registry).run_task(
            routine.routine_id,
            task.task_id,
            {"keyword.message": "Coffee please"},
        ).routine_results[0]

        self.assertFalse(result.succeeded)
        self.assertEqual(result.trigger_type, "task_test")
        self.assertNotIn("keyword.message", dict(result.context_values))

    def test_single_task_run_does_not_execute_other_routine_tasks(self) -> None:
        handler = ExampleTask()
        self.registry.register(handler)
        routine = self.store.add("Two tasks")
        first = self.store.add_task(
            routine.routine_id,
            task_type=handler.task_type,
            name="First",
        )
        second = self.store.add_task(
            routine.routine_id,
            task_type=handler.task_type,
            name="Second",
        )

        result = AutomationService(self.store, self.registry).run_task(
            routine.routine_id,
            second.task_id,
            {"user": "TestViewer"},
        )

        self.assertTrue(result.succeeded)
        self.assertEqual([call[0].task_id for call in handler.calls], [second.task_id])
        self.assertNotEqual(first.task_id, handler.calls[0][0].task_id)
        self.assertEqual(handler.calls[0][1].context["user"], "TestViewer")

    def test_routine_store_round_trip_preserves_named_task_structure(self) -> None:
        routine = self.store.create_managed(
            trigger_id="trigger-1",
            name="Share link",
            managed_by="twitch.command",
            task_type="twitch.send_chat_message",
            task_name="Send Twitch chat response",
            task_config={"message": "Hello"},
        )
        loaded = RoutineStore(self.store.path)
        loaded.load()

        saved = loaded.get(routine.routine_id)
        self.assertEqual(saved.name, "Share link")
        self.assertEqual(saved.tasks[0].name, "Send Twitch chat response")
        self.assertEqual(saved.tasks[0].config["message"], "Hello")

    def test_custom_groups_are_ordered_editable_and_delete_to_ungrouped(self) -> None:
        chat = self.store.add_group("Chat Commands")
        stream = self.store.add_group("Stream Control", collapsed=True)
        routine = self.store.add("Welcome", group_id=chat.group_id)

        self.store.update_group(chat.group_id, name="Chat", collapsed=True)
        self.store.reorder_group(stream.group_id, 0)

        self.assertEqual(
            [group.name for group in self.store.groups],
            ["Stream Control", "Chat"],
        )
        self.assertTrue(self.store.get_group(chat.group_id).collapsed)
        self.assertEqual(self.store.grouped(chat.group_id)[0].routine_id, routine.routine_id)
        self.assertTrue(self.store.delete_group(chat.group_id))
        self.assertEqual(self.store.get(routine.routine_id).group_id, "")
        self.assertEqual(self.store.grouped("")[0].routine_id, routine.routine_id)

    def test_group_reorder_round_trip_preserves_ids_and_membership(self) -> None:
        first = self.store.add_group("First")
        second = self.store.add_group("Second")
        third = self.store.add_group("Third")
        first_routine = self.store.add("First routine", group_id=first.group_id)
        third_routine = self.store.add("Third routine", group_id=third.group_id)

        self.store.reorder_group(third.group_id, 0)
        reloaded = RoutineStore(self.store.path)
        reloaded.load()

        self.assertEqual(
            [group.group_id for group in reloaded.groups],
            [third.group_id, first.group_id, second.group_id],
        )
        self.assertEqual(reloaded.get(first_routine.routine_id).group_id, first.group_id)
        self.assertEqual(reloaded.get(third_routine.routine_id).group_id, third.group_id)
        self.assertEqual(
            {routine.routine_id for routine in reloaded.routines},
            {first_routine.routine_id, third_routine.routine_id},
        )

        added = reloaded.add_group("Added later")
        self.assertEqual(reloaded.groups[-1].group_id, added.group_id)
        self.assertTrue(reloaded.delete_group(second.group_id))
        self.assertEqual(
            [group.group_id for group in reloaded.groups],
            [third.group_id, first.group_id, added.group_id],
        )

    def test_routines_can_move_between_groups_and_reorder(self) -> None:
        first_group = self.store.add_group("First")
        second_group = self.store.add_group("Second")
        first = self.store.add("First routine", group_id=first_group.group_id)
        second = self.store.add("Second routine", group_id=first_group.group_id)
        third = self.store.add("Third routine", group_id=second_group.group_id)

        self.store.move_routine(second.routine_id, first_group.group_id, 0)
        self.assertEqual(
            [routine.routine_id for routine in self.store.grouped(first_group.group_id)],
            [second.routine_id, first.routine_id],
        )

        self.store.move_routine(first.routine_id, second_group.group_id, 0)
        self.assertEqual(
            [routine.routine_id for routine in self.store.grouped(second_group.group_id)],
            [first.routine_id, third.routine_id],
        )

    def test_routine_crud_and_duplicate_detaches_service_relationships(self) -> None:
        group = self.store.add_group("Stream")
        routine = self.store.add(
            "Going Live",
            trigger_id="manual-1",
            group_id=group.group_id,
            description="Prepare the show",
        )
        task = self.store.add_task(
            routine.routine_id,
            task_type="test.example",
            name="First task",
            config={"value": 1},
        )

        changed = self.store.update(
            routine.routine_id,
            name="Start Stream",
            enabled=False,
            description="Updated",
        )
        duplicate = self.store.duplicate(routine.routine_id)

        self.assertEqual(changed.name, "Start Stream")
        self.assertFalse(changed.enabled)
        self.assertEqual(duplicate.group_id, group.group_id)
        self.assertEqual(duplicate.trigger_id, "")
        self.assertEqual(duplicate.managed_by, "")
        self.assertNotEqual(duplicate.tasks[0].task_id, task.task_id)
        self.assertTrue(self.store.delete(duplicate.routine_id))

    def test_task_crud_preserves_order_and_copies_configuration(self) -> None:
        routine = self.store.add("Example")
        first = self.store.add_task(
            routine.routine_id,
            task_type="test.example",
            name="First",
            config={"nested": {"value": 1}},
        )
        second = self.store.add_task(
            routine.routine_id,
            task_type="test.example",
            name="Second",
        )
        self.store.update_task(
            routine.routine_id,
            first.task_id,
            name="Updated",
            enabled=False,
        )
        copied = self.store.duplicate_task(routine.routine_id, first.task_id)
        self.store.move_task(routine.routine_id, second.task_id, 0)

        saved = self.store.get(routine.routine_id)
        self.assertEqual(
            [task.task_id for task in saved.tasks],
            [second.task_id, first.task_id, copied.task_id],
        )
        self.assertEqual(saved.tasks[1].name, "Updated")
        self.assertFalse(saved.tasks[1].enabled)
        self.assertEqual(saved.tasks[2].config, {"nested": {"value": 1}})
        self.assertTrue(self.store.delete_task(routine.routine_id, copied.task_id))

    def test_task_order_can_be_saved_atomically(self) -> None:
        routine = self.store.add("Example")
        first = self.store.add_task(
            routine.routine_id, task_type="test.example", name="First"
        )
        second = self.store.add_task(
            routine.routine_id, task_type="test.example", name="Second"
        )

        self.store.reorder_tasks(routine.routine_id, [second.task_id, first.task_id])

        self.assertEqual(
            [task.task_id for task in self.store.get(routine.routine_id).tasks],
            [second.task_id, first.task_id],
        )
        with self.assertRaisesRegex(ValueError, "every task exactly once"):
            self.store.reorder_tasks(routine.routine_id, [first.task_id])

    def test_managed_update_preserves_extra_tasks_and_primary_task_position(self) -> None:
        routine = self.store.create_managed(
            trigger_id="trigger-1",
            name="Command",
            managed_by="twitch.command",
            task_type="twitch.send_chat_message",
            task_name="Response",
            task_config={"message": "Before"},
        )
        primary_id = routine.tasks[0].task_id
        extra = self.store.add_task(
            routine.routine_id,
            task_type="test.example",
            name="Extra",
            index=0,
        )
        self.store.update_managed_task(
            routine.routine_id,
            name="Updated command",
            managed_by="twitch.command",
            task_type="twitch.send_chat_message",
            task_name="Response",
            task_config={"message": "After"},
        )

        saved = self.store.get(routine.routine_id)
        self.assertEqual([task.task_id for task in saved.tasks], [extra.task_id, primary_id])
        self.assertEqual(saved.tasks[1].config["message"], "After")
        with self.assertRaisesRegex(ValueError, "service-managed task"):
            self.store.delete_task(routine.routine_id, primary_id)
        with self.assertRaisesRegex(ValueError, "through their trigger"):
            self.store.delete(routine.routine_id)

    def test_failed_write_does_not_change_in_memory_editor_state(self) -> None:
        group = self.store.add_group("Original")
        with patch(
            "shared.streamhouse_runtime.json_store.atomic_write_bytes",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(OSError):
                self.store.update_group(group.group_id, name="Changed")

        self.assertEqual(self.store.get_group(group.group_id).name, "Original")

    def test_discarded_pre_alpha_routine_schema_is_rejected(self) -> None:
        self.store.path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "routines": [
                        {
                            "routine_id": "legacy-routine",
                            "name": "Legacy",
                            "trigger_id": "legacy-trigger",
                            "tasks": [
                                {
                                    "task_id": "legacy-task",
                                    "task_type": "test.example",
                                    "name": "Legacy task",
                                    "config": {"value": 1},
                                }
                            ],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "Unsupported routine schema"):
            self.store.load()

    def test_nested_if_round_trips_in_current_routine_schema(self) -> None:
        routine = self.store.add("Nested")
        condition = self.store.add_task(
            routine.routine_id,
            task_type="core.if",
            name="If command data",
            config={"left": "{command.data}", "operator": "equals", "right": "yes"},
            then_tasks=[
                TaskDefinition("then-task", "test.example", "Then task", {"value": 1})
            ],
            else_tasks=[
                TaskDefinition("else-task", "test.example", "Else task", {"value": 2})
            ],
        )

        payload = json.loads(self.store.path.read_text(encoding="utf-8"))
        reloaded = RoutineStore(self.store.path)
        reloaded.load()
        saved = reloaded.get(routine.routine_id).tasks[0]

        self.assertEqual(payload["version"], 5)
        self.assertEqual(saved.task_id, condition.task_id)
        self.assertEqual(saved.then_tasks[0].task_id, "then-task")
        self.assertEqual(saved.else_tasks[0].config, {"value": 2})

        reloaded.update_task(
            routine.routine_id,
            condition.task_id,
            then_tasks=[
                TaskDefinition("second", "test.example", "Second"),
                TaskDefinition("first", "test.example", "First"),
            ],
        )
        final_store = RoutineStore(self.store.path)
        final_store.load()
        self.assertEqual(
            [task.task_id for task in final_store.get(routine.routine_id).tasks[0].then_tasks],
            ["second", "first"],
        )

    def test_if_tree_moves_real_tasks_between_root_and_branches(self) -> None:
        routine = self.store.add("Tree")
        condition = self.store.add_task(
            routine.routine_id,
            task_type="core.if",
            name="If live",
            config={"left": "{stream.live}", "operator": "equals", "right": "true"},
        )
        child = self.store.add_task(
            routine.routine_id,
            task_type="test.example",
            name="Child",
        )

        self.store.move_task_to_branch(
            routine.routine_id,
            child.task_id,
            condition.task_id,
            "then",
            0,
        )
        nested = self.store.get(routine.routine_id).tasks[0].then_tasks[0]
        self.assertEqual(nested.task_id, child.task_id)

        self.store.move_task_to_branch(
            routine.routine_id,
            child.task_id,
            "",
            "root",
            1,
        )
        self.assertEqual(
            [task.task_id for task in self.store.get(routine.routine_id).tasks],
            [condition.task_id, child.task_id],
        )

    def test_if_tree_moves_between_nested_branches_and_rejects_cycles(self) -> None:
        routine = self.store.add("Nested move")
        inner = TaskDefinition(
            "inner",
            "core.if",
            "Inner",
            {"left": "1", "operator": "equals", "right": "1"},
        )
        outer = self.store.add_task(
            routine.routine_id,
            task_type="core.if",
            name="Outer",
            config={"left": "1", "operator": "equals", "right": "1"},
            then_tasks=[inner],
            else_tasks=[TaskDefinition("child", "test.example", "Child")],
        )

        self.store.move_task_to_branch(
            routine.routine_id,
            "child",
            "inner",
            "then",
            0,
        )
        saved = self.store.get(routine.routine_id).tasks[0]
        self.assertEqual(saved.then_tasks[0].then_tasks[0].task_id, "child")
        with self.assertRaisesRegex(ValueError, "own subtree"):
            self.store.move_task_to_branch(
                routine.routine_id,
                outer.task_id,
                "inner",
                "else",
                0,
            )

    def test_nested_task_edit_duplicate_and_delete_preserve_sibling_ownership(self) -> None:
        routine = self.store.add("Nested lifecycle")
        condition = self.store.add_task(
            routine.routine_id,
            task_type="core.if",
            name="If",
            config={"left": "1", "operator": "equals", "right": "1"},
            then_tasks=[TaskDefinition("child", "test.example", "Child")],
        )

        updated = self.store.update_task(
            routine.routine_id,
            "child",
            name="Edited",
        )
        copied = self.store.duplicate_task(routine.routine_id, updated.task_id)
        self.assertNotEqual(copied.task_id, updated.task_id)
        self.assertEqual(
            [task.name for task in self.store.get(routine.routine_id).tasks[0].then_tasks],
            ["Edited", "Edited Copy"],
        )
        self.assertTrue(self.store.delete_task(routine.routine_id, updated.task_id))
        self.assertEqual(
            [task.task_id for task in self.store.get(routine.routine_id).tasks[0].then_tasks],
            [copied.task_id],
        )
        self.assertEqual(self.store.get(routine.routine_id).tasks[0].task_id, condition.task_id)

    def test_else_if_chain_preserves_final_else_and_stable_ids(self) -> None:
        routine = self.store.add("Branches")
        condition = self.store.add_task(
            routine.routine_id,
            task_type="core.if",
            name="If reward",
            config={"left": "{event.reward}", "operator": "equals", "right": "coffee"},
            else_tasks=[TaskDefinition("fallback", "test.example", "Fallback")],
        )

        else_if = self.store.add_else_if_branch(
            routine.routine_id,
            condition.task_id,
        )
        saved = self.store.get(routine.routine_id).tasks[0]

        self.assertEqual(saved.task_id, condition.task_id)
        self.assertEqual(saved.else_tasks[0].task_id, else_if.task_id)
        self.assertEqual(saved.else_tasks[0].config["branch_role"], "else_if")
        self.assertEqual(saved.else_tasks[0].else_tasks[0].task_id, "fallback")

        self.assertTrue(
            self.store.delete_else_if_branch(routine.routine_id, else_if.task_id)
        )
        restored = self.store.get(routine.routine_id).tasks[0]
        self.assertEqual(restored.else_tasks[0].task_id, "fallback")

    def test_released_single_if_condition_normalizes_without_schema_bump(self) -> None:
        routine = self.store.add("Old If")
        condition = self.store.add_task(
            routine.routine_id,
            task_type="core.if",
            name="If old",
            config={"left": "coffee", "operator": "equals", "right": "coffee"},
        )
        payload = json.loads(self.store.path.read_text(encoding="utf-8"))
        saved = payload["routines"][0]["tasks"][0]

        self.assertEqual(payload["version"], 5)
        self.assertEqual(saved["task_id"], condition.task_id)
        self.assertEqual(saved["config"]["condition_join"], "and")
        self.assertEqual(saved["config"]["conditions"][0]["left"], "coffee")

    def test_previous_routine_schema_is_rejected_without_compatibility(self) -> None:
        self.store.path.write_text(
            json.dumps({"version": 4, "groups": [], "routines": []}),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "Unsupported routine schema"):
            self.store.load()

    def test_current_schema_never_invents_missing_persisted_identity(self) -> None:
        group = self.store.add_group("Alerts")
        routine = self.store.add("Nested", group_id=group.group_id)
        self.store.add_task(
            routine.routine_id,
            task_type="core.if",
            name="If",
            config={"left": "1", "operator": "equals", "right": "1"},
            then_tasks=[TaskDefinition("child-id", "test.example", "Child")],
        )
        original = json.loads(self.store.path.read_text(encoding="utf-8"))

        mutations = {
            "group": lambda payload: payload["groups"][0].pop("group_id"),
            "routine": lambda payload: payload["routines"][0].pop("routine_id"),
            "task": lambda payload: payload["routines"][0]["tasks"][0].pop("task_id"),
            "nested task": lambda payload: payload["routines"][0]["tasks"][0]["then_tasks"][0].pop("task_id"),
        }
        for label, mutate in mutations.items():
            with self.subTest(label=label):
                payload = deepcopy(original)
                mutate(payload)
                with self.assertRaisesRegex(ValueError, "stable ID"):
                    RoutineStore(self.store.path)._parse_payload(payload)

    def test_current_schema_rejects_malformed_task_structure_without_dropping_it(self) -> None:
        routine = self.store.add("Structured")
        self.store.add_task(
            routine.routine_id,
            task_type="test.example",
            name="Task",
            config={"value": 1},
        )
        original = json.loads(self.store.path.read_text(encoding="utf-8"))

        mutations = {
            "task collection": lambda payload: payload["routines"][0].__setitem__("tasks", {}),
            "task entry": lambda payload: payload["routines"][0].__setitem__("tasks", ["bad"]),
            "task config": lambda payload: payload["routines"][0]["tasks"][0].__setitem__("config", []),
            "nested collection": lambda payload: payload["routines"][0]["tasks"][0].__setitem__("then_tasks", {}),
        }
        for label, mutate in mutations.items():
            with self.subTest(label=label):
                payload = deepcopy(original)
                mutate(payload)
                with self.assertRaises(ValueError):
                    RoutineStore(self.store.path)._parse_payload(payload)

    def test_duplicate_if_regenerates_every_nested_task_id(self) -> None:
        routine = self.store.add("Duplicate nested")
        condition = self.store.add_task(
            routine.routine_id,
            task_type="core.if",
            name="If",
            config={"left": "1", "operator": "equals", "right": "1"},
            then_tasks=[
                TaskDefinition(
                    "nested-if",
                    "core.if",
                    "Nested If",
                    {"left": "2", "operator": "equals", "right": "2"},
                    then_tasks=[TaskDefinition("leaf", "test.example", "Leaf")],
                )
            ],
        )

        copied = self.store.duplicate_task(routine.routine_id, condition.task_id)

        self.assertNotEqual(copied.task_id, condition.task_id)
        self.assertNotEqual(copied.then_tasks[0].task_id, "nested-if")
        self.assertNotEqual(copied.then_tasks[0].then_tasks[0].task_id, "leaf")


class SendTwitchChatMessageTaskTests(unittest.TestCase):
    def test_task_renders_trigger_context_and_uses_bot_account(self) -> None:
        twitch_service = Mock()
        twitch_service.send_message.return_value = True
        twitch_service.prepare_automation_write.side_effect = (
            lambda method, *args, cancellation=None, **kwargs:
            (lambda: getattr(twitch_service, method)(*args, **kwargs), lambda: True)
        )
        handler = SendTwitchChatMessageTask(twitch_service)
        task = TaskDefinition(
            task_id="task-1",
            task_type=handler.task_type,
            name="Send response",
            config={"message": "Hello {user.display_name} in {stream.channel}", "as_bot": True},
        )

        result = handler.execute(
            task,
            TriggerEvent(
                trigger_id="trigger-1",
                service="twitch",
                trigger_type="command",
                context={"user.display_name": "Viewer", "stream.channel": "streamhouse"},
            ),
        )

        self.assertTrue(result.succeeded)
        twitch_service.send_message.assert_called_once_with(
            "Hello Viewer in streamhouse",
            as_bot=True,
        )


if __name__ == "__main__":
    unittest.main()
