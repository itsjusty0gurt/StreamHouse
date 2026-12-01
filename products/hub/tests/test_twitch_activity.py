import unittest
from datetime import datetime, timezone

from products.hub.twitch.activity import EngagementActivity, format_twitch_activity
from products.hub.twitch.models import TwitchEvent, TwitchEventTransport


class TwitchActivityFormattingTests(unittest.TestCase):
    def make_event(self, event_type: str, event: dict) -> TwitchEvent:
        return TwitchEvent(
            subscription_type=event_type,
            version="1",
            received_at=datetime.now(timezone.utc),
            message_id="message-1",
            broadcaster_user_id="42",
            broadcaster_user_login="channel",
            broadcaster_user_name="Channel",
            transport=TwitchEventTransport.WEBSOCKET,
            payload={"event": event},
        )

    def test_formats_supported_activity_families(self) -> None:
        cases = (
            ("channel.follow", {"user_name": "Follower"}, "Follows"),
            ("channel.subscribe", {"user_name": "Sub"}, "Subscriptions"),
            ("channel.raid", {"from_broadcaster_user_name": "Raider", "viewers": 12}, "Raids"),
            ("channel.cheer", {"user_name": "Cheerer", "bits": 100}, "Cheers"),
            (
                "channel.channel_points_custom_reward_redemption.add",
                {"user_name": "Viewer", "reward": {"title": "Hydrate"}},
                "Rewards",
            ),
        )
        for event_type, payload, category in cases:
            with self.subTest(event_type=event_type):
                entry = format_twitch_activity(self.make_event(event_type, payload))
                self.assertIsNotNone(entry)
                self.assertEqual(entry.category, category)
                self.assertTrue(entry.color.startswith("#"))

    def test_ignores_non_activity_event(self) -> None:
        entry = format_twitch_activity(
            self.make_event("channel.chat.message", {})
        )
        self.assertIsNone(entry)

    def test_engagement_feed_suppresses_progress_spam_and_duplicate_lifecycle(self) -> None:
        feed = EngagementActivity()
        scenarios = (
            ("poll.begin", {"title": "Map?"}, "Poll created: Map?"),
            ("poll.progress", {"title": "Map?"}, None),
            ("poll.end", {"title": "Map?", "status": "completed"}, "Poll completed: Map?"),
            ("poll.end", {"title": "Map?", "status": "completed"}, None),
            ("poll.end", {"title": "Map?", "status": "archived"}, "Poll archived: Map?"),
            ("prediction.begin", {}, "Prediction created"),
            ("prediction.lock", {}, "Prediction locked"),
            ("prediction.progress", {}, None),
            ("prediction.end", {"status": "canceled"}, "Prediction cancelled"),
            ("hype_train.progress", {"level": 2}, None),
            ("hype_train.begin", {"level": 1}, "Hype Train began at level 1"),
            ("hype_train.progress", {"level": 1}, None),
            ("hype_train.progress", {"level": 2}, None),
            ("hype_train.progress", {"level": 3}, "Hype Train reached level 3"),
            ("hype_train.progress", {"level": 3}, None),
            ("hype_train.end", {"level": 3}, "Hype Train ended at level 3"),
            ("hype_train.progress", {"level": 4}, None),
        )
        for event_type, raw, expected in scenarios:
            with self.subTest(event_type=event_type, raw=raw):
                event = self.make_event(f"channel.{event_type}", {"id": "record", **raw})
                entry = format_twitch_activity(event, feed)
                self.assertEqual(entry.text if entry else None, expected)


if __name__ == "__main__":
    unittest.main()
