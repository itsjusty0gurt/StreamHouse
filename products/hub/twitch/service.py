from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from functools import partial
from secrets import token_hex
from threading import Event, Lock, Thread
from time import monotonic
from typing import Callable
from urllib.error import HTTPError, URLError

from products.hub.config.twitch import TWITCH_REDEMPTION_SCOPES
from products.hub.core.events import Events
from products.hub.twitch.ads import AdWriteRejected
from shared.streamhouse_runtime.logger import Logger
from shared.streamhouse_runtime.redaction import redact_secret_text
from products.hub.twitch.eventsub import EventSubWebhookProcessor, LocalEventSubListener
from products.hub.twitch.auth import TwitchAuthService, TwitchToken
from products.hub.twitch.engagement import TwitchEngagementService
from products.hub.twitch.general_actions import TwitchActionError, TwitchGeneralActions
from products.hub.twitch.stream_information import TwitchStreamInformationService
from products.hub.twitch.live import TwitchEventSubSocket, TwitchHelixClient
from products.hub.twitch.raid_contract import RAID_COUNTDOWN_SECONDS, OutgoingRaidStartedEvent
from products.hub.twitch.models import (
    TwitchChatNotice,
    TwitchCustomReward,
    TwitchEvent,
    TwitchEventDiagnostic,
    TwitchEventTransport,
    TwitchMessage,
)
from products.hub.twitch.slash_commands import (
    TwitchSlashRequest,
    slash_command,
)
from datetime import datetime, timezone
from products.hub.twitch.simulator import (
    create_chat_notification,
    send_signed_eventsub_request,
    simulated_user_id,
)


class TwitchConnectionState(StrEnum):
    DISCONNECTED = "Disconnected"
    CONNECTING = "Connecting"
    RECONNECTING = "Reconnecting"
    CONNECTED = "Connected"
    ERROR = "Error"


@dataclass(frozen=True, slots=True)
class TwitchTransportHealth:
    """Current module-owned state of the Twitch live transports."""

    chat: TwitchConnectionState = TwitchConnectionState.DISCONNECTED
    eventsub: TwitchConnectionState = TwitchConnectionState.DISCONNECTED
    chat_accounts: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class ManualChatSend:
    connection_generation: int
    auth_generation: int
    broadcaster_id: str
    sender_id: str
    text: str = field(repr=False)


class TwitchService:
    """UI-independent Twitch service with a local EventSub test transport."""

    def __init__(
        self,
        auth: TwitchAuthService | None = None,
        bot_auth: TwitchAuthService | None = None,
        helix: TwitchHelixClient | None = None,
    ) -> None:
        self.auth = auth
        self.bot_auth = bot_auth
        self.helix = helix or TwitchHelixClient()
        self.engagement = TwitchEngagementService(
            lambda: self.helix, self.engagement_token
        )
        self.general_actions = TwitchGeneralActions(self)
        self.stream_information = TwitchStreamInformationService(self)
        self._raid_lock = Lock()
        self._raid_busy: set[str] = set()
        self._pending_raids: dict[str, tuple[str, float]] = {}
        self.state = TwitchConnectionState.DISCONNECTED
        self._chat_connection_generation = 0
        self._transport_health = TwitchTransportHealth()
        self.channel = ""
        self.eventsub_secret = token_hex(32)
        self.webhook_processor = EventSubWebhookProcessor(
            secret=self.eventsub_secret,
            on_chat_message=self._receive_chat_message,
            on_revocation=self._receive_revocation,
            on_diagnostic=self._receive_diagnostic,
            on_notification=self._receive_notification,
            on_bus_event=self._dispatch_bus_event,
        )
        self.local_listener = LocalEventSubListener(self.webhook_processor)
        self.live_socket: TwitchEventSubSocket | None = None
        self.activity_socket: TwitchEventSubSocket | None = None
        # Pin the identities selected when the sockets open. Twitch auth
        # restore completes asynchronously, so looking the tokens up again in
        # a later welcome callback can otherwise mix broadcaster and bot
        # subscriptions on the same WebSocket session.
        self._live_chat_token = None
        self._live_chat_uses_bot = False
        self._activity_token = None
        self._socket_epochs = {"chat": 0, "activity": 0}
        self._chat_subscription_session = ""
        self._activity_subscription_session = ""
        self._automation_subscription_session = ""
        self._automation_subscription_cancel = Event()
        self.broadcaster_user_id = ""
        self.broadcaster_display_name = ""
        self.badge_urls: dict[tuple[str, str], str] = {}
        self.cheermote_assets: dict[tuple[str, int], tuple[str, str]] = {}
        self._cheermote_load_generation = 0

    @property
    def listener_url(self) -> str:
        return self.local_listener.url

    @property
    def transport_health(self) -> TwitchTransportHealth:
        return self._transport_health

    def connect(self, channel: str) -> bool:
        clean_channel = channel.strip().lstrip("#").lower()

        if not clean_channel:
            self._report_error("A Twitch channel is required.")
            return False

        if self.state in {
            TwitchConnectionState.CONNECTING,
            TwitchConnectionState.RECONNECTING,
            TwitchConnectionState.CONNECTED,
        }:
            if self.channel == clean_channel:
                Logger.debug(
                    f'Twitch connection for "{clean_channel}" is already active.',
                    source="TWITCH",
                )
                return True
            self.disconnect()

        self.channel = clean_channel
        self._set_transport_health(
            chat=TwitchConnectionState.CONNECTING,
            eventsub=TwitchConnectionState.CONNECTING,
        )
        self._set_state(TwitchConnectionState.CONNECTING)
        if self.auth is not None and self.auth.token is None:
            self.channel = ""
            self._report_error("Sign in with Twitch before connecting.")
            return False

        if self.auth is not None:
            return self._connect_live(clean_channel)

        Logger.info(
            f'Connecting to Twitch channel "{clean_channel}" (simulated).',
            source="TWITCH",
        )

        try:
            self.local_listener.start()
        except OSError as error:
            self.channel = ""
            self._report_error(
                f"Could not start the local EventSub listener: {error}"
            )
            return False

        self._set_state(TwitchConnectionState.CONNECTED)
        self._set_transport_health(
            chat=TwitchConnectionState.CONNECTED,
            eventsub=TwitchConnectionState.CONNECTED,
        )
        Logger.info(
            f'Connected to Twitch channel "{clean_channel}" (simulated).',
            source="TWITCH",
        )
        return True

    def _connect_live(self, channel: str) -> bool:
        token = self.auth.token if self.auth is not None else None
        if token is None:
            self._report_error("Sign in with Twitch before connecting.")
            return False
        try:
            broadcaster = self.helix.get_user(channel, token)
            self.broadcaster_user_id = str(broadcaster["id"])
            self.broadcaster_display_name = str(
                broadcaster.get("display_name", broadcaster.get("login", channel))
            ).strip()
            self.local_listener.start()
        except (HTTPError, URLError, OSError, ValueError, KeyError) as error:
            self.channel = ""
            self._report_error(f"Could not prepare Twitch connection: {error}")
            return False

        try:
            self.badge_urls = self.helix.get_badge_urls(
                self.broadcaster_user_id,
                token,
            )
        except (HTTPError, URLError, OSError, ValueError) as error:
            self.badge_urls = {}
            Logger.warning(
                f"Twitch badges could not be loaded: {error}",
                source="TWITCH",
            )

        self._start_cheermote_asset_load(token)

        # Keep activity independently owned even before a bot is configured:
        # replacing the chat reader must not replace broadcaster subscriptions.
        self._activity_token = token
        self.activity_socket = self._new_eventsub_socket("activity")
        self.activity_socket.open()
        self.reconcile_chat_identity()
        Logger.info(
            f'Opening live EventSub connection for "{channel}".',
            source="TWITCH",
        )
        return True

    def _new_eventsub_socket(self, role: str) -> TwitchEventSubSocket:
        epoch = self._socket_epochs[role]
        activity = role == "activity"

        def current(callback):
            def deliver(*args):
                if self._socket_epochs[role] == epoch and self._socket_token(role) is not None:
                    callback(*args)
            return deliver

        return TwitchEventSubSocket(
            on_welcome=current(
                self._receive_activity_welcome if activity else self._receive_live_welcome
            ),
            on_message=current(self._receive_chat_message),
            on_notification=current(self._receive_notification),
            on_diagnostic=current(self._receive_diagnostic),
            on_revocation=current(
                self._receive_activity_revocation if activity else self._receive_chat_revocation
            ),
            on_error=current(self._receive_activity_error if activity else self._receive_live_error),
            on_bus_event=current(self._dispatch_bus_event),
            on_reconnecting=current(
                self._receive_activity_reconnecting if activity else self._receive_live_reconnecting
            ),
            on_reconnected=current(
                self._receive_activity_reconnected if activity else self._receive_live_reconnected
            ),
        )

    def _retire_eventsub_socket(self, role: str) -> None:
        # Invalidate callbacks before close can emit signals or schedule deletion.
        self._socket_epochs[role] += 1
        if role == "chat":
            socket, self.live_socket = self.live_socket, None
            self._live_chat_token = None
            self._live_chat_uses_bot = False
            self._chat_subscription_session = ""
        else:
            socket, self.activity_socket = self.activity_socket, None
            self._activity_token = None
            self._activity_subscription_session = ""
        if socket is not None:
            socket.close()
            socket.deleteLater()

    def reconcile_chat_identity(self) -> bool:
        """Switch only the EventSub chat reader, leaving activity and HTTP intact."""
        broadcaster = self.auth.token if self.auth is not None else None
        if broadcaster is None or not self.channel or self.activity_socket is None:
            return False
        bot = self.bot_auth.token if self.bot_auth is not None else None
        if bot is not None and bot.user_id and bot.user_id == broadcaster.user_id:
            self._report_error(
                "Your channel and bot account are signed into the same Twitch account. "
                "Chat is using the broadcaster account; sign in with a different bot account.",
                change_state=False,
            )
        uses_bot, token = self._selected_chat_identity()
        old = self._live_chat_token
        if (
            self.live_socket is not None and old is not None and token is not None
            and old.user_id == token.user_id and uses_bot == self._live_chat_uses_bot
            and self.transport_health.chat is not TwitchConnectionState.ERROR
        ):
            # A healthy same-account reauthorization does not create a second
            # subscription. The next fresh welcome uses that slot's latest token.
            self._set_transport_health(chat_accounts=self._selected_chat_accounts())
            return False

        replacing = self.live_socket is not None
        self._retire_eventsub_socket("chat")
        self._live_chat_uses_bot, self._live_chat_token = uses_bot, token
        self._set_transport_health(
            chat=(
                TwitchConnectionState.RECONNECTING if replacing else TwitchConnectionState.CONNECTING
            ),
            chat_accounts=self._selected_chat_accounts(),
        )
        self.live_socket = self._new_eventsub_socket("chat")
        self.live_socket.open()
        return True

    def _receive_live_welcome(self, session_id: str) -> None:
        if session_id == self._chat_subscription_session:
            return
        reconnecting = self.transport_health.chat is TwitchConnectionState.RECONNECTING
        chat_token = self._socket_token("chat")
        if chat_token is None or not chat_token.user_id:
            self._receive_live_error("The Twitch sign-in is missing its user identity.")
            return
        try:
            self.helix.create_chat_subscriptions(
                session_id,
                self.broadcaster_user_id,
                chat_token.user_id,
                chat_token,
            )
        except (HTTPError, URLError, OSError, ValueError) as error:
            self._receive_live_error(f"Could not subscribe to Twitch chat: {error}")
            self._retire_eventsub_socket("chat")
            return
        self._chat_subscription_session = session_id
        self._set_state(TwitchConnectionState.CONNECTED)
        self._set_transport_health(chat=TwitchConnectionState.CONNECTED)
        if reconnecting:
            Logger.debug(
                f'Reconnected to live Twitch chat for "{self.channel}".',
                source="TWITCH",
            )
        else:
            Logger.info(
                f'Connected to live Twitch chat for "{self.channel}".',
                source="TWITCH",
            )

    def _receive_activity_welcome(self, session_id: str) -> None:
        if session_id == self._activity_subscription_session:
            return
        token = self._socket_token("activity")
        if token is None or not token.user_id:
            Logger.warning(
                "Channel activity EventSub is missing broadcaster identity.",
                source="TWITCH",
            )
            return
        try:
            warnings = self.helix.create_activity_subscriptions(
                session_id,
                self.broadcaster_user_id,
                token.user_id,
                token,
            )
        except (HTTPError, URLError, OSError, ValueError) as error:
            Logger.warning(
                f"Could not subscribe to optional Twitch activity: {error}",
                source="TWITCH",
            )
            return
        self._log_activity_warnings(warnings)
        self._activity_subscription_session = session_id
        self._start_automation_activity_subscriptions(session_id, token)
        self._set_transport_health(eventsub=TwitchConnectionState.CONNECTED)
        if (
            self.state is TwitchConnectionState.CONNECTING
            and self.transport_health.chat is TwitchConnectionState.ERROR
        ):
            self._set_state(TwitchConnectionState.CONNECTED)

    def _start_automation_activity_subscriptions(self, session_id: str, token: TwitchToken) -> None:
        if session_id == self._automation_subscription_session:
            return
        self._automation_subscription_cancel.set()
        cancel = self._automation_subscription_cancel = Event()
        self._automation_subscription_session = session_id
        broadcaster_user_id = self.broadcaster_user_id

        def register() -> None:
            if cancel.is_set():
                return
            warnings = self.helix.create_automation_activity_subscriptions(
                session_id, broadcaster_user_id, token, cancel.is_set
            )
            if not cancel.is_set() and isinstance(warnings, (tuple, list)):
                for warning in warnings:
                    Logger.warning(
                        f"Optional Twitch Automation subscription unavailable: {warning}",
                        source="TWITCH",
                    )

        Thread(target=register, name="TwitchAutomationSubscriptions", daemon=True).start()

    def _log_activity_warnings(self, warnings: object) -> None:
        if not isinstance(warnings, (tuple, list)):
            return
        unauthorized = False
        for warning in warnings:
            warning_text = str(warning)
            Logger.warning(
                f"Optional Twitch activity subscription unavailable: {warning_text}",
                source="TWITCH",
            )
            unauthorized = unauthorized or (
                "HTTP 401" in warning_text
                or "invalid oauth token" in warning_text.casefold()
            )
        if (
            unauthorized
            and self.auth is not None
            and self.auth.recover_unauthorized()
        ):
            Logger.info(
                "Refreshing Twitch login after activity subscriptions were rejected.",
                source="TWITCH",
            )

    def _socket_token(self, role: str) -> TwitchToken | None:
        """Use only the current token from the socket's pinned identity slot."""
        activity = role == "activity"
        selected = self._activity_token if activity else self._live_chat_token
        auth = self.bot_auth if not activity and self._live_chat_uses_bot else self.auth
        current = auth.token if auth is not None else None
        if selected is not None and current is not None and current.user_id == selected.user_id:
            return current
        return None

    def _receive_activity_revocation(self, status: str) -> None:
        self._receive_activity_error(f"EventSub subscription revoked: {status}.")

    def _receive_chat_revocation(self, status: str) -> None:
        self._receive_live_error(f"EventSub chat subscription revoked: {status}.")

    def _receive_activity_error(self, message: str) -> None:
        self._set_transport_health(eventsub=TwitchConnectionState.ERROR)
        Logger.warning(
            f"Twitch activity EventSub connection issue: {message}",
            source="TWITCH",
        )

    def _receive_live_reconnecting(self, native_transfer: bool) -> None:
        already_reconnecting = self.transport_health.chat is TwitchConnectionState.RECONNECTING
        self._set_transport_health(chat=TwitchConnectionState.RECONNECTING)
        if native_transfer:
            Logger.debug(
                "Twitch EventSub is transferring to a replacement session.",
                source="TWITCH",
            )
            return
        if already_reconnecting:
            Logger.debug(
                "Twitch chat reconnect attempt is still pending.",
                source="TWITCH",
            )
            return
        Logger.warning(
            "Twitch chat connection was interrupted; reconnecting automatically.",
            source="TWITCH",
        )
    def _receive_live_reconnected(self, native_transfer: bool) -> None:
        self._set_transport_health(chat=TwitchConnectionState.CONNECTED)
        if native_transfer:
            Logger.debug(
                "Twitch EventSub session transfer completed.",
                source="TWITCH",
            )
            return

    def _receive_activity_reconnecting(self, native_transfer: bool) -> None:
        if not native_transfer:
            self._automation_subscription_cancel.set()
            self._activity_subscription_session = ""
        self._set_transport_health(eventsub=TwitchConnectionState.RECONNECTING)
        reason = "session transfer" if native_transfer else "connection interruption"
        Logger.debug(
            f"Twitch activity EventSub recovery started ({reason}).",
            source="TWITCH",
        )

    def _receive_activity_reconnected(self, native_transfer: bool) -> None:
        if not native_transfer and not self._activity_subscription_session:
            return  # A failed fresh registration must not report a healthy session.
        self._set_transport_health(eventsub=TwitchConnectionState.CONNECTED)
        reason = "session transfer" if native_transfer else "reconnect"
        Logger.debug(
            f"Twitch activity EventSub recovery completed ({reason}).",
            source="TWITCH",
        )

    def _receive_live_error(self, message: str) -> None:
        self._set_transport_health(chat=TwitchConnectionState.ERROR)
        if (
            self.state is TwitchConnectionState.CONNECTING
            and self.transport_health.eventsub is TwitchConnectionState.CONNECTED
        ):
            self._set_state(TwitchConnectionState.CONNECTED)
        self._report_error(message, change_state=False)

    def send_message(self, text: str, *, as_bot: bool = True) -> bool:
        clean_text = text.strip()
        if self.state is not TwitchConnectionState.CONNECTED:
            self._report_error(
                "Connect to Twitch before sending a message.",
                change_state=False,
            )
            return False
        token = (
            self._chat_token()
            if as_bot
            else self.auth.token if self.auth is not None else None
        )
        if token is None or not token.user_id:
            self._report_error("Sign in with Twitch before sending.", change_state=False)
            return False
        if not clean_text:
            self._report_error("A chat message is required.", change_state=False)
            return False
        sent, _message_id = self._send_chat_message_request(
            clean_text,
            token,
            recover_bot=(
                as_bot
                and self.bot_auth is not None
                and self.bot_auth.token is token
            ),
            error_label="Could not send Twitch message",
        )
        return sent

    def prepare_manual_chat_send(self, text: str) -> ManualChatSend:
        """Capture the composer channel and broadcaster identity at submission."""
        if self.state is not TwitchConnectionState.CONNECTED or not self.broadcaster_user_id:
            raise ValueError("Connect to Twitch before sending a message.")
        auth = self.auth
        token = auth.token if auth is not None else None
        if auth is None or token is None or not token.user_id:
            raise ValueError("Sign in with Twitch before sending.")
        clean_text = text.strip()
        if not clean_text:
            raise ValueError("A chat message is required.")
        return ManualChatSend(
            self._chat_connection_generation, auth.session_generation,
            self.broadcaster_user_id, token.user_id, clean_text,
        )

    def _manual_chat_token(self, request: ManualChatSend) -> TwitchToken | None:
        auth = self.auth
        token = auth.token if auth is not None else None
        if (
            self.state is not TwitchConnectionState.CONNECTED
            or request.connection_generation != self._chat_connection_generation
            or request.broadcaster_id != self.broadcaster_user_id
            or auth is None or token is None
            or request.auth_generation != auth.session_generation
            or request.sender_id != token.user_id
        ):
            return None
        return token

    def manual_chat_send_is_current(self, request: ManualChatSend) -> bool:
        return self._manual_chat_token(request) is not None

    def send_manual_chat(self, request: ManualChatSend, cancelled: Event) -> tuple[bool, str]:
        """Send once using the pinned destination; return errors to the owning composer."""
        token = self._manual_chat_token(request)
        if token is None or cancelled.is_set():
            return False, ""
        errors: list[str] = []
        sent, _message_id = self._send_chat_message_request(
            request.text, token, recover_bot=False,
            error_label="Could not send Twitch message",
            broadcaster_id=request.broadcaster_id, on_error=errors.append,
        )
        return sent, redact_secret_text(errors[0]) if errors else ""

    def send_pinned_message(self, text: str) -> tuple[bool, bool]:
        """Send through the bot account, then pin as the broadcaster."""

        clean_text = text.strip()
        if self.state is not TwitchConnectionState.CONNECTED:
            return False, False
        chat_token = self._chat_token()
        moderator_token = self.auth.token if self.auth is not None else None
        if (
            not clean_text
            or chat_token is None
            or not chat_token.user_id
            or moderator_token is None
            or not moderator_token.user_id
            or not self.broadcaster_user_id
        ):
            return False, False
        sent, message_id = self._send_chat_message_request(
            clean_text,
            chat_token,
            recover_bot=(
                self.bot_auth is not None
                and self.bot_auth.token is chat_token
            ),
            error_label="Could not send pinned Twitch message",
        )
        if not sent:
            return False, False
        if not message_id:
            Logger.warning(
                "Twitch sent the training notice without returning a message ID; "
                "it could not be pinned.",
                source="TWITCH",
            )
            return True, False
        try:
            self.helix.pin_chat_message(
                self.broadcaster_user_id,
                moderator_token.user_id,
                message_id,
                moderator_token,
            )
        except (HTTPError, URLError, OSError, ValueError) as error:
            Logger.warning(
                f"Training notice was sent but could not be pinned: {error}",
                source="TWITCH",
            )
            return True, False
        return True, True

    def _send_chat_message_request(
        self,
        text: str,
        token: TwitchToken,
        *,
        recover_bot: bool,
        error_label: str,
        broadcaster_id: str | None = None,
        on_error: Callable[[str], None] | None = None,
        before_send: Callable[[], None] | None = None,
        recovery_auth: TwitchAuthService | None = None,
        helix: TwitchHelixClient | None = None,
    ) -> tuple[bool, str]:
        destination = self.broadcaster_user_id if broadcaster_id is None else broadcaster_id
        recovery = self.bot_auth if recovery_auth is None else recovery_auth
        client = self.helix if helix is None else helix

        def report_error(detail: str) -> None:
            message = f"{error_label}: {detail}"
            if on_error is None:
                self._report_error(message, change_state=False)
            else:
                on_error(message)

        if before_send is not None:
            before_send()
        try:
            message_id = client.send_chat_message(
                destination,
                token.user_id,
                text,
                token,
            )
            return True, str(message_id or "")
        except HTTPError as error:
            if error.code != 401 or not recover_bot or recovery is None:
                report_error(str(error))
                return False, ""
            Logger.info(
                "Bot account token was rejected; attempting one refresh before retrying chat.",
                source="TWITCH",
            )
            if before_send is not None:
                before_send()
            refreshed = recovery.recover_unauthorized_and_wait(token)
            if refreshed is None or refreshed.user_id != token.user_id:
                report_error("Bot account authentication requires attention.")
                return False, ""
            if before_send is not None:
                before_send()
            try:
                message_id = client.send_chat_message(
                    destination,
                    refreshed.user_id,
                    text,
                    refreshed,
                )
            except HTTPError as retry_error:
                if retry_error.code == 401:
                    if before_send is not None:
                        before_send()
                    recovery.reject_unauthorized_token(refreshed)
                report_error(str(retry_error))
                return False, ""
            except (URLError, OSError, ValueError) as retry_error:
                report_error(str(retry_error))
                return False, ""
            Logger.info(
                "Outgoing bot chat succeeded after authentication recovery.",
                source="TWITCH",
            )
            return True, str(message_id or "")
        except (URLError, OSError, ValueError) as error:
            report_error(str(error))
            return False, ""

    def _selected_chat_identity(self) -> tuple[bool, TwitchToken | None]:
        broadcaster = self.auth.token if self.auth is not None else None
        bot = self.bot_auth.token if self.bot_auth is not None else None
        if (
            bot is not None and bot.user_id
            and (broadcaster is None or bot.user_id != broadcaster.user_id)
        ):
            return True, bot
        return False, broadcaster

    def _chat_token(self) -> TwitchToken | None:
        return self._selected_chat_identity()[1]

    def badge_url(self, set_id: str, badge_id: str) -> str:
        return self.badge_urls.get((set_id, badge_id), "")

    def cheermote_asset(self, prefix: str, tier: int) -> tuple[str, str]:
        try:
            tier_id = int(tier)
        except (TypeError, ValueError):
            return ("", "")
        return self.cheermote_assets.get(
            (str(prefix).strip().casefold(), tier_id),
            ("", ""),
        )

    def _start_cheermote_asset_load(self, token: TwitchToken) -> None:
        self._cheermote_load_generation += 1
        self.cheermote_assets.clear()
        generation = self._cheermote_load_generation
        broadcaster_id = self.broadcaster_user_id
        Thread(
            target=self._load_cheermote_assets,
            args=(generation, broadcaster_id, token),
            name="TwitchCheermoteAssets",
            daemon=True,
        ).start()

    def _load_cheermote_assets(
        self,
        generation: int,
        broadcaster_id: str,
        token: TwitchToken,
    ) -> None:
        try:
            assets = self.helix.get_cheermote_assets(broadcaster_id, token)
        except (HTTPError, URLError, OSError, ValueError) as error:
            Logger.warning(
                f"Twitch cheermotes could not be loaded: {error}",
                source="TWITCH",
            )
            return
        if (
            generation == self._cheermote_load_generation
            and broadcaster_id == self.broadcaster_user_id
            and isinstance(assets, dict)
        ):
            self.cheermote_assets = assets

    def engagement_token(self) -> TwitchToken | None:
        token = self.auth.token if self.auth is not None else None
        if token and self.broadcaster_user_id not in ("", token.user_id):
            return None
        return token

    def _broadcaster_credentials(self, required_scope: str = ""):
        token = self.auth.token if self.auth is not None else None
        broadcaster_id = self.broadcaster_user_id or (
            token.user_id if token is not None else ""
        )
        if token is None or not broadcaster_id:
            raise ValueError("Sign in with your channel account first.")
        if required_scope and required_scope not in set(token.scopes):
            raise ValueError(
                "Reconnect Twitch to grant the required permission: "
                f"{required_scope}."
            )
        return broadcaster_id, token

    def get_custom_rewards(self) -> list[TwitchCustomReward]:
        broadcaster_id, token = self._broadcaster_credentials()
        all_rewards = self.helix.get_custom_rewards(broadcaster_id, token)
        manageable_ids = {
            str(item.get("id", ""))
            for item in self.helix.get_custom_rewards(
                broadcaster_id, token, only_manageable=True
            )
        }
        return [
            TwitchCustomReward.from_dict(
                item,
                manageable=str(item.get("id", "")) in manageable_ids,
            )
            for item in all_rewards
        ]

    def get_custom_rewards_for_discovery(self) -> list[TwitchCustomReward]:
        """Return every custom reward using either supported redemption scope."""

        broadcaster_id, token = self._broadcaster_credentials()
        if not set(token.scopes).intersection(TWITCH_REDEMPTION_SCOPES):
            raise ValueError(
                "Reconnect Twitch to grant channel:read:redemptions or "
                "channel:manage:redemptions."
            )
        return [
            TwitchCustomReward.from_dict(item)
            for item in self.helix.get_custom_rewards(
                broadcaster_id, token, only_manageable=False
            )
        ]

    def create_custom_reward(
        self, values: dict[str, object]
    ) -> TwitchCustomReward:
        broadcaster_id, token = self._broadcaster_credentials()
        result = self.helix.create_custom_reward(
            broadcaster_id, values, token
        )
        return TwitchCustomReward.from_dict(result, manageable=True)

    def update_custom_reward(
        self,
        reward_id: str,
        values: dict[str, object],
    ) -> TwitchCustomReward:
        broadcaster_id, token = self._broadcaster_credentials()
        result = self._update_reward_record(broadcaster_id, token, reward_id, values)
        return TwitchCustomReward.from_dict(result, manageable=True)

    def _update_reward_record(self, broadcaster_id, token, reward_id, values):
        return self.helix.update_custom_reward(broadcaster_id, reward_id, values, token)

    def delete_custom_reward(self, reward_id: str) -> None:
        broadcaster_id, token = self._broadcaster_credentials()
        self.helix.delete_custom_reward(broadcaster_id, reward_id, token)

    def update_redemption_status(
        self, reward_id: str, redemption_id: str, status: str
    ) -> dict:
        broadcaster_id, token = self._broadcaster_credentials()
        return self.helix.update_redemption_status(
            broadcaster_id,
            reward_id,
            redemption_id,
            status,
            token,
        )

    def run_commercial(
        self, length: int, *, expected_broadcaster_id: str | None = None
    ) -> dict:
        broadcaster_id, token = self._ads_credentials(
            "channel:edit:commercial", expected_broadcaster_id
        )
        return self.helix.start_commercial(
            broadcaster_id, min(max(int(length), 30), 180), token
        )

    def snooze_next_ad(self, *, expected_broadcaster_id: str | None = None) -> dict:
        broadcaster_id, token = self._ads_credentials(
            "channel:manage:ads", expected_broadcaster_id
        )
        return self.helix.snooze_ad(broadcaster_id, token)

    def _ads_credentials(self, required_scope: str, expected_broadcaster_id: str | None):
        try:
            broadcaster_id, token = self._broadcaster_credentials(required_scope)
        except ValueError as error:
            raise AdWriteRejected(str(error)) from error
        if expected_broadcaster_id is not None and (
            broadcaster_id != expected_broadcaster_id or token.user_id != expected_broadcaster_id
        ):
            raise AdWriteRejected("Twitch broadcaster changed before the ad request.")
        if isinstance(token.user_id, str) and token.user_id and token.user_id != broadcaster_id:
            raise AdWriteRejected(
                "Twitch broadcaster identity is changing. Wait for Twitch to reconnect."
            )
        return broadcaster_id, token

    def update_stream_title(self, title: str) -> None:
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Enter a stream title.")
        broadcaster_id, token = self._broadcaster_credentials()
        self.helix.update_channel_information(
            broadcaster_id,
            {"title": clean_title[:140]},
            token,
        )

    def update_stream_category(self, category: str) -> str:
        broadcaster_id, token = self._broadcaster_credentials()
        return self._update_stream_category(self.helix, broadcaster_id, token, category)

    @staticmethod
    def _update_stream_category(helix, broadcaster_id, token, category, before_write=lambda: None):
        clean_category = category.strip()
        if not clean_category:
            raise ValueError("Enter a Twitch category name.")
        matches = helix.search_categories(clean_category, token)
        exact = next(
            (
                item
                for item in matches
                if str(item.get("name", "")).casefold()
                == clean_category.casefold()
            ),
            None,
        )
        selected = exact or (matches[0] if len(matches) == 1 else None)
        if selected is None:
            raise ValueError(
                f'Twitch category "{clean_category}" was not an exact match.'
            )
        game_id = str(selected.get("id", "")).strip()
        category_name = str(selected.get("name", clean_category)).strip()
        if not game_id:
            raise ValueError("Twitch returned an invalid category.")
        before_write()
        helix.update_channel_information(
            broadcaster_id,
            {"game_id": game_id},
            token,
        )
        return category_name

    def resolve_user_id(self, reference: str) -> str:
        clean = self._clean_user_reference(reference)
        if clean.isdigit():
            return clean
        _broadcaster_id, token = self._broadcaster_credentials()
        return self._resolve_user_id(self.helix, token, clean)

    @staticmethod
    def _resolve_user_id(helix, token, reference):
        clean = reference.strip().lstrip("@")
        if not clean or clean == "--":
            raise ValueError("A Twitch user is required.")
        if clean.isdigit():
            return clean
        user = helix.get_user(clean, token)
        user_id = str(user.get("id", ""))
        if not user_id:
            raise ValueError(f'Twitch user "{clean}" was not found.')
        return user_id

    def prepare_automation_write(self, method, *args, cancellation=None, expected_broadcaster_id=None, **kwargs):
        """Capture identity before dispatch; the worker never selects a new account."""
        broadcaster, token, broadcaster_current = self._automation_read_identity()
        if broadcaster != token.user_id:
            raise ValueError("Twitch broadcaster identity is changing. Wait for Twitch to reconnect.")
        if expected_broadcaster_id is not None and broadcaster != expected_broadcaster_id:
            raise AdWriteRejected("Twitch broadcaster changed before the ad request.")
        helix = self.helix
        chat = method in {"send_message", "send_pinned_message"}
        as_bot = method == "send_pinned_message" or kwargs.get("as_bot", True)
        uses_bot, sender = self._selected_chat_identity() if chat and as_bot else (False, token)
        bot = self.bot_auth if uses_bot else None
        bot_generation = bot.session_generation if bot is not None else None
        if chat and (not self.broadcaster_user_id or self.state is not TwitchConnectionState.CONNECTED):
            raise ValueError("Connect to Twitch before sending a message.")
        if method in {"moderate_user", "send_shoutout"} and not self.broadcaster_user_id:
            raise ValueError("Connect your Twitch account before using this action.")

        def current():
            return (
                broadcaster_current()
                and self.helix is helix
                and (not chat or self.state is TwitchConnectionState.CONNECTED)
                and (bot is None or (
                    self.bot_auth is bot and bot.session_generation == bot_generation
                    and bot.token is not None and bot.token.user_id == sender.user_id
                ))
            )

        def check():
            if not current() or (cancellation is not None and cancellation.cancelled):
                raise AdWriteRejected("Twitch write cancelled or account changed before it was sent.")

        def work():
            check()
            if chat:
                errors = []
                sent, message_id = self._send_chat_message_request(
                    args[0], sender, recover_bot=uses_bot,
                    error_label="Could not send Twitch message", broadcaster_id=broadcaster,
                    on_error=errors.append, before_send=check, recovery_auth=bot, helix=helix,
                )
                if not sent:
                    detail = errors[0] if errors else "Twitch send failed."
                    raise ValueError(f"{detail} Check Twitch before retrying if the outcome is unknown.")
                if method == "send_message":
                    return True
                if not message_id:
                    raise ValueError("Twitch sent the message without a message ID; it could not be pinned.")
                check()
                try:
                    helix.pin_chat_message(broadcaster, token.user_id, message_id, token)
                except (HTTPError, OSError, ValueError) as error:
                    raise ValueError(f"Message sent; pin could not be verified: {error}") from error
                return True, True
            if method == "update_stream_title":
                return helix.update_channel_information(broadcaster, {"title": args[0]}, token)
            if method == "update_stream_category":
                return self._update_stream_category(helix, broadcaster, token, args[0], check)
            if method == "update_redemption_status":
                return helix.update_redemption_status(broadcaster, *args, token)
            if method in {"send_shoutout", "moderate_user"}:
                if method == "send_shoutout" and "moderator:manage:shoutouts" not in token.scopes:
                    raise ValueError("Twitch permission moderator:manage:shoutouts is required.")
                target = self._resolve_user_id(helix, token, args[-1])
                check()
                if method == "send_shoutout":
                    helix.send_shoutout(broadcaster, target, token.user_id, token)
                    return target
                self._apply_moderation(helix, broadcaster, token, args[0], target, **kwargs)
                return True
            if method in {"run_commercial", "snooze_next_ad"}:
                scope = "channel:edit:commercial" if method == "run_commercial" else "channel:manage:ads"
                if scope not in token.scopes:
                    raise AdWriteRejected(f"Reconnect Twitch to grant the required permission: {scope}.")
                if method == "run_commercial":
                    return helix.start_commercial(broadcaster, min(max(int(args[0]), 30), 180), token)
                return helix.snooze_ad(broadcaster, token)
            raise ValueError("Unsupported prepared Twitch write.")

        return work, current

    def resolve_user(self, reference: str) -> dict:
        clean = self._clean_user_reference(reference)
        _broadcaster_id, token = self._broadcaster_credentials()
        return self._read_user(self.helix, token, clean)

    @staticmethod
    def _read_user(helix, token, clean: str) -> dict:
        return helix.get_user_by_id(clean, token) if clean.isdigit() else helix.get_user(clean, token)

    @staticmethod
    def _clean_user_reference(reference: str) -> str:
        clean = reference.strip().lstrip("@")
        if not clean or clean == "--":
            raise ValueError("A Twitch user is required.")
        return clean

    def prepare_resolve_user(self, reference: str):
        clean = self._clean_user_reference(reference)
        _broadcaster_id, token, current = self._automation_read_identity()
        return partial(self._read_user, self.helix, token, clean), current

    def get_account_profile(self, token: TwitchToken) -> dict:
        """Load the Twitch identity represented by an existing account token."""

        if not token.user_id:
            raise ValueError("The Twitch account identity is unavailable.")
        return self.helix.get_user_by_id(token.user_id, token)

    def get_user_clips(
        self,
        target_reference: str,
        *,
        featured_only: bool = False,
    ) -> list[dict]:
        read, _ = self.prepare_user_clips(target_reference, featured_only=featured_only)
        return read()

    def prepare_user_clips(self, reference: str, *, featured_only: bool = False):
        clean = self._clean_user_reference(reference)
        _broadcaster_id, token, current = self._automation_read_identity()
        helix = self.helix

        def read():
            user_id = clean if clean.isdigit() else str(helix.get_user(clean, token).get("id", ""))
            if not user_id:
                raise ValueError(f'Twitch user "{clean}" was not found.')
            return helix.get_clips(user_id, token, featured_only=featured_only)

        return read, current

    def get_user_information(self, target_reference: str) -> tuple[dict, dict]:
        """Return authoritative Twitch user and channel metadata for one target."""
        read, _ = self.prepare_user_information(target_reference)
        return read()

    def prepare_user_information(self, reference: str):
        clean = self._clean_user_reference(reference)
        _broadcaster_id, token, current = self._automation_read_identity()
        helix = self.helix
        lookup = self._read_user

        def read():
            user = lookup(helix, token, clean)
            user_id = str(user.get("id", "")).strip()
            if not user_id:
                raise ValueError("Twitch returned invalid user information.")
            channel = helix.get_channel_information(user_id, token)
            if channel is None:
                raise ValueError("Twitch channel information was not found.")
            return user, channel

        return read, current

    def get_stream_information(self) -> dict | None:
        broadcaster_id, token = self._broadcaster_credentials()
        return self.helix.get_stream_information(broadcaster_id, token)

    def prepare_stream_information(self):
        broadcaster_id, token, current = self._automation_read_identity()
        return partial(self.helix.get_stream_information, broadcaster_id, token), current

    def _automation_read_identity(self):
        """Capture one broadcaster identity for every request in a read task."""
        auth = self.auth
        auth_generation = auth.session_generation if auth is not None else None
        connection_generation = self._chat_connection_generation
        channel = self.broadcaster_user_id
        token = auth.token if auth is not None else None
        broadcaster_id = channel or (token.user_id if token is not None else "")
        if token is None or not broadcaster_id:
            raise ValueError("Sign in with your channel account first.")
        token_user_id = token.user_id

        def is_current():
            return (
                self.auth is auth
                and auth.session_generation == auth_generation
                and self._chat_connection_generation == connection_generation
                and self.broadcaster_user_id == channel
                and auth.token is not None
                and auth.token.user_id == token_user_id
            )

        return broadcaster_id, token, is_current

    def get_followed_live_channels(self) -> list[dict]:
        token = self.auth.token if self.auth is not None else None
        if token is None or not token.user_id:
            raise PermissionError(
                "Connect Twitch to find channels to raid."
            )
        if "user:read:follows" not in set(token.scopes):
            raise PermissionError(
                "Additional Twitch permission is required to view followed "
                "live channels. Reauthorize the Main / Broadcaster Account."
            )
        return self.helix.get_followed_streams(token.user_id, token)

    def get_channel_information(self) -> dict | None:
        broadcaster_id, token = self._broadcaster_credentials()
        return self.helix.get_channel_information(broadcaster_id, token)

    def get_follow_relationship(self, user_id: str) -> dict | None:
        read, _ = self.prepare_follow_relationship(user_id)
        return read()

    def prepare_follow_relationship(self, user_id: str):
        broadcaster_id, token, current = self._automation_read_identity()
        if "moderator:read:followers" not in set(token.scopes):
            raise PermissionError(
                "Follow information requires the moderator:read:followers permission."
            )
        return partial(self.helix.get_follow_relationship, broadcaster_id, user_id, token), current

    def channel_display_name(self) -> str:
        return self.broadcaster_display_name or self.channel or "the channel"

    def moderate_user(
        self,
        action: str,
        user_id: str,
        *,
        message_id: str = "",
        duration: int | None = None,
        reason: str = "",
    ) -> bool:
        """Apply a moderation action using the signed-in Twitch identity."""
        token = self.auth.token if self.auth is not None else None
        if token is None or not token.user_id or not self.broadcaster_user_id:
            self._report_error(
                "Connect your Twitch account before moderating chat.",
                change_state=False,
            )
            return False
        try:
            self._apply_moderation(self.helix, self.broadcaster_user_id, token, action, user_id,
                                   message_id=message_id, duration=duration, reason=reason)
        except (HTTPError, URLError, OSError, ValueError) as error:
            self._report_error(
                f"Twitch moderation failed: {error}",
                change_state=False,
            )
            return False
        Logger.info(
            f'Twitch moderation action "{action}" completed for user {user_id}.',
            source="TWITCH",
        )
        return True

    @staticmethod
    def _apply_moderation(helix, broadcaster, token, action, user_id, *, message_id="", duration=None, reason=""):
        if action in {"timeout", "ban"}:
            helix.ban_user(broadcaster, token.user_id, user_id, token,
                           duration=duration if action == "timeout" else None, reason=reason)
        elif action == "unban":
            helix.unban_user(broadcaster, token.user_id, user_id, token)
        elif action == "delete_message" and message_id:
            helix.delete_chat_message(broadcaster, token.user_id, message_id, token)
        else:
            raise ValueError("Unsupported Twitch moderation action.")

    def require_scope(self, scope: str, *, broadcaster_only: bool = False):
        token = self.auth.token if self.auth is not None else None
        if token is None or not token.user_id or not self.broadcaster_user_id:
            raise PermissionError("Connect your Twitch account before using this action.")
        if scope not in set(token.scopes):
            raise PermissionError(
                f"Twitch permission {scope} is required. Reauthorize the Main / Broadcaster Account."
            )
        if broadcaster_only and token.user_id != self.broadcaster_user_id:
            raise PermissionError("This action requires the signed-in broadcaster account.")
        return token

    def manage_user_role(self, action: str, user_id: str) -> bool:
        if action not in {"mod", "unmod", "vip", "unvip"}:
            raise ValueError("Unsupported Twitch channel-role action.")
        role = "moderator" if action in {"mod", "unmod"} else "vip"
        scope = (
            "channel:manage:moderators"
            if role == "moderator"
            else "channel:manage:vips"
        )
        token = self.require_scope(scope, broadcaster_only=True)
        try:
            self.general_actions.role(
                self.broadcaster_user_id,
                token,
                user_id,
                role,
                action in {"mod", "vip"},
            )
        except (HTTPError, URLError, OSError, ValueError) as error:
            self._report_error(
                f"Twitch role update failed: {error}",
                change_state=False,
            )
            return False
        return True

    def update_chat_mode(self, action: str, duration: int | None = None) -> bool:
        token = self.require_scope("moderator:manage:chat_settings")
        settings = {
            "slow": {"slow_mode": True, "slow_mode_wait_time": duration},
            "slowoff": {"slow_mode": False},
            "followers": {
                "follower_mode": True,
                "follower_mode_duration": duration,
            },
            "followersoff": {"follower_mode": False},
            "subscribers": {"subscriber_mode": True},
            "subscribersoff": {"subscriber_mode": False},
            "emoteonly": {"emote_mode": True},
            "emoteonlyoff": {"emote_mode": False},
            "uniquechat": {"unique_chat_mode": True},
            "uniquechatoff": {"unique_chat_mode": False},
        }.get(action)
        if settings is None:
            raise ValueError("Unsupported Twitch chat-mode action.")
        try:
            self.general_actions.chat_settings(
                self.broadcaster_user_id,
                token,
                settings,
            )
        except (HTTPError, URLError, OSError, ValueError) as error:
            self._report_error(
                f"Twitch chat-mode update failed: {error}",
                change_state=False,
            )
            return False
        return True

    def start_raid(self, target_user_id: str) -> datetime | None:
        token = self.require_scope("channel:manage:raids", broadcaster_only=True)
        try:
            return self.request_raid(target_user_id, token.user_id, token)
        except (HTTPError, URLError, OSError, ValueError) as error:
            self._report_error(
                f"Twitch raid start failed: {error}",
                change_state=False,
            )
            return None

    def cancel_raid(self) -> bool:
        token = self.require_scope("channel:manage:raids", broadcaster_only=True)
        try:
            self.request_raid_cancel(token.user_id, token)
        except (HTTPError, URLError, OSError, ValueError) as error:
            self._report_error(
                f"Twitch raid cancellation failed: {error}",
                change_state=False,
            )
            return False
        return True

    def request_raid(self, target_id, broadcaster, token, *, cancellation=None, automation_target=None):
        if not target_id or target_id == broadcaster:
            raise TwitchActionError("Choose a different Twitch channel to raid.")
        with self._raid_lock:
            if broadcaster in self._raid_busy or self._pending_raids.get(broadcaster, ("", 0))[1] > monotonic():
                raise TwitchActionError("An outgoing raid is already pending. Check Twitch before trying another.")
            self._raid_busy.add(broadcaster)
            self._pending_raids[broadcaster] = (target_id, float("inf"))
        try:
            def start():
                timestamp = self.helix.start_raid(broadcaster, target_id, token)
                if not isinstance(timestamp, datetime) or timestamp.tzinfo is None:
                    raise ValueError("Twitch did not confirm the raid start time.")
                return timestamp

            try:
                created_at = self.general_actions._write(broadcaster, token, start, cancellation)
            except TwitchActionError as error:
                with self._raid_lock:
                    if broadcaster in self._pending_raids:
                        if error.status in {"unknown", "unverified", "http_409"}:
                            self._pending_raids[broadcaster] = (target_id, monotonic() + RAID_COUNTDOWN_SECONDS)
                        else:
                            self._pending_raids.pop(broadcaster)
                raise
            with self._raid_lock:
                if broadcaster not in self._pending_raids:
                    raise TwitchActionError("Twitch accepted the raid, but the pending countdown is no longer active.", "unverified")
                self._pending_raids[broadcaster] = (target_id, monotonic() + RAID_COUNTDOWN_SECONDS)
        finally:
            with self._raid_lock:
                self._raid_busy.discard(broadcaster)
                if self._pending_raids.get(broadcaster, ("", 0))[1] == float("inf"):
                    self._pending_raids[broadcaster] = (target_id, monotonic() + RAID_COUNTDOWN_SECONDS)
        if automation_target is not None:
            Events.emit("twitch_automation_raid_started", event=OutgoingRaidStartedEvent(
                started_at=created_at, countdown_seconds=RAID_COUNTDOWN_SECONDS,
                source_id=broadcaster, source_login=token.login,
                source_name=self.broadcaster_display_name,
                target_id=target_id, target_login=str(automation_target.get("login", "")),
                target_name=str(automation_target.get("display_name", "")), viewers=0,
            ))
        return created_at

    def request_raid_cancel(self, broadcaster, token, *, cancellation=None, automation=False):
        with self._raid_lock:
            if broadcaster in self._raid_busy:
                raise TwitchActionError("Wait for the current Twitch raid request to finish.")
            if automation and self._pending_raids.get(broadcaster, ("", 0))[1] <= monotonic():
                raise TwitchActionError("There is no eligible pending outgoing raid tracked by Hub.")
            self._raid_busy.add(broadcaster)
        try:
            try:
                self.general_actions._write(
                    broadcaster, token, lambda: self.helix.cancel_raid(broadcaster, token), cancellation,
                )
            except TwitchActionError as error:
                if error.status == "http_404":
                    with self._raid_lock:
                        self._pending_raids.pop(broadcaster, None)
                raise
            with self._raid_lock:
                self._pending_raids.pop(broadcaster, None)
            Events.emit("twitch_raid_cancelled", broadcaster_id=broadcaster)
        finally:
            with self._raid_lock:
                self._raid_busy.discard(broadcaster)

    def send_announcement(self, message: str) -> bool:
        token = self.require_scope("moderator:manage:announcements")
        try:
            self.general_actions.announcement(
                self.broadcaster_user_id,
                token,
                message,
            )
        except (HTTPError, URLError, OSError, ValueError) as error:
            self._report_error(f"Twitch announcement failed: {error}", change_state=False)
            return False
        return True

    def send_shoutout(self, target_reference: str) -> str:
        """Resolve a Twitch user and send one real Helix shoutout."""
        token = self.require_scope("moderator:manage:shoutouts")
        target_user_id = self.resolve_user_id(target_reference)
        self.helix.send_shoutout(
            self.broadcaster_user_id,
            target_user_id,
            token.user_id,
            token,
        )
        return target_user_id

    def execute_slash_action(
        self,
        request: TwitchSlashRequest,
    ) -> tuple[bool, str]:
        command = slash_command(request.action)
        self.require_scope(
            command.required_scope,
            broadcaster_only=request.action
            in {"mod", "unmod", "vip", "unvip", "raid", "unraid"},
        )
        user_id = ""
        target = request.user_reference
        if command.requires_user and request.action != "shoutout":
            user_id = request.user_id
            if not user_id:
                user = self.resolve_user(request.user_reference)
                user_id = str(user.get("id", "")) if isinstance(user, dict) else ""
            if not user_id:
                raise ValueError(
                    f"Twitch user @{request.user_reference} was not found."
                )

        if request.action in {"ban", "timeout", "unban"}:
            success = self.moderate_user(
                request.action,
                user_id,
                duration=request.duration,
                reason=request.reason,
            )
        elif request.action == "clear":
            token = self.require_scope(command.required_scope)
            try:
                self.general_actions.clear_chat(self.broadcaster_user_id, token)
                success = True
            except (HTTPError, URLError, OSError, ValueError) as error:
                self._report_error(f"Twitch chat clear failed: {error}", change_state=False)
                success = False
            target = "chat"
        elif request.action in {
            "slow",
            "slowoff",
            "followers",
            "followersoff",
            "subscribers",
            "subscribersoff",
            "emoteonly",
            "emoteonlyoff",
            "uniquechat",
            "uniquechatoff",
        }:
            success = self.update_chat_mode(request.action, request.duration)
            target = "chat"
        elif request.action in {"mod", "unmod", "vip", "unvip"}:
            success = self.manage_user_role(request.action, user_id)
        elif request.action in {"raid", "unraid"}:
            success = (
                self.start_raid(user_id) is not None
                if request.action == "raid"
                else self.cancel_raid()
            )
            target = request.user_reference or "pending raid"
        elif request.action == "announce":
            success = self.send_announcement(request.message)
            target = "chat"
        elif request.action == "shoutout":
            self.send_shoutout(request.user_reference)
            success = True
        else:
            raise ValueError("Unsupported Twitch slash action.")
        return success, target

    def disconnect(self) -> bool:
        if self.state is TwitchConnectionState.DISCONNECTED:
            return False

        previous_channel = self.channel
        self._automation_subscription_cancel.set()
        self._automation_subscription_session = ""
        self._retire_eventsub_socket("chat")
        self._retire_eventsub_socket("activity")
        self.local_listener.stop()
        self.channel = ""
        self.broadcaster_user_id = ""
        self.broadcaster_display_name = ""
        self.badge_urls.clear()
        self._cheermote_load_generation += 1
        self.cheermote_assets.clear()
        self._set_transport_health(
            chat=TwitchConnectionState.DISCONNECTED,
            eventsub=TwitchConnectionState.DISCONNECTED,
            chat_accounts=self._selected_chat_accounts(),
        )
        self._set_state(TwitchConnectionState.DISCONNECTED)
        Logger.info(
            f'Disconnected from Twitch channel "{previous_channel}".',
            source="TWITCH",
        )
        return True

    def simulate_message(self, username: str, text: str) -> bool:
        if self.state is not TwitchConnectionState.CONNECTED:
            self._report_error(
                "Connect to a Twitch channel before simulating chat.",
                change_state=False,
            )
            return False

        clean_username = username.strip()
        clean_text = text.strip()

        if not clean_username or not clean_text:
            self._report_error(
                "A username and chat message are required.",
                change_state=False,
            )
            return False

        payload = create_chat_notification(
            channel=self.channel,
            username=clean_username,
            text=clean_text,
            user_id=simulated_user_id(clean_username),
        )
        try:
            status = send_signed_eventsub_request(
                url=self.listener_url,
                secret=self.eventsub_secret,
                payload=payload,
            )
        except (OSError, URLError) as error:
            self._report_error(
                f"Local EventSub simulation failed: {error}",
                change_state=False,
            )
            return False

        return status in (200, 202, 204)

    def simulate_event(
        self,
        subscription_type: str,
        version: str,
        payload: dict,
    ) -> bool:
        if self.state is not TwitchConnectionState.CONNECTED:
            self._report_error(
                "Connect to a Twitch channel before simulating events.",
                change_state=False,
            )
            return False

        if not subscription_type.strip() or not version.strip():
            self._report_error(
                "An EventSub type and version are required.",
                change_state=False,
            )
            return False

        try:
            status = send_signed_eventsub_request(
                url=self.listener_url,
                secret=self.eventsub_secret,
                payload=payload,
                subscription_type=subscription_type.strip(),
                version=version.strip(),
            )
        except (OSError, URLError) as error:
            self._report_error(
                f"Local EventSub simulation failed: {error}",
                change_state=False,
            )
            return False

        return status in (200, 202, 204)

    def _receive_chat_message(self, chat_message: TwitchMessage) -> None:
        # Chat content is intentionally not written to application logs. The
        # message remains transient for live UI and runtime trigger consumers.
        Logger.debug("Twitch chat message received.", source="TWITCH")
        Events.emit(
            "twitch_message_received",
            chat_message=chat_message,
        )

    def _receive_revocation(self, status: str) -> None:
        self._report_error(
            f"EventSub subscription revoked: {status}.",
        )

    @staticmethod
    def _receive_diagnostic(diagnostic: TwitchEventDiagnostic) -> None:
        Events.emit("twitch_event_received", diagnostic=diagnostic)

    @staticmethod
    def _receive_notification(
        subscription_type: str,
        payload: dict,
    ) -> None:
        Events.emit(
            "twitch_notification_received",
            subscription_type=subscription_type,
            payload=payload,
        )
        event = payload.get("event")
        if not isinstance(event, dict) or subscription_type == "channel.chat.message":
            return
        notice = TwitchService._make_chat_notice(subscription_type, event)
        if notice is not None:
            Events.emit("twitch_notice_received", notice=notice)

    @staticmethod
    def _make_chat_notice(
        subscription_type: str,
        event: dict,
    ) -> TwitchChatNotice | None:
        now = datetime.now(timezone.utc)
        if subscription_type == "channel.chat.clear":
            return TwitchChatNotice("clear", "Chat was cleared by a moderator.", now)
        if subscription_type == "channel.chat.clear_user_messages":
            login = str(event.get("target_user_login", "a user"))
            return TwitchChatNotice(
                "clear_user",
                f"Messages from {login} were cleared.",
                now,
                target_user_id=str(event.get("target_user_id", "")),
                target_user_login=login,
            )
        if subscription_type == "channel.chat.message_delete":
            login = str(event.get("target_user_login", "a user"))
            return TwitchChatNotice(
                "delete",
                f"A message from {login} was deleted.",
                now,
                target_message_id=str(event.get("message_id", "")),
                target_user_id=str(event.get("target_user_id", "")),
                target_user_login=login,
            )
        if subscription_type == "channel.chat.notification":
            notice_type = str(event.get("notice_type", "notification"))
            system_message = str(event.get("system_message", "")).strip()
            chatter = str(event.get("chatter_user_name", "Someone"))
            text = system_message or f"{chatter}: {notice_type.replace('_', ' ')}"
            return TwitchChatNotice(notice_type, text, now)
        return None

    def _dispatch_bus_event(self, twitch_event: TwitchEvent) -> None:
        if (
            twitch_event.subscription_type == "channel.raid"
            and twitch_event.transport is TwitchEventTransport.WEBSOCKET
        ):
            event = twitch_event.payload.get("event")
            if isinstance(event, dict):
                broadcaster = event.get("from_broadcaster_user_id")
                target = event.get("to_broadcaster_user_id")
                if isinstance(broadcaster, str) and isinstance(target, str):
                    with self._raid_lock:
                        if self._pending_raids.get(broadcaster, ("", 0))[0] == target:
                            self._pending_raids.pop(broadcaster)
        self._publish_bus_event(twitch_event)

    @staticmethod
    def _publish_bus_event(twitch_event: TwitchEvent) -> None:
        Events.emit("twitch_event", twitch_event=twitch_event)
        Events.emit(
            f"twitch_event.{twitch_event.subscription_type}",
            twitch_event=twitch_event,
        )

    def _set_state(self, state: TwitchConnectionState) -> None:
        if self.state is state:
            return
        self._chat_connection_generation += 1
        self.state = state
        Events.emit(
            "twitch_status_changed",
            state=state,
            channel=self.channel,
        )

    def _selected_chat_accounts(self) -> frozenset[str]:
        broadcaster = self.auth.token if self.auth is not None else None
        bot = self.bot_auth.token if self.bot_auth is not None else None
        accounts = set()
        if broadcaster is not None and broadcaster.user_id:
            accounts.add("main")
        if (
            bot is not None
            and bot.user_id
            and (broadcaster is None or bot.user_id != broadcaster.user_id)
        ):
            accounts.add("bot")
        return frozenset(accounts)

    def _set_transport_health(
        self,
        *,
        chat: TwitchConnectionState | None = None,
        eventsub: TwitchConnectionState | None = None,
        chat_accounts: frozenset[str] | None = None,
    ) -> None:
        current = self._transport_health
        updated = TwitchTransportHealth(
            chat=chat or current.chat,
            eventsub=eventsub or current.eventsub,
            chat_accounts=(
                chat_accounts if chat_accounts is not None else current.chat_accounts
            ),
        )
        if updated == current:
            return
        self._transport_health = updated
        Events.emit("twitch_transport_health_changed", health=updated)

    def _report_error(
        self,
        message: str,
        change_state: bool = True,
        *,
        transport_error: bool = True,
    ) -> None:
        message = redact_secret_text(message)
        if change_state:
            if self.state is not TwitchConnectionState.ERROR:
                self._chat_connection_generation += 1
            self.state = TwitchConnectionState.ERROR
            if transport_error:
                self._set_transport_health(
                    chat=TwitchConnectionState.ERROR,
                    eventsub=TwitchConnectionState.ERROR,
                )
        Logger.error(message, source="TWITCH")
        Events.emit("twitch_error", message=message)
        if change_state:
            Events.emit(
                "twitch_status_changed",
                state=self.state,
                channel=self.channel,
            )
