from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox
from shiboken6 import delete

from products.hub.automation.models import TaskDefinition
from products.hub.twitch.engagement import ENGAGEMENT_TASKS
from products.hub.twitch.general_catalog import GENERAL_TASKS
from products.hub.ui.automation_page import AutomationPage, TaskTestDialog


_EXISTING_WRITES = (
    "twitch.send_chat_message", "twitch.send_pinned_message", "twitch.shoutout_user",
    "twitch.run_commercial", "twitch.snooze_ad", "twitch.update_stream_title",
    "twitch.update_stream_category", "twitch.moderate_user", "twitch.update_redemption",
)
_ENGAGEMENT_WRITES = tuple(
    task_type for task_type, (_, _, operation) in ENGAGEMENT_TASKS.items()
    if operation != "get"
)
_GENERAL_WRITES = tuple(
    task_type for task_type in GENERAL_TASKS if task_type != "twitch.get_hype_train_status"
)


@pytest.mark.parametrize("task_type", _EXISTING_WRITES + _ENGAGEMENT_WRITES + _GENERAL_WRITES)
def test_twitch_write_has_external_action_description(task_type):
    assert AutomationPage._task_external_effect(TaskDefinition("task", task_type, "Test"))


@pytest.mark.parametrize("task_type", (
    "twitch.get_hype_train_status", "twitch.get_poll_information",
    "twitch.get_prediction_information",
))
def test_newer_twitch_reads_have_no_write_warning(task_type):
    assert AutomationPage._task_external_effect(TaskDefinition("task", task_type, "Test")) == ""


def test_clear_chat_warning_reaches_selected_task_and_routine_previews():
    app = QApplication.instance() or QApplication([])
    task = TaskDefinition("task", "twitch.clear_chat", "Clear Chat")
    description = AutomationPage._task_external_effect(task)
    dialog = TaskTestDialog(task, {}, description)
    try:
        labels = [label.text() for label in dialog.findChildren(QLabel)]
        assert "External action: Clears messages from the connected Twitch channel's chat" in labels
        assert "No external side effect was detected for this task." not in labels
    finally:
        delete(dialog)

    page = SimpleNamespace(
        routine_store=Mock(),
        automation_service=Mock(),
        _task_external_effect=AutomationPage._task_external_effect,
    )
    page.routine_store.get.return_value = SimpleNamespace(name="Example", tasks=[task])
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as confirm:
        AutomationPage._test_routine(page, "example")
    assert description in confirm.call_args.args[2]
    page.automation_service.run_routine.assert_not_called()
