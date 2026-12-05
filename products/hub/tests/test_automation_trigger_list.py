import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton

from products.hub.automation.core_triggers import CoreTriggerStore
from products.hub.automation.models import TaskDefinition
from products.hub.automation.routines import RoutineStore
from products.hub.automation.service import AutomationService
from products.hub.automation.tasks import TaskRegistry
from products.hub.integrations.music_triggers import MusicTriggerStore
from products.hub.modules import (
    Availability,
    TriggerProviderContribution,
    TriggerProviderRegistry,
)
from products.hub.obs_service.triggers import OBS_TRIGGER_TYPES, ObsTriggerStore
from products.hub.twitch.automation_triggers import TwitchEventTriggerStore
from products.hub.twitch.commands import TwitchCommandTriggerStore
from products.hub.ui.automation_page import AutomationPage
from products.hub.ui.automation_task_cards import IfTaskCardWidget, TaskCardWidget


class AutomationTriggerListTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.routine_store = RoutineStore(root / "routines.json")
        self.command_store = TwitchCommandTriggerStore(
            root / "commands.json",
            self.routine_store,
        )
        self.event_store = TwitchEventTriggerStore(
            root / "event-triggers.json",
            self.routine_store,
        )
        self.core_store = CoreTriggerStore(
            root / "core-triggers.json",
            self.routine_store,
        )
        self.music_store = MusicTriggerStore(
            root / "music-triggers.json",
            self.routine_store,
        )
        self.obs_store = ObsTriggerStore(
            root / "obs-triggers.json",
            self.routine_store,
        )
        self.task_registry = TaskRegistry()
        self.automation_service = AutomationService(
            self.routine_store,
            self.task_registry,
        )
        providers = TriggerProviderRegistry()
        self.obs_availability = Mock(return_value=Availability(True))
        providers.register(
            TriggerProviderContribution(
                provider_id="obs.automation",
                owner_module_id="streamhouse.obs",
                display_name="OBS",
                store=self.obs_store,
                event_types=OBS_TRIGGER_TYPES,
                availability=self.obs_availability,
            )
        )
        self.page = AutomationPage(
            self.routine_store,
            self.command_store,
            self.event_store,
            self.core_store,
            self.music_store,
            self.task_registry,
            self.automation_service,
            trigger_provider_registry=providers,
        )

    def tearDown(self) -> None:
        self.page.queue_timer.stop()
        self.page.close()
        self.page.deleteLater()
        self.application.processEvents()
        self.directory.cleanup()

    def test_unresolved_saved_links_are_counted_and_only_removed_after_confirmation(self) -> None:
        routine = self.routine_store.add("Preserved routine")
        task = self.routine_store.add_task(
            routine.routine_id, task_type="core.comment", name="Keep this task",
        )
        self.routine_store.link_trigger(routine.routine_id, "missing-primary")
        valid = self.event_store.add(routine.routine_id, "channel.raid")
        self.routine_store.link_trigger(routine.routine_id, "missing-secondary")
        self.page.select_routine(routine.routine_id)
        self.assertEqual(self.page.editor_tabs.tabText(0), "Triggers (3)")
        self.assertIn("2 unresolved trigger links", self.page.routine_summary_label.text())
        self.assertEqual(self.page.trigger_list.count(), 3)
        self.page._select_trigger("unresolved", "missing-primary")
        self.assertIn("missing-primary", self.page.trigger_list.currentItem().toolTip())
        self.assertFalse(self.page.edit_trigger_button.isEnabled())
        self.assertTrue(self.page.remove_trigger_button.isEnabled())
        self.page._edit_trigger()  # No dialog from double-click or a direct edit action.
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            self.page._remove_trigger()
        self.assertEqual(self.routine_store.get(routine.routine_id).trigger_ids, (
            "missing-primary", valid.trigger_id, "missing-secondary",
        ))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.page._remove_trigger()
        saved = RoutineStore(self.routine_store.path)
        saved.load()
        self.assertEqual(saved.get(routine.routine_id).trigger_ids, (
            valid.trigger_id, "missing-secondary",
        ))
        self.assertEqual(saved.matching(valid.trigger_id)[0].tasks[0].task_id, task.task_id)
        self.assertIn("no definition", self.page.trigger_list.itemWidget(
            self.page.trigger_list.item(1)
        ).accessibleName())
        self.assertIs(self.event_store.get(valid.trigger_id), valid)
        self.assertEqual(self.page.editor_tabs.tabText(0), "Triggers (2)")
        self.assertIn("1 unresolved trigger link", self.page.routine_summary_label.text())

    def test_unavailable_provider_definition_is_not_an_unresolved_link(self) -> None:
        routine = self.routine_store.add("Offline OBS routine")
        trigger = self.obs_store.add(routine.routine_id, "CurrentProgramSceneChanged")
        self.obs_availability.return_value = Availability(False, "OBS module is disabled or unavailable.")
        self.page.select_routine(routine.routine_id)
        self.assertEqual(self.page._selected_trigger(), ("obs", trigger.trigger_id))
        self.assertIn("OBS module is disabled or unavailable", self.page.routine_summary_label.text())
        item = self.page.trigger_list.currentItem()
        card = self.page.trigger_list.itemWidget(item)
        self.assertEqual(card.content.issues, ("OBS module is disabled or unavailable.",))
        self.assertEqual(card.state_label.text(), "Unavailable")
        self.assertEqual(item.toolTip().count("OBS module is disabled or unavailable"), 1)
        self.assertNotIn("unresolved", self.page.routine_summary_label.text())

    def test_double_click_uses_shared_editor_for_core_twitch_and_obs(self) -> None:
        routine = self.routine_store.add("Double-click trigger editors")
        twitch_trigger = self.event_store.add(routine.routine_id, "channel.raid")
        core_trigger = self.core_store.add(
            routine.routine_id,
            "application.started",
            enabled=False,
        )
        obs_trigger = self.obs_store.add(
            routine.routine_id,
            "CurrentProgramSceneChanged",
        )
        self.page.select_routine(routine.routine_id)
        self.page._edit_event_trigger = Mock()
        self.page._edit_core_trigger = Mock()
        self.page._edit_obs_trigger = Mock()
        self.page.automation_service.run_routine = Mock()

        for kind, trigger_id, editor in (
            ("event", twitch_trigger.trigger_id, self.page._edit_event_trigger),
            ("core", core_trigger.trigger_id, self.page._edit_core_trigger),
            ("obs", obs_trigger.trigger_id, self.page._edit_obs_trigger),
        ):
            self.page._select_trigger(kind, trigger_id)
            item = self.page.trigger_list.currentItem()
            self.assertIsNotNone(item)
            self.page.trigger_list.itemDoubleClicked.emit(item)
            self.assertEqual(editor.call_count, 1)

        self.assertFalse(core_trigger.enabled)
        self.page.automation_service.run_routine.assert_not_called()

    def test_empty_space_is_inert_and_edit_button_still_uses_same_path(self) -> None:
        routine = self.routine_store.add("Trigger edit controls")
        trigger = self.core_store.add(
            routine.routine_id,
            "application.started",
        )
        self.page.select_routine(routine.routine_id)
        self.page._edit_core_trigger = Mock()

        self.page._edit_trigger_item(None)
        self.page._edit_core_trigger.assert_not_called()

        self.page._select_trigger("core", trigger.trigger_id)
        self.page._edit_core_trigger.assert_not_called()
        self.page.edit_trigger_button.click()
        self.page._edit_core_trigger.assert_called_once()

    def test_if_trigger_card_uses_plain_summary(self) -> None:
        routine = self.routine_store.add("Conditional start")
        trigger = self.core_store.add_if(
            routine.routine_id,
            condition_join="and",
            conditions=[
                {
                    "left": "{obs.current_scene}",
                    "operator": "equals",
                    "right": "Game",
                    "ignore_case": False,
                    "group_id": "",
                }
            ],
            firing_mode="becomes_true",
        )

        content = self.page._core_trigger_card_content(trigger)

        self.assertEqual(content.title, "Core — If")
        self.assertIn("{obs.current_scene}", content.summary)
        self.assertIn("Becomes True", content.summary)
        self.assertNotIn("conditions", content.summary)

    def test_if_tree_renders_real_branch_lists_and_nested_cards(self) -> None:
        routine = self.routine_store.add("Tree")
        condition = self.routine_store.add_task(
            routine.routine_id,
            task_type="core.if",
            name="If live",
            config={"left": "{stream.live}", "operator": "equals", "right": "true"},
            then_tasks=[TaskDefinition("then", "core.wait", "Then")],
            else_tasks=[TaskDefinition("else", "core.wait", "Else")],
        )
        self.page.select_routine(routine.routine_id)

        card = self.page.task_list.itemWidget(self.page.task_list.item(0))
        self.assertIsInstance(card, IfTaskCardWidget)
        self.assertEqual(
            [
                branch.findChild(QLabel, "automationIfBranchLabel").text()
                for branch in card.branches
            ],
            ["IF", "ELSE"],
        )
        self.assertEqual(set(self.page._task_items_by_id), {condition.task_id, "then", "else"})
        for task_id in ("then", "else"):
            task_list, item = self.page._task_items_by_id[task_id]
            self.assertIsInstance(task_list.itemWidget(item), TaskCardWidget)

    def test_if_tree_moves_tasks_between_root_and_branch_lists(self) -> None:
        routine = self.routine_store.add("Move")
        condition = self.routine_store.add_task(
            routine.routine_id,
            task_type="core.if",
            name="If",
            config={"left": "1", "operator": "equals", "right": "1"},
        )
        child = self.routine_store.add_task(
            routine.routine_id,
            task_type="core.wait",
            name="Wait",
        )
        self.page.select_routine(routine.routine_id)

        self.page._task_moved(
            routine.routine_id,
            child.task_id,
            "",
            "root",
            condition.task_id,
            "then",
            0,
        )

        saved = self.routine_store.get(routine.routine_id)
        self.assertEqual(saved.tasks[0].then_tasks[0].task_id, child.task_id)
        self.assertIn(child.task_id, self.page._task_items_by_id)

    def test_if_tree_else_if_and_collapse_use_same_parent_card(self) -> None:
        routine = self.routine_store.add("Branches")
        condition = self.routine_store.add_task(
            routine.routine_id,
            task_type="core.if",
            name="If",
            config={"left": "{event.reward}", "operator": "equals", "right": "coffee"},
        )
        branch = self.routine_store.add_else_if_branch(
            routine.routine_id,
            condition.task_id,
        )
        self.page.select_routine(routine.routine_id)
        card = self.page.task_list.itemWidget(self.page.task_list.item(0))

        self.assertEqual(len(card.branches), 3)
        self.assertIsNotNone(
            card.findChild(QPushButton, "automationElseIfEditCondition")
        )
        self.page._toggle_if_collapsed(condition.task_id, True)
        collapsed = self.page.task_list.itemWidget(self.page.task_list.item(0))
        self.assertTrue(collapsed.branch_container.isHidden())


if __name__ == "__main__":
    unittest.main()
