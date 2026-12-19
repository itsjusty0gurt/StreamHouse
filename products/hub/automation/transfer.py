from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Iterable, Mapping

from products.hub.automation.models import RoutineDefinition, TaskDefinition
from products.hub.automation.routines import RoutineStore
from products.hub.automation.tasks import TaskRegistry
from products.hub.automation.variable_registry import CallbackVariableProvider, VariableRegistry
from products.hub.automation.core_triggers import CORE_TRIGGER_TYPES, CoreTriggerStore
from products.hub.automation.http_request_task import validate_http_config
from products.hub.automation.keyboard_press_task import shortcut_keys
from products.hub.automation.system_trigger_config import SYSTEM_TRIGGER_TYPES, system_config
from products.hub.obs_service.triggers import OBS_TRIGGER_TYPES, ObsTriggerStore
from products.hub.integrations.music_triggers import MUSIC_TRIGGER_TYPES, MusicTriggerStore
from products.hub.twitch.automation_triggers import (
    REDEMPTION_EVENT_TYPES,
    TWITCH_AUTOMATION_EVENT_TYPES,
    TwitchEventTriggerStore,
)
from products.hub.twitch.commands import TwitchCommandTriggerStore
from products.hub.twitch.channel_information import ChannelInformationStore
from shared.streamhouse_runtime.json_store import guarded_publication
from shared.streamhouse_runtime.store_presence import bound_inventory_for


FORMAT = "streamhouse.automation.routine"
VERSION = 2

_AUTOMATION_STORES = {
    "command_store": ("twitch/commands.json", TwitchCommandTriggerStore),
    "event_store": ("twitch/event_triggers.json", TwitchEventTriggerStore),
    "core_store": ("automation/core_triggers.json", CoreTriggerStore),
    "obs_store": ("obs/triggers.json", ObsTriggerStore),
    "music_store": ("automation/music_triggers.json", MusicTriggerStore),
}
_ROUTINES_PATH = "automation/routines.json"
_FIRST_MESSAGE_PATH = "twitch/first_message_state.json"
_CHANNEL_INFORMATION_PATH = "twitch/channel-information.json"


@dataclass(frozen=True)
class PublishedAutomationEdit:
    value: Any
    routines: RoutineStore
    providers: dict[str, Any]

    def adopt(self, routines: RoutineStore, **providers) -> Any:
        routines.adopt_loaded(self.routines)
        for key, source in self.providers.items():
            target = providers[key]
            target._storage.adopt_loaded_permission(source._storage)
            target.triggers = source.triggers
            if key == "event_store":
                target.adopt_loaded_first_message(source)
        return self.value


def _automation_stores(root: Path, routines: RoutineStore, keys):
    return {key: constructor(root / path, routines) for key in keys
            for path, constructor in (_AUTOMATION_STORES[key],)}


def _load_automation_stores(stores) -> None:
    for key, store in stores.items():
        if key == "command_store":
            store.load(initialize=False)
        else:
            store.load()


def publish_automation_edit(profile_root: Path, operation, keys) -> PublishedAutomationEdit:
    """Return matching live-store permits and models after a worker commits."""
    # Hold the gate across the edit and its post-publication cache snapshot.
    with guarded_publication():
        value = operation()
        routines = RoutineStore(profile_root / _ROUTINES_PATH)
        routines.load()
        stores = _automation_stores(profile_root, routines, keys)
        _load_automation_stores(stores)
        return PublishedAutomationEdit(value, routines, stores)


def _task_payload(task: TaskDefinition) -> dict[str, Any]:
    return {
        "task_type": task.task_type,
        "name": task.name,
        "config": task.config,
        "enabled": task.enabled,
        "then_tasks": [_task_payload(child) for child in task.then_tasks],
        "else_tasks": [_task_payload(child) for child in task.else_tasks],
    }


def _validate_task_payloads(
    tasks: object,
    available: set[str],
    unavailable: list[str],
) -> None:
    if not isinstance(tasks, list):
        raise ValueError("The imported task list is invalid.")
    for task in tasks:
        if not isinstance(task, Mapping) or not isinstance(task.get("config", {}), Mapping):
            raise ValueError("The imported routine contains an invalid task.")
        task_type = str(task.get("task_type", "")).strip().casefold()
        if task_type not in available:
            unavailable.append(task_type or "missing task type")
        if task_type == "core.http_request":
            validate_http_config(task.get("config", {}))
        elif task_type == "core.keyboard_press":
            shortcut_keys(str(task.get("config", {}).get("shortcut", "")))
        elif task_type == "core.stop_audio" and task.get("config", {}):
            raise ValueError("Stop Audio has no configurable settings.")
        for key in ("then_tasks", "else_tasks"):
            children = task.get(key, [])
            _validate_task_payloads(children, available, unavailable)
            if task_type != "core.if" and children:
                raise ValueError("Only Core If tasks may contain nested branches.")


def export_routine(
    routine: RoutineDefinition,
    *,
    routine_store: RoutineStore,
    command_store: TwitchCommandTriggerStore,
    event_store: TwitchEventTriggerStore,
    core_store: CoreTriggerStore,
    obs_store: ObsTriggerStore,
    music_store: MusicTriggerStore,
) -> dict[str, Any]:
    group = routine_store.get_group(routine.group_id)
    command = command_store.for_routine(routine.routine_id)
    command_payload: dict[str, Any] | None = None
    if command is not None:
        command_payload = {
            "name": command.name,
            "aliases": list(command.aliases),
            "permission": command.permission,
            "global_cooldown_seconds": command.global_cooldown_seconds,
            "user_cooldown_seconds": command.user_cooldown_seconds,
            "enabled": command.enabled,
            "response": command_store.response_for(command),
        }
    return {
        "format": FORMAT,
        "version": VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "routine": {
            "name": routine.name,
            "description": routine.description,
            "enabled": routine.enabled,
            "group": group.name if group is not None else "",
            "tasks": [
                _task_payload(task)
                for task in routine.tasks
                if not task.managed_key
            ],
        },
        "triggers": {
            "twitch_command": command_payload,
            "twitch_events": [
                {
                    "event_type": trigger.event_type,
                    "filters": trigger.filters,
                    "enabled": trigger.enabled,
                    **(
                        {"reward_id": trigger.reward_id, "reward_title": trigger.reward_title}
                        if trigger.event_type in REDEMPTION_EVENT_TYPES and trigger.reward_id else {}
                    ),
                }
                for trigger in event_store.for_routine(routine.routine_id)
            ],
            "core": [
                {
                    "event_type": trigger.event_type,
                    "enabled": trigger.enabled,
                    "timer_mode": trigger.timer_mode,
                    "timer_minimum": trigger.timer_minimum,
                    "timer_minimum_unit": trigger.timer_minimum_unit,
                    "timer_maximum": trigger.timer_maximum,
                    "timer_maximum_unit": trigger.timer_maximum_unit,
                    "condition_join": trigger.condition_join,
                    "conditions": trigger.conditions,
                    "firing_mode": trigger.firing_mode,
                    "event_name": trigger.event_name,
                    **({"system_config": trigger.system_config} if trigger.system_config else {}),
                }
                for trigger in core_store.for_routine(routine.routine_id)
            ],
            "obs": [
                {
                    "event_type": trigger.event_type,
                    "filters": trigger.filters,
                    "enabled": trigger.enabled,
                }
                for trigger in obs_store.for_routine(routine.routine_id)
            ],
            "music": [
                {"event_type": trigger.event_type, "enabled": trigger.enabled}
                for trigger in music_store.for_routine(routine.routine_id)
            ],
        },
    }


def validate_import(
    payload: Mapping[str, Any],
    *,
    task_registry: TaskRegistry,
    command_store: TwitchCommandTriggerStore,
) -> None:
    if (
        payload.get("format") != FORMAT
        or int(payload.get("version", 0)) != VERSION
    ):
        raise ValueError("This is not a supported Streamhouse routine file.")
    routine = payload.get("routine")
    triggers = payload.get("triggers", {})
    if not isinstance(routine, Mapping) or not isinstance(triggers, Mapping):
        raise ValueError("The routine file is missing its routine or trigger data.")
    if not str(routine.get("name", "")).strip():
        raise ValueError("The imported routine has no name.")
    tasks = routine.get("tasks", [])
    available = set(task_registry.registered_types())
    unavailable: list[str] = []
    _validate_task_payloads(tasks, available, unavailable)
    if unavailable:
        raise ValueError(
            "Unavailable task provider(s): " + ", ".join(sorted(set(unavailable)))
        )
    command = triggers.get("twitch_command")
    if command is not None:
        if not isinstance(command, Mapping):
            raise ValueError("The imported Twitch command is invalid.")
        names = [str(command.get("name", "")), *map(str, command.get("aliases", []))]
        for name in names:
            if command_store.resolve(name) is not None:
                raise ValueError(f"Twitch command already exists: !{name.lstrip('!')}")
    for key in ("twitch_events", "core", "obs", "music"):
        if not isinstance(triggers.get(key, []), list):
            raise ValueError(f"The imported {key.replace('_', ' ')} trigger list is invalid.")
    supported = {
        "twitch_events": set(TWITCH_AUTOMATION_EVENT_TYPES),
        "core": set(CORE_TRIGGER_TYPES),
        "obs": set(OBS_TRIGGER_TYPES),
        "music": set(MUSIC_TRIGGER_TYPES),
    }
    for key, event_types in supported.items():
        for trigger in triggers.get(key, []):
            if (
                not isinstance(trigger, Mapping)
                or str(trigger.get("event_type", "")) not in event_types
            ):
                raise ValueError(f"The imported routine contains an unsupported {key.replace('_', ' ')} trigger.")
            if key == "core" and trigger["event_type"] in SYSTEM_TRIGGER_TYPES:
                system_config(trigger["event_type"], trigger.get("system_config", {}))
            if key == "twitch_events" and trigger["event_type"] in REDEMPTION_EVENT_TYPES:
                if any(not isinstance(trigger.get(field, ""), str) for field in ("reward_id", "reward_title")):
                    raise ValueError("The imported custom reward selection is invalid.")


def import_routine(
    payload: Mapping[str, Any],
    *,
    group_id: str,
    routine_store: RoutineStore,
    task_registry: TaskRegistry,
    command_store: TwitchCommandTriggerStore,
    event_store: TwitchEventTriggerStore,
    core_store: CoreTriggerStore,
    obs_store: ObsTriggerStore,
    music_store: MusicTriggerStore,
) -> RoutineDefinition:
    if bound_inventory_for(routine_store.path.parent.parent) is not None:
        raise ValueError("Import into the active Hub profile requires transactional publication.")
    validate_import(
        payload,
        task_registry=task_registry,
        command_store=command_store,
    )
    routine_values = payload["routine"]
    trigger_values = payload["triggers"]
    name = _unique_routine_name(str(routine_values["name"]), routine_store.routines)
    routine = routine_store.add(
        name,
        group_id=group_id,
        description=str(routine_values.get("description", "")),
        enabled=bool(routine_values.get("enabled", True)),
    )
    event_ids: list[str] = []
    core_ids: list[str] = []
    obs_ids: list[str] = []
    music_ids: list[str] = []
    command_id = ""
    try:
        for values in trigger_values.get("twitch_events", []):
            event_type = str(values.get("event_type", ""))
            redemption = event_type in REDEMPTION_EVENT_TYPES
            trigger = event_store.add(
                routine.routine_id,
                event_type,
                filters=dict(values.get("filters", {})),
                enabled=bool(values.get("enabled", True)),
                reset_minutes=int(values.get("reset_minutes", 15)),
                reward_id=values.get("reward_id", "") if redemption else "",
                reward_title=values.get("reward_title", "") if redemption else "",
            )
            event_ids.append(trigger.trigger_id)
        for values in trigger_values.get("core", []):
            event_type = str(values.get("event_type", ""))
            trigger = core_store.add(
                routine.routine_id,
                event_type,
                enabled=event_type not in SYSTEM_TRIGGER_TYPES and bool(values.get("enabled", True)),
                timer_mode=str(values.get("timer_mode", "")),
                timer_minimum=str(values.get("timer_minimum", "")),
                timer_minimum_unit=str(values.get("timer_minimum_unit", "seconds")),
                timer_maximum=str(values.get("timer_maximum", "")),
                timer_maximum_unit=str(values.get("timer_maximum_unit", "seconds")),
                condition_join=str(values.get("condition_join", "and")),
                conditions=list(values.get("conditions", [])),
                firing_mode=str(values.get("firing_mode", "")),
                event_name=str(values.get("event_name") or ""),
                system_config=values.get("system_config", {}),
            )
            core_ids.append(trigger.trigger_id)
        for values in trigger_values.get("obs", []):
            trigger = obs_store.add(
                routine.routine_id,
                str(values.get("event_type", "")),
                filters=dict(values.get("filters", {})),
                enabled=bool(values.get("enabled", True)),
            )
            obs_ids.append(trigger.trigger_id)
        for values in trigger_values.get("music", []):
            trigger = music_store.add(
                routine.routine_id,
                str(values.get("event_type", "")),
                enabled=bool(values.get("enabled", True)),
            )
            music_ids.append(trigger.trigger_id)
        command = trigger_values.get("twitch_command")
        if isinstance(command, Mapping):
            created = command_store.attach_routine(
                routine.routine_id,
                str(command.get("name", "")),
                str(command.get("response", "")),
                aliases=[str(value) for value in command.get("aliases", [])],
                permission=str(command.get("permission", "everyone")),
                global_cooldown_seconds=int(command.get("global_cooldown_seconds", 10)),
                user_cooldown_seconds=int(command.get("user_cooldown_seconds", 30)),
            )
            command_id = created.trigger_id
            command_store.set_enabled(command_id, bool(command.get("enabled", True)))
        for values in routine_values.get("tasks", []):
            definition = TaskDefinition.from_dict(values)
            _prepare_imported_task(definition)
            routine_store.add_task(
                routine.routine_id,
                task_type=definition.task_type,
                name=definition.name or "Imported task",
                config=definition.config,
                enabled=definition.enabled,
                then_tasks=definition.then_tasks,
                else_tasks=definition.else_tasks,
            )
    except (OSError, TypeError, ValueError):
        for trigger_id in reversed(music_ids):
            music_store.delete(trigger_id)
        if command_id:
            command_store.delete(command_id, delete_routine=False)
        for trigger_id in reversed(obs_ids):
            obs_store.delete(trigger_id)
        for trigger_id in reversed(core_ids):
            core_store.delete(trigger_id)
        for trigger_id in reversed(event_ids):
            event_store.delete(trigger_id)
        routine_store.delete(routine.routine_id, allow_managed=True)
        raise
    return routine_store.get(routine.routine_id)  # type: ignore[return-value]


def reserve_routine_import(
    payload: Mapping[str, Any], *, profile_root: Path, group_id: str = "", task_registry: TaskRegistry,
    group_name: str = "", apply_now: bool = False,
) -> RoutineDefinition:
    """Plan a portable import (including any new group) within one transaction."""
    def import_into_stores(routines, stores):
        selected_group = group_id
        clean = group_name.strip()
        if not selected_group and clean and clean.casefold() != "ungrouped":
            group = next((item for item in routines.groups if item.name.casefold() == clean.casefold()), None)
            selected_group = (group or routines.add_group(clean)).group_id
        return import_routine(payload, group_id=selected_group, routine_store=routines, task_registry=task_registry, **stores)

    return _reserve_automation_edit(profile_root, import_into_stores, apply_now=apply_now)


def reserve_provider_edit(
    profile_root: Path, provider: str, action: str, *args, apply_now: bool = False,
    editor_generations=None, variable_definitions=None, **kwargs,
):
    """Plan a provider definition and the routine-link changes its owner makes."""
    common = {"add", "update", "delete"}
    providers = {
        "commands": ("command_store", common | {"attach_routine", "configure_default", "reset_default"}),
        "twitch": ("event_store", common | {"add_keyword_phrase", "update_keyword_phrase"}),
        "core": ("core_store", common | {"add_timer", "update_timer", "add_if", "update_if"}),
        "obs": ("obs_store", common),
        "music": ("music_store", common),
    }
    if provider not in providers or action not in providers[provider][1]:
        raise ValueError("Unsupported provider edit.")
    store_key, _ = providers[provider]

    def edit(_routines, stores):
        if provider == "commands" and variable_definitions is not None:
            registry = VariableRegistry()
            registry.register(CallbackVariableProvider("command-validation", variable_definitions, lambda *_: (False, None, "")))
            stores[store_key].variable_registry = registry
        return getattr(stores[store_key], action)(*args, **kwargs)

    return _reserve_automation_edit(profile_root, edit, apply_now=apply_now, editor_generations=editor_generations)


def publish_routine_deletion(profile_root: Path, routine_id: str, *, editor_generations) -> PublishedAutomationEdit:
    def delete(routines, stores):
        routine = routines.get(routine_id)
        if routine is None:
            raise ValueError("The routine no longer exists.")
        for store_key in ("event_store", "core_store", "obs_store", "music_store"):
            store = stores[store_key]
            for trigger in store.for_routine(routine_id):
                store.delete(trigger.trigger_id)
        commands = stores["command_store"]
        command = commands.for_routine(routine_id)
        if command is not None:
            commands.delete(command.trigger_id)
        else:
            routines.delete(routine_id, allow_managed=routine.managed_by == commands.MANAGED_BY)

    return publish_automation_edit(profile_root, lambda: _reserve_automation_edit(
        profile_root, delete, apply_now=True, editor_generations=editor_generations,
    ), _AUTOMATION_STORES)


def publish_command_startup_defaults(profile_root: Path) -> PublishedAutomationEdit:
    """Install or reconcile paired command defaults before the UI event loop."""
    return publish_automation_edit(profile_root, lambda: _reserve_automation_edit(
        profile_root, lambda _routines, stores: stores["command_store"].load(initialize=True), apply_now=True,
    ), ("command_store",))


def publish_channel_information(profile_root: Path, candidate, default_id: str, *, expected):
    def save(_routines, stores):
        commands = stores["command_store"]
        information = ChannelInformationStore(commands.path.with_name("channel-information.json"))
        information.load()
        information.save(candidate)
        if information.field_available(commands.setup_requirement(default_id)):
            command = commands.configure_default(default_id)
            commands.set_enabled(command.trigger_id, True)
            return True
        return False

    with guarded_publication():
        snapshot = publish_automation_edit(profile_root, lambda: _reserve_automation_edit(
            profile_root, save, apply_now=True, editor_generations={_CHANNEL_INFORMATION_PATH: expected},
        ), ("command_store",))
        information = ChannelInformationStore(profile_root / _CHANNEL_INFORMATION_PATH)
        information.load()
        return snapshot, information


def _reserve_automation_edit(profile_root: Path, operation, *, apply_now: bool = False, editor_generations=None):
    from products.hub.core.profile_compatibility import ProfileStartupBlocked, profile_store_generation
    from products.hub.core.profile_transactions import StoreChange, fingerprint

    root = profile_root.resolve()
    inventory = bound_inventory_for(root)
    if inventory is None:
        raise ProfileStartupBlocked("Automation edits require the active, exclusively owned Hub profile.")
    names = (_ROUTINES_PATH, _FIRST_MESSAGE_PATH, _CHANNEL_INFORMATION_PATH, *(path for path, _ in _AUTOMATION_STORES.values()))
    # External commands can veto imported names, but they are not a target.
    external = "twitch/external-commands.json"
    with TemporaryDirectory(prefix="hub-portable-import-") as directory:
        staging = Path(directory)
        with guarded_publication():
            generation = profile_store_generation(root)
            expected = dict(generation)
            for name, permit in (editor_generations or {}).items():
                if permit != (expected.get(name), expected.get(name + ".bak")):
                    raise ProfileStartupBlocked("This editor is out of date. Reopen it before saving changes.")
            for name in (*names, external):
                for item in (name, name + ".bak"):
                    if item not in expected:
                        continue
                    data = (root / item).read_bytes()
                    if fingerprint(data) != expected[item]:
                        raise ProfileStartupBlocked("Profile stores changed while preparing routine transfer.")
                    target = staging / item
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)

        routines = RoutineStore(staging / _ROUTINES_PATH)
        routines.load()
        stores = _automation_stores(staging, routines, _AUTOMATION_STORES)
        _load_automation_stores(stores)
        result = operation(routines, stores)
        changes = []
        for name in names:
            target = staging / name
            if target.is_file():
                after = target.read_bytes()
                if fingerprint(after) != expected.get(name):
                    changes.append(StoreChange(name, expected.get(name), after))
        if changes:
            publication = {"apply_now": True} if apply_now else {}
            if not inventory.authorize_restart_transaction(changes, generation, **publication):
                raise ProfileStartupBlocked("Automation edit did not reserve any changes.")
        return result


def _prepare_imported_task(task: TaskDefinition) -> None:
    if task.task_type == "core.set_trigger_state":
        task.config["requires_relink"] = True
    if task.task_type.strip().casefold() in {"core.http_request", "core.keyboard_press"}:
        task.enabled = False
    for child in task.child_tasks:
        _prepare_imported_task(child)


def _unique_routine_name(name: str, routines: Iterable[RoutineDefinition]) -> str:
    clean = name.strip()
    occupied = {routine.name.casefold() for routine in routines}
    if clean.casefold() not in occupied:
        return clean
    candidate = f"{clean} (Imported)"
    suffix = 2
    while candidate.casefold() in occupied:
        candidate = f"{clean} (Imported {suffix})"
        suffix += 1
    return candidate
