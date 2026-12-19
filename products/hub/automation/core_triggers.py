from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from decimal import Decimal, InvalidOperation
from math import isfinite
from pathlib import Path
from typing import Any, Callable, Mapping
from uuid import uuid4

from products.hub.automation.models import TriggerEvent
from products.hub.automation.routines import RoutineStore
from products.hub.automation.system_trigger_config import SYSTEM_TRIGGER_TYPES, system_config
from products.hub.automation.conditions import (
    condition_definitions,
    condition_join_mode,
    normalize_if_config,
)
from shared.streamhouse_runtime.json_store import (
    UnsupportedJsonSchemaError,
    GuardedJsonStore,
    JsonDependencyMismatch,
    JsonMigrationRequired,
)
from shared.streamhouse_runtime.paths import user_data_root


CORE_TRIGGER_TYPES = {
    "application.started": "Application Started",
    "application.closing": "Application Closing",
    "timer": "Timer",
    "if": "If",
    "custom_event": "Custom Event",
    **SYSTEM_TRIGGER_TYPES,
}


def normalize_custom_event_name(value: str) -> str:
    return " ".join(value.split())

IF_TRIGGER_FIRING_MODES = {
    "becomes_true": "Becomes True",
    "becomes_false": "Becomes False",
    "changes": "Changes",
}
TIMER_MODES = {"fixed": "Exact", "random": "Random"}
TIMER_UNITS = {
    "milliseconds": Decimal("0.001"),
    "seconds": Decimal("1"),
    "minutes": Decimal("60"),
    "hours": Decimal("3600"),
}
TIMER_UNIT_LABELS = {
    "milliseconds": "Milliseconds",
    "seconds": "Seconds",
    "minutes": "Minutes",
    "hours": "Hours",
}
MINIMUM_TIMER_MILLISECONDS = 100


@dataclass(slots=True)
class CoreAutomationTrigger:
    trigger_id: str
    routine_id: str
    event_type: str
    enabled: bool = True
    timer_mode: str = ""
    timer_minimum: str = ""
    timer_minimum_unit: str = "seconds"
    timer_maximum: str = ""
    timer_maximum_unit: str = "seconds"
    condition_join: str = "and"
    conditions: list[dict[str, object]] = field(default_factory=list)
    firing_mode: str = ""
    event_name: str = ""
    system_config: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, values: Mapping[str, Any]) -> CoreAutomationTrigger:
        event_type = str(values.get("event_type", "")).strip()
        condition_config = normalize_if_config(
            {
                "condition_join": values.get("condition_join", "and"),
                "conditions": values.get("conditions", []),
            }
        )
        return cls(
            trigger_id=str(values.get("trigger_id", "")),
            routine_id=str(values.get("routine_id", "")),
            event_type=event_type,
            enabled=bool(values.get("enabled", True)),
            timer_mode=str(values.get("timer_mode", "")).strip(),
            timer_minimum=str(values.get("timer_minimum", "")).strip(),
            timer_minimum_unit=str(values.get("timer_minimum_unit", "seconds")).strip(),
            timer_maximum=str(values.get("timer_maximum", "")).strip(),
            timer_maximum_unit=str(values.get("timer_maximum_unit", "seconds")).strip(),
            condition_join=(
                str(condition_config["condition_join"])
                if event_type == "if"
                else "and"
            ),
            conditions=(
                list(condition_config["conditions"])
                if event_type == "if"
                else []
            ),
            firing_mode=(
                str(values.get("firing_mode", "")).strip().casefold()
                if event_type == "if"
                else ""
            ),
            event_name=normalize_custom_event_name(str(values.get("event_name") or "")),
            system_config=system_config(event_type, values.get("system_config", {})),
        )

    def condition_config(self) -> dict[str, object]:
        return {
            "condition_join": self.condition_join,
            "conditions": list(self.conditions),
        }


class CoreTriggerStore:
    """Persistent bindings between Streamhouse Hub lifecycle events and routines."""

    VERSION = 3
    LEGACY_VERSION = 2

    def __init__(
        self,
        path: Path | None = None,
        routine_store: RoutineStore | None = None,
    ) -> None:
        self.path = path or user_data_root() / "automation" / "core_triggers.json"
        self.routine_store = routine_store or RoutineStore()
        self.triggers: list[CoreAutomationTrigger] = []
        self._change_subscribers: list[Callable[[], None]] = []
        self._storage = GuardedJsonStore(
            self.path, self._parse_payload,
            backup_parser=lambda value: self._parse_payload(value, check_links=False),
        )

    def subscribe_changes(self, callback: Callable[[], None]) -> None:
        if callback not in self._change_subscribers:
            self._change_subscribers.append(callback)

    def unsubscribe_changes(self, callback: Callable[[], None]) -> None:
        if callback in self._change_subscribers:
            self._change_subscribers.remove(callback)

    def _notify_changed(self) -> None:
        for callback in tuple(self._change_subscribers):
            callback()

    def load(self) -> list[CoreAutomationTrigger]:
        self.triggers = self._storage.load() or []
        return list(self.triggers)

    def _parse_payload(self, payload: object, *, check_links: bool = True) -> list[CoreAutomationTrigger]:
        if not isinstance(payload, dict):
            raise ValueError("Core triggers must contain a JSON object.")
        version = payload.get("version")
        if type(version) is not int or version not in {
            self.LEGACY_VERSION,
            self.VERSION,
        }:
            raise UnsupportedJsonSchemaError(
                "Unsupported Core trigger version "
                f"{version}; expected {self.LEGACY_VERSION} or {self.VERSION}."
            )
        if version == self.LEGACY_VERSION and check_links:
            raise JsonMigrationRequired("Core triggers require staged migration.")
        values = payload.get("triggers", [])
        if not isinstance(values, list):
            raise ValueError("Core triggers must contain a trigger list.")
        loaded: list[CoreAutomationTrigger] = []
        for value in values:
            if not isinstance(value, dict):
                raise ValueError("Every Core trigger must be a JSON object.")
            if value.get("event_type") not in CORE_TRIGGER_TYPES:
                raise UnsupportedJsonSchemaError("Unsupported Core trigger event.")
            try:
                trigger = CoreAutomationTrigger.from_dict(value)
                self._validate(trigger)
            except (TypeError, ValueError) as error:
                raise ValueError("Core trigger data contains an invalid trigger.") from error
            if check_links:
                routine = self.routine_store.get(trigger.routine_id)
                if routine is None or trigger.trigger_id not in routine.trigger_ids:
                    raise JsonDependencyMismatch("Core trigger has no linked routine.")
            loaded.append(trigger)
        return loaded

    def save(self) -> None:
        self._storage.save(
            {
                "version": self.VERSION,
                "triggers": [
                    {k: v for k, v in asdict(trigger).items() if k != "system_config" or v}
                    for trigger in self.triggers
                ],
            },
        )

    def add(
        self,
        routine_id: str,
        event_type: str,
        *,
        enabled: bool = True,
        timer_mode: str = "",
        timer_minimum: str = "",
        timer_minimum_unit: str = "seconds",
        timer_maximum: str = "",
        timer_maximum_unit: str = "seconds",
        condition_join: str = "and",
        conditions: list[dict[str, object]] | None = None,
        firing_mode: str = "",
        event_name: str = "",
        system_config: Mapping[str, object] | None = None,
    ) -> CoreAutomationTrigger:
        trigger = CoreAutomationTrigger(
            trigger_id=uuid4().hex,
            routine_id=routine_id,
            event_type=event_type.strip(),
            enabled=bool(enabled),
            timer_mode=timer_mode.strip(),
            timer_minimum=timer_minimum.strip(),
            timer_minimum_unit=timer_minimum_unit.strip(),
            timer_maximum=timer_maximum.strip(),
            timer_maximum_unit=timer_maximum_unit.strip(),
            condition_join=condition_join.strip().casefold(),
            conditions=list(conditions or []),
            firing_mode=firing_mode.strip().casefold(),
            event_name=normalize_custom_event_name(event_name),
            system_config=dict(system_config) if system_config is not None else {},
        )
        self._validate(trigger)
        if self.routine_store.get(routine_id) is None:
            raise ValueError("The selected routine no longer exists.")
        self._storage.require_current()
        self.routine_store.link_trigger(routine_id, trigger.trigger_id)
        self.triggers.append(trigger)
        try:
            self.save()
        except OSError:
            self.triggers.remove(trigger)
            self.routine_store.unlink_trigger(routine_id, trigger.trigger_id)
            raise
        self._notify_changed()
        return trigger

    def update(
        self,
        trigger_id: str,
        *,
        event_type: str,
        enabled: bool | None = None,
        timer_mode: str = "",
        timer_minimum: str = "",
        timer_minimum_unit: str = "seconds",
        timer_maximum: str = "",
        timer_maximum_unit: str = "seconds",
        condition_join: str = "and",
        conditions: list[dict[str, object]] | None = None,
        firing_mode: str = "",
        event_name: str = "",
        system_config: Mapping[str, object] | None = None,
    ) -> CoreAutomationTrigger:
        trigger = self.get(trigger_id)
        if trigger is None:
            raise ValueError("The selected Core trigger no longer exists.")
        candidate = CoreAutomationTrigger(
            trigger_id=trigger.trigger_id,
            routine_id=trigger.routine_id,
            event_type=event_type.strip(),
            enabled=trigger.enabled if enabled is None else bool(enabled),
            timer_mode=timer_mode.strip(),
            timer_minimum=timer_minimum.strip(),
            timer_minimum_unit=timer_minimum_unit.strip(),
            timer_maximum=timer_maximum.strip(),
            timer_maximum_unit=timer_maximum_unit.strip(),
            condition_join=condition_join.strip().casefold(),
            conditions=list(conditions or []),
            firing_mode=firing_mode.strip().casefold(),
            event_name=normalize_custom_event_name(event_name),
            system_config=dict(system_config) if system_config is not None else {},
        )
        self._validate(candidate)
        return self._replace(trigger, candidate)

    def set_enabled(self, trigger_id: str, enabled: bool) -> bool:
        trigger = self.get(trigger_id)
        if trigger is None:
            return False
        if trigger.enabled != enabled:
            self._replace(trigger, replace(trigger, enabled=enabled))
        return True

    def _replace(self, trigger, candidate) -> CoreAutomationTrigger:
        index = self.triggers.index(trigger)
        self.triggers[index] = candidate
        try:
            self.save()
        except OSError:
            self.triggers[index] = trigger
            raise
        self._notify_changed()
        return candidate

    def delete(self, trigger_id: str) -> bool:
        trigger = self.get(trigger_id)
        if trigger is None:
            return False
        self._storage.require_current()
        self.routine_store.unlink_trigger(trigger.routine_id, trigger.trigger_id)
        self.triggers.remove(trigger)
        try:
            self.save()
        except OSError:
            self.triggers.append(trigger)
            self.routine_store.link_trigger(trigger.routine_id, trigger.trigger_id)
            raise
        self._notify_changed()
        return True

    def add_timer(
        self,
        routine_id: str,
        *,
        timer_mode: str,
        timer_minimum: str,
        timer_minimum_unit: str,
        timer_maximum: str = "",
        timer_maximum_unit: str = "seconds",
        enabled: bool = True,
    ) -> CoreAutomationTrigger:
        return self.add(
            routine_id,
            "timer",
            enabled=enabled,
            timer_mode=timer_mode,
            timer_minimum=timer_minimum,
            timer_minimum_unit=timer_minimum_unit,
            timer_maximum=timer_maximum,
            timer_maximum_unit=timer_maximum_unit,
        )

    def update_timer(
        self,
        trigger_id: str,
        *,
        timer_mode: str,
        timer_minimum: str,
        timer_minimum_unit: str,
        timer_maximum: str = "",
        timer_maximum_unit: str = "seconds",
        enabled: bool | None = None,
    ) -> CoreAutomationTrigger:
        return self.update(
            trigger_id,
            event_type="timer",
            enabled=enabled,
            timer_mode=timer_mode,
            timer_minimum=timer_minimum,
            timer_minimum_unit=timer_minimum_unit,
            timer_maximum=timer_maximum,
            timer_maximum_unit=timer_maximum_unit,
        )

    def add_if(
        self,
        routine_id: str,
        *,
        condition_join: str,
        conditions: list[dict[str, object]],
        firing_mode: str,
        enabled: bool = True,
    ) -> CoreAutomationTrigger:
        return self.add(
            routine_id,
            "if",
            enabled=enabled,
            condition_join=condition_join,
            conditions=conditions,
            firing_mode=firing_mode,
        )

    def update_if(
        self,
        trigger_id: str,
        *,
        condition_join: str,
        conditions: list[dict[str, object]],
        firing_mode: str,
        enabled: bool | None = None,
    ) -> CoreAutomationTrigger:
        return self.update(
            trigger_id,
            event_type="if",
            enabled=enabled,
            condition_join=condition_join,
            conditions=conditions,
            firing_mode=firing_mode,
        )

    def get(self, trigger_id: str) -> CoreAutomationTrigger | None:
        return next(
            (
                trigger
                for trigger in self.triggers
                if trigger.trigger_id == trigger_id
            ),
            None,
        )

    def for_routine(self, routine_id: str) -> tuple[CoreAutomationTrigger, ...]:
        return tuple(
            trigger for trigger in self.triggers if trigger.routine_id == routine_id
        )

    def evaluate(
        self,
        event_type: str,
        context: Mapping[str, str] | None = None,
    ) -> tuple[TriggerEvent, ...]:
        clean_type = event_type.strip()
        if clean_type == "custom_event" or clean_type in SYSTEM_TRIGGER_TYPES:
            return ()
        values = {
            "event": CORE_TRIGGER_TYPES.get(clean_type, clean_type),
            "event_type": clean_type,
            **dict(context or {}),
        }
        return tuple(
            TriggerEvent(
                trigger_id=trigger.trigger_id,
                service="core",
                trigger_type=clean_type,
                context=values,
            )
            for trigger in self.triggers
            if trigger.enabled and trigger.event_type == clean_type
        )

    def evaluate_custom_event(self, event: TriggerEvent) -> tuple[TriggerEvent, ...]:
        name = normalize_custom_event_name(event.context.get("core.custom_event.name", ""))
        if not name:
            return ()
        return tuple(
            replace(event, trigger_id=trigger.trigger_id)
            for trigger in self.triggers
            if trigger.enabled and trigger.event_type == "custom_event"
            and trigger.event_name.casefold() == name.casefold()
        )

    def event_for(self, trigger_id: str) -> TriggerEvent | None:
        trigger = self.get(trigger_id)
        if trigger is None or not trigger.enabled or trigger.event_type != "timer":
            return None
        return TriggerEvent(
            trigger_id=trigger.trigger_id,
            service="core",
            trigger_type="timer",
            context={"event": "Timer", "event_type": "timer"},
        )

    @classmethod
    def timer_bounds_seconds(
        cls,
        trigger: CoreAutomationTrigger,
    ) -> tuple[Decimal, Decimal]:
        minimum = cls._seconds(trigger.timer_minimum, trigger.timer_minimum_unit)
        maximum = (
            minimum
            if trigger.timer_mode == "fixed"
            else cls._seconds(trigger.timer_maximum, trigger.timer_maximum_unit)
        )
        return minimum, maximum

    @classmethod
    def timer_bounds_milliseconds(
        cls,
        trigger: CoreAutomationTrigger,
    ) -> tuple[int, int]:
        minimum, maximum = cls.timer_bounds_seconds(trigger)
        return (
            cls._milliseconds(minimum),
            cls._milliseconds(maximum),
        )

    @staticmethod
    def timer_description(trigger: CoreAutomationTrigger) -> str:
        minimum_unit = CoreTriggerStore._display_unit(
            trigger.timer_minimum,
            trigger.timer_minimum_unit,
        )
        if trigger.timer_mode == "random":
            maximum_unit = CoreTriggerStore._display_unit(
                trigger.timer_maximum,
                trigger.timer_maximum_unit,
            )
            if trigger.timer_minimum_unit == trigger.timer_maximum_unit:
                return (
                    f"Random: {trigger.timer_minimum}–{trigger.timer_maximum} "
                    f"{maximum_unit}"
                )
            return (
                f"Random: {trigger.timer_minimum} {minimum_unit}–"
                f"{trigger.timer_maximum} {maximum_unit}"
            )
        return f"Every {trigger.timer_minimum} {minimum_unit}"

    @staticmethod
    def if_description(trigger: CoreAutomationTrigger) -> str:
        conditions = condition_definitions(trigger.condition_config())
        mode = IF_TRIGGER_FIRING_MODES.get(
            trigger.firing_mode,
            trigger.firing_mode.replace("_", " ").title(),
        )
        if len(conditions) != 1:
            return f"{len(conditions)} conditions · {mode}"
        condition = conditions[0]
        operator = condition.operator.replace("_", " ").title()
        summary = f"{condition.left} {operator}"
        if condition.operator not in {"is_empty", "is_not_empty"}:
            summary += f" {condition.right}"
        return f"{summary.strip()} · {mode}"

    @staticmethod
    def _display_unit(value: str, unit: str) -> str:
        try:
            singular = Decimal(value) == 1
        except InvalidOperation:
            singular = False
        return unit[:-1] if singular else unit

    @staticmethod
    def _seconds(value: str, unit: str) -> Decimal:
        if unit not in TIMER_UNITS:
            raise ValueError(
                "Timer unit must be Milliseconds, Seconds, Minutes, or Hours."
            )
        try:
            number = Decimal(value)
        except (InvalidOperation, ValueError):
            raise ValueError("Timer values must be positive numbers.") from None
        if not number.is_finite() or number <= 0:
            raise ValueError("Timer values must be positive finite numbers.")
        return number * TIMER_UNITS[unit]

    @staticmethod
    def _milliseconds(seconds: Decimal) -> int:
        milliseconds = seconds * 1000
        integral = milliseconds.to_integral_value()
        if milliseconds != integral:
            raise ValueError("Timer values must resolve to a whole millisecond.")
        if not isfinite(float(milliseconds)):
            raise ValueError("Timer duration is too large.")
        value = int(integral)
        if value < MINIMUM_TIMER_MILLISECONDS:
            raise ValueError(
                "Timer intervals must be at least "
                f"{MINIMUM_TIMER_MILLISECONDS} milliseconds."
            )
        return value

    @classmethod
    def validate_timer(cls, trigger: CoreAutomationTrigger) -> None:
        if trigger.timer_mode not in TIMER_MODES:
            raise ValueError("Choose Exact or Random.")
        minimum, maximum = cls.timer_bounds_milliseconds(trigger)
        if minimum > maximum:
            raise ValueError("Random timer minimum must not exceed its maximum.")

    @staticmethod
    def _validate(trigger: CoreAutomationTrigger) -> None:
        if not trigger.trigger_id or not trigger.routine_id:
            raise ValueError("Core triggers require IDs.")
        if trigger.event_type not in CORE_TRIGGER_TYPES:
            raise ValueError("That Core program trigger is not supported.")
        if trigger.event_type == "custom_event" and not trigger.event_name:
            raise ValueError("Custom Event name is required.")
        trigger.system_config = system_config(trigger.event_type, trigger.system_config)
        if trigger.event_type == "timer":
            CoreTriggerStore.validate_timer(trigger)
        elif trigger.event_type == "if":
            if trigger.firing_mode not in IF_TRIGGER_FIRING_MODES:
                raise ValueError("Choose when the If trigger should fire.")
            config = trigger.condition_config()
            if condition_join_mode(config) != trigger.condition_join:
                raise ValueError("If trigger conditions must use AND or OR.")
            conditions = condition_definitions(config)
            if not conditions or not trigger.conditions:
                raise ValueError("Add at least one If trigger condition.")
            for condition in conditions:
                if condition.operator == "user_in_group":
                    raise ValueError(
                        "User Group conditions require trigger user context and "
                        "cannot be used by a Core If trigger."
                    )
                if not condition.left:
                    raise ValueError(
                        "Every If trigger condition needs a value or Variable."
                    )
            if any((trigger.timer_mode, trigger.timer_minimum, trigger.timer_maximum)):
                raise ValueError("If triggers cannot contain timer settings.")
        elif any((trigger.timer_mode, trigger.timer_minimum, trigger.timer_maximum)):
            raise ValueError("Only Timer triggers may contain timer settings.")
        elif trigger.conditions or trigger.firing_mode:
            raise ValueError("Only If triggers may contain conditions.")
