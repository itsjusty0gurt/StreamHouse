import io
import logging
import threading
import unittest
from urllib.error import HTTPError
from unittest.mock import Mock, patch

from products.hub.core.events import Events
from products.hub.modules.bundled.twitch.module import TwitchModule
from shared.streamhouse_runtime.logger import Logger
from products.hub.twitch.auth import TwitchAuthService, TwitchAuthState, TwitchToken
from products.hub.twitch.models import TwitchEvent, TwitchEventTransport, TwitchMessage
from datetime import datetime, timezone
from products.hub.twitch.service import (
    TwitchConnectionState,
    TwitchService,
)
from products.hub.twitch.simulator import create_eventsub_notification
from products.hub.twitch.slash_commands import (
    TwitchSlashRequest,
    parse_twitch_slash_request,
)


class TwitchServiceTests(unittest.TestCase):
    @staticmethod
    def _http_error(code: int) -> HTTPError:
        return HTTPError(
            "https://api.twitch.tv/helix/chat/messages",
            code,
            "Unauthorized" if code == 401 else "Request failed",
            {},
            None,
        )

    @staticmethod
    def _chat_service(
        broadcaster: TwitchToken,
        bot: TwitchToken | None,
        helix: Mock,
        *,
        bot_client: Mock | None = None,
        bot_store: Mock | None = None,
    ) -> tuple[TwitchService, TwitchAuthService | None]:
        bot_auth = None
        if bot is not None:
            bot_auth = TwitchAuthService(
                client=bot_client or Mock(),
                store=bot_store or Mock(),
                account_label="Bot account",
            )
            bot_auth.token = bot
            bot_auth.state = TwitchAuthState.SIGNED_IN
        service = TwitchService(
            auth=Mock(token=broadcaster),
            bot_auth=bot_auth,
            helix=helix,
        )
        service.state = TwitchConnectionState.CONNECTED
        service.broadcaster_user_id = broadcaster.user_id
        return service, bot_auth

    def test_cheermote_asset_cache_uses_prefix_tier_and_rejects_stale_load(
        self,
    ) -> None:
        token = TwitchToken("access", "refresh", 999, [])
        helix = Mock()
        helix.get_cheermote_assets.return_value = {
            ("cheer", 100): ("https://cdn.example/cheer100.gif", "#9c3ee8")
        }
        service = TwitchService(helix=helix)
        service.broadcaster_user_id = "channel-1"
        service._cheermote_load_generation = 2

        service._load_cheermote_assets(2, "channel-1", token)

        self.assertEqual(
            service.cheermote_asset("Cheer", 100),
            ("https://cdn.example/cheer100.gif", "#9c3ee8"),
        )
        helix.get_cheermote_assets.return_value = {
            ("cheer", 1): ("https://cdn.example/stale.gif", "#979797")
        }
        service._load_cheermote_assets(1, "channel-1", token)
        self.assertEqual(service.cheermote_asset("cheer", 1), ("", ""))

    def setUp(self) -> None:
        self.original_logger = Logger._logger
        Logger._logger = logging.Logger("TwitchServiceTest", logging.DEBUG)
        Logger._logger.addHandler(logging.NullHandler())
        Events.clear()
        self.service = TwitchService()

    def tearDown(self) -> None:
        self.service.disconnect()
        Events.clear()
        Logger._logger = self.original_logger

    def test_get_user_information_uses_user_and_channel_helix_helpers(self) -> None:
        token = TwitchToken(
            "access",
            "refresh",
            999,
            [],
            user_id="broadcaster-1",
            login="broadcaster",
        )
        helix = Mock()
        helix.get_user.return_value = {"id": "target-1", "login": "targetlogin"}
        helix.get_user_by_id.return_value = {"id": "target-2", "login": "byid"}
        helix.get_channel_information.side_effect = [
            {"game_name": "Science & Technology"},
            {"game_name": "Just Chatting"},
        ]
        service = TwitchService(auth=Mock(token=token), helix=helix)

        by_login = service.get_user_information("@TargetLogin")
        by_id = service.get_user_information("2")

        self.assertEqual(by_login[0]["id"], "target-1")
        self.assertEqual(by_id[0]["id"], "target-2")
        helix.get_user.assert_called_once_with("TargetLogin", token)
        helix.get_user_by_id.assert_called_once_with("2", token)
        self.assertEqual(
            helix.get_channel_information.call_args_list,
            [
                unittest.mock.call("target-1", token),
                unittest.mock.call("target-2", token),
            ],
        )

    def test_account_profile_uses_the_supplied_account_identity(self) -> None:
        broadcaster = TwitchToken(
            "main-access", "main-refresh", 999, [], user_id="main-1"
        )
        bot = TwitchToken("bot-access", "bot-refresh", 999, [], user_id="bot-1")
        helix = Mock()
        helix.get_user_by_id.side_effect = lambda user_id, _token: {
            "id": user_id,
            "login": "streamer" if user_id == "main-1" else "helperbot",
        }
        service = TwitchService(helix=helix)

        self.assertEqual(service.get_account_profile(broadcaster)["id"], "main-1")
        self.assertEqual(service.get_account_profile(bot)["id"], "bot-1")
        self.assertEqual(
            helix.get_user_by_id.call_args_list,
            [
                unittest.mock.call("main-1", broadcaster),
                unittest.mock.call("bot-1", bot),
            ],
        )

    def test_get_user_information_requires_valid_user_and_channel_metadata(self) -> None:
        token = TwitchToken("access", "refresh", 999, [], user_id="broadcaster-1")
        helix = Mock()
        service = TwitchService(auth=Mock(token=token), helix=helix)

        helix.get_user.return_value = {}
        with self.assertRaisesRegex(ValueError, "invalid user"):
            service.get_user_information("missing")

        helix.get_user.return_value = {"id": "target-1", "login": "target"}
        helix.get_channel_information.return_value = None
        with self.assertRaisesRegex(ValueError, "channel information"):
            service.get_user_information("target")

    def test_connect_emits_state_changes_and_normalizes_channel(self) -> None:
        states: list[tuple[TwitchConnectionState, str]] = []

        def receive_status(
            state: TwitchConnectionState,
            channel: str,
        ) -> None:
            states.append((state, channel))

        Events.subscribe("twitch_status_changed", receive_status)

        self.assertTrue(self.service.connect(" #ItsJustY0gurt "))
        self.assertEqual(self.service.channel, "itsjusty0gurt")
        self.assertEqual(self.service.state, TwitchConnectionState.CONNECTED)
        self.assertTrue(self.service.listener_url.startswith("http://127.0.0.1:"))
        self.assertEqual(
            states,
            [
                (TwitchConnectionState.CONNECTING, "itsjusty0gurt"),
                (TwitchConnectionState.CONNECTED, "itsjusty0gurt"),
            ],
        )

    @patch("products.hub.twitch.service.TwitchEventSubSocket", side_effect=lambda **kw: Mock(**kw))
    def test_authenticated_connect_uses_live_eventsub(self, socket_type: Mock) -> None:
        token = TwitchToken(
            access_token="access",
            refresh_token="refresh",
            expires_at=999,
            scopes=["user:read:chat"],
            user_id="bot-1",
            login="testbot",
        )
        auth = Mock(token=token)
        helix = Mock()
        helix.get_user.return_value = {"id": "channel-1", "login": "streamer"}
        helix.get_badge_urls.return_value = {
            ("moderator", "1"): "https://example.test/mod.png"
        }
        service = TwitchService(auth=auth, helix=helix)

        try:
            self.assertTrue(service.connect("Streamer"))
            self.assertIs(service.state, TwitchConnectionState.CONNECTING)
            self.assertEqual(socket_type.call_count, 2)
            self.assertIsNot(service.live_socket, service.activity_socket)
            service.live_socket.open.assert_called_once_with()
            service.activity_socket.open.assert_called_once_with()

            service.live_socket.on_welcome("session-1")
            service.activity_socket.on_welcome("activity-session-1")

            helix.create_chat_subscriptions.assert_called_once_with(
                "session-1", "channel-1", "bot-1", token
            )
            helix.create_activity_subscriptions.assert_called_once_with(
                "activity-session-1", "channel-1", "bot-1", token
            )
            self.assertIs(service.state, TwitchConnectionState.CONNECTED)
            self.assertEqual(
                service.badge_url("moderator", "1"),
                "https://example.test/mod.png",
            )

            self.assertTrue(service.send_message("Hello chat!"))
            helix.send_chat_message.assert_called_once_with(
                "channel-1", "bot-1", "Hello chat!", token
            )
        finally:
            service.disconnect()

    @patch("products.hub.twitch.service.TwitchEventSubSocket")
    def test_separate_bot_token_reads_and_sends_chat(self, socket_type: Mock) -> None:
        broadcaster = TwitchToken(
            "broadcaster-access",
            "refresh",
            999,
            ["channel:bot", "channel:read:subscriptions"],
            user_id="channel-1",
            login="streamer",
        )
        bot = TwitchToken(
            "bot-access",
            "refresh",
            999,
            ["user:read:chat", "user:write:chat", "user:bot"],
            user_id="bot-1",
            login="testbot",
        )
        helix = Mock()
        helix.get_user.return_value = {"id": "channel-1"}
        helix.get_badge_urls.return_value = {}
        service = TwitchService(
            auth=Mock(token=broadcaster),
            bot_auth=Mock(token=bot),
            helix=helix,
        )

        try:
            self.assertTrue(service.connect("streamer"))
            service._receive_live_welcome("session-1")
            service._receive_activity_welcome("activity-session-1")
            self.assertTrue(service.send_message("Hello from the bot"))

            helix.create_chat_subscriptions.assert_called_once_with(
                "session-1", "channel-1", "bot-1", bot
            )
            helix.create_activity_subscriptions.assert_called_once_with(
                "activity-session-1",
                "channel-1",
                "channel-1",
                broadcaster,
            )
            self.assertEqual(socket_type.return_value.open.call_count, 2)
            helix.send_chat_message.assert_called_once_with(
                "channel-1", "bot-1", "Hello from the bot", bot
            )
            self.assertTrue(
                service.send_message("Hello from streamer", as_bot=False)
            )
            self.assertEqual(
                helix.send_chat_message.call_args_list[-1],
                unittest.mock.call(
                    "channel-1",
                    "channel-1",
                    "Hello from streamer",
                    broadcaster,
                ),
            )
        finally:
            service.disconnect()

    def test_bot_chat_401_refreshes_and_retries_once_with_bot_identity(self) -> None:
        broadcaster = TwitchToken(
            "broadcaster-access", "broadcaster-refresh", 999, [],
            user_id="channel-1", login="streamer",
        )
        bot = TwitchToken(
            "expired-bot-access", "bot-refresh", 999, [],
            user_id="bot-1", login="testbot",
        )
        refreshed = TwitchToken(
            "fresh-bot-access", "bot-refresh-2", 9999, [],
            user_id="bot-1", login="testbot",
        )
        helix = Mock()
        helix.send_chat_message.side_effect = [
            self._http_error(401),
            "message-1",
            "message-2",
        ]
        client = Mock()
        client.refresh.return_value = refreshed
        client.validate.return_value = refreshed
        store = Mock()
        service, bot_auth = self._chat_service(
            broadcaster, bot, helix, bot_client=client, bot_store=store
        )

        self.assertTrue(service.send_message("Hello after refresh"))
        self.assertTrue(service.send_message("Later message"))

        self.assertIsNotNone(bot_auth)
        self.assertIs(bot_auth.token, refreshed)
        client.refresh.assert_called_once_with(bot)
        store.save.assert_called_once_with(refreshed)
        self.assertEqual(
            helix.send_chat_message.call_args_list,
            [
                unittest.mock.call(
                    "channel-1", "bot-1", "Hello after refresh", bot
                ),
                unittest.mock.call(
                    "channel-1", "bot-1", "Hello after refresh", refreshed
                ),
                unittest.mock.call(
                    "channel-1", "bot-1", "Later message", refreshed
                ),
            ],
        )
        self.assertEqual(service.auth.token.access_token, "broadcaster-access")

    def test_bot_chat_refresh_failure_does_not_retry_or_touch_broadcaster(self) -> None:
        broadcaster = TwitchToken(
            "broadcaster-access", "broadcaster-refresh", 999, [],
            user_id="channel-1", login="streamer",
        )
        bot = TwitchToken(
            "expired-bot-access", "bot-refresh", 999, [],
            user_id="bot-1", login="testbot",
        )
        helix = Mock()
        helix.send_chat_message.side_effect = self._http_error(401)
        client = Mock()
        client.refresh.side_effect = self._http_error(401)
        store = Mock()
        service, bot_auth = self._chat_service(
            broadcaster, bot, helix, bot_client=client, bot_store=store
        )

        self.assertFalse(service.send_message("Cannot refresh"))

        self.assertIsNotNone(bot_auth)
        self.assertIsNone(bot_auth.token)
        self.assertIs(bot_auth.state, TwitchAuthState.ERROR)
        self.assertEqual(helix.send_chat_message.call_count, 1)
        client.refresh.assert_called_once_with(bot)
        store.clear.assert_not_called()
        store.save.assert_not_called()
        self.assertIs(service.auth.token, broadcaster)

    def test_bot_chat_retry_401_stops_and_marks_bot_auth_for_attention(self) -> None:
        broadcaster = TwitchToken(
            "broadcaster-access", "broadcaster-refresh", 999, [],
            user_id="channel-1", login="streamer",
        )
        bot = TwitchToken(
            "expired-bot-access", "bot-refresh", 999, [],
            user_id="bot-1", login="testbot",
        )
        refreshed = TwitchToken(
            "still-rejected", "bot-refresh-2", 9999, [],
            user_id="bot-1", login="testbot",
        )
        helix = Mock()
        helix.send_chat_message.side_effect = self._http_error(401)
        client = Mock()
        client.refresh.return_value = refreshed
        client.validate.return_value = refreshed
        service, bot_auth = self._chat_service(
            broadcaster, bot, helix, bot_client=client
        )

        self.assertFalse(service.send_message("Still unauthorized"))

        self.assertIsNotNone(bot_auth)
        self.assertIsNone(bot_auth.token)
        self.assertIs(bot_auth.state, TwitchAuthState.ERROR)
        self.assertEqual(helix.send_chat_message.call_count, 2)
        client.refresh.assert_called_once_with(bot)

    def test_non_401_bot_chat_failure_does_not_refresh(self) -> None:
        broadcaster = TwitchToken(
            "broadcaster-access", "broadcaster-refresh", 999, [],
            user_id="channel-1", login="streamer",
        )
        bot = TwitchToken(
            "bot-access", "bot-refresh", 999, [],
            user_id="bot-1", login="testbot",
        )
        helix = Mock()
        helix.send_chat_message.side_effect = self._http_error(500)
        client = Mock()
        service, _bot_auth = self._chat_service(
            broadcaster, bot, helix, bot_client=client
        )

        self.assertFalse(service.send_message("Server failed"))

        client.refresh.assert_not_called()
        self.assertEqual(helix.send_chat_message.call_count, 1)

    def test_broadcaster_only_chat_401_does_not_use_bot_recovery(self) -> None:
        broadcaster = TwitchToken(
            "broadcaster-access", "broadcaster-refresh", 999, [],
            user_id="channel-1", login="streamer",
        )
        helix = Mock()
        helix.send_chat_message.side_effect = self._http_error(401)
        service, bot_auth = self._chat_service(broadcaster, None, helix)

        self.assertFalse(service.send_message("Broadcaster message"))

        self.assertIsNone(bot_auth)
        self.assertEqual(helix.send_chat_message.call_count, 1)
        self.assertIs(service.auth.token, broadcaster)

    def test_concurrent_bot_chat_401s_share_one_refresh_and_retry_each_once(self) -> None:
        broadcaster = TwitchToken(
            "broadcaster-access", "broadcaster-refresh", 999, [],
            user_id="channel-1", login="streamer",
        )
        bot = TwitchToken(
            "expired-bot-access", "bot-refresh", 999, [],
            user_id="bot-1", login="testbot",
        )
        refreshed = TwitchToken(
            "fresh-bot-access", "bot-refresh-2", 9999, [],
            user_id="bot-1", login="testbot",
        )
        first_attempts = threading.Barrier(2)
        successful_messages: list[str] = []

        def send(_channel_id, _sender_id, message, token):
            if token is bot:
                first_attempts.wait(timeout=2)
                raise self._http_error(401)
            successful_messages.append(message)
            return f"message-{message}"

        helix = Mock()
        helix.send_chat_message.side_effect = send
        client = Mock()
        client.refresh.return_value = refreshed
        client.validate.return_value = refreshed
        service, _bot_auth = self._chat_service(
            broadcaster, bot, helix, bot_client=client
        )
        results: list[bool] = []
        threads = [
            threading.Thread(
                target=lambda text=text: results.append(service.send_message(text))
            )
            for text in ("first", "second")
        ]

        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=3)

        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(results, [True, True])
        client.refresh.assert_called_once_with(bot)
        self.assertCountEqual(successful_messages, ["first", "second"])
        self.assertEqual(helix.send_chat_message.call_count, 4)

    @patch("products.hub.twitch.service.TwitchEventSubSocket", side_effect=lambda **kw: Mock(**kw))
    def test_welcome_keeps_identity_selected_when_socket_opened(
        self, socket_type: Mock
    ) -> None:
        broadcaster = TwitchToken(
            "broadcaster-access",
            "refresh",
            999,
            ["user:read:chat", "channel:read:ads"],
            user_id="channel-1",
            login="streamer",
        )
        bot = TwitchToken(
            "bot-access",
            "refresh",
            999,
            ["user:read:chat", "user:bot"],
            user_id="bot-1",
            login="testbot",
        )
        bot_auth = Mock(token=None)
        helix = Mock()
        helix.get_user.return_value = {"id": "channel-1"}
        helix.get_badge_urls.return_value = {}
        service = TwitchService(
            auth=Mock(token=broadcaster),
            bot_auth=bot_auth,
            helix=helix,
        )

        try:
            self.assertTrue(service.connect("streamer"))
            bot_auth.token = bot  # Bot restore finishes before Twitch welcomes.
            service.live_socket.on_welcome("session-1")
            service.activity_socket.on_welcome("activity-session-1")

            helix.create_chat_subscriptions.assert_called_once_with(
                "session-1", "channel-1", "channel-1", broadcaster
            )
            helix.create_activity_subscriptions.assert_called_once_with(
                "activity-session-1", "channel-1", "channel-1", broadcaster
            )
            self.assertEqual(socket_type.call_count, 2)
        finally:
            service.disconnect()

    @patch("products.hub.twitch.service.TwitchEventSubSocket")
    def test_reconnected_sockets_use_refreshed_tokens_for_pinned_identities(
        self, socket_type: Mock
    ) -> None:
        broadcaster = TwitchToken(
            "expired-broadcaster-access",
            "refresh",
            999,
            ["channel:manage:redemptions"],
            user_id="channel-1",
            login="streamer",
        )
        bot = TwitchToken(
            "expired-bot-access",
            "refresh",
            999,
            ["user:read:chat", "user:bot"],
            user_id="bot-1",
            login="testbot",
        )
        broadcaster_auth = Mock(token=broadcaster)
        bot_auth = Mock(token=bot)
        helix = Mock()
        helix.get_user.return_value = {"id": "channel-1"}
        helix.get_badge_urls.return_value = {}
        service = TwitchService(
            auth=broadcaster_auth,
            bot_auth=bot_auth,
            helix=helix,
        )

        try:
            self.assertTrue(service.connect("streamer"))
            self.assertEqual(
                service.transport_health.chat_accounts,
                frozenset({"main", "bot"}),
            )
            self.assertIs(
                service.transport_health.chat,
                TwitchConnectionState.CONNECTING,
            )
            refreshed_broadcaster = TwitchToken(
                "fresh-broadcaster-access",
                "refresh-2",
                1999,
                ["channel:manage:redemptions"],
                user_id="channel-1",
                login="streamer",
            )
            refreshed_bot = TwitchToken(
                "fresh-bot-access",
                "refresh-2",
                1999,
                ["user:read:chat", "user:bot"],
                user_id="bot-1",
                login="testbot",
            )
            broadcaster_auth.token = refreshed_broadcaster
            bot_auth.token = refreshed_bot

            service._receive_live_welcome("chat-session-2")
            service._receive_activity_welcome("activity-session-2")

            self.assertIs(
                service.transport_health.chat,
                TwitchConnectionState.CONNECTED,
            )
            self.assertIs(
                service.transport_health.eventsub,
                TwitchConnectionState.CONNECTED,
            )

            helix.create_chat_subscriptions.assert_called_once_with(
                "chat-session-2", "channel-1", "bot-1", refreshed_bot
            )
            helix.create_activity_subscriptions.assert_called_once_with(
                "activity-session-2",
                "channel-1",
                "channel-1",
                refreshed_broadcaster,
            )
        finally:
            service.disconnect()

    def test_live_transport_recovery_is_concise_and_does_not_emit_error(self) -> None:
        service = TwitchService()
        service.channel = "streamer"
        service.state = TwitchConnectionState.CONNECTED
        states = []
        errors = []
        health_updates = []
        Events.subscribe(
            "twitch_status_changed",
            lambda state, channel: states.append((state, channel)),
        )
        Events.subscribe("twitch_error", lambda message: errors.append(message))
        Events.subscribe("twitch_transport_health_changed", lambda health: health_updates.append(health))

        with patch.object(Logger, "warning") as warning:
            service._receive_live_reconnecting(False)
            service._receive_live_reconnecting(False)
            service._receive_live_reconnected(False)

        self.assertEqual(states, [])
        self.assertIs(service.state, TwitchConnectionState.CONNECTED)
        self.assertEqual([snapshot.chat for snapshot in health_updates], [
            TwitchConnectionState.RECONNECTING, TwitchConnectionState.CONNECTED,
        ])
        self.assertEqual(errors, [])
        warning.assert_called_once()

    def test_transport_health_tracks_separate_chat_and_activity_recovery(self) -> None:
        service = TwitchService()
        service.activity_socket = Mock()
        service._transport_health = service.transport_health.__class__(
            chat=TwitchConnectionState.CONNECTED,
            eventsub=TwitchConnectionState.CONNECTED,
            chat_accounts=frozenset({"main", "bot"}),
        )
        updates = []
        Events.subscribe(
            "twitch_transport_health_changed",
            lambda health: updates.append(health),
        )
        try:
            service._receive_live_reconnecting(False)
            self.assertIs(service.transport_health.chat, TwitchConnectionState.RECONNECTING)
            self.assertIs(service.transport_health.eventsub, TwitchConnectionState.CONNECTED)

            service._receive_activity_reconnecting(False)
            self.assertIs(
                service.transport_health.eventsub,
                TwitchConnectionState.RECONNECTING,
            )
            service._receive_live_reconnected(False)
            service._receive_activity_reconnected(True)
        finally:
            Events.clear("twitch_transport_health_changed")

        self.assertIs(service.transport_health.chat, TwitchConnectionState.CONNECTED)
        self.assertIs(service.transport_health.eventsub, TwitchConnectionState.CONNECTED)
        self.assertTrue(updates)

    def test_chat_participants_follow_current_broadcaster_and_bot_identities(self) -> None:
        broadcaster = TwitchToken(
            "broadcaster-access",
            "broadcaster-refresh",
            999,
            [],
            user_id="main-1",
            login="streamer",
        )
        bot = TwitchToken(
            "bot-access",
            "bot-refresh",
            999,
            [],
            user_id="bot-1",
            login="helperbot",
        )
        auth = Mock(token=broadcaster)
        bot_auth = Mock(token=None)
        service = TwitchService(auth=auth, bot_auth=bot_auth)

        self.assertEqual(service._selected_chat_accounts(), frozenset({"main"}))

        bot_auth.token = bot
        self.assertEqual(
            service._selected_chat_accounts(),
            frozenset({"main", "bot"}),
        )

        auth.token = None
        self.assertEqual(service._selected_chat_accounts(), frozenset({"bot"}))

        bot_auth.token = None
        self.assertEqual(service._selected_chat_accounts(), frozenset())

    def test_native_eventsub_transfer_keeps_global_connection_state(self) -> None:
        service = TwitchService()
        service.channel = "streamer"
        service.state = TwitchConnectionState.CONNECTED
        service._transport_health = service.transport_health.__class__(
            chat=TwitchConnectionState.CONNECTED,
            eventsub=TwitchConnectionState.CONNECTED,
            chat_accounts=frozenset({"main"}),
        )

        health_updates = []
        Events.subscribe(
            "twitch_transport_health_changed",
            lambda health: health_updates.append(health),
        )
        service._receive_live_reconnecting(True)
        service._receive_live_reconnected(True)

        self.assertIs(service.state, TwitchConnectionState.CONNECTED)
        self.assertEqual(
            [snapshot.chat for snapshot in health_updates],
            [TwitchConnectionState.RECONNECTING, TwitchConnectionState.CONNECTED],
        )

    def test_connect_during_recovery_does_not_construct_duplicate_runtime(self) -> None:
        service = TwitchService(auth=Mock(), helix=Mock())
        service.channel = "streamer"
        service.state = TwitchConnectionState.RECONNECTING

        with patch.object(service, "_connect_live") as connect_live:
            self.assertTrue(service.connect("streamer"))

        connect_live.assert_not_called()

    def test_activity_subscription_unauthorized_requests_token_recovery(self) -> None:
        auth = Mock()
        auth.recover_unauthorized.return_value = True
        service = TwitchService(auth=auth, helix=Mock())

        service._log_activity_warnings(
            (
                "channel.channel_points_custom_reward_redemption.add: "
                'Twitch rejected EventSub subscription with HTTP 401: '
                'Invalid OAuth token',
            )
        )

        auth.recover_unauthorized.assert_called_once_with()

    def _mock_transport_module(self, bot: TwitchToken | None):
        broadcaster = TwitchToken("main", "fixture", 999, [], "42")
        helix = Mock()
        helix.get_user.return_value = {"id": "42"}
        helix.get_badge_urls.return_value = {}
        module = TwitchModule()
        module._started = True
        module.auth.token = broadcaster
        module.bot_auth.token = bot
        module.auth.store = Mock()
        module.bot_auth.store = Mock()
        service = module.service = TwitchService(
            auth=module.auth, bot_auth=module.bot_auth, helix=helix,
        )
        service.local_listener = Mock()
        service._start_cheermote_asset_load = Mock()
        self.addCleanup(service.disconnect)
        return module, service, helix, broadcaster

    @patch("products.hub.twitch.service.TwitchEventSubSocket", side_effect=lambda **kw: Mock(**kw))
    def test_bot_sign_out_does_not_reopen_broadcaster_activity_or_listener(self, socket_type):
        bot = TwitchToken("bot", "fixture", 999, [], "43")
        module, service, helix, broadcaster = self._mock_transport_module(bot)
        service._start_automation_activity_subscriptions = Mock()
        self.assertTrue(service.connect("streamer"))
        old_chat = service.live_socket
        activity = service.activity_socket
        old_chat.on_welcome("bot-chat")
        activity.on_welcome("main-activity")

        module.bot_auth.sign_out()
        self.assertTrue(module.reconcile_bot_auth(
            TwitchAuthState.SIGNED_OUT, TwitchAuthState.SIGNED_IN,
        ))

        self.assertIs(service.activity_socket, activity)
        self.assertIsNot(service.live_socket, old_chat)
        old_chat.close.assert_called_once()
        activity.close.assert_not_called()
        service.local_listener.stop.assert_not_called()
        module.bot_auth.store.clear.assert_called_once()
        self.assertEqual(module.auth.store.mock_calls, [])
        service.live_socket.on_welcome("main-chat")
        helix.create_chat_subscriptions.assert_called_with("main-chat", "42", "42", broadcaster)
        helix.create_activity_subscriptions.assert_called_once_with(
            "main-activity", "42", "42", broadcaster,
        )
        service._start_automation_activity_subscriptions.assert_called_once_with(
            "main-activity", broadcaster,
        )
        self.assertEqual(socket_type.call_count, 3)

    @patch("products.hub.twitch.service.TwitchEventSubSocket", side_effect=lambda **kw: Mock(**kw))
    def test_bot_handoffs_keep_activity_session_and_dispatch_one_automation_event(self, socket_type):
        module, service, helix, broadcaster = self._mock_transport_module(None)
        trigger = object()
        module.trigger_store = Mock()
        module.trigger_store.evaluate.return_value = [trigger]
        module._context = Mock(execution_recorder=None)
        Events.subscribe("twitch_event", lambda twitch_event: module.observe_activity(twitch_event))
        states = []
        Events.subscribe("twitch_status_changed", lambda state, channel: states.append(state))
        messages = []
        Events.subscribe("twitch_message_received", lambda chat_message: messages.append(chat_message))

        with patch("products.hub.twitch.service.Thread", side_effect=lambda **kw: Mock(start=kw["target"])):
            self.assertTrue(service.connect("streamer"))
            activity = service.activity_socket
            initial_chat = service.live_socket
            activity.on_welcome("main-activity")
            activity.on_welcome("main-activity")
        initial_chat.on_welcome("main-chat")
        cancel = service._automation_subscription_cancel
        states.clear()

        bot_a = TwitchToken("bot-a", "fixture", 999, [], "43")
        bot_b = TwitchToken("bot-b", "fixture", 999, [], "44")
        event = TwitchEvent(
            "stream.online", "1", datetime.now(timezone.utc), "one-event", "42",
            "streamer", "Streamer", TwitchEventTransport.WEBSOCKET, {"event": {}},
        )
        for index, token in enumerate((bot_a, bot_b, None)):
            with self.subTest(index=index):
                previous_chat = service.live_socket
                module.bot_auth.token = token
                if index == 1:
                    # The auth worker committed the new token before the UI
                    # had a chance to replace the old Qt socket.
                    previous_chat.on_bus_event(event)
                self.assertTrue(module.reconcile_bot_auth(
                    TwitchAuthState.SIGNED_IN if token else TwitchAuthState.SIGNED_OUT,
                    TwitchAuthState.WAITING if token else TwitchAuthState.SIGNED_IN,
                ))
                previous_chat.close.assert_called_once()
                previous_chat.deleteLater.assert_called_once()
                previous_chat.on_welcome("retired-welcome")
                previous_chat.on_reconnecting(False)
                previous_chat.on_revocation("authorization_revoked")
                previous_chat.on_message(object())
                previous_chat.on_bus_event(event)
                previous_chat.on_reconnected(True)
                self.assertIs(service.activity_socket, activity)
                self.assertIs(service.transport_health.eventsub, TwitchConnectionState.CONNECTED)
                self.assertIs(service.transport_health.chat, TwitchConnectionState.RECONNECTING)
                self.assertFalse(cancel.is_set())
                if index == 1:
                    activity.on_bus_event(event)
                service.live_socket.on_welcome(f"chat-{index}")
                service.live_socket.on_welcome(f"chat-{index}")
                self.assertIs(service.transport_health.chat, TwitchConnectionState.CONNECTED)

        module.trigger_store.evaluate.assert_called_once_with(event)
        module._context.automation.publish_trigger.assert_called_once_with(trigger, defer=True)
        self.assertEqual(messages, [])
        self.assertEqual(states, [])
        self.assertEqual(socket_type.call_count, 5)
        self.assertEqual(helix.create_chat_subscriptions.call_args_list, [
            unittest.mock.call("main-chat", "42", "42", broadcaster),
            unittest.mock.call("chat-0", "42", "43", bot_a),
            unittest.mock.call("chat-1", "42", "44", bot_b),
            unittest.mock.call("chat-2", "42", "42", broadcaster),
        ])
        helix.create_activity_subscriptions.assert_called_once_with(
            "main-activity", "42", "42", broadcaster,
        )
        helix.create_automation_activity_subscriptions.assert_called_once()
        activity.close.assert_not_called()
        service.local_listener.start.assert_called_once()
        service.local_listener.stop.assert_not_called()
        helix.get_user.assert_called_once()
        self.assertIs(module.auth.token, broadcaster)
        self.assertEqual(module.auth.store.mock_calls, [])
        self.assertEqual(module.bot_auth.store.mock_calls, [])

    @patch("products.hub.twitch.service.TwitchEventSubSocket", side_effect=lambda **kw: Mock(**kw))
    def test_same_bot_reauthorization_and_reconnect_stay_on_chat_transport(self, socket_type):
        bot = TwitchToken("bot", "fixture", 999, [], "43")
        module, service, helix, broadcaster = self._mock_transport_module(bot)
        service._start_automation_activity_subscriptions = Mock()
        self.assertTrue(service.connect("streamer"))
        chat, activity = service.live_socket, service.activity_socket
        activity.on_welcome("main-activity")
        chat.on_welcome("bot-chat")
        renewed = TwitchToken("new-bot", "fixture", 999, [], "43")
        module.bot_auth.token = renewed
        self.assertFalse(module.reconcile_bot_auth(TwitchAuthState.SIGNED_IN, TwitchAuthState.WAITING))
        self.assertIs(service.live_socket, chat)
        chat.on_reconnecting(True)
        chat.on_reconnected(True)
        helix.create_chat_subscriptions.assert_called_once()
        chat.on_reconnecting(False)
        chat.on_welcome("fresh-bot-chat")
        chat.on_reconnected(False)
        helix.create_chat_subscriptions.assert_called_with("fresh-bot-chat", "42", "43", renewed)
        self.assertIs(service.transport_health.eventsub, TwitchConnectionState.CONNECTED)

        chat.on_revocation("authorization_revoked")
        self.assertIs(service.transport_health.chat, TwitchConnectionState.ERROR)
        self.assertIs(service.transport_health.eventsub, TwitchConnectionState.CONNECTED)
        self.assertTrue(module.reconcile_bot_auth(TwitchAuthState.SIGNED_IN, TwitchAuthState.WAITING))
        self.assertIsNot(service.live_socket, chat)
        self.assertIs(service.activity_socket, activity)
        service.live_socket.on_welcome("reauthorized-chat")
        helix.create_chat_subscriptions.assert_called_with("reauthorized-chat", "42", "43", renewed)
        helix.create_activity_subscriptions.assert_called_once_with("main-activity", "42", "42", broadcaster)
        self.assertEqual(socket_type.call_count, 3)

    @patch("products.hub.twitch.service.TwitchEventSubSocket", side_effect=lambda **kw: Mock(**kw))
    def test_activity_native_transfer_and_fresh_recovery_keep_chat_untouched(self, socket_type):
        bot = TwitchToken("bot", "fixture", 999, [], "43")
        _module, service, helix, broadcaster = self._mock_transport_module(bot)
        with patch("products.hub.twitch.service.Thread", side_effect=lambda **kw: Mock(start=kw["target"])):
            self.assertTrue(service.connect("streamer"))
            activity, chat = service.activity_socket, service.live_socket
            activity.on_welcome("main-activity")
            chat.on_welcome("bot-chat")
            original_cancel = service._automation_subscription_cancel
            activity.on_reconnecting(True)
            activity.on_reconnected(True)
            self.assertFalse(original_cancel.is_set())
            helix.create_activity_subscriptions.assert_called_once()
            helix.create_automation_activity_subscriptions.assert_called_once()

            activity.on_reconnecting(False)
            self.assertTrue(original_cancel.is_set())
            activity.on_welcome("fresh-main-activity")
            activity.on_reconnected(False)
        self.assertIs(service.activity_socket, activity)
        self.assertIs(service.live_socket, chat)
        self.assertIs(service.transport_health.eventsub, TwitchConnectionState.CONNECTED)
        self.assertIs(service.transport_health.chat, TwitchConnectionState.CONNECTED)
        helix.create_activity_subscriptions.assert_called_with(
            "fresh-main-activity", "42", "42", broadcaster,
        )
        self.assertEqual(helix.create_activity_subscriptions.call_count, 2)
        self.assertEqual(helix.create_automation_activity_subscriptions.call_count, 2)
        helix.create_chat_subscriptions.assert_called_once_with("bot-chat", "42", "43", bot)
        self.assertEqual(socket_type.call_count, 2)

    def test_ads_actions_require_broadcaster_ads_scopes(self) -> None:
        token = TwitchToken(
            "access",
            "refresh",
            999,
            [],
            user_id="channel-1",
            login="streamer",
        )
        helix = Mock()
        service = TwitchService(auth=Mock(token=token), helix=helix)
        service.broadcaster_user_id = "channel-1"

        with self.assertRaisesRegex(ValueError, "channel:edit:commercial"):
            service.run_commercial(60)
        with self.assertRaisesRegex(ValueError, "channel:manage:ads"):
            service.snooze_next_ad()
        helix.start_commercial.assert_not_called()
        helix.snooze_ad.assert_not_called()

    def test_ads_actions_do_not_use_a_new_token_with_an_old_broadcaster_id(self) -> None:
        token = TwitchToken(
            "access", "refresh", 999,
            ["channel:edit:commercial", "channel:manage:ads"],
            user_id="new-broadcaster",
        )
        helix = Mock()
        service = TwitchService(auth=Mock(token=token), helix=helix)
        service.broadcaster_user_id = "old-broadcaster"
        with self.assertRaisesRegex(ValueError, "identity is changing"):
            service.run_commercial(60)
        with self.assertRaisesRegex(ValueError, "identity is changing"):
            service.snooze_next_ad()
        helix.start_commercial.assert_not_called()
        helix.snooze_ad.assert_not_called()
        service.broadcaster_user_id = "new-broadcaster"
        with self.assertRaisesRegex(ValueError, "broadcaster changed"):
            service.run_commercial(60, expected_broadcaster_id="old-broadcaster")
        with self.assertRaisesRegex(ValueError, "broadcaster changed"):
            service.snooze_next_ad(expected_broadcaster_id="old-broadcaster")
        helix.start_commercial.assert_not_called()
        helix.snooze_ad.assert_not_called()
        service.snooze_next_ad(expected_broadcaster_id="new-broadcaster")
        helix.snooze_ad.assert_called_once_with("new-broadcaster", token)

    def test_get_user_clips_resolves_target_instead_of_using_broadcaster(self) -> None:
        token = TwitchToken(
            "access",
            "refresh",
            999,
            [],
            user_id="signed-in-broadcaster",
        )
        helix = Mock()
        helix.get_user.return_value = {"id": "target-42"}
        helix.get_clips.return_value = [{"id": "clip-1"}]
        service = TwitchService(auth=Mock(token=token), helix=helix)
        service.broadcaster_user_id = "signed-in-broadcaster"

        clips = service.get_user_clips("@TargetLogin", featured_only=True)

        self.assertEqual(clips, [{"id": "clip-1"}])
        helix.get_user.assert_called_once_with("TargetLogin", token)
        helix.get_clips.assert_called_once_with(
            "target-42",
            token,
            featured_only=True,
        )

    @patch("products.hub.twitch.service.TwitchEventSubSocket", side_effect=lambda **kw: Mock(**kw))
    def test_same_account_uses_broadcaster_only_without_interruption(self, socket_type: Mock) -> None:
        token = TwitchToken(
            "access",
            "refresh",
            999,
            ["user:read:chat", "user:write:chat"],
            user_id="same-1",
            login="testbot",
        )
        helix = Mock()
        helix.get_user.return_value = {"id": "same-1"}
        bot_token = TwitchToken("bot", "fixture", 999, [], "same-1")
        service = TwitchService(
            auth=Mock(token=token),
            bot_auth=Mock(token=bot_token),
            helix=helix,
        )
        service.local_listener = Mock()
        self.addCleanup(service.disconnect)
        errors = []
        Events.subscribe(
            "twitch_error",
            lambda message: errors.append(message),
        )

        self.assertTrue(service.connect("testbot"))
        service.live_socket.on_welcome("main-chat")
        service.activity_socket.on_welcome("main-activity")
        self.assertIn("same Twitch account", errors[0])
        self.assertEqual(service.transport_health.chat_accounts, frozenset({"main"}))
        self.assertEqual(socket_type.call_count, 2)
        helix.create_chat_subscriptions.assert_called_once_with("main-chat", "same-1", "same-1", token)
        helix.create_activity_subscriptions.assert_called_once_with(
            "main-activity", "same-1", "same-1", token,
        )

    def test_chat_moderation_notification_emits_notice(self) -> None:
        notices = []
        Events.subscribe(
            "twitch_notice_received",
            lambda notice: notices.append(notice),
        )

        self.service._receive_notification(
            "channel.chat.message_delete",
            {
                "event": {
                    "target_user_id": "viewer-1",
                    "target_user_login": "viewer",
                    "message_id": "message-1",
                }
            },
        )

        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0].kind, "delete")
        self.assertEqual(notices[0].target_message_id, "message-1")
        self.assertEqual(notices[0].target_user_id, "viewer-1")

    def test_clear_user_notice_preserves_stable_target_identity(self) -> None:
        notices = []
        Events.subscribe(
            "twitch_notice_received",
            lambda notice: notices.append(notice),
        )

        self.service._receive_notification(
            "channel.chat.clear_user_messages",
            {
                "event": {
                    "target_user_id": "viewer-1",
                    "target_user_login": "Viewer",
                }
            },
        )

        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0].kind, "clear_user")
        self.assertEqual(notices[0].target_user_id, "viewer-1")

    def test_moderation_actions_use_signed_in_identity(self) -> None:
        token = TwitchToken(
            access_token="access",
            refresh_token="refresh",
            expires_at=999,
            scopes=["moderator:manage:banned_users"],
            user_id="moderator-1",
            login="streamer",
        )
        helix = Mock()
        service = TwitchService(auth=Mock(token=token), helix=helix)
        service.broadcaster_user_id = "channel-1"

        self.assertTrue(
            service.moderate_user(
                "timeout", "viewer-1", duration=600, reason="spam"
            )
        )
        helix.ban_user.assert_called_once_with(
            "channel-1",
            "moderator-1",
            "viewer-1",
            token,
            duration=600,
            reason="spam",
        )

    def test_slash_actions_reuse_authoritative_twitch_service_paths(self) -> None:
        token = TwitchToken(
            "access",
            "refresh",
            999,
            [
                "moderator:manage:banned_users",
                "moderator:manage:chat_messages",
                "moderator:manage:chat_settings",
                "moderator:manage:announcements",
                "moderator:manage:shoutouts",
                "channel:manage:moderators",
                "channel:manage:vips",
                "channel:manage:raids",
            ],
            user_id="channel-1",
            login="streamer",
        )
        helix = Mock()
        helix.get_user.return_value = {"id": "viewer-1"}
        helix.start_raid.return_value = datetime(
            2026, 9, 25, tzinfo=timezone.utc
        )
        service = TwitchService(auth=Mock(token=token), helix=helix)
        service.broadcaster_user_id = "channel-1"

        self.assertEqual(
            service.execute_slash_action(parse_twitch_slash_request("/slow 15")),
            (True, "chat"),
        )
        helix.update_chat_settings.assert_called_once_with(
            "channel-1",
            "channel-1",
            {"slow_mode": True, "slow_mode_wait_time": 15},
            token,
        )
        service.execute_slash_action(parse_twitch_slash_request("/mod viewer"))
        helix.update_channel_role.assert_called_once_with(
            "channel-1", "viewer-1", "moderator", True, token
        )
        service.execute_slash_action(parse_twitch_slash_request("/vip viewer"))
        helix.update_channel_role.assert_called_with(
            "channel-1", "viewer-1", "vip", True, token
        )
        service.execute_slash_action(parse_twitch_slash_request("/clear"))
        helix.delete_chat_message.assert_called_once_with(
            "channel-1", "channel-1", "", token
        )
        service.execute_slash_action(parse_twitch_slash_request("/raid viewer"))
        helix.start_raid.assert_called_once_with("channel-1", "viewer-1", token)
        service.execute_slash_action(parse_twitch_slash_request("/unraid"))
        helix.cancel_raid.assert_called_once_with("channel-1", token)
        service.execute_slash_action(
            parse_twitch_slash_request("/announce Stream starts now!")
        )
        helix.send_chat_announcement.assert_called_once_with(
            "channel-1", "channel-1", "Stream starts now!", token
        )
        service.execute_slash_action(
            parse_twitch_slash_request("/shoutout @viewer")
        )
        helix.send_shoutout.assert_called_once_with(
            "channel-1", "viewer-1", "channel-1", token
        )

    def test_shoutout_service_resolves_login_and_uses_stable_id_directly(self) -> None:
        token = TwitchToken(
            "access",
            "refresh",
            999,
            ["moderator:manage:shoutouts"],
            user_id="moderator-1",
        )
        helix = Mock()
        helix.get_user.return_value = {"id": "viewer-1"}
        service = TwitchService(auth=Mock(token=token), helix=helix)
        service.broadcaster_user_id = "channel-1"

        self.assertEqual(service.send_shoutout("  @Viewer  "), "viewer-1")
        helix.get_user.assert_called_once_with("Viewer", token)
        helix.send_shoutout.assert_called_once_with(
            "channel-1", "viewer-1", "moderator-1", token
        )

        helix.reset_mock()
        self.assertEqual(service.send_shoutout("12345"), "12345")
        helix.get_user.assert_not_called()
        helix.send_shoutout.assert_called_once_with(
            "channel-1", "12345", "moderator-1", token
        )

    def test_shoutout_requires_auth_scope_and_preserves_api_failures(self) -> None:
        token = TwitchToken(
            "access", "refresh", 999, [], user_id="moderator-1"
        )
        helix = Mock()
        service = TwitchService(auth=Mock(token=token), helix=helix)
        service.broadcaster_user_id = "channel-1"

        with self.assertRaisesRegex(
            PermissionError, "moderator:manage:shoutouts"
        ):
            service.send_shoutout("viewer")
        helix.send_shoutout.assert_not_called()

        token.scopes.append("moderator:manage:shoutouts")
        helix.get_user.return_value = {"id": "viewer-1"}
        helix.send_shoutout.side_effect = ValueError(
            "Twitch could not send the shoutout (HTTP 429): cooldown"
        )
        with self.assertRaisesRegex(ValueError, "HTTP 429.*cooldown"):
            service.send_shoutout("viewer")

        helix.send_shoutout.side_effect = OSError("network unavailable")
        with self.assertRaisesRegex(OSError, "network unavailable"):
            service.send_shoutout("viewer")

        helix.send_shoutout.reset_mock(side_effect=True)
        helix.get_user.side_effect = ValueError('Twitch user "missing" was not found.')
        with self.assertRaisesRegex(ValueError, "was not found"):
            service.send_shoutout("missing")

        disconnected = TwitchService(auth=Mock(token=None), helix=Mock())
        with self.assertRaisesRegex(PermissionError, "Connect your Twitch account"):
            disconnected.send_shoutout("viewer")

    def test_users_role_action_uses_stable_id_without_lookup(self) -> None:
        token = TwitchToken(
            "access",
            "refresh",
            999,
            ["channel:manage:vips"],
            user_id="channel-1",
            login="streamer",
        )
        helix = Mock()
        service = TwitchService(auth=Mock(token=token), helix=helix)
        service.broadcaster_user_id = "channel-1"
        request = TwitchSlashRequest(
            action="vip",
            user_reference="Viewer",
            user_id="stable-viewer-id",
        )

        self.assertEqual(service.execute_slash_action(request), (True, "Viewer"))
        helix.get_user.assert_not_called()
        helix.update_channel_role.assert_called_once_with(
            "channel-1", "stable-viewer-id", "vip", True, token
        )

    def test_followed_live_channels_use_signed_in_user_and_required_scope(self) -> None:
        token = TwitchToken(
            "access",
            "refresh",
            999,
            ["user:read:follows"],
            user_id="channel-1",
        )
        helix = Mock()
        helix.get_followed_streams.return_value = [
            {"user_id": "viewer-1", "type": "live"}
        ]
        service = TwitchService(auth=Mock(token=token), helix=helix)

        self.assertEqual(
            service.get_followed_live_channels(),
            [{"user_id": "viewer-1", "type": "live"}],
        )
        helix.get_followed_streams.assert_called_once_with("channel-1", token)

        token.scopes.clear()
        with self.assertRaisesRegex(PermissionError, "Additional Twitch permission"):
            service.get_followed_live_channels()

    def test_all_chat_mode_slash_actions_use_chat_settings_service(self) -> None:
        token = TwitchToken(
            "access",
            "refresh",
            999,
            ["moderator:manage:chat_settings"],
            user_id="moderator-1",
        )
        helix = Mock()
        service = TwitchService(auth=Mock(token=token), helix=helix)
        service.broadcaster_user_id = "channel-1"
        cases = (
            ("/slow 15", {"slow_mode": True, "slow_mode_wait_time": 15}),
            ("/slowoff", {"slow_mode": False}),
            (
                "/followers 2h",
                {"follower_mode": True, "follower_mode_duration": 120},
            ),
            ("/followersoff", {"follower_mode": False}),
            ("/subscribers", {"subscriber_mode": True}),
            ("/subscribersoff", {"subscriber_mode": False}),
            ("/emoteonly", {"emote_mode": True}),
            ("/emoteonlyoff", {"emote_mode": False}),
            ("/uniquechat", {"unique_chat_mode": True}),
            ("/uniquechatoff", {"unique_chat_mode": False}),
        )

        for source, expected in cases:
            with self.subTest(source=source):
                helix.update_chat_settings.reset_mock()
                self.assertEqual(
                    service.execute_slash_action(
                        parse_twitch_slash_request(source)
                    ),
                    (True, "chat"),
                )
                helix.update_chat_settings.assert_called_once_with(
                    "channel-1", "moderator-1", expected, token
                )

    def test_all_role_slash_actions_use_shared_role_service(self) -> None:
        token = TwitchToken(
            "access",
            "refresh",
            999,
            ["channel:manage:moderators", "channel:manage:vips"],
            user_id="channel-1",
        )
        helix = Mock()
        helix.get_user.return_value = {"id": "viewer-1"}
        service = TwitchService(auth=Mock(token=token), helix=helix)
        service.broadcaster_user_id = "channel-1"
        cases = (
            ("/mod viewer", "moderator", True),
            ("/unmod viewer", "moderator", False),
            ("/vip viewer", "vip", True),
            ("/unvip viewer", "vip", False),
        )

        for source, role, enabled in cases:
            with self.subTest(source=source):
                helix.update_channel_role.reset_mock()
                self.assertEqual(
                    service.execute_slash_action(
                        parse_twitch_slash_request(source)
                    ),
                    (True, "viewer"),
                )
                helix.update_channel_role.assert_called_once_with(
                    "channel-1", "viewer-1", role, enabled, token
                )

    def test_slash_permission_failure_is_distinct_from_network_failure(self) -> None:
        token = TwitchToken(
            "access", "refresh", 999, [], user_id="channel-1", login="streamer"
        )
        helix = Mock()
        service = TwitchService(auth=Mock(token=token), helix=helix)
        service.broadcaster_user_id = "channel-1"

        with self.assertRaisesRegex(
            PermissionError, "moderator:manage:announcements"
        ):
            service.execute_slash_action(
                parse_twitch_slash_request("/announce Hello")
            )
        helix.send_chat_announcement.assert_not_called()

    def test_pinned_message_uses_bot_sender_and_broadcaster_moderator(self) -> None:
        broadcaster = TwitchToken(
            "broadcaster-access",
            "refresh",
            999,
            ["moderator:manage:chat_messages"],
            user_id="channel-1",
            login="streamer",
        )
        bot = TwitchToken(
            "bot-access",
            "refresh",
            999,
            ["user:write:chat"],
            user_id="bot-1",
            login="testbot",
        )
        helix = Mock()
        helix.send_chat_message.return_value = "message-1"
        service = TwitchService(
            auth=Mock(token=broadcaster),
            bot_auth=Mock(token=bot),
            helix=helix,
        )
        service.broadcaster_user_id = "channel-1"
        service.state = TwitchConnectionState.CONNECTED

        self.assertEqual(
            service.send_pinned_message("Optional training notice"),
            (True, True),
        )
        helix.send_chat_message.assert_called_once_with(
            "channel-1",
            "bot-1",
            "Optional training notice",
            bot,
        )
        helix.pin_chat_message.assert_called_once_with(
            "channel-1",
            "channel-1",
            "message-1",
            broadcaster,
        )

    def test_custom_rewards_mark_only_hub_managed_rewards_manageable(self) -> None:
        token = TwitchToken(
            "access",
            "refresh",
            999,
            ["channel:manage:redemptions"],
            user_id="channel-1",
        )
        helix = Mock()
        helix.get_custom_rewards.side_effect = (
            [
                {"id": "hub-1", "title": "Hydrate", "cost": 500},
                {"id": "other-1", "title": "Stretch", "cost": 750},
            ],
            [{"id": "hub-1", "title": "Hydrate", "cost": 500}],
        )
        service = TwitchService(auth=Mock(token=token), helix=helix)

        rewards = service.get_custom_rewards()

        self.assertEqual([reward.manageable for reward in rewards], [True, False])
        self.assertEqual(rewards[0].title, "Hydrate")
        helix.get_custom_rewards.assert_any_call("channel-1", token)
        helix.get_custom_rewards.assert_any_call(
            "channel-1", token, only_manageable=True
        )

    def test_custom_reward_discovery_accepts_read_scope_and_includes_all(self) -> None:
        token = TwitchToken(
            "access", "refresh", 999, ["channel:read:redemptions"], user_id="channel-1"
        )
        helix = Mock()
        helix.get_custom_rewards.return_value = [
            {"id": "other-1", "title": "External reward", "cost": 750}
        ]
        service = TwitchService(auth=Mock(token=token), helix=helix)

        rewards = service.get_custom_rewards_for_discovery()

        self.assertEqual([(item.id, item.title) for item in rewards], [("other-1", "External reward")])
        helix.get_custom_rewards.assert_called_once_with(
            "channel-1", token, only_manageable=False
        )

    def test_custom_reward_discovery_explains_missing_scope(self) -> None:
        token = TwitchToken("access", "refresh", 999, [], user_id="channel-1")
        service = TwitchService(auth=Mock(token=token), helix=Mock())

        with self.assertRaisesRegex(ValueError, "channel:read:redemptions"):
            service.get_custom_rewards_for_discovery()

    def test_pin_failure_does_not_resend_successful_notice(self) -> None:
        broadcaster = TwitchToken(
            "broadcaster-access",
            "refresh",
            999,
            ["moderator:manage:chat_messages"],
            user_id="channel-1",
        )
        bot = TwitchToken(
            "bot-access",
            "refresh",
            999,
            ["user:write:chat"],
            user_id="bot-1",
        )
        helix = Mock()
        helix.send_chat_message.return_value = "message-1"
        helix.pin_chat_message.side_effect = ValueError("open beta unavailable")
        service = TwitchService(
            auth=Mock(token=broadcaster),
            bot_auth=Mock(token=bot),
            helix=helix,
        )
        service.broadcaster_user_id = "channel-1"
        service.state = TwitchConnectionState.CONNECTED

        self.assertEqual(
            service.send_pinned_message("Optional training notice"),
            (True, False),
        )
        helix.send_chat_message.assert_called_once()

    def test_disconnect_returns_to_disconnected(self) -> None:
        self.service.connect("channel")

        self.assertTrue(self.service.disconnect())
        self.assertEqual(
            self.service.state,
            TwitchConnectionState.DISCONNECTED,
        )
        self.assertEqual(self.service.channel, "")
        self.assertEqual(self.service.listener_url, "")

    def test_simulated_message_emits_typed_message(self) -> None:
        messages = []

        def receive_message(chat_message) -> None:
            messages.append(chat_message)

        Events.subscribe("twitch_message_received", receive_message)
        self.service.connect("channel")

        self.assertTrue(self.service.simulate_message(" viewer ", " Hi! "))
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].username, "viewer")
        self.assertEqual(messages[0].text, "Hi!")
        self.assertIsNotNone(messages[0].received_at.tzinfo)
        self.assertTrue(messages[0].message_id)
        self.assertEqual(messages[0].fragments[0].text, "Hi!")
        first_user_id = messages[0].user_id

        self.assertTrue(self.service.simulate_message("viewer", "Again"))
        self.assertTrue(self.service.simulate_message("other", "Hello"))
        self.assertEqual(messages[1].user_id, first_user_id)
        self.assertNotEqual(messages[2].user_id, first_user_id)

    def test_received_chat_content_is_not_written_to_logs(self) -> None:
        output = io.StringIO()
        handler = logging.StreamHandler(output)
        Logger._logger.addHandler(handler)
        try:
            self.service._receive_chat_message(
                TwitchMessage(
                    username="Viewer",
                    text="private viewer log sentinel",
                    received_at=datetime.now(timezone.utc),
                    message_id="message-1",
                    user_id="viewer-1",
                )
            )
        finally:
            Logger._logger.removeHandler(handler)
        self.assertNotIn("private viewer log sentinel", output.getvalue())

    def test_invalid_operations_emit_errors(self) -> None:
        errors: list[str] = []

        def receive_error(message: str) -> None:
            errors.append(message)

        Events.subscribe("twitch_error", receive_error)

        self.assertFalse(self.service.connect("  "))
        self.assertFalse(self.service.simulate_message("viewer", "hello"))
        self.assertEqual(len(errors), 2)
        self.assertEqual(self.service.state, TwitchConnectionState.ERROR)

    def test_invalid_message_does_not_drop_active_connection(self) -> None:
        self.service.connect("channel")

        self.assertFalse(self.service.simulate_message("", "hello"))
        self.assertEqual(self.service.state, TwitchConnectionState.CONNECTED)
        self.assertEqual(self.service.channel, "channel")

    def test_generic_event_uses_signed_local_listener(self) -> None:
        notifications = []
        generic_bus_events = []
        typed_bus_events = []

        def receive_notification(subscription_type: str, payload: dict) -> None:
            notifications.append((subscription_type, payload))

        Events.subscribe("twitch_notification_received", receive_notification)
        Events.subscribe(
            "twitch_event",
            lambda twitch_event: generic_bus_events.append(twitch_event),
        )
        Events.subscribe(
            "twitch_event.channel.follow",
            lambda twitch_event: typed_bus_events.append(twitch_event),
        )
        self.service.connect("channel")
        payload = create_eventsub_notification(
            "channel.follow",
            "2",
            "channel",
        )

        self.assertTrue(
            self.service.simulate_event("channel.follow", "2", payload)
        )
        self.assertEqual(notifications[0][0], "channel.follow")
        self.assertIn("followed_at", notifications[0][1]["event"])
        self.assertEqual(len(generic_bus_events), 1)
        self.assertEqual(typed_bus_events, generic_bus_events)
        bus_event = generic_bus_events[0]
        self.assertEqual(bus_event.subscription_type, "channel.follow")
        self.assertEqual(bus_event.version, "2")
        self.assertIs(bus_event.transport, TwitchEventTransport.SIMULATOR)
        self.assertTrue(bus_event.message_id)
        self.assertEqual(bus_event.payload, payload)


if __name__ == "__main__":
    unittest.main()
