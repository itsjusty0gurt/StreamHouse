"""Bridge the Twitch general-purpose operations into root routine execution."""
from functools import partial

from products.hub.automation.cancellation import current_cancellation
from products.hub.automation.models import TaskExecutionResult
from products.hub.automation.variable_registry import PLACEHOLDER_PATTERN, render_placeholders
from products.hub.twitch.engagement import EngagementError
from products.hub.twitch.engagement_tasks import _off_gui
from products.hub.twitch.general_actions import TwitchActionError
from products.hub.twitch.general_catalog import GENERAL_INPUTS, GENERAL_OUTPUTS


class TwitchGeneralTask:
    def __init__(self, service, task_type, resolver):
        self.service, self.task_type, self.resolver = service, task_type, resolver

    def execute(self, task, trigger):
        context = trigger.context
        config = dict(task.config)
        status = {
            "twitch.create_clip": "clip_creation_status",
            "twitch.get_hype_train_status": "hype_train_lookup_status",
        }.get(self.task_type)
        source = dict(context)
        if status:
            if not isinstance(context, dict):
                return TaskExecutionResult(task.task_id, task.task_type, False, "Twitch outputs need a routine execution context.")
            for output in GENERAL_OUTPUTS[self.task_type]:
                context.pop(f"automation.{output}", None)
        try:
            for key in GENERAL_INPUTS[self.task_type]:
                if key not in config:
                    continue
                if (
                    (key == "follower_mode_duration" and config.get("follower_mode") != "on")
                    or (key == "slow_mode_wait_time" and config.get("slow_mode") != "on")
                ):
                    continue
                template = str(config[key])
                values = dict(source)
                if self.resolver is not None:
                    values.update(self.resolver(template, source))
                if any(
                    name not in values or str(values[name]).strip() in {"", "—", "--"}
                    for name in PLACEHOLDER_PATTERN.findall(template)
                ):
                    raise TwitchActionError("A Twitch task input contains an unavailable Variable.")
                config[key] = render_placeholders(template, values).strip()
            detail, outputs = _off_gui(partial(
                self.service.general_actions.execute, self.task_type, config, cancellation=current_cancellation(),
            ))
        except (EngagementError, TwitchActionError, PermissionError) as error:
            if status:
                context[f"automation.{status}"] = getattr(error, "status", "missing_permission")
            return TaskExecutionResult(task.task_id, task.task_type, False, str(error))
        except (AttributeError, KeyError, TypeError, ValueError, RuntimeError):
            if status:
                context[f"automation.{status}"] = "error"
            return TaskExecutionResult(task.task_id, task.task_type, False, "Twitch action could not be verified. Check Twitch before retrying a write.")
        if status:
            context.update({f"automation.{key}": value for key, value in outputs.items()})
        return TaskExecutionResult(task.task_id, task.task_type, True, detail)
