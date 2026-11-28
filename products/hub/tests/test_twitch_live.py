import json
import os
import unittest
from io import BytesIO
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from products.hub.twitch.ads import AdWriteRejected
from products.hub.twitch.auth import TwitchToken
from products.hub.twitch.automation_triggers import CHANNEL_POINT_REDEMPTION_EVENT_TYPE
from products.hub.twitch.live import TwitchEventSubSocket, TwitchHelixClient
from products.hub.twitch.models import TwitchEventTransport
from products.hub.twitch.simulator import create_chat_notification


class _JsonResponse:
    def __init__(self, payload: dict) -> None:
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return self.payload


class TwitchHelixClientTests(unittest.TestCase):
    @patch("products.hub.twitch.live.urlopen")
    def test_get_cheermote_assets_uses_twitch_tiers_and_dark_images(
        self, open_url
    ) -> None:
        open_url.return_value = _JsonResponse(
            {
                "data": [
                    {
                        "prefix": "Cheer",
                        "tiers": [
                            {
                                "id": "1",
                                "color": "#979797",
                                "images": {
                                    "dark": {
                                        "animated": {
                                            "1": "https://cdn.example/cheer1.gif"
                                        },
                                        "static": {
                                            "1": "https://cdn.example/cheer1.png"
                                        },
                                    }
                                },
                            },
                            {
                                "id": "100",
                                "color": "#9c3ee8",
                                "images": {
                                    "dark": {
                                        "animated": {},
                                        "static": {
                                            "1": "https://cdn.example/cheer100.png"
                                        },
                                    }
                                },
                            },
                        ],
                    },
                    {
                        "prefix": "Custom",
                        "tiers": [
                            {
                                "id": "1",
                                "color": "#ffffff",
                                "images": {
                                    "dark": {
                                        "animated": {
                                            "1": "http://unsafe.example/custom.gif"
                                        }
                                    }
                                },
                            }
                        ],
                    },
                ]
            }
        )
        token = TwitchToken("access", "refresh", 999, [])

        assets = TwitchHelixClient().get_cheermote_assets("channel-1", token)

        self.assertEqual(
            assets,
            {
                ("cheer", 1): (
                    "https://cdn.example/cheer1.gif",
                    "#979797",
                ),
                ("cheer", 100): (
                    "https://cdn.example/cheer100.png",
                    "#9c3ee8",
                ),
            },
        )
        self.assertIn("broadcaster_id=channel-1", open_url.call_args.args[0].full_url)

    @patch("products.hub.twitch.live.urlopen")
    def test_followed_streams_paginate_deduplicate_and_keep_only_live(
        self, open_url
    ) -> None:
        open_url.side_effect = (
            _JsonResponse(
                {
                    "data": [
                        {"user_id": "one", "type": "live", "viewer_count": 10},
                        {"user_id": "offline", "type": "", "viewer_count": 0},
                    ],
                    "pagination": {"cursor": "next-page"},
                }
            ),
            _JsonResponse(
                {
                    "data": [
                        {"user_id": "one", "type": "live", "viewer_count": 11},
                        {"user_id": "two", "type": "live", "viewer_count": 5},
                    ],
                    "pagination": {},
                }
            ),
        )
        token = TwitchToken(
            "access", "refresh", 999, ["user:read:follows"], user_id="channel-1"
        )

        results = TwitchHelixClient().get_followed_streams("channel-1", token)

        self.assertEqual(
            [(item["user_id"], item["viewer_count"]) for item in results],
            [("one", 11), ("two", 5)],
        )
        urls = [call.args[0].full_url for call in open_url.call_args_list]
        self.assertIn("streams/followed", urls[0])
        self.assertIn("user_id=channel-1", urls[0])
        self.assertIn("first=100", urls[0])
        self.assertIn("after=next-page", urls[1])

    @patch("products.hub.twitch.live.urlopen")
    def test_get_clips_uses_target_broadcaster_and_featured_filter(
        self, open_url
    ) -> None:
        open_url.return_value = _JsonResponse(
            {
                "data": [{"id": "clip-1", "url": "https://clips.twitch.tv/clip-1"}],
                "pagination": {},
            }
        )
        token = TwitchToken("access", "refresh", 999, [])

        clips = TwitchHelixClient().get_clips(
            "target-42", token, featured_only=True
        )

        self.assertEqual(clips[0]["id"], "clip-1")
        request = open_url.call_args.args[0]
        self.assertIn("helix/clips", request.full_url)
        self.assertIn("broadcaster_id=target-42", request.full_url)
        self.assertIn("first=100", request.full_url)
        self.assertIn("is_featured=true", request.full_url)

    def test_chat_subscriptions_include_moderation_sync_events(self) -> None:
        client = TwitchHelixClient()
        client._create_subscription = Mock()
        token = TwitchToken("access", "refresh", 999, ["user:read:chat"])

        client.create_chat_subscriptions(
            "session-1",
            "channel-1",
            "bot-1",
            token,
        )

        calls = {
            call.args[0]: (call.args[1], call.args[2])
            for call in client._create_subscription.call_args_list
        }
        for event_type in (
            "channel.chat.message_delete",
            "channel.chat.clear_user_messages",
            "channel.chat.clear",
        ):
            self.assertEqual(
                calls[event_type],
                (
                    "1",
                    {
                        "broadcaster_user_id": "channel-1",
                        "user_id": "bot-1",
                    },
                ),
            )

    @patch("products.hub.twitch.live.urlopen")
    def test_user_stream_channel_and_follow_queries_use_helix_contract(
        self, open_url
    ) -> None:
        open_url.side_effect = (
            _JsonResponse({"data": [{"id": "42", "login": "viewer", "created_at": "2020-01-01T00:00:00Z"}]}),
            _JsonResponse({"data": [{"id": "stream-1", "started_at": "2026-08-02T00:00:00Z"}]}),
            _JsonResponse({"data": [{"title": "Offline title", "game_name": "Games"}]}),
            _JsonResponse({"data": [{"user_id": "42", "followed_at": "2024-01-01T00:00:00Z"}]}),
        )
        token = TwitchToken("access", "refresh", 999, ["moderator:read:followers"])
        client = TwitchHelixClient()

        self.assertEqual(client.get_user_by_id("42", token)["created_at"], "2020-01-01T00:00:00Z")
        self.assertEqual(client.get_stream_information("1", token)["id"], "stream-1")
        self.assertEqual(client.get_channel_information("1", token)["title"], "Offline title")
        self.assertEqual(client.get_follow_relationship("1", "42", token)["user_id"], "42")

        urls = [call.args[0].full_url for call in open_url.call_args_list]
        self.assertIn("id=42", urls[0])
        self.assertIn("user_id=1", urls[1])
        self.assertIn("broadcaster_id=1", urls[2])
        self.assertIn("broadcaster_id=1", urls[3])
        self.assertIn("user_id=42", urls[3])

    @patch("products.hub.twitch.live.urlopen")
    def test_channel_updates_use_category_search_and_patch_contract(
        self,
        open_url,
    ) -> None:
        open_url.side_effect = (
            _JsonResponse({"data": [{"id": "509658", "name": "Just Chatting"}]}),
            _JsonResponse({}),
        )
        token = TwitchToken("access", "refresh", 999, [])
        client = TwitchHelixClient()

        matches = client.search_categories("Just Chatting", token)
        client.update_channel_information(
            "channel-1",
            {"game_id": matches[0]["id"]},
            token,
        )

        search_request = open_url.call_args_list[0].args[0]
        self.assertIn("search/categories", search_request.full_url)
        self.assertIn("query=Just+Chatting", search_request.full_url)
        update_request = open_url.call_args_list[1].args[0]
        self.assertEqual(update_request.method, "PATCH")
        self.assertIn("broadcaster_id=channel-1", update_request.full_url)
        self.assertEqual(
            json.loads(update_request.data.decode()),
            {"game_id": "509658"},
        )

    @patch("products.hub.twitch.live.urlopen")
    def test_channel_snapshot_includes_official_ad_schedule_fields(
        self, open_url
    ) -> None:
        schedule = {
            "next_ad_at": "2026-07-20T16:30:00Z",
            "last_ad_at": "2026-07-20T16:00:00Z",
            "duration": 90,
            "preroll_free_time": 1200,
            "snooze_count": 2,
            "snooze_refresh_at": "2026-07-20T17:00:00Z",
        }
        open_url.side_effect = (
            _JsonResponse({"data": [{"id": "stream-1"}]}),
            _JsonResponse(
                {
                    "data": [
                        {
                            "game_name": "Science & Technology",
                            "title": "Building Streamhouse",
                        }
                    ]
                }
            ),
            _JsonResponse({"data": [schedule]}),
        )
        token = TwitchToken(
            "access", "refresh", 999, ["channel:read:ads"]
        )

        snapshot = TwitchHelixClient().get_channel_snapshot(
            "channel-1", token
        )

        self.assertEqual(snapshot["ad_schedule"], schedule)
        self.assertEqual(
            snapshot["channel"]["game_name"],
            "Science & Technology",
        )
        channel_request = open_url.call_args_list[1].args[0]
        self.assertIn("helix/channels", channel_request.full_url)
        self.assertIn("broadcaster_id=channel-1", channel_request.full_url)
        request = open_url.call_args_list[2].args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertIn("channels/ads", request.full_url)
        self.assertIn("broadcaster_id=channel-1", request.full_url)

    @patch("products.hub.twitch.live.urlopen")
    def test_missing_or_invalid_ad_schedule_is_not_a_usable_schedule(self, open_url) -> None:
        client = TwitchHelixClient()
        for ads, warning in (({"data": []}, False), ({"data": [{}]}, False),
                             ({"data": ["invalid"]}, True)):
            with self.subTest(ads=ads):
                open_url.side_effect = (
                    _JsonResponse({"data": [{"id": "stream-1"}]}),
                    _JsonResponse({"data": []}),
                    _JsonResponse(ads),
                )
                token = TwitchToken("test", "refresh", 999, ["channel:read:ads"])
                snapshot = client.get_channel_snapshot("channel-1", token)
                self.assertIsNone(snapshot["ad_schedule"])
                self.assertEqual(bool(snapshot["warnings"]), warning)

    @patch("products.hub.twitch.live.urlopen")
    def test_ads_mutations_use_broadcaster_and_return_the_accepted_result(self, open_url) -> None:
        client = TwitchHelixClient()
        token = TwitchToken("test", "refresh", 999, [])
        commercial = {"length": 90, "retry_after": 45, "message": ""}
        snooze = {"next_ad_at": 1793000000, "snooze_count": 1}
        open_url.side_effect = [
            _JsonResponse({"data": [commercial]}),
            _JsonResponse({"data": [snooze]}),
        ]
        self.assertEqual(client.start_commercial("channel-1", 120, token), commercial)
        self.assertEqual(client.snooze_ad("channel-1", token), snooze)
        first, second = [call.args[0] for call in open_url.call_args_list]
        self.assertEqual(first.method, "POST")
        self.assertEqual(first.full_url, client.COMMERCIAL_URL)
        self.assertEqual(json.loads(first.data), {"broadcaster_id": "channel-1", "length": 120})
        self.assertEqual(second.method, "POST")
        self.assertEqual(second.full_url, f"{client.SNOOZE_AD_URL}?broadcaster_id=channel-1")

    @patch("products.hub.twitch.live.urlopen")
    def test_ads_mutations_do_not_replay_after_ambiguous_or_rejected_responses(self, open_url) -> None:
        client = TwitchHelixClient()
        token = TwitchToken("test", "refresh", 999, [])
        for action, operation in (
            ("commercial", lambda: client.start_commercial("channel-1", 60, token)),
            ("snooze", lambda: client.snooze_ad("channel-1", token)),
        ):
            for code in (None, 400, 401, 404, 429, 503):
                with self.subTest(action=action, code=code):
                    open_url.reset_mock()
                    error = (
                        URLError(TimeoutError("timed out")) if code is None else
                        HTTPError("https://example.test", code, "rejected", {},
                                  BytesIO(b'{"message":"rejected"}'))
                    )
                    open_url.side_effect = [error, _JsonResponse({"data": [{"length": 60}]})]
                    if code is None:
                        with self.assertRaisesRegex(URLError, "timed out"):
                            operation()
                    else:
                        expected = AdWriteRejected if code != 503 else ValueError
                        with self.assertRaisesRegex(expected, f"HTTP {code}.*rejected") as caught:
                            operation()
                        self.assertIs(type(caught.exception), expected)
                        if isinstance(caught.exception, AdWriteRejected):
                            self.assertEqual(caught.exception.status, code)
                    open_url.assert_called_once()

    @patch("products.hub.twitch.live.urlopen")
    def test_paginated_collection_follows_cursor(self, open_url) -> None:
        open_url.side_effect = (
            _JsonResponse(
                {
                    "data": [{"user_id": "1"}],
                    "pagination": {"cursor": "next-page"},
                }
            ),
            _JsonResponse(
                {"data": [{"user_id": "2"}], "pagination": {}}
            ),
        )
        token = TwitchToken("access", "refresh", 999, [])

        records = TwitchHelixClient()._get_paginated(
            "https://example.test/items?first=100",
            token,
        )

        self.assertEqual([item["user_id"] for item in records], ["1", "2"])
        second_url = open_url.call_args_list[1].args[0].full_url
        self.assertIn("after=next-page", second_url)

    @patch("products.hub.twitch.live.urlopen")
    def test_pin_uses_broadcaster_moderator_and_no_duration(self, open_url) -> None:
        open_url.return_value = _JsonResponse({})
        token = TwitchToken("access", "refresh", 999, [])

        TwitchHelixClient().pin_chat_message(
            "channel-1",
            "moderator-1",
            "message-1",
            token,
        )

        request = open_url.call_args.args[0]
        self.assertEqual(request.method, "PUT")
        self.assertIn("broadcaster_id=channel-1", request.full_url)
        self.assertIn("moderator_id=moderator-1", request.full_url)
        self.assertIn("message_id=message-1", request.full_url)
        self.assertNotIn("duration_seconds", request.full_url)

    @patch("products.hub.twitch.live.urlopen")
    def test_chat_settings_clear_and_announcement_use_helix_contracts(
        self, open_url
    ) -> None:
        open_url.side_effect = (
            _JsonResponse({"data": [{"slow_mode": True}]}),
            _JsonResponse({}),
            _JsonResponse({}),
        )
        token = TwitchToken("access", "refresh", 999, [])
        client = TwitchHelixClient()

        client.update_chat_settings(
            "channel-1",
            "moderator-1",
            {"slow_mode": True, "slow_mode_wait_time": 15},
            token,
        )
        client.delete_chat_message("channel-1", "moderator-1", "", token)
        client.send_chat_announcement(
            "channel-1", "moderator-1", "Stream starts now!", token
        )

        settings = open_url.call_args_list[0].args[0]
        self.assertEqual(settings.method, "PATCH")
        self.assertIn("chat/settings", settings.full_url)
        self.assertEqual(
            json.loads(settings.data.decode()),
            {"slow_mode": True, "slow_mode_wait_time": 15},
        )
        clear = open_url.call_args_list[1].args[0]
        self.assertEqual(clear.method, "DELETE")
        self.assertIn("moderation/chat", clear.full_url)
        self.assertNotIn("message_id", clear.full_url)
        announcement = open_url.call_args_list[2].args[0]
        self.assertEqual(announcement.method, "POST")
        self.assertIn("chat/announcements", announcement.full_url)
        self.assertEqual(
            json.loads(announcement.data.decode()),
            {"message": "Stream starts now!"},
        )

    @patch("products.hub.twitch.live.urlopen")
    def test_shoutout_uses_current_helix_contract(self, open_url) -> None:
        open_url.return_value = _JsonResponse({})
        token = TwitchToken("access", "refresh", 999, [])

        TwitchHelixClient().send_shoutout(
            "channel-1", "target-2", "moderator-3", token
        )

        request = open_url.call_args.args[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.data, b"")
        self.assertIn("chat/shoutouts", request.full_url)
        self.assertIn("from_broadcaster_id=channel-1", request.full_url)
        self.assertIn("to_broadcaster_id=target-2", request.full_url)
        self.assertIn("moderator_id=moderator-3", request.full_url)

    @patch("products.hub.twitch.live.urlopen")
    def test_shoutout_cooldown_error_keeps_twitch_detail(self, open_url) -> None:
        open_url.side_effect = HTTPError(
            "https://api.twitch.tv/helix/chat/shoutouts",
            429,
            "Too Many Requests",
            {},
            BytesIO(json.dumps({"message": "The broadcaster is on cooldown."}).encode()),
        )
        token = TwitchToken("access", "refresh", 999, [])

        with self.assertRaisesRegex(
            ValueError, "HTTP 429.*broadcaster is on cooldown"
        ):
            TwitchHelixClient().send_shoutout(
                "channel-1", "target-2", "moderator-3", token
            )

    @patch("products.hub.twitch.live.urlopen")
    def test_role_and_raid_actions_use_current_helix_contracts(self, open_url) -> None:
        open_url.side_effect = (
            _JsonResponse({}),
            _JsonResponse({}),
            _JsonResponse({"data": [{"created_at": "2026-09-25T00:00:00Z"}]}),
            _JsonResponse({}),
        )
        token = TwitchToken("access", "refresh", 999, [])
        client = TwitchHelixClient()

        client.update_channel_role(
            "channel-1", "viewer-1", "moderator", True, token
        )
        client.update_channel_role("channel-1", "viewer-1", "vip", False, token)
        created_at = client.start_raid("channel-1", "target-1", token)
        client.cancel_raid("channel-1", token)

        self.assertEqual(
            created_at,
            datetime(2026, 9, 25, tzinfo=timezone.utc),
        )

        add_mod = open_url.call_args_list[0].args[0]
        self.assertEqual(add_mod.method, "POST")
        self.assertIn("moderation/moderators", add_mod.full_url)
        remove_vip = open_url.call_args_list[1].args[0]
        self.assertEqual(remove_vip.method, "DELETE")
        self.assertIn("channels/vips", remove_vip.full_url)
        start_raid = open_url.call_args_list[2].args[0]
        self.assertEqual(start_raid.method, "POST")
        self.assertIn("from_broadcaster_id=channel-1", start_raid.full_url)
        self.assertIn("to_broadcaster_id=target-1", start_raid.full_url)
        cancel_raid = open_url.call_args_list[3].args[0]
        self.assertEqual(cancel_raid.method, "DELETE")
        self.assertIn("broadcaster_id=channel-1", cancel_raid.full_url)

    def test_activity_subscriptions_include_stream_state(self) -> None:
        client = TwitchHelixClient()
        client._create_subscription = Mock()
        token = TwitchToken("access", "refresh", 999, [])

        client.create_activity_subscriptions(
            "session-1",
            "channel-1",
            "moderator-1",
            token,
        )

        event_types = {
            call.args[0]
            for call in client._create_subscription.call_args_list
        }
        self.assertIn("stream.online", event_types)
        self.assertIn("stream.offline", event_types)

    def test_activity_subscriptions_include_both_raid_directions(self) -> None:
        client = TwitchHelixClient()
        client._create_subscription = Mock()
        token = TwitchToken("access", "refresh", 999, [])

        with patch("products.hub.twitch.live.Logger.info") as log_info:
            client.create_activity_subscriptions(
                "session-1",
                "channel-1",
                "moderator-1",
                token,
            )

        raid_conditions = [
            call.args[2]
            for call in client._create_subscription.call_args_list
            if call.args[0] == "channel.raid"
        ]
        self.assertEqual(
            raid_conditions,
            [
                {"to_broadcaster_user_id": "channel-1"},
                {"from_broadcaster_user_id": "channel-1"},
            ],
        )
        log_info.assert_any_call(
            "Outgoing channel.raid confirmation subscription active.",
            source="TWITCH",
        )

    def test_activity_subscriptions_include_supported_moderation_events(self) -> None:
        client = TwitchHelixClient()
        client._create_subscription = Mock()
        token = TwitchToken(
            "access",
            "refresh",
            999,
            [
                "channel:moderate",
                "moderation:read",
                "moderator:read:unban_requests",
            ],
        )

        warnings = client.create_activity_subscriptions(
            "session-1",
            "channel-1",
            "moderator-1",
            token,
        )

        calls = {
            call.args[0]: (call.args[1], call.args[2])
            for call in client._create_subscription.call_args_list
            if call.args[0]
            in {
                "channel.ban",
                "channel.unban",
                "channel.moderator.add",
                "channel.moderator.remove",
                "channel.unban_request.create",
                "channel.unban_request.resolve",
            }
        }
        self.assertEqual(
            calls,
            {
                "channel.ban": (
                    "1",
                    {"broadcaster_user_id": "channel-1"},
                ),
                "channel.unban": (
                    "1",
                    {"broadcaster_user_id": "channel-1"},
                ),
                "channel.moderator.add": (
                    "1",
                    {"broadcaster_user_id": "channel-1"},
                ),
                "channel.moderator.remove": (
                    "1",
                    {"broadcaster_user_id": "channel-1"},
                ),
                "channel.unban_request.create": (
                    "1",
                    {
                        "broadcaster_user_id": "channel-1",
                        "moderator_user_id": "moderator-1",
                    },
                ),
                "channel.unban_request.resolve": (
                    "1",
                    {
                        "broadcaster_user_id": "channel-1",
                        "moderator_user_id": "moderator-1",
                    },
                ),
            },
        )
        self.assertEqual(warnings, ())

    def test_missing_moderation_scopes_skip_only_moderation_subscriptions(self) -> None:
        client = TwitchHelixClient()
        client._create_subscription = Mock()
        token = TwitchToken("access", "refresh", 999, [])

        warnings = client.create_activity_subscriptions(
            "session-1",
            "channel-1",
            "moderator-1",
            token,
        )

        event_types = [
            call.args[0] for call in client._create_subscription.call_args_list
        ]
        self.assertIn("stream.online", event_types)
        self.assertIn("stream.offline", event_types)
        self.assertEqual(event_types.count("channel.raid"), 2)
        self.assertFalse(
            {
                "channel.ban",
                "channel.unban",
                "channel.moderator.add",
                "channel.moderator.remove",
                "channel.unban_request.create",
                "channel.unban_request.resolve",
            }.intersection(event_types)
        )
        self.assertEqual(len(warnings), 6)
        self.assertTrue(all("missing Twitch permission" in item for item in warnings))

    def test_ads_scope_enables_ad_break_begin_eventsub(self) -> None:
        client = TwitchHelixClient()
        client._create_subscription = Mock()
        token = TwitchToken("access", "refresh", 999, ["channel:read:ads"])

        client.create_activity_subscriptions(
            "session-1", "channel-1", "channel-1", token
        )

        event_types = {
            call.args[0] for call in client._create_subscription.call_args_list
        }
        self.assertIn("channel.ad_break.begin", event_types)

    @patch("products.hub.twitch.live.urlopen")
    def test_custom_reward_crud_uses_helix_contract(self, open_url) -> None:
        reward = {"id": "reward-1", "title": "Hydrate", "cost": 500}
        open_url.side_effect = (
            _JsonResponse({"data": [reward]}),
            _JsonResponse({"data": [reward]}),
            _JsonResponse({"data": [reward]}),
            _JsonResponse({}),
        )
        token = TwitchToken("access", "refresh", 999, [])
        client = TwitchHelixClient()

        self.assertEqual(
            client.get_custom_rewards(
                "channel-1", token, only_manageable=True
            ),
            [reward],
        )
        client.create_custom_reward(
            "channel-1", {"title": "Hydrate", "cost": 500}, token
        )
        client.update_custom_reward(
            "channel-1", "reward-1", {"is_enabled": False}, token
        )
        client.delete_custom_reward("channel-1", "reward-1", token)

        requests = [call.args[0] for call in open_url.call_args_list]
        self.assertIn("only_manageable_rewards=true", requests[0].full_url)
        self.assertEqual(requests[1].method, "POST")
        self.assertEqual(
            json.loads(requests[1].data.decode()),
            {"title": "Hydrate", "cost": 500},
        )
        self.assertEqual(requests[2].method, "PATCH")
        self.assertIn("id=reward-1", requests[2].full_url)
        self.assertEqual(requests[3].method, "DELETE")

    def test_manage_redemptions_scope_enables_reward_eventsub(self) -> None:
        client = TwitchHelixClient()
        client._create_subscription = Mock()
        token = TwitchToken(
            "access", "refresh", 999, ["channel:manage:redemptions"]
        )

        client.create_activity_subscriptions(
            "session-1", "channel-1", "channel-1", token
        )

        event_types = {
            call.args[0] for call in client._create_subscription.call_args_list
        }
        self.assertIn(
            "channel.channel_points_custom_reward_redemption.add",
            event_types,
        )

    def test_read_redemptions_scope_creates_one_broadcaster_reward_subscription(self) -> None:
        client = TwitchHelixClient()
        client._create_subscription = Mock()
        token = TwitchToken(
            "access", "refresh", 999, ["channel:read:redemptions"]
        )

        client.create_activity_subscriptions(
            "session-1", "channel-1", "bot-1", token
        )

        calls = [
            call for call in client._create_subscription.call_args_list
            if call.args[0] == CHANNEL_POINT_REDEMPTION_EVENT_TYPE
        ]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].args[1], "1")
        self.assertEqual(calls[0].args[2], {"broadcaster_user_id": "channel-1"})

    @patch("products.hub.twitch.live.urlopen")
    def test_redemption_status_uses_official_patch_contract(self, open_url) -> None:
        open_url.return_value = _JsonResponse({"data": [{"id": "redeem-1"}]})
        token = TwitchToken("access", "refresh", 999, [])

        result = TwitchHelixClient().update_redemption_status(
            "channel-1", "reward-1", "redeem-1", "FULFILLED", token
        )

        request = open_url.call_args.args[0]
        self.assertEqual(request.method, "PATCH")
        self.assertIn("reward_id=reward-1", request.full_url)
        self.assertIn("id=redeem-1", request.full_url)
        self.assertEqual(json.loads(request.data.decode()), {"status": "FULFILLED"})
        self.assertEqual(result["id"], "redeem-1")


class TwitchEventSubSocketTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def test_welcome_and_chat_notification_are_forwarded_once(self) -> None:
        welcomes = []
        messages = []
        notifications = []
        diagnostics = []
        errors = []
        bus_events = []
        socket = TwitchEventSubSocket(
            on_welcome=welcomes.append,
            on_message=messages.append,
            on_notification=lambda kind, payload: notifications.append(kind),
            on_diagnostic=diagnostics.append,
            on_revocation=lambda status: None,
            on_error=errors.append,
            on_bus_event=bus_events.append,
        )
        socket._receive_text(
            json.dumps(
                {
                    "metadata": {
                        "message_id": "welcome-1",
                        "message_type": "session_welcome",
                        "message_timestamp": "2026-07-12T18:00:00Z",
                    },
                    "payload": {"session": {"id": "session-1"}},
                }
            )
        )
        event_payload = create_chat_notification("channel", "viewer", "Hello!")
        live_message = {
            "metadata": {
                "message_id": "chat-1",
                "message_type": "notification",
                "message_timestamp": "2026-07-12T18:00:01Z",
                "subscription_type": "channel.chat.message",
                "subscription_version": "1",
            },
            "payload": event_payload,
        }

        socket._receive_text(json.dumps(live_message))
        socket._receive_text(json.dumps(live_message))

        self.assertEqual(welcomes, ["session-1"])
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].text, "Hello!")
        self.assertEqual(notifications, ["channel.chat.message"])
        self.assertEqual(len(diagnostics), 1)
        self.assertEqual(errors, [])
        self.assertEqual(len(bus_events), 1)
        self.assertEqual(bus_events[0].message_id, "chat-1")
        self.assertIs(
            bus_events[0].transport,
            TwitchEventTransport.WEBSOCKET,
        )

    def test_native_reconnect_is_owned_quiet_and_keeps_subscriptions(self) -> None:
        welcomes = []
        reconnecting = []
        reconnected = []
        errors = []
        socket = TwitchEventSubSocket(
            on_welcome=welcomes.append,
            on_message=lambda _message: None,
            on_notification=lambda _kind, _payload: None,
            on_diagnostic=lambda _diagnostic: None,
            on_revocation=lambda _status: None,
            on_error=errors.append,
            on_reconnecting=reconnecting.append,
            on_reconnected=reconnected.append,
        )
        transport = Mock()
        socket.socket = transport

        socket._receive_text(
            json.dumps(
                {
                    "metadata": {
                        "message_id": "reconnect-1",
                        "message_type": "session_reconnect",
                    },
                    "payload": {
                        "session": {
                            "reconnect_url": "wss://eventsub.wss.twitch.tv/reconnect"
                        }
                    },
                }
            )
        )

        self.assertEqual(reconnecting, [True])
        self.assertTrue(socket._reconnect_timer.isActive())
        socket._reconnect_timer.stop()
        socket._reopen_if_needed()
        transport.open.assert_called_once()

        socket._receive_text(
            json.dumps(
                {
                    "metadata": {
                        "message_id": "welcome-2",
                        "message_type": "session_welcome",
                    },
                    "payload": {"session": {"id": "session-2"}},
                }
            )
        )

        self.assertEqual(welcomes, [])
        self.assertEqual(reconnected, [True])
        self.assertEqual(errors, [])

    def test_unexpected_disconnect_schedules_one_recovery_and_resubscribes(self) -> None:
        welcomes = []
        reconnecting = []
        reconnected = []
        errors = []
        socket = TwitchEventSubSocket(
            on_welcome=welcomes.append,
            on_message=lambda _message: None,
            on_notification=lambda _kind, _payload: None,
            on_diagnostic=lambda _diagnostic: None,
            on_revocation=lambda _status: None,
            on_error=errors.append,
            on_reconnecting=reconnecting.append,
            on_reconnected=reconnected.append,
        )
        transport = Mock()
        transport.errorString.return_value = "temporary TLS failure"
        socket.socket = transport
        socket._intentional_close = False

        socket._socket_error(Mock())
        socket._disconnected()
        socket._disconnected()

        self.assertEqual(reconnecting, [False])
        self.assertTrue(socket._reconnect_timer.isActive())
        self.assertEqual(errors, [])
        socket._reconnect_timer.stop()
        socket._reopen_if_needed()
        transport.open.assert_called_once()

        socket._receive_text(
            json.dumps(
                {
                    "metadata": {
                        "message_id": "welcome-recovered",
                        "message_type": "session_welcome",
                    },
                    "payload": {"session": {"id": "session-recovered"}},
                }
            )
        )

        self.assertEqual(welcomes, ["session-recovered"])
        self.assertEqual(reconnected, [False])

    def test_close_cancels_pending_reconnect_and_late_reopen(self) -> None:
        socket = TwitchEventSubSocket(
            on_welcome=lambda _session_id: None,
            on_message=lambda _message: None,
            on_notification=lambda _kind, _payload: None,
            on_diagnostic=lambda _diagnostic: None,
            on_revocation=lambda _status: None,
            on_error=lambda _message: None,
        )
        transport = Mock()
        socket.socket = transport
        socket._intentional_close = False
        socket._disconnected()

        socket.close()
        socket._reopen_if_needed()

        self.assertFalse(socket._reconnect_timer.isActive())
        transport.open.assert_not_called()

    def test_failed_native_transfer_falls_back_to_fresh_subscriptions(self) -> None:
        welcomes = []
        reconnecting = []
        socket = TwitchEventSubSocket(
            on_welcome=welcomes.append,
            on_message=lambda _message: None,
            on_notification=lambda _kind, _payload: None,
            on_diagnostic=lambda _diagnostic: None,
            on_revocation=lambda _status: None,
            on_error=lambda _message: None,
            on_reconnecting=reconnecting.append,
        )
        socket._intentional_close = False
        socket._reconnect_transfer = True

        socket._disconnected()
        socket._reconnect_timer.stop()
        socket._receive_text(
            json.dumps(
                {
                    "metadata": {
                        "message_id": "welcome-fallback",
                        "message_type": "session_welcome",
                    },
                    "payload": {"session": {"id": "session-fallback"}},
                }
            )
        )

        self.assertEqual(reconnecting, [False])
        self.assertEqual(welcomes, ["session-fallback"])

    def test_outgoing_raid_notification_preserves_authoritative_payload(self) -> None:
        bus_events = []
        event = {
            "from_broadcaster_user_id": "channel-1",
            "from_broadcaster_user_login": "streamer",
            "from_broadcaster_user_name": "Streamer",
            "to_broadcaster_user_id": "target-1",
            "to_broadcaster_user_login": "target",
            "to_broadcaster_user_name": "Target",
            "viewers": 42,
        }
        socket = TwitchEventSubSocket(
            on_welcome=lambda _session_id: None,
            on_message=lambda _message: None,
            on_notification=lambda _kind, _payload: None,
            on_diagnostic=lambda _diagnostic: None,
            on_revocation=lambda _status: None,
            on_error=lambda _message: None,
            on_bus_event=bus_events.append,
        )

        socket._receive_text(
            json.dumps(
                {
                    "metadata": {
                        "message_id": "raid-live-1",
                        "message_type": "notification",
                        "message_timestamp": "2026-09-25T19:01:30Z",
                        "subscription_type": "channel.raid",
                        "subscription_version": "1",
                    },
                    "payload": {
                        "subscription": {"version": "1"},
                        "event": event,
                    },
                }
            )
        )

        self.assertEqual(len(bus_events), 1)
        self.assertEqual(bus_events[0].payload["event"], event)


if __name__ == "__main__":
    unittest.main()
