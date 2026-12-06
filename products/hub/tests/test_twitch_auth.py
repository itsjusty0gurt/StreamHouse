import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError, URLError
from unittest.mock import Mock, call, patch

from products.hub.config.twitch import TWITCH_SCOPES
from products.hub.twitch.auth import TwitchAuthClient, TwitchAuthService, TwitchAuthState, TwitchToken
from products.hub.twitch.token_store import TwitchTokenStore
from products.hub.core.secret_store import SecretStore
from products.hub.core.events import Events


class TwitchTokenStoreTests(unittest.TestCase):
    def test_protected_stores_use_current_user_dpapi_scope(self) -> None:
        self.assertEqual(TwitchTokenStore.DPAPI_FLAGS, 0x1)
        self.assertEqual(SecretStore.DPAPI_FLAGS, 0x1)

    def test_generic_windows_secret_store_round_trip_is_not_plaintext(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = SecretStore(Path(directory) / "password.dat", "Test secret")

            store.save("private-password")

            self.assertEqual(store.load(), "private-password")
            self.assertNotIn(b"private-password", store.path.read_bytes())

    def test_windows_encrypted_token_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = TwitchTokenStore(Path(directory) / "token.dat")
            expected = TwitchToken(
                access_token="access",
                refresh_token="refresh",
                expires_at=123.0,
                scopes=["user:read:chat"],
                user_id="42",
                login="testbot",
            )

            store.save(expected)

            self.assertEqual(store.load(), expected)
            self.assertNotIn(b"access", store.path.read_bytes())
            store.clear()
            self.assertFalse(store.path.exists())

    def test_missing_and_corrupt_protected_values_have_no_plaintext_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            token_store = TwitchTokenStore(root / "token.dat")
            secret_store = SecretStore(root / "password.dat", "Test secret")

            self.assertIsNone(token_store.load())
            self.assertEqual(secret_store.load(), "")
            token_store.path.write_bytes(b"not-a-dpapi-token")
            secret_store.path.write_bytes(b"not-a-dpapi-secret")

            with self.assertRaises(OSError):
                token_store.load()
            with self.assertRaises(OSError):
                secret_store.load()


class TwitchAuthServiceTests(unittest.TestCase):
    def test_broadcaster_permissions_include_shoutout_management(self) -> None:
        self.assertIn("moderator:manage:shoutouts", TWITCH_SCOPES)

    def test_broadcaster_permissions_include_moderation_event_scopes(self) -> None:
        self.assertIn("channel:moderate", TWITCH_SCOPES)
        self.assertIn("moderation:read", TWITCH_SCOPES)
        self.assertIn("moderator:read:unban_requests", TWITCH_SCOPES)

    @staticmethod
    def _device_error(reason: str, description: str = "") -> HTTPError:
        payload = {"status": 400, "message": reason}
        if description:
            payload = {
                "error": reason,
                "error_description": description,
            }
        return HTTPError(
            "https://id.twitch.tv/oauth2/token",
            400,
            "Bad Request",
            {},
            io.BytesIO(json.dumps(payload).encode("utf-8")),
        )

    @staticmethod
    def _device_service(*responses):
        client = Mock()
        client.start_device_flow.return_value = {
            "user_code": "TEST-CODE",
            "verification_uri": "https://www.twitch.tv/activate",
            "interval": 1,
            "expires_in": 600,
            "device_code": "device-code",
        }
        client.exchange_device_code.side_effect = responses
        store = Mock()
        service = TwitchAuthService(client=client, store=store)
        service._cancel = Mock()
        service._cancel.wait.return_value = False
        service._cancel.is_set.return_value = False
        return service, client, store

    def test_sign_out_clears_token_and_store(self) -> None:
        store = Mock()
        service = TwitchAuthService(client=Mock(), store=store)
        service.token = TwitchToken("a", "r", 1, [])

        service.sign_out()

        self.assertIsNone(service.token)
        self.assertIs(service.state, TwitchAuthState.SIGNED_OUT)
        store.clear.assert_called_once_with()

    def test_new_optional_scopes_do_not_discard_valid_login(self) -> None:
        token = TwitchToken(
            "access",
            "refresh",
            999,
            ["user:read:chat"],
            user_id="42",
            login="testbot",
        )
        client = Mock()
        client.validate.return_value = token
        store = Mock()
        service = TwitchAuthService(client=client, store=store)

        service._validate_saved(token)

        self.assertIs(service.token, token)
        self.assertIs(service.state, TwitchAuthState.SIGNED_IN)
        store.save.assert_called_once_with(token)
        store.clear.assert_not_called()

    def test_unreadable_saved_token_is_retained_without_crashing(self) -> None:
        store = Mock()
        store.load.side_effect = OSError("unreadable")
        service = TwitchAuthService(client=Mock(), store=store)

        service.restore()

        store.clear.assert_not_called()
        self.assertIs(service.state, TwitchAuthState.ERROR)

    def test_unauthorized_recovery_refreshes_and_saves_token(self) -> None:
        old_token = TwitchToken("old", "refresh", 999, [])
        new_token = TwitchToken(
            "new",
            "new-refresh",
            9999,
            ["user:read:chat"],
            user_id="42",
            login="testbot",
        )
        client = Mock()
        client.refresh.return_value = new_token
        client.validate.return_value = new_token
        store = Mock()
        service = TwitchAuthService(client=client, store=store)
        service.token = old_token
        def run_now(function, *args):
            function(*args)
            return True

        service._run_async = run_now

        self.assertTrue(service.recover_unauthorized())

        self.assertIs(service.token, new_token)
        store.save.assert_called_once_with(new_token)
        self.assertFalse(service.recover_unauthorized())

    def test_synchronous_recovery_rejects_a_different_account_identity(self) -> None:
        old_token = TwitchToken(
            "old", "refresh", 999, [], user_id="bot-1", login="testbot"
        )
        wrong_account = TwitchToken(
            "new", "new-refresh", 9999, [], user_id="other-1", login="otherbot"
        )
        client = Mock()
        client.refresh.return_value = wrong_account
        client.validate.return_value = wrong_account
        store = Mock()
        service = TwitchAuthService(
            client=client,
            store=store,
            account_label="Bot account",
        )
        service.token = old_token
        service.state = TwitchAuthState.SIGNED_IN

        self.assertIsNone(service.recover_unauthorized_and_wait(old_token))

        self.assertIsNone(service.token)
        self.assertIs(service.state, TwitchAuthState.ERROR)
        store.save.assert_not_called()
        store.clear.assert_not_called()

    def test_maintenance_validation_is_not_an_auth_state_transition(self) -> None:
        token = TwitchToken(
            "access", "refresh", 9_999_999_999, [], user_id="42", login="channel"
        )
        client = Mock()
        client.validate.return_value = token
        store = Mock()
        service = TwitchAuthService(client=client, store=store)
        service.token = token
        service.state = TwitchAuthState.SIGNED_IN

        with patch.object(Events, "emit") as emit, patch("products.hub.twitch.auth.Logger.info") as info:
            service._maintain_token(token)

        info.assert_not_called()
        client.refresh.assert_not_called()
        store.save.assert_called_once_with(token)
        emit.assert_called_once_with(
            "twitch_token_validated", account="Twitch", token=token
        )
        self.assertIs(service.state, TwitchAuthState.SIGNED_IN)

    def test_maintenance_refresh_saves_token_without_auth_transition(self) -> None:
        old = TwitchToken("old", "refresh", 1, [], login="channel")
        new = TwitchToken(
            "new", "new-refresh", 9_999_999_999, [], user_id="42", login="channel"
        )
        client = Mock()
        client.refresh.return_value = new
        client.validate.return_value = new
        store = Mock()
        service = TwitchAuthService(client=client, store=store)
        service.token = old
        service.state = TwitchAuthState.SIGNED_IN

        with patch.object(Events, "emit") as emit:
            service._maintain_token(old)

        self.assertIs(service.token, new)
        store.save.assert_called_once_with(new)
        emit.assert_called_once_with(
            "twitch_token_refreshed", account="Twitch", token=new
        )

    def test_credential_diagnostics_record_renewal_and_later_restore_by_role(self) -> None:
        for role, event_name in (("broadcaster", "twitch_auth_changed"), ("bot", "twitch_bot_auth_changed")):
            with self.subTest(role=role):
                old = TwitchToken("synthetic-old", "synthetic-grant", 1, [])
                new = TwitchToken("synthetic-new", "synthetic-rotated", 9_999_999_999, [])
                client = Mock()
                client.refresh.return_value = client.validate.return_value = new
                store = Mock()
                store.load.return_value = new
                service = TwitchAuthService(client, store, scopes=(), event_name=event_name)
                service.token = old
                with patch("products.hub.twitch.auth.Logger.info") as info:
                    service._maintain_token(old)
                    restarted = TwitchAuthService(client, store, scopes=(), event_name=event_name)
                    with patch.object(restarted, "_run_async", side_effect=lambda fn, *args: fn(*args)):
                        restarted.restore()
                client.refresh.assert_called_once_with(old)
                self.assertEqual(store.save.call_args_list, [call(new), call(new)])
                self.assertEqual(info.call_args_list, [
                    call(f"Twitch token renewal ({role}): renewed credentials validated and saved.", source="TWITCH"),
                    call(f"Twitch saved credential restoration ({role}): existing credentials validated and saved; no renewal.", source="TWITCH"),
                ])

    def test_credential_diagnostics_distinguish_recovery_failure_stages(self) -> None:
        for stage, expected in (
            ("refresh", "refresh request did not authorize the session; reauthorization required"),
            ("validate", "replacement validation did not authorize the session; reauthorization required"),
            ("save", "replacement validated; save failed"),
            ("stale", None),
            ("success", "renewed credentials validated and saved"),
        ):
            with self.subTest(stage=stage):
                old = TwitchToken("synthetic-old", "synthetic-grant", 1, [])
                new = TwitchToken("synthetic-new", "synthetic-rotated", 99, [])
                client, store = Mock(), Mock()
                client.refresh.return_value = client.validate.return_value = new
                service = TwitchAuthService(client, store)
                service.token = old
                if stage in ("refresh", "validate"):
                    getattr(client, stage).side_effect = HTTPError(
                        "https://example.invalid/", 401, "synthetic sensitive response", {}, None,
                    )
                elif stage == "save":
                    store.save.side_effect = OSError("synthetic sensitive storage detail")
                elif stage == "stale":
                    def validate_then_sign_out(token):
                        service.sign_out()
                        return token
                    client.validate.side_effect = validate_then_sign_out
                with patch("products.hub.twitch.auth.Logger.info") as info:
                    result = service.recover_unauthorized_and_wait(old)
                self.assertIs(result, new if stage == "success" else None)
                if expected is None:
                    info.assert_not_called()
                    store.save.assert_not_called()
                else:
                    info.assert_called_once_with(f"Twitch authorization recovery (broadcaster): {expected}.", source="TWITCH")

    def test_credential_diagnostics_do_not_call_a_saved_pending_replacement_validated(self) -> None:
        old = TwitchToken("synthetic-old", "synthetic-grant", 1, [], user_id="test-id")
        new = TwitchToken("synthetic-new", "synthetic-rotated", 99, [], user_id="test-id")
        client, store = Mock(), Mock()
        client.refresh.return_value = new
        client.validate.side_effect = [URLError("synthetic transport detail"), new]
        service = TwitchAuthService(client, store, scopes=(), event_name="twitch_bot_auth_changed")
        service.token = old
        with patch("products.hub.twitch.auth.Logger.info") as info:
            service._maintain_token(old)
            self.assertIsNone(service.token)
            service._validate_saved(new)
        self.assertIs(service.token, new)
        self.assertEqual(info.call_args_list, [
            call("Twitch token renewal (bot): replacement received and saved; validation deferred.", source="TWITCH"),
            call("Twitch pending credential retry (bot): existing credentials validated and saved; no renewal.", source="TWITCH"),
        ])

    def test_duplicate_signed_in_state_is_idempotent(self) -> None:
        service = TwitchAuthService(client=Mock(), store=Mock())
        service.state = TwitchAuthState.SIGNED_IN

        with patch.object(Events, "emit") as emit:
            service._set_state(TwitchAuthState.SIGNED_IN, "channel")

        emit.assert_not_called()

    def test_maintenance_and_unauthorized_recovery_cannot_overlap(self) -> None:
        token = TwitchToken(
            "access", "refresh", 9_999_999_999, [], user_id="42", login="channel"
        )
        service = TwitchAuthService(client=Mock(), store=Mock())
        service.token = token
        service._worker = Mock()
        service._worker.is_alive.return_value = True

        service.maintain()

        self.assertFalse(service.recover_unauthorized())
        self.assertEqual(service._last_unauthorized_recovery, 0.0)

    def test_maintenance_and_waiting_401_recovery_share_one_refresh(self) -> None:
        old = TwitchToken(
            "old", "refresh", 1, [], user_id="bot-1", login="testbot"
        )
        refreshed = TwitchToken(
            "new", "refresh-2", 9_999_999_999, [],
            user_id="bot-1", login="testbot",
        )
        refresh_started = threading.Event()
        allow_refresh = threading.Event()
        client = Mock()

        def refresh(_token):
            refresh_started.set()
            self.assertTrue(allow_refresh.wait(timeout=2))
            return refreshed

        client.refresh.side_effect = refresh
        client.validate.return_value = refreshed
        service = TwitchAuthService(client=client, store=Mock())
        service.token = old
        service.state = TwitchAuthState.SIGNED_IN
        recovery_results: list[TwitchToken | None] = []
        maintenance = threading.Thread(target=service._maintain_token, args=(old,))
        recovery = threading.Thread(
            target=lambda: recovery_results.append(
                service.recover_unauthorized_and_wait(old)
            )
        )

        maintenance.start()
        self.assertTrue(refresh_started.wait(timeout=2))
        recovery.start()
        allow_refresh.set()
        maintenance.join(timeout=2)
        recovery.join(timeout=2)

        self.assertFalse(maintenance.is_alive())
        self.assertFalse(recovery.is_alive())
        client.refresh.assert_called_once_with(old)
        self.assertEqual(recovery_results, [refreshed])
        self.assertIs(service.token, refreshed)

    def test_maintenance_failure_keeps_technical_detail_out_of_auth_state(self) -> None:
        token = TwitchToken("access", "refresh", 1, [], login="channel")
        client = Mock()
        client.refresh.side_effect = OSError("socket failed at private endpoint")
        service = TwitchAuthService(client=client, store=Mock())
        service.token = token
        service.state = TwitchAuthState.SIGNED_IN

        with patch.object(Events, "emit") as emit:
            service._maintain_token(token)

        self.assertIs(service.state, TwitchAuthState.UNAVAILABLE)
        self.assertEqual(
            emit.call_args.kwargs["detail"],
            "Twitch sign-in is temporarily unavailable. Hub will retry automatically.",
        )
        service.store.clear.assert_not_called()

    @staticmethod
    def _run_now(function, *args):
        function(*args)
        return True

    def test_startup_retries_transient_validation_without_deleting_saved_token(self) -> None:
        for error in (
            URLError("offline"),
            TimeoutError(),
            HTTPError(None, 503, "Unavailable", {}, None),
            HTTPError(None, 429, "Rate limited", {}, None),
            KeyError("missing response field"),
        ):
            with self.subTest(error=type(error).__name__, status=getattr(error, "code", None)):
                token = TwitchToken("fixture-access", "fixture-refresh", 9_999_999_999, [])
                client, store = Mock(), Mock()
                client.validate.side_effect = [error, token]
                store.load.return_value = token
                service = TwitchAuthService(client=client, store=store)
                service._run_async = self._run_now

                service.restore()
                self.assertIs(service.state, TwitchAuthState.UNAVAILABLE)
                self.assertIsNone(service.token)
                store.save.assert_not_called()
                store.clear.assert_not_called()

                service.maintain()
                self.assertIs(service.state, TwitchAuthState.SIGNED_IN)
                self.assertIs(service.token, token)
                store.save.assert_called_once_with(token)
                store.clear.assert_not_called()

    def test_temporary_maintenance_failure_keeps_valid_session_and_retries(self) -> None:
        token = TwitchToken("fixture-access", "fixture-refresh", 9_999_999_999, [])
        client, store = Mock(), Mock()
        client.validate.side_effect = [HTTPError(None, 502, "Bad gateway", {}, None), token]
        service = TwitchAuthService(client=client, store=store)
        service.token, service.state = token, TwitchAuthState.SIGNED_IN
        service._run_async = self._run_now

        service.maintain()
        self.assertIs(service.state, TwitchAuthState.SIGNED_IN)
        self.assertIs(service.token, token)
        store.save.assert_not_called()

        service.maintain()
        store.save.assert_called_once_with(token)
        store.clear.assert_not_called()

    def test_refresh_rotation_survives_validation_outage_and_restart(self) -> None:
        old = TwitchToken("old", "old-refresh", 1, [], user_id="42")
        rotated = TwitchToken("new", "new-refresh", 9_999_999_999, [], user_id="42")
        with tempfile.TemporaryDirectory() as directory:
            store = TwitchTokenStore(Path(directory) / "token.dat")
            store.save(old)
            client = Mock()
            client.validate.side_effect = [
                HTTPError(None, 401, "Expired", {}, None),
                HTTPError(None, 503, "Unavailable", {}, None),
            ]
            client.refresh.return_value = rotated
            service = TwitchAuthService(client=client, store=store)
            service._run_async = self._run_now
            service.restore()

            self.assertIs(service.state, TwitchAuthState.UNAVAILABLE)
            self.assertIsNone(service.token)
            self.assertEqual(store.load(), rotated)

            recovered_client = Mock()
            recovered_client.validate.side_effect = lambda token: token
            restarted = TwitchAuthService(client=recovered_client, store=store)
            restarted._run_async = self._run_now
            restarted.restore()
            self.assertIs(restarted.state, TwitchAuthState.SIGNED_IN)
            self.assertEqual(restarted.token, rotated)
            recovered_client.refresh.assert_not_called()

    def test_confirmed_refresh_rejection_is_not_transient_and_does_not_delete(self) -> None:
        for body, state in (
            ("Invalid refresh token", TwitchAuthState.ERROR),
            ("Unexpected upstream response", TwitchAuthState.UNAVAILABLE),
        ):
            with self.subTest(body=body):
                token = TwitchToken("fixture-access", "fixture-refresh", 1, [])
                store, client = Mock(), TwitchAuthClient()
                service = TwitchAuthService(client=client, store=store)
                service.token, service.state = token, TwitchAuthState.SIGNED_IN
                with patch.object(client, "_request_json", side_effect=self._device_error(body)):
                    service._maintain_token(token)
                self.assertIs(service.state, state)
                self.assertIsNone(service.token)
                store.save.assert_not_called()
                store.clear.assert_not_called()

    def test_rejected_active_token_is_suspended_on_transient_renewal_failure(self) -> None:
        token = TwitchToken("fixture-access", "fixture-refresh", 9_999_999_999, [])
        renewed = TwitchToken("new", "new-refresh", 9_999_999_999, [])
        client, store = Mock(), Mock()
        client.validate.side_effect = [
            HTTPError(None, 401, "Invalid access token", {}, None),
            HTTPError(None, 401, "Invalid access token", {}, None),
            renewed,
        ]
        client.refresh.side_effect = [TimeoutError(), renewed]
        service = TwitchAuthService(client=client, store=store)
        service.token, service.state = token, TwitchAuthState.SIGNED_IN
        service._run_async = self._run_now

        service.maintain()
        self.assertIs(service.state, TwitchAuthState.UNAVAILABLE)
        self.assertIsNone(service.token)
        service.maintain()
        self.assertIs(service.token, renewed)
        self.assertIs(service.state, TwitchAuthState.SIGNED_IN)
        store.save.assert_called_once_with(renewed)
        store.clear.assert_not_called()

    def test_late_startup_failure_after_sign_out_cannot_queue_recovery(self) -> None:
        token = TwitchToken("fixture-access", "fixture-refresh", 9_999_999_999, [])
        client, store = Mock(), Mock()
        service = TwitchAuthService(client=client, store=store)
        service._run_async = self._run_now
        store.load.return_value = token

        def sign_out_then_fail(_token):
            service.sign_out()
            raise TimeoutError()

        client.validate.side_effect = sign_out_then_fail
        service.restore()
        service.maintain()
        self.assertIs(service.state, TwitchAuthState.SIGNED_OUT)
        self.assertIsNone(service.token)
        store.clear.assert_called_once_with()
        store.save.assert_not_called()
        client.validate.assert_called_once_with(token)

    def test_late_maintenance_results_do_not_touch_replacement_or_other_account(self) -> None:
        original = TwitchToken("old", "old-refresh", 1, [], user_id="42")
        replacement = TwitchToken("replacement", "other-grant", 9_999_999_999, [], user_id="43")
        late = TwitchToken("late", "old-grant", 9_999_999_999, [], user_id="42")
        for result in (late, TimeoutError(), HTTPError(None, 401, "Revoked", {}, None)):
            with self.subTest(result_type=type(result).__name__):
                main_client, main_store, bot_store = Mock(), Mock(), Mock()
                main = TwitchAuthService(client=main_client, store=main_store)
                bot = TwitchAuthService(client=Mock(), store=bot_store, account_label="Bot")
                main.token, main.state = original, TwitchAuthState.SIGNED_IN
                bot.token, bot.state = late, TwitchAuthState.SIGNED_IN

                def replace_then_complete(_token):
                    main.sign_out()
                    main.token, main.state = replacement, TwitchAuthState.SIGNED_IN
                    main_store.save(replacement)
                    if isinstance(result, Exception):
                        raise result
                    return result

                main_client.refresh.side_effect = replace_then_complete
                main_client.validate.return_value = late
                main._maintain_token(original)
                self.assertIs(main.token, replacement)
                self.assertIs(main.state, TwitchAuthState.SIGNED_IN)
                main_store.save.assert_called_once_with(replacement)
                main_store.clear.assert_called_once_with()
                self.assertIs(bot.token, late)
                self.assertEqual(bot_store.mock_calls, [])

    def test_sign_out_during_refresh_cannot_restore_stale_credentials(self) -> None:
        old = TwitchToken("old", "refresh", 1, [], login="channel")
        new = TwitchToken(
            "new", "refresh-2", 9_999_999_999, [], user_id="42", login="channel"
        )
        store = Mock()
        service = TwitchAuthService(client=Mock(), store=store)
        service.token = old
        service.state = TwitchAuthState.SIGNED_IN

        def refresh_then_sign_out(_token):
            service.sign_out()
            return new

        service.client.refresh.side_effect = refresh_then_sign_out
        service.client.validate.return_value = new

        service._maintain_token(old)

        self.assertIsNone(service.token)
        store.save.assert_not_called()

    def test_shutdown_suppresses_late_auth_state_callbacks(self) -> None:
        service = TwitchAuthService(client=Mock(), store=Mock())

        with patch.object(Events, "emit") as emit:
            service.shutdown()
            service._set_state(TwitchAuthState.SIGNED_IN, "channel")
            service.restore()

        emit.assert_not_called()
        self.assertTrue(service._cancel.is_set())

    def test_auth_state_errors_do_not_expose_credentials(self) -> None:
        service = TwitchAuthService(client=Mock(), store=Mock())

        with patch.object(Events, "emit") as emit:
            service._set_state(
                TwitchAuthState.ERROR,
                "Request failed: Authorization: Bearer private-access-token",
            )

        detail = emit.call_args.kwargs["detail"]
        self.assertNotIn("private-access-token", detail)
        self.assertIn("<REDACTED>", detail)

    @patch("products.hub.twitch.auth.webbrowser.open")
    def test_device_flow_keeps_polling_while_authorization_is_pending(
        self,
        _open: Mock,
    ) -> None:
        token = TwitchToken("access", "refresh", 9999, [], login="testbot")
        service, client, store = self._device_service(
            self._device_error("authorization_pending"),
            token,
        )
        client.validate.return_value = token

        service._device_flow()

        self.assertIs(service.state, TwitchAuthState.SIGNED_IN)
        self.assertEqual(service._cancel.wait.call_args_list, [call(1), call(1)])
        store.save.assert_called_once_with(token)

    @patch("products.hub.twitch.auth.webbrowser.open")
    def test_device_flow_slow_down_adds_five_seconds_to_polling(
        self,
        _open: Mock,
    ) -> None:
        token = TwitchToken("access", "refresh", 9999, [], login="testbot")
        service, client, _store = self._device_service(
            self._device_error("slow_down"),
            token,
        )
        client.validate.return_value = token

        service._device_flow()

        self.assertIs(service.state, TwitchAuthState.SIGNED_IN)
        self.assertEqual(service._cancel.wait.call_args_list, [call(1), call(6)])

    @patch("products.hub.twitch.auth.webbrowser.open")
    def test_device_flow_reports_denial_immediately(self, _open: Mock) -> None:
        service, client, _store = self._device_service(
            self._device_error("access_denied")
        )
        service._set_state = Mock(wraps=service._set_state)

        service._device_flow()

        self.assertIs(service.state, TwitchAuthState.ERROR)
        self.assertEqual(client.exchange_device_code.call_count, 1)
        service._set_state.assert_called_with(
            TwitchAuthState.ERROR,
            "Twitch authorization was denied.",
        )

    @patch("products.hub.twitch.auth.webbrowser.open")
    def test_device_flow_reports_expired_code_immediately(self, _open: Mock) -> None:
        service, client, _store = self._device_service(
            self._device_error("expired_token")
        )
        service._set_state = Mock(wraps=service._set_state)

        service._device_flow()

        self.assertIs(service.state, TwitchAuthState.ERROR)
        self.assertEqual(client.exchange_device_code.call_count, 1)
        service._set_state.assert_called_with(
            TwitchAuthState.ERROR,
            "The Twitch activation code expired.",
        )


if __name__ == "__main__":
    unittest.main()
