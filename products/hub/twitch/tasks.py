from __future__ import annotations

import re
from collections.abc import Callable
from random import choice
from typing import Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from products.hub.automation.async_tasks import TaskOperation, TaskOperationCancelled, run_task_execution
from products.hub.automation.cancellation import current_cancellation

from products.hub.automation.models import TaskDefinition, TaskExecutionResult, TriggerEvent
from products.hub.automation.variable_outputs import automation_output_name, output_id
from products.hub.automation.variable_registry import (
    PLACEHOLDER_PATTERN,
    VariableDefinition,
    VariableRegistry,
    render_placeholders,
    validate_variable_name,
    validate_placeholders,
)
from products.hub.twitch.channel_information import ChannelInformationStore
from products.hub.twitch.engagement import ENGAGEMENT_LABELS
from products.hub.twitch.engagement_tasks import TwitchEngagementTask
from products.hub.twitch.general_catalog import GENERAL_TASKS
from products.hub.twitch.general_tasks import TwitchGeneralTask
from products.hub.twitch.service import TwitchService
from shared.streamhouse_runtime.logger import Logger


class SendTwitchChatMessageTask:
    task_type = "twitch.send_chat_message"
    TEMPLATE_PATTERN = PLACEHOLDER_PATTERN

    def __init__(
        self,
        twitch_service: TwitchService,
        variable_registry: VariableRegistry | None = None,
    ) -> None:
        self.twitch_service = twitch_service
        self.variable_registry = variable_registry

    def execute(
        self, task: TaskDefinition, trigger: TriggerEvent,
    ) -> TaskExecutionResult:
        return run_task_execution(self.execute_resumable(task, trigger))

    async def execute_resumable(
        self,
        task: TaskDefinition,
        trigger: TriggerEvent,
    ) -> TaskExecutionResult:
        template = str(task.config.get("message", "")).strip()
        context = dict(trigger.context)
        if self.variable_registry is not None:
            for name in self.TEMPLATE_PATTERN.findall(template):
                if name in context:
                    continue
                snapshot = self.variable_registry.resolve(name, context)
                if snapshot is not None and snapshot.available:
                    context[name] = snapshot.display_value
        try:
            self.validate_template(
                template,
                context,
                registry=self.variable_registry,
            )
        except ValueError as error:
            return TaskExecutionResult(
                task_id=task.task_id,
                task_type=task.task_type,
                succeeded=False,
                detail=str(error),
            )
        missing = sorted(
            name
            for name in set(self.TEMPLATE_PATTERN.findall(template))
            if name not in context
        )
        unavailable = sorted(
            name
            for name in set(self.TEMPLATE_PATTERN.findall(template))
            if str(
                context.get(
                    (
                        validate_variable_name(f"{name}_status")
                        if name.count(".") > 1
                        else automation_output_name(name, "status")
                    )
                    if name.startswith("automation.")
                    else "",
                    "",
                )
            ).casefold()
            in {"missing", "unavailable", "error"}
        )
        blocked = missing or unavailable
        if blocked:
            return TaskExecutionResult(
                task_id=task.task_id,
                task_type=task.task_type,
                succeeded=False,
                detail=f"Message not sent because {{{blocked[0]}}} is unavailable.",
            )
        message = self.render(template, context)[:500]
        if not message.strip():
            return TaskExecutionResult(
                task_id=task.task_id,
                task_type=task.task_type,
                succeeded=False,
                detail="Message not sent because the rendered message is empty.",
            )
        try:
            succeeded = await _complete_write(
                self.twitch_service, "send_message", message, as_bot=bool(task.config.get("as_bot", True)),
            )
        except (HTTPError, OSError, ValueError) as error:
            return _task_result(task, _write_error(error), False)
        return TaskExecutionResult(
            task_id=task.task_id,
            task_type=task.task_type,
            succeeded=succeeded,
            detail="Sent Twitch chat message." if succeeded else "Twitch send failed.",
        )

    @classmethod
    def validate_template(
        cls,
        template: str,
        allowed_variables: Mapping[str, object] | set[str] | tuple[str, ...] = (),
        *,
        registry: VariableRegistry | None = None,
        extra_definitions: tuple[VariableDefinition, ...] = (),
    ) -> None:
        if not template or len(template) > 500:
            raise ValueError("Twitch messages must contain 1-500 characters.")
        validate_placeholders(
            template,
            allowed_variables,
            registry=registry,
            extra_definitions=extra_definitions,
        )

    @classmethod
    def render(cls, template: str, values: Mapping[str, str]) -> str:
        return render_placeholders(template, values, strip_values=True)


TWITCH_TASK_LABELS = {
    SendTwitchChatMessageTask.task_type: "Twitch — Send chat message",
    "twitch.resolve_user": "Twitch — Resolve user",
    "twitch.shoutout_user": "Twitch — Shoutout User",
    "twitch.get_user_clip": "Twitch — Get User Clip",
    "twitch.get_user_info": "Twitch — Get User Info",
    "twitch.get_stream_information": "Twitch — Get stream information",
    "twitch.get_follow_relationship": "Twitch — Get follow relationship",
    "twitch.build_command_list": "Twitch — Build command list",
    "twitch.build_social_links_message": "Twitch — Build social links message",
    "twitch.send_pinned_message": "Twitch — Send and pin chat message",
    "twitch.run_commercial": "Twitch — Run commercial",
    "twitch.snooze_ad": "Twitch — Snooze next ad",
    "twitch.update_stream_title": "Twitch — Change stream title",
    "twitch.update_stream_category": "Twitch — Change stream category",
    "twitch.moderate_user": "Twitch — Moderate user",
    "twitch.update_redemption": "Twitch — Fulfill or refund redemption",
    **ENGAGEMENT_LABELS,
    **{key: f"Twitch — {value[0]}" for key, value in GENERAL_TASKS.items()},
}

TWITCH_INFORMATION_TASK_TYPES = frozenset(
    {
        "twitch.resolve_user",
        "twitch.get_stream_information",
        "twitch.get_follow_relationship",
        "twitch.get_user_clip",
        "twitch.get_user_info",
        "twitch.build_social_links_message",
    }
)


def _mutable_context(trigger: TriggerEvent) -> dict[str, str]:
    if not isinstance(trigger.context, dict):
        raise ValueError("Twitch task output requires a mutable routine context.")
    return trigger.context


def _publish(context: dict[str, str], values: Mapping[str, object]) -> None:
    context.update(
        {automation_output_name(name): str(value) for name, value in values.items()}
    )


def _output(context: Mapping[str, str], name: str, default: str = "") -> str:
    return str(context.get(automation_output_name(name), default))


def _set_output(context: dict[str, str], name: str, value: object) -> None:
    context[automation_output_name(name)] = str(value)


def _obs_clip_embed_url(clip: Mapping[str, object]) -> str:
    clip_id = str(clip.get("id", "")).strip()
    embed_url = str(clip.get("embed_url", "")).strip()
    if not clip_id or not embed_url:
        raise ValueError("Twitch returned incomplete clip embed information.")
    try:
        parsed = urlsplit(embed_url)
        parameters = parse_qsl(parsed.query, keep_blank_values=True)
    except ValueError as error:
        raise ValueError("Twitch returned an invalid clip embed URL.") from error
    if (
        parsed.scheme.casefold() != "https"
        or parsed.netloc.casefold() != "clips.twitch.tv"
        or parsed.path != "/embed"
    ):
        raise ValueError("Twitch returned an invalid clip embed URL.")
    embedded_clip_ids = [
        value for key, value in parameters if key.casefold() == "clip"
    ]
    if embedded_clip_ids != [clip_id]:
        raise ValueError("Twitch returned mismatched clip embed information.")
    controlled = {"clip", "parent", "autoplay", "muted"}
    normalized_parameters = [
        (key, value)
        for key, value in parameters
        if key.casefold() not in controlled
    ]
    normalized_parameters.extend(
        (
            ("clip", clip_id),
            ("parent", "localhost"),
            ("autoplay", "true"),
            ("muted", "false"),
        )
    )
    return urlunsplit(parsed._replace(query=urlencode(normalized_parameters)))


def _normal_clip_url(clip: Mapping[str, object]) -> str:
    clip_url = str(clip.get("url", "")).strip()
    if not clip_url:
        raise ValueError("Twitch returned incomplete clip information.")
    try:
        parsed = urlsplit(clip_url)
    except ValueError as error:
        raise ValueError("Twitch returned an invalid clip URL.") from error
    hostname = (parsed.hostname or "").casefold()
    if (
        parsed.scheme.casefold() != "https"
        or not (hostname == "twitch.tv" or hostname.endswith(".twitch.tv"))
        or not parsed.path.strip("/")
    ):
        raise ValueError("Twitch returned an invalid clip URL.")
    return clip_url


USER_INFO_OUTPUTS = (
    "id",
    "login",
    "display_name",
    "description",
    "profile_image_url",
    "broadcaster_type",
    "game_id",
    "game_name",
    "stream_title",
    "channel_url",
)


def _publish_user_info(context: dict[str, str], values: Mapping[str, object]) -> None:
    for name in USER_INFO_OUTPUTS:
        canonical_name = validate_variable_name(f"automation.user.{name}")
        context[canonical_name] = str(values.get(name, ""))


def _task_result(task: TaskDefinition, detail: str, succeeded: bool = True):
    return TaskExecutionResult(task.task_id, task.task_type, succeeded, detail)


async def _complete_read(prepared, *, changed="Twitch broadcaster session changed."):
    work, is_current = prepared

    def check_current():
        cancellation = current_cancellation()
        if cancellation is not None and cancellation.cancelled:
            raise TaskOperationCancelled(cancellation.reason)
        if not is_current():
            raise TaskOperationCancelled(changed)

    try:
        result = await TaskOperation(work)
    except Exception:
        check_current()
        raise
    check_current()
    return result


async def _complete_write(service, method, *args, **kwargs):
    return await _complete_read(
        service.prepare_automation_write(method, *args, cancellation=current_cancellation(), **kwargs),
        changed="Twitch account changed. Check Twitch before retrying the write.",
    )


def _write_error(error):
    if (isinstance(error, OSError) and not isinstance(error, HTTPError)) or (
        isinstance(error, HTTPError) and error.code >= 500
    ):
        return "Twitch write could not be verified. Check Twitch before retrying."
    return str(error)


class _ResumableReadTask:
    def execute(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        return run_task_execution(self.execute_resumable(task, trigger))


class ResolveTwitchUserTask(_ResumableReadTask):
    task_type = "twitch.resolve_user"

    def __init__(self, service: TwitchService) -> None:
        self.service = service

    async def execute_resumable(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        context = _mutable_context(trigger)
        reference = SendTwitchChatMessageTask.render(
            str(task.config.get("reference", "{command.target}")), context
        ).strip().lstrip("@")
        if not reference or reference == "--" or PLACEHOLDER_PATTERN.fullmatch(reference):
            reference = str(context.get("user.id", context.get("user_id", ""))).strip()
        _publish(context,
            {
                "target_user_id": "",
                "target_login": "",
                "target_display_name": "",
                "account_created_at": "",
                "user_lookup_status": "error",
            }
        )
        try:
            user = await _complete_read(self.service.prepare_resolve_user(reference))
        except ValueError as error:
            if "not found" in str(error).casefold():
                _set_output(context, "user_lookup_status", "not_found")
                return _task_result(task, "Twitch user was not found.")
            Logger.warning(f"Could not resolve Twitch user: {error}", source="TWITCH")
            return _task_result(task, "Twitch user lookup is unavailable.")
        except (HTTPError, URLError, OSError) as error:
            Logger.warning(f"Could not resolve Twitch user: {error}", source="TWITCH")
            return _task_result(task, "Twitch user lookup is unavailable.")
        _publish(context,
            {
                "target_user_id": str(user.get("id", "")),
                "target_login": str(user.get("login", "")),
                "target_display_name": str(
                    user.get("display_name", user.get("login", reference))
                ),
                "account_created_at": str(user.get("created_at", "")),
                "user_lookup_status": "found",
            }
        )
        return _task_result(task, "Resolved Twitch user.")


class GetStreamInformationTask(_ResumableReadTask):
    task_type = "twitch.get_stream_information"

    def __init__(self, service: TwitchService) -> None:
        self.service = service

    async def execute_resumable(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        context = _mutable_context(trigger)
        outputs = {
                "stream_status": "error",
                "is_live": "false",
                "stream_started_at": "",
                "stream_title": "",
                "stream_category": "",
                "stream_id": "",
                "stream_viewers": "0",
                "stream_game_id": "",
        }
        try:
            stream = await _complete_read(self.service.prepare_stream_information())
        except (HTTPError, URLError, OSError, ValueError) as error:
            Logger.warning(f"Could not retrieve Twitch stream information ({type(error).__name__}).", source="TWITCH")
            _publish(context, outputs)
            return _task_result(task, "Twitch stream information is unavailable.")
        _publish(context, outputs)
        if not stream:
            _set_output(context, "stream_status", "offline")
            return _task_result(task, "The Twitch channel is offline.")
        _publish(context,
            {
                "stream_status": "live",
                "is_live": "true",
                "stream_started_at": str(stream.get("started_at", "")),
                "stream_title": str(stream.get("title", "")),
                "stream_category": str(stream.get("game_name", "")),
                "stream_id": str(stream.get("id", "")),
                "stream_viewers": str(stream.get("viewer_count", 0)),
                "stream_game_id": str(stream.get("game_id", "")),
            }
        )
        return _task_result(task, "Retrieved live Twitch stream information.")


class GetFollowRelationshipTask(_ResumableReadTask):
    task_type = "twitch.get_follow_relationship"

    def __init__(self, service: TwitchService) -> None:
        self.service = service

    async def execute_resumable(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        context = _mutable_context(trigger)
        user_id = SendTwitchChatMessageTask.render(
            str(task.config.get("user_id", "{automation.target_user_id}")), context
        ).strip()
        _publish(context,
            {
                "is_following": "false",
                "followed_at": "",
                "follow_status": "error",
                "channel_display_name": self.service.channel_display_name(),
            }
        )
        if not user_id:
            if _output(context, "user_lookup_status") == "not_found":
                _set_output(context, "follow_status", "user_not_found")
                return _task_result(task, "Follow lookup skipped because the user was not found.")
            return _task_result(task, "Follow lookup skipped because user lookup failed.")
        if user_id == getattr(self.service, "broadcaster_user_id", ""):
            _set_output(context, "follow_status", "broadcaster")
            return _task_result(task, "The selected user is the broadcaster.")
        try:
            relationship = await _complete_read(self.service.prepare_follow_relationship(user_id))
        except PermissionError:
            _set_output(context, "follow_status", "missing_scope")
            return _task_result(task, "Follow information permission has not been granted.")
        except HTTPError as error:
            _set_output(context, "follow_status", "missing_scope" if error.code in {401, 403} else "error")
            Logger.warning(f"Could not retrieve Twitch follow information: HTTP {error.code}", source="TWITCH")
            return _task_result(task, "Twitch follow information is unavailable.")
        except (URLError, OSError, ValueError) as error:
            Logger.warning(f"Could not retrieve Twitch follow information: {error}", source="TWITCH")
            return _task_result(task, "Twitch follow information is unavailable.")
        if not relationship:
            _set_output(context, "follow_status", "not_following")
            return _task_result(task, "The selected user is not following the channel.")
        _publish(context,
            {
                "is_following": "true",
                "followed_at": str(relationship.get("followed_at", "")),
                "follow_status": "following",
            }
        )
        return _task_result(task, "Retrieved Twitch follow relationship.")


class BuildCommandListTask:
    task_type = "twitch.build_command_list"
    PERMISSION_RANK = {
        "everyone": 0,
        "subscriber": 1,
        "vip": 2,
        "moderator": 3,
        "broadcaster": 4,
    }

    def __init__(self, command_provider: Callable[[], object]) -> None:
        self.command_provider = command_provider

    def execute(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        context = _mutable_context(trigger)
        _publish(context, {"command_list": "", "command_list_status": "empty"})
        role = str(context.get("viewer_permission", "everyone")).casefold()
        rank = self.PERMISSION_RANK.get(role, 0)
        try:
            store = self.command_provider()
            commands = getattr(store, "triggers", ())
            external_names = getattr(store, "external_listing_names", lambda: set())()
            names = sorted(
                {
                    f"!{command.name}"
                    for command in commands
                    if command.enabled
                    and self.PERMISSION_RANK.get(command.permission, 99) <= rank
                } | {f"!{name}" for name in external_names}
            )
        except Exception as error:
            Logger.warning(f"Could not build Twitch command list: {error}", source="TWITCH")
            _set_output(context, "command_list_status", "error")
            return _task_result(task, "Command list is unavailable.")
        try:
            requested_limit = int(task.config.get("maximum_characters", 450))
        except (TypeError, ValueError):
            requested_limit = 450
        limit = min(max(requested_limit, 50), 480)
        selected: list[str] = []
        for name in names:
            candidate = ", ".join((*selected, name))
            if len(candidate) > limit:
                break
            selected.append(name)
        _set_output(context, "command_list", ", ".join(selected))
        _set_output(context, "command_list_status", "available" if selected else "empty")
        return _task_result(task, f"Listed {len(selected)} enabled Twitch commands.")


class BuildSocialLinksMessageTask:
    task_type = "twitch.build_social_links_message"

    def __init__(self, store_provider: Callable[[], ChannelInformationStore]) -> None:
        self.store_provider = store_provider

    @staticmethod
    def output_name(config: Mapping[str, object]) -> str:
        requested = str(config.get("output_variable", "")).strip()
        return automation_output_name(requested or "social_links_message")

    def execute(self, task: TaskDefinition, trigger: TriggerEvent) -> TaskExecutionResult:
        context = _mutable_context(trigger)
        try:
            output_name = self.output_name(task.config)
        except ValueError as error:
            return _task_result(task, str(error), False)
        context.update(
            {
                output_name: "",
                automation_output_name(output_name, "status"): "unavailable",
                automation_output_name("channel_information_available"): "false",
                automation_output_name("channel_information_status"): "unavailable",
            }
        )
        try:
            maximum = int(task.config.get("maximum_characters", 480))
            message = self.store_provider().build_social_links_message(maximum)
        except (OSError, TypeError, ValueError) as error:
            _set_output(context, "channel_information_status", "error")
            context[automation_output_name(output_name, "status")] = "error"
            return _task_result(task, f"Could not build social links: {error}", False)
        if not message:
            return _task_result(
                task,
                "Select at least one valid link in Twitch > Channel Information before running this task.",
                False,
            )
        context.update(
            {
                output_name: message,
                automation_output_name(output_name, "status"): "available",
                automation_output_name("channel_information_available"): "true",
                automation_output_name("channel_information_status"): "available",
            }
        )
        return _task_result(task, "Built a Twitch-ready social links message.")


class TwitchUserReadTask(_ResumableReadTask):
    def __init__(self, service, task_type, variable_resolver=None):
        self.service = service
        self.task_type = task_type
        self.variable_resolver = variable_resolver

    async def execute_resumable(self, task, trigger):
        try:
            detail = await self._read(task, trigger)
        except (HTTPError, URLError, OSError, TypeError, ValueError) as error:
            return _task_result(task, str(error), False)
        return _task_result(task, detail)

    async def _read(self, task, trigger):
        config = task.config
        def render(key: str, default: str = "") -> str:
            template = str(config.get(key, default))
            context = dict(trigger.context)
            if self.variable_resolver is not None:
                context.update(self.variable_resolver(template, context))
            return SendTwitchChatMessageTask.render(template, context).strip()
        if self.task_type == "twitch.get_user_clip":
            context = _mutable_context(trigger)
            _publish(
                context,
                {
                    "clip_url": "",
                    "clip_embed_url": "",
                    "clip_id": "",
                    "clip_title": "",
                    "clip_duration": "",
                    "clip_thumbnail": "",
                },
            )
            target = render("target", "{user.id}")
            if not target:
                raise ValueError("Enter a Twitch user whose clips should be fetched.")
            selection_mode = str(config.get("selection_mode", "random")).casefold()
            if selection_mode not in {
                "random",
                "random_featured",
                "recent",
                "most_viewed",
            }:
                raise ValueError("Choose a valid clip selection mode.")
            featured_only = selection_mode == "random_featured"
            clips = await _complete_read(self.service.prepare_user_clips(
                target,
                featured_only=featured_only,
            ))
            if not clips:
                if featured_only:
                    raise ValueError(
                        "No featured Twitch clips were found for the target user."
                    )
                raise ValueError("No Twitch clips were found for the target user.")
            if selection_mode in {"random", "random_featured"}:
                selected = choice(clips)
            elif selection_mode == "recent":
                selected = max(clips, key=lambda clip: str(clip.get("created_at", "")))
            else:
                selected = max(clips, key=lambda clip: int(clip.get("view_count", 0)))
            clip_id = str(selected.get("id", "")).strip()
            if not clip_id:
                raise ValueError("Twitch returned invalid clip information.")
            clip_url = _normal_clip_url(selected)
            clip_embed_url = _obs_clip_embed_url(selected)
            _publish(
                context,
                {
                    "clip_url": clip_url,
                    "clip_embed_url": clip_embed_url,
                    "clip_id": clip_id,
                    "clip_title": selected.get("title", ""),
                    "clip_duration": selected.get("duration", 0),
                    "clip_thumbnail": selected.get("thumbnail_url", ""),
                },
            )
            return f'Selected Twitch clip "{selected.get("title", clip_id)}".'
        if self.task_type == "twitch.get_user_info":
            context = _mutable_context(trigger)
            _publish_user_info(context, {})
            target = render("target", "{user.id}")
            if not target or target == "--" or PLACEHOLDER_PATTERN.fullmatch(target):
                raise ValueError("Enter a Twitch user to look up.")
            user, channel = await _complete_read(self.service.prepare_user_information(target))
            user_id = str(user.get("id", "")).strip()
            login = str(user.get("login", "")).strip()
            if not user_id or not login:
                raise ValueError("Twitch returned invalid user information.")
            _publish_user_info(
                context,
                {
                    "id": user_id,
                    "login": login,
                    "display_name": user.get("display_name", login),
                    "description": user.get("description", ""),
                    "profile_image_url": user.get("profile_image_url", ""),
                    "broadcaster_type": user.get("broadcaster_type", ""),
                    "game_id": channel.get("game_id", ""),
                    "game_name": channel.get("game_name", ""),
                    "stream_title": channel.get("title", ""),
                    "channel_url": f"https://www.twitch.tv/{login}",
                },
            )
            return f'Retrieved Twitch user information for "{login}".'
        raise ValueError(f"Unsupported Twitch read task: {self.task_type}")


class TwitchAutomationTask:
    def __init__(
        self,
        service: TwitchService,
        task_type: str,
        variable_resolver: Callable[
            [str, Mapping[str, str]], Mapping[str, str]
        ] | None = None,
    ) -> None:
        self.service = service
        self.task_type = task_type
        self.variable_resolver = variable_resolver

    def execute(
        self, task: TaskDefinition, trigger: TriggerEvent,
    ) -> TaskExecutionResult:
        return run_task_execution(self.execute_resumable(task, trigger))

    async def execute_resumable(
        self, task: TaskDefinition, trigger: TriggerEvent
    ) -> TaskExecutionResult:
        try:
            detail = await self._execute(task, trigger)
            succeeded = True
        except (HTTPError, URLError, OSError, TypeError, ValueError) as error:
            succeeded = False
            detail = _write_error(error)
        return TaskExecutionResult(
            task.task_id, task.task_type, succeeded, detail
        )

    async def _execute(self, task: TaskDefinition, trigger: TriggerEvent) -> str:
        config = task.config
        def render(key: str, default: str = "") -> str:
            template = str(config.get(key, default))
            context = dict(trigger.context)
            if self.variable_resolver is not None:
                context.update(self.variable_resolver(template, context))
            return SendTwitchChatMessageTask.render(template, context).strip()
        if self.task_type == "twitch.send_pinned_message":
            message = render("message")[:500]
            SendTwitchChatMessageTask.validate_template(
                str(config.get("message", "")),
                trigger.context,
            )
            sent, pinned = await _complete_write(self.service, "send_pinned_message", message)
            if not sent or not pinned:
                raise ValueError(
                    "Twitch could not send and pin the message."
                )
            return "Sent and pinned Twitch chat message."
        if self.task_type == "twitch.run_commercial":
            result = await _complete_write(self.service, "run_commercial", int(config.get("length", 30)))
            return str(result.get("message", "Commercial started.")) or "Commercial started."
        if self.task_type == "twitch.snooze_ad":
            await _complete_write(self.service, "snooze_next_ad")
            return "Snoozed the next ad by five minutes."
        if self.task_type == "twitch.update_stream_title":
            title = render("title")[:140]
            if not title:
                raise ValueError("Enter a stream title.")
            await _complete_write(self.service, "update_stream_title", title)
            return f'Changed the Twitch stream title to "{title}".'
        if self.task_type == "twitch.update_stream_category":
            category = render("category")
            if not category:
                raise ValueError("Enter a Twitch category name.")
            selected = await _complete_write(self.service, "update_stream_category", category)
            return f'Changed the Twitch stream category to "{selected}".'
        if self.task_type == "twitch.shoutout_user":
            target = render("target")
            if not target:
                raise ValueError("Enter a Twitch user to shout out.")
            await _complete_write(self.service, "send_shoutout", target)
            return "Sent Twitch shoutout."
        if self.task_type == "twitch.moderate_user":
            action = str(config.get("action", "timeout"))
            target = render("user", "{user.id}")
            duration = int(config.get("duration_seconds", 600)) if action == "timeout" else None
            message_id = render("message_id", "{chat.message_id}")
            succeeded = await _complete_write(
                self.service, "moderate_user",
                action,
                target,
                duration=duration,
                reason=render("reason"),
                message_id="" if message_id == "--" else message_id,
            )
            if not succeeded:
                raise ValueError("Twitch moderation action failed.")
            return f"Completed Twitch moderation action: {action}."
        if self.task_type == "twitch.update_redemption":
            status = "FULFILLED" if config.get("action", "fulfill") == "fulfill" else "CANCELED"
            await _complete_write(self.service, "update_redemption_status",
                render("reward_id", "{event.reward_id}"),
                render("redemption_id", "{event.redemption_id}"),
                status,
            )
            return "Fulfilled Twitch redemption." if status == "FULFILLED" else "Refunded Twitch redemption."
        raise ValueError(f"Unsupported Twitch task type: {self.task_type}")


def register_twitch_tasks(
    registry,
    service: TwitchService,
    variable_resolver: Callable[
        [str, Mapping[str, str]], Mapping[str, str]
    ] | None = None,
    command_provider: Callable[[], object] | None = None,
    channel_information_provider: Callable[[], ChannelInformationStore] | None = None,
    variable_registry: VariableRegistry | None = None,
    ads_service: object | None = None,
) -> None:
    registry.register(SendTwitchChatMessageTask(service, variable_registry))
    registry.register(ResolveTwitchUserTask(service))
    registry.register(GetStreamInformationTask(service))
    registry.register(GetFollowRelationshipTask(service))
    registry.register(BuildCommandListTask(command_provider or (lambda: None)))
    information_provider = channel_information_provider or ChannelInformationStore
    registry.register(BuildSocialLinksMessageTask(information_provider))
    for task_type in TWITCH_TASK_LABELS:
        if task_type in {"twitch.get_user_clip", "twitch.get_user_info"}:
            registry.register(TwitchUserReadTask(service, task_type, variable_resolver))
            continue
        if task_type in GENERAL_TASKS:
            registry.register(TwitchGeneralTask(service, task_type, variable_resolver))
            continue
        if task_type in ENGAGEMENT_LABELS:
            registry.register(TwitchEngagementTask(service, task_type, variable_resolver))
            continue
        if task_type not in {
            SendTwitchChatMessageTask.task_type,
            ResolveTwitchUserTask.task_type,
            GetStreamInformationTask.task_type,
            GetFollowRelationshipTask.task_type,
            BuildCommandListTask.task_type,
            BuildSocialLinksMessageTask.task_type,
        }:
            task_service = (
                ads_service
                if ads_service is not None
                and task_type in {"twitch.run_commercial", "twitch.snooze_ad"}
                else service
            )
            registry.register(
                TwitchAutomationTask(task_service, task_type, variable_resolver)
            )
