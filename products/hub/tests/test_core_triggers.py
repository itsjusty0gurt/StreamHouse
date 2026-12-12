import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from products.hub.automation.core_triggers import CoreTriggerStore
from products.hub.automation.routines import RoutineStore
from shared.streamhouse_runtime.json_store import JsonStoreCorruptionError


class CoreTriggerStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.routines = RoutineStore(root / "routines.json")
        self.store = CoreTriggerStore(root / "core_triggers.json", self.routines)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_round_trip_links_lifecycle_trigger_to_routine(self) -> None:
        routine = self.routines.add("Start Stream")
        trigger = self.store.add(routine.routine_id, "application.started")

        loaded_routines = RoutineStore(self.routines.path)
        loaded_routines.load()
        loaded = CoreTriggerStore(self.store.path, loaded_routines)
        loaded.load()

        saved = loaded.get(trigger.trigger_id)
        self.assertIsNotNone(saved)
        self.assertEqual(saved.event_type, "application.started")
        self.assertIn(
            trigger.trigger_id,
            loaded_routines.get(routine.routine_id).trigger_ids,
        )

    def test_evaluate_emits_only_enabled_matching_core_events(self) -> None:
        started = self.routines.add("Started")
        closing = self.routines.add("Closing")
        start_trigger = self.store.add(started.routine_id, "application.started")
        self.store.add(
            closing.routine_id, "application.closing", enabled=False
        )

        events = self.store.evaluate(
            "application.started", {"channel": "testchannel"}
        )

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].trigger_id, start_trigger.trigger_id)
        self.assertEqual(events[0].service, "core")
        self.assertEqual(events[0].trigger_type, "application.started")
        self.assertEqual(events[0].context["event"], "Application Started")
        self.assertEqual(events[0].context["channel"], "testchannel")
        self.assertEqual(self.store.evaluate("application.closing"), ())

    def test_update_and_delete_preserve_routine_linkage(self) -> None:
        routine = self.routines.add("Lifecycle")
        trigger = self.store.add(routine.routine_id, "application.started")

        updated = self.store.update(
            trigger.trigger_id,
            event_type="application.closing",
            enabled=False,
        )
        self.assertEqual(updated.event_type, "application.closing")
        self.assertFalse(updated.enabled)
        self.assertTrue(self.store.delete(trigger.trigger_id))
        self.assertEqual(self.routines.get(routine.routine_id).trigger_ids, ())
        payload = json.loads(self.store.path.read_text(encoding="utf-8"))
        self.assertEqual(payload["triggers"], [])

    def test_timer_configuration_round_trips_in_current_schema(self) -> None:
        routine = self.routines.add("Random promo")
        trigger = self.store.add_timer(
            routine.routine_id,
            timer_mode="random",
            timer_minimum="1.5",
            timer_minimum_unit="minutes",
            timer_maximum="2",
            timer_maximum_unit="hours",
        )

        loaded = CoreTriggerStore(self.store.path, self.routines)
        saved = loaded.load()[0]
        payload = json.loads(self.store.path.read_text(encoding="utf-8"))

        self.assertEqual(payload["version"], 3)
        self.assertEqual(saved.trigger_id, trigger.trigger_id)
        self.assertEqual(saved.timer_mode, "random")
        self.assertEqual(saved.timer_minimum, "1.5")
        self.assertEqual(saved.timer_maximum_unit, "hours")

    def test_if_trigger_round_trips_and_preserves_stable_ids(self) -> None:
        routine = self.routines.add("Watch scene")
        trigger = self.store.add_if(
            routine.routine_id,
            condition_join="and",
            conditions=[
                {
                    "left": "{obs.current_scene}",
                    "operator": "equals",
                    "right": "Game",
                    "ignore_case": True,
                    "group_id": "",
                }
            ],
            firing_mode="becomes_true",
        )

        loaded_routines = RoutineStore(self.routines.path)
        loaded_routines.load()
        loaded_store = CoreTriggerStore(self.store.path, loaded_routines)
        saved = loaded_store.load()[0]

        self.assertEqual(saved.trigger_id, trigger.trigger_id)
        self.assertEqual(saved.routine_id, routine.routine_id)
        self.assertEqual(saved.conditions, trigger.conditions)
        self.assertEqual(saved.firing_mode, "becomes_true")

    def test_schema_two_requires_staged_migration_without_changing_links(self) -> None:
        routine = self.routines.add("Lifecycle")
        trigger = self.store.add(routine.routine_id, "application.started")
        payload = json.loads(self.store.path.read_text(encoding="utf-8"))
        payload["version"] = 2
        for values in payload["triggers"]:
            for key in ("condition_join", "conditions", "firing_mode"):
                values.pop(key, None)
        self.store.path.write_text(json.dumps(payload), encoding="utf-8")

        loaded_routines = RoutineStore(self.routines.path)
        loaded_routines.load()
        loaded_store = CoreTriggerStore(self.store.path, loaded_routines)
        before = (self.store.path.read_bytes(), self.routines.path.read_bytes())
        with self.assertRaisesRegex(ValueError, "staged migration"):
            loaded_store.load()
        with self.assertRaises(OSError):
            loaded_store.save()
        self.assertEqual((self.store.path.read_bytes(), self.routines.path.read_bytes()), before)
        self.assertIn(trigger.trigger_id, loaded_routines.get(routine.routine_id).trigger_ids)

    def test_timer_units_normalize_exactly_to_milliseconds(self) -> None:
        routine = self.routines.add("Exact durations")
        cases = (
            ("500", "milliseconds", 500),
            ("10", "seconds", 10_000),
            ("5", "minutes", 300_000),
            ("2", "hours", 7_200_000),
            ("1.5", "seconds", 1_500),
            ("0.5", "minutes", 30_000),
        )
        for value, unit, expected in cases:
            with self.subTest(value=value, unit=unit):
                trigger = self.store.add_timer(
                    routine.routine_id,
                    timer_mode="fixed",
                    timer_minimum=value,
                    timer_minimum_unit=unit,
                )
                self.assertEqual(
                    self.store.timer_bounds_milliseconds(trigger),
                    (expected, expected),
                )
                seconds, _ = self.store.timer_bounds_seconds(trigger)
                self.assertIsInstance(seconds, Decimal)
                self.store.delete(trigger.trigger_id)

    def test_timer_summary_uses_friendly_exact_and_mixed_range_text(self) -> None:
        routine = self.routines.add("Descriptions")
        exact = self.store.add_timer(
            routine.routine_id,
            timer_mode="fixed",
            timer_minimum="1",
            timer_minimum_unit="hours",
        )
        mixed = self.store.add_timer(
            routine.routine_id,
            timer_mode="random",
            timer_minimum="30",
            timer_minimum_unit="seconds",
            timer_maximum="2",
            timer_maximum_unit="minutes",
        )

        self.assertEqual(self.store.timer_description(exact), "Every 1 hour")
        self.assertEqual(
            self.store.timer_description(mixed),
            "Random: 30 seconds–2 minutes",
        )

    def test_random_timer_ranges_support_independent_units(self) -> None:
        routine = self.routines.add("Random ranges")
        cases = (
            ("500", "milliseconds", "2", "seconds", (500, 2_000)),
            ("5", "minutes", "10", "minutes", (300_000, 600_000)),
            ("1", "hours", "2", "hours", (3_600_000, 7_200_000)),
            ("30", "seconds", "2", "minutes", (30_000, 120_000)),
        )
        for minimum, minimum_unit, maximum, maximum_unit, expected in cases:
            with self.subTest(minimum_unit=minimum_unit, maximum_unit=maximum_unit):
                trigger = self.store.add_timer(
                    routine.routine_id,
                    timer_mode="random",
                    timer_minimum=minimum,
                    timer_minimum_unit=minimum_unit,
                    timer_maximum=maximum,
                    timer_maximum_unit=maximum_unit,
                )
                self.assertEqual(
                    self.store.timer_bounds_milliseconds(trigger),
                    expected,
                )
                self.store.delete(trigger.trigger_id)

    def test_unknown_core_event_is_rejected(self) -> None:
        routine = self.routines.add("Unknown")
        with self.assertRaisesRegex(ValueError, "not supported"):
            self.store.add(routine.routine_id, "application.exploded")

    def test_obsolete_or_unversioned_schema_is_rejected(self) -> None:
        for payload in (
            {"triggers": []},
            {"version": 0, "triggers": []},
            {"version": 1, "triggers": []},
            {"version": "1", "triggers": []},
        ):
            with self.subTest(payload=payload):
                self.store.path.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Unsupported Core trigger"):
                    self.store.load()

    def test_current_schema_does_not_invent_missing_trigger_ids(self) -> None:
        routine = self.routines.add("Lifecycle")
        self.store.path.write_text(
            json.dumps(
                {
                    "version": self.store.VERSION,
                    "triggers": [
                        {
                            "routine_id": routine.routine_id,
                            "event_type": "application.started",
                            "enabled": True,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        with self.assertRaises(JsonStoreCorruptionError):
            self.store.load()


if __name__ == "__main__":
    unittest.main()
