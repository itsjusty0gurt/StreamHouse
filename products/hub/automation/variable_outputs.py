from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from products.hub.automation.models import RoutineDefinition, TaskDefinition
from products.hub.automation.variable_registry import (
    VariableAvailability,
    VariableDataType,
    VariableDefinition,
    validate_variable_name,
)
from products.hub.twitch.engagement import ENGAGEMENT_OUTPUTS
from products.hub.twitch.general_catalog import GENERAL_OUTPUTS


OUTPUT_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

INTEGER_SUFFIXES = frozenset(
    {
        "file_count",
        "line_count",
        "stream_viewers",
    }
)
BOOLEAN_SUFFIXES = frozenset({"accepted", "available", "exists", "is_live", "is_following"})
DATETIME_SUFFIXES = frozenset({"created_at", "started_at", "followed_at"})

OUTPUT_DESCRIPTIONS = {
    "automation.clip_url": "Normal shareable Twitch clip URL produced during this routine.",
    "automation.clip_embed_url": "Normalized Twitch iframe/embed URL produced during this routine.",
}


def output_id(value: object) -> str:
    clean = str(value).strip().casefold().removeprefix("automation.")
    if not OUTPUT_ID_PATTERN.fullmatch(clean):
        raise ValueError(
            "Automation output names must start with a letter and contain only "
            "lowercase letters, numbers, and underscores."
        )
    return clean


def automation_output_name(value: object, suffix: str = "") -> str:
    base = output_id(value)
    if suffix:
        clean_suffix = output_id(suffix)
        base = f"{base}_{clean_suffix}"
    return validate_variable_name(f"automation.{base}")


def http_output_names(config: Mapping[str, object]) -> tuple[str, ...]:
    prefix = str(config.get("result_prefix", "")).strip()
    base = f"{output_id(prefix)}_http" if prefix else "http"
    return tuple(automation_output_name(base, suffix) for suffix in ("status", "body", "success", "error"))


def generated_output_definitions(
    task_type: str,
    config: Mapping[str, object],
    *,
    source: str = "",
) -> tuple[VariableDefinition, ...]:
    """Describe routine-scoped task outputs without registering them globally."""
    normalized = task_type.strip().casefold()
    try:
        names = _output_definition_names(normalized, config)
    except ValueError:
        return ()
    task_source = source.strip() or _source_name(task_type)
    definitions: list[VariableDefinition] = []
    for name in names:
        data_type = _output_type(task_type, name, config)
        display_name = _display_name(name)
        availability = _output_availability(task_type)
        lifetime_text = (
            "while its variable store scope remains active"
            if availability is VariableAvailability.GLOBAL
            else "during this routine"
        )
        definitions.append(
            VariableDefinition(
                name=name,
                display_name=display_name,
                description=OUTPUT_DESCRIPTIONS.get(
                    name,
                    f"{display_name} produced by {task_source} {lifetime_text}.",
                ),
                data_type=data_type,
                source=task_source,
                category="Automation outputs",
                availability=availability,
                writable=availability is VariableAvailability.GLOBAL,
                preview_value=_preview_value(data_type),
                context_label="Current routine after its producing task",
            )
        )
    return tuple(definitions)


def task_output_definitions(
    task: TaskDefinition,
    *,
    source: str = "",
) -> tuple[VariableDefinition, ...]:
    """Return outputs available after a task, including conditional children."""

    definitions: dict[str, VariableDefinition] = {
        definition.name: definition
        for definition in generated_output_definitions(
            task.task_type,
            task.config,
            source=source or task.name,
        )
    }
    if task.task_type == "core.if":
        for child in task.child_tasks:
            for definition in task_output_definitions(child, source=child.name):
                definitions[definition.name] = definition
    return tuple(definitions.values())


@dataclass(frozen=True, slots=True)
class ConfiguredOutputReference:
    definition: VariableDefinition
    routine_id: str
    routine_name: str
    routine_enabled: bool
    task_id: str
    task_name: str
    task_number: int
    task_enabled: bool


def configured_output_references(
    routines: Iterable[RoutineDefinition],
) -> tuple[ConfiguredOutputReference, ...]:
    """Describe configured routine outputs without registering them globally."""
    references: list[ConfiguredOutputReference] = []
    for routine in routines:
        for task_number, task in enumerate(routine.tasks, start=1):
            definitions = task_output_definitions(task, source=task.name)
            for definition in definitions:
                if (
                    definition.availability is not VariableAvailability.TEMPORARY
                    or not definition.name.startswith("automation.")
                ):
                    continue
                references.append(
                    ConfiguredOutputReference(
                        definition=definition,
                        routine_id=routine.routine_id,
                        routine_name=routine.name,
                        routine_enabled=routine.enabled,
                        task_id=task.task_id,
                        task_name=task.name,
                        task_number=task_number,
                        task_enabled=task.enabled,
                    )
                )
    return tuple(references)


def _output_availability(task_type: str) -> VariableAvailability:
    if task_type.strip().casefold() in {
        "core.create_global_variable",
        "core.create_session_variable",
    }:
        return VariableAvailability.GLOBAL
    return VariableAvailability.TEMPORARY


STATIC_OUTPUTS = {
    **GENERAL_OUTPUTS,
    **ENGAGEMENT_OUTPUTS,
    "twitch.resolve_user": ("target_user_id", "target_login", "target_display_name", "account_created_at", "user_lookup_status"),
    "twitch.get_stream_information": ("stream_status", "is_live", "stream_started_at", "stream_title", "stream_category", "stream_id", "stream_viewers", "stream_game_id"),
    "twitch.get_follow_relationship": ("is_following", "followed_at", "follow_status", "channel_display_name"),
    "twitch.build_command_list": ("command_list", "command_list_status"),
    "twitch.get_user_clip": (
        "clip_url",
        "clip_embed_url",
        "clip_id",
        "clip_title",
        "clip_duration",
        "clip_thumbnail",
    ),
    "twitch.get_user_info": (
        "automation.user.id",
        "automation.user.login",
        "automation.user.display_name",
        "automation.user.description",
        "automation.user.profile_image_url",
        "automation.user.broadcaster_type",
        "automation.user.game_id",
        "automation.user.game_name",
        "automation.user.stream_title",
        "automation.user.channel_url",
    ),
    "obs.take_screenshot": ("screenshot_path",),
}

OUTPUT_CONFIG_KEYS = {
    "core.create_global_variable": "name",
    "core.create_session_variable": "name",
    "core.create_routine_variable": "name",
    "core.logic_get_input": "name",
    "core.logic_random_number": "name",
    "core.file_read": "variable",
    "core.file_random_line": "variable",
    "core.file_specific_line": "variable",
    "core.path_exists": "variable",
    "core.file_count_lines": "variable",
    "core.format_duration": "output_variable",
    "core.select_text": "output_variable",
    "core.http_request": "result_prefix",
}


def output_config_key(task_type: str) -> str:
    return OUTPUT_CONFIG_KEYS.get(str(task_type).strip().casefold(), "")


def has_temporary_outputs(task_type: str) -> bool:
    """Return whether a task type can publish routine-scoped automation.* data."""
    normalized = str(task_type).strip().casefold()
    return (
        normalized in STATIC_OUTPUTS
        or normalized == "twitch.build_social_links_message"
        or normalized in OUTPUT_CONFIG_KEYS
        and normalized
        not in {"core.create_global_variable", "core.create_session_variable"}
    )


def _output_definition_names(task_type: str, config: Mapping[str, object]) -> tuple[str, ...]:
    if task_type == "core.http_request":
        return http_output_names(config)
    if task_type in STATIC_OUTPUTS:
        return tuple(
            validate_variable_name(name)
            if name.startswith("automation.")
            else automation_output_name(name)
            for name in STATIC_OUTPUTS[task_type]
        )
    if task_type == "twitch.build_social_links_message":
        default = "social_links_message"
        base = output_id(config.get("output_variable") or default)
        return tuple(
            automation_output_name(name)
            for name in (base, f"{base}_status", "channel_information_available", "channel_information_status")
        )
    key = output_config_key(task_type)
    if key is None:
        return ()
    base = output_id(config.get(key, ""))
    if task_type in {"core.create_global_variable", "core.create_session_variable"}:
        return (validate_variable_name(f"custom.{base}"),)
    names = [automation_output_name(base)]
    if task_type == "core.logic_get_input":
        names.append(automation_output_name(base, "accepted"))
    if task_type == "core.format_duration":
        names.append(automation_output_name(base, "status"))
    return tuple(names)


def _source_name(task_type: str) -> str:
    return str(task_type).replace(".", " — ", 1).replace("_", " ").title()


def _output_type(
    task_type: str,
    name: str,
    config: Mapping[str, object],
) -> VariableDataType:
    normalized = task_type.strip().casefold()
    if normalized == "twitch.get_hype_train_status":
        if name.endswith("_active"):
            return VariableDataType.BOOLEAN
        if any(name.endswith(f"_{key}") for key in ("level", "progress", "goal", "total")):
            return VariableDataType.INTEGER
        if name.endswith("_at"):
            return VariableDataType.DATETIME
    if normalized in ENGAGEMENT_OUTPUTS:
        if name.endswith("_at"):
            return VariableDataType.DATETIME
        if name.endswith("_tied"):
            return VariableDataType.BOOLEAN
    if normalized == "core.http_request":
        return {
            "status": VariableDataType.INTEGER, "success": VariableDataType.BOOLEAN,
        }.get(name.rsplit("_", 1)[-1], VariableDataType.TEXT)
    if normalized == "core.logic_random_number":
        return (
            VariableDataType.NUMBER
            if str(config.get("mode", "integer")).casefold() == "decimal"
            else VariableDataType.INTEGER
        )
    if normalized == "core.path_exists":
        return VariableDataType.BOOLEAN
    if normalized == "twitch.get_user_clip" and name.endswith(".clip_duration"):
        return VariableDataType.NUMBER
    if normalized == "core.file_count_lines":
        return VariableDataType.INTEGER
    suffix = _matching_suffix(name)
    if suffix in INTEGER_SUFFIXES:
        return VariableDataType.INTEGER
    if suffix in BOOLEAN_SUFFIXES:
        return VariableDataType.BOOLEAN
    if suffix in DATETIME_SUFFIXES:
        return VariableDataType.DATETIME
    return VariableDataType.TEXT


def _matching_suffix(name: str) -> str:
    leaf = name.split(".", 1)[-1]
    candidates = sorted(
        (*INTEGER_SUFFIXES, *BOOLEAN_SUFFIXES, *DATETIME_SUFFIXES), key=len, reverse=True
    )
    return next(
        (
            suffix
            for suffix in candidates
            if leaf == suffix or leaf.endswith(f"_{suffix}")
        ),
        "",
    )


def _display_name(name: str) -> str:
    return name.removeprefix("automation.").replace(".", " ").replace("_", " ").title()


def _preview_value(data_type: VariableDataType) -> object:
    if data_type is VariableDataType.BOOLEAN:
        return True
    if data_type in {VariableDataType.INTEGER, VariableDataType.NUMBER}:
        return 1
    if data_type is VariableDataType.DATETIME:
        return "2026-01-01T00:00:00Z"
    return "Example"
