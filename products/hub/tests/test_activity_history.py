import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

from products.hub.twitch.activity_history import ActivityHistoryStore, PersistedActivity
from products.hub.twitch.activity import format_twitch_activity
from products.hub.twitch.models import TwitchEvent, TwitchEventTransport
from shared.streamhouse_runtime.json_store import JsonStoreCorruptionError


class ActivityHistoryStoreTests(unittest.TestCase):
    def test_round_trip_keeps_newest_events(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "activity.json"
            store = ActivityHistoryStore(path)
            for index in range(store.LIMIT + 5):
                store.add(
                    PersistedActivity(
                        category="Follows",
                        text=f"Viewer {index} followed",
                        color="#bf94ff",
                        occurred_at=datetime(
                            2026, 7, 12, 12, 0, tzinfo=timezone.utc
                        ).isoformat(),
                    )
                )

            restored = ActivityHistoryStore(path)
            entries = restored.load()
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["version"], ActivityHistoryStore.VERSION)
            self.assertEqual(len(entries), store.LIMIT)
            self.assertEqual(entries[0].text, "Viewer 204 followed")
            self.assertEqual(entries[-1].text, "Viewer 5 followed")

    def test_current_schema_malformed_entry_is_preserved_as_corruption(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "activity.json"
            path.write_text(
                json.dumps(
                    {
                        "version": ActivityHistoryStore.VERSION,
                        "events": [
                            {"text": "bad date", "occurred_at": "nope"},
                            {
                                "category": "Raids",
                                "text": "A raid",
                                "color": "#fff",
                                "occurred_at": "2026-07-12T12:00:00+00:00",
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            before = path.read_bytes()
            with self.assertRaises(JsonStoreCorruptionError):
                ActivityHistoryStore(path).load()
            self.assertEqual(path.read_bytes(), before)
            self.assertFalse((path.parent / "corrupt").exists())

    def test_obsolete_schema_is_rejected_before_alpha(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "activity.json"
            path.write_text(
                json.dumps({"version": 1, "events": []}),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "unsupported schema version"):
                ActivityHistoryStore(path).load()

    def test_display_uses_elapsed_time_bands(self) -> None:
        now = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)
        cases = (
            (30, "just now"),
            (20 * 60, "20m ago"),
            (3 * 60 * 60, "3h ago"),
            (2 * 24 * 60 * 60, "2d ago"),
            (7 * 24 * 60 * 60, "7d ago"),
            (15 * 24 * 60 * 60, "2w ago"),
        )
        for elapsed_seconds, expected in cases:
            occurred_at = datetime.fromtimestamp(
                now.timestamp() - elapsed_seconds,
                timezone.utc,
            ).isoformat()
            entry = PersistedActivity(
                "Raids",
                "A raid",
                "#fff",
                occurred_at,
            )
            with self.subTest(expected=expected):
                self.assertIn(expected, entry.display_text(now))

    def test_refresh_interval_slows_as_newest_event_ages(self) -> None:
        now = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)
        store = ActivityHistoryStore(Path("unused.json"))
        cases = (
            (20 * 60, store.MINUTE_MS),
            (3 * 60 * 60, store.HOUR_MS),
            (2 * 24 * 60 * 60, store.DAY_MS),
            (8 * 24 * 60 * 60, store.WEEK_MS),
        )
        for elapsed_seconds, expected in cases:
            store.entries = [
                PersistedActivity(
                    "Raids",
                    "A raid",
                    "#fff",
                    datetime.fromtimestamp(
                        now.timestamp() - elapsed_seconds,
                        timezone.utc,
                    ).isoformat(),
                )
            ]
            with self.subTest(expected=expected):
                self.assertEqual(store.refresh_interval_ms(now), expected)

        store.entries = []
        self.assertIsNone(store.refresh_interval_ms(now))

    def test_delete_user_uses_stable_twitch_identity(self) -> None:
        store = ActivityHistoryStore(Path("unused.json"))
        occurred = datetime.now(timezone.utc).isoformat()
        store.entries = [
            PersistedActivity("Follows", "Viewer followed", "#fff", occurred, "1"),
            PersistedActivity("Cheers", "Viewer cheered", "#fff", occurred),
            PersistedActivity("Raids", "Other raided", "#fff", occurred, "2"),
        ]
        store.save = Mock()

        self.assertEqual(store.delete_user("1"), 1)
        self.assertEqual([entry.user_id for entry in store.entries], ["", "2"])
        store.save.assert_called_once()

    def test_ordinary_chat_message_is_not_persistable_activity(self) -> None:
        event = TwitchEvent(
            subscription_type="channel.chat.message",
            version="1",
            received_at=datetime.now(timezone.utc),
            message_id="event-1",
            broadcaster_user_id="channel-1",
            broadcaster_user_login="channel",
            broadcaster_user_name="Channel",
            transport=TwitchEventTransport.WEBSOCKET,
            payload={
                "event": {
                    "chatter_user_id": "viewer-1",
                    "message": {"text": "private viewer message"},
                }
            },
        )

        self.assertIsNone(format_twitch_activity(event))


if __name__ == "__main__":
    unittest.main()
