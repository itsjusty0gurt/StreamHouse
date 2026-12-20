from __future__ import annotations

import json
import threading
import time
import webbrowser
from dataclasses import dataclass
from enum import StrEnum
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from products.hub.config.twitch import TWITCH_CLIENT_ID, TWITCH_SCOPES
from products.hub.core.events import Events
from shared.streamhouse_runtime.logger import Logger
from shared.streamhouse_runtime.redaction import redact_secret_text
from products.hub.twitch.token_store import TwitchTokenStore


class TwitchAuthState(StrEnum):
    SIGNED_OUT = "Signed out"
    WAITING = "Waiting for authorization"
    SIGNED_IN = "Signed in"
    ERROR = "Authentication error"
    UNAVAILABLE = "Authentication temporarily unavailable"


class _AuthorizationRejected(ValueError):
    """The response established that this grant cannot be used."""


_AUTH_FAILURES = (OSError, HTTPException, ValueError, KeyError, TypeError, OverflowError)


@dataclass(slots=True)
class TwitchToken:
    access_token: str
    refresh_token: str
    expires_at: float
    scopes: list[str]
    user_id: str = ""
    login: str = ""

    @classmethod
    def from_dict(cls, values: dict[str, Any]) -> TwitchToken:
        return cls(
            access_token=str(values["access_token"]),
            refresh_token=str(values["refresh_token"]),
            expires_at=float(values["expires_at"]),
            scopes=[str(scope) for scope in values.get("scopes", [])],
            user_id=str(values.get("user_id", "")),
            login=str(values.get("login", "")),
        )


class TwitchAuthClient:
    DEVICE_URL = "https://id.twitch.tv/oauth2/device"
    TOKEN_URL = "https://id.twitch.tv/oauth2/token"
    VALIDATE_URL = "https://id.twitch.tv/oauth2/validate"

    @staticmethod
    def _request_json(request: Request, timeout: float = 15) -> dict[str, Any]:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Twitch returned an invalid response.")
        return payload

    def start_device_flow(
        self,
        scopes: tuple[str, ...] = TWITCH_SCOPES,
    ) -> dict[str, Any]:
        body = urlencode(
            {"client_id": TWITCH_CLIENT_ID, "scopes": " ".join(scopes)}
        ).encode("ascii")
        return self._request_json(Request(self.DEVICE_URL, data=body, method="POST"))

    def exchange_device_code(self, device_code: str, scopes: list[str]) -> TwitchToken:
        body = urlencode(
            {
                "client_id": TWITCH_CLIENT_ID,
                "scopes": " ".join(scopes),
                "device_code": device_code,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            }
        ).encode("ascii")
        values = self._request_json(Request(self.TOKEN_URL, data=body, method="POST"))
        return TwitchToken(
            access_token=str(values["access_token"]),
            refresh_token=str(values["refresh_token"]),
            expires_at=time.time() + int(values["expires_in"]),
            scopes=[str(scope) for scope in values.get("scope", scopes)],
        )

    def validate(self, token: TwitchToken) -> TwitchToken:
        request = Request(
            self.VALIDATE_URL,
            headers={"Authorization": f"OAuth {token.access_token}"},
        )
        values = self._request_json(request)
        client_id = values["client_id"]
        user_id = values["user_id"]
        login = values["login"]
        if not all(isinstance(value, str) and value for value in (client_id, user_id, login)):
            raise ValueError("Twitch returned incomplete account validation.")
        if client_id != TWITCH_CLIENT_ID or (token.user_id and user_id != token.user_id):
            raise _AuthorizationRejected("Twitch validated a different application or user.")
        scopes = values.get("scopes", token.scopes)
        if not isinstance(scopes, list) or not all(isinstance(scope, str) for scope in scopes):
            raise ValueError("Twitch returned invalid validation scopes.")
        expires_in = int(values["expires_in"])
        if expires_in < 0:
            raise ValueError("Twitch returned invalid validation expiry.")
        expires_at = time.time() + expires_in
        token.user_id, token.login = user_id, login
        token.scopes, token.expires_at = scopes, expires_at
        return token

    def refresh(self, token: TwitchToken) -> TwitchToken:
        body = urlencode(
            {
                "client_id": TWITCH_CLIENT_ID,
                "grant_type": "refresh_token",
                "refresh_token": token.refresh_token,
            }
        ).encode("ascii")
        try:
            values = self._request_json(Request(self.TOKEN_URL, data=body, method="POST"))
        except HTTPError as error:
            if error.code == 401 or (
                error.code == 400 and self._invalid_refresh_token(error)
            ):
                raise _AuthorizationRejected("Twitch rejected the refresh grant.") from error
            raise
        access_token = values["access_token"]
        refresh_token = values["refresh_token"]
        expires_in = int(values["expires_in"])
        if (
            not isinstance(access_token, str) or not access_token
            or not isinstance(refresh_token, str) or not refresh_token
            or expires_in <= 0
        ):
            raise ValueError("Twitch returned incomplete token renewal.")
        return TwitchToken(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=time.time() + expires_in,
            scopes=[str(scope) for scope in values.get("scope", token.scopes)],
            user_id=token.user_id,
            login=token.login,
        )

    @staticmethod
    def _invalid_refresh_token(error: HTTPError) -> bool:
        try:
            payload = json.loads(error.read(4096))
        except (OSError, HTTPException, ValueError, TypeError):
            return False
        return isinstance(payload, dict) and (
            str(payload.get("message", "")).strip().casefold() == "invalid refresh token"
            or payload.get("error") == "invalid_grant"
        )


class TwitchAuthService:
    """Run Twitch's Public-client Device Code flow outside the UI thread."""

    def __init__(
        self,
        client: TwitchAuthClient | None = None,
        store: TwitchTokenStore | None = None,
        scopes: tuple[str, ...] = TWITCH_SCOPES,
        event_name: str = "twitch_auth_changed",
        account_label: str = "Twitch",
    ) -> None:
        self.client = client or TwitchAuthClient()
        self.store = store or TwitchTokenStore()
        self.scopes = tuple(scopes)
        self.event_name = event_name
        self.account_label = account_label
        self.state = TwitchAuthState.SIGNED_OUT
        self.token: TwitchToken | None = None
        self._cancel = threading.Event()
        self._worker: threading.Thread | None = None
        self._worker_lock = threading.Lock()
        self._token_refresh_lock = threading.RLock()
        # Network work never holds this lock. Only current-session state and
        # protected-store commits are serialized with sign-out/replacement.
        self._session_lock = threading.RLock()
        self._generation = 0
        self._pending_token: TwitchToken | None = None
        self._last_unauthorized_recovery = 0.0
        self._stopped = False

    def restore(self) -> None:
        with self._session_lock:
            if self._stopped or self._cancel.is_set() or self.token is not None:
                return
            try:
                token = self.store.load()
            except _AUTH_FAILURES:
                Logger.warning("Could not read saved Twitch credentials.", source="TWITCH")
                self._set_state(
                    TwitchAuthState.ERROR,
                    "Saved Twitch sign-in could not be read. Sign in again if needed.",
                )
                return
            if token is not None:
                self._run_async(self._validate_saved, token, self._generation)

    def maintain(self) -> None:
        with self._session_lock:
            if self.token is not None:
                self._run_async(self._maintain_token, self.token)
            elif self._pending_token is not None:
                self._run_async(self._validate_saved, self._pending_token, self._generation)

    @property
    def session_generation(self) -> int:
        """Identify explicit sign-in/sign-out boundaries, not token renewals."""
        return self._generation

    def missing_scopes(self, scopes: set[str] | frozenset[str]) -> set[str]:
        granted = set(self.token.scopes) if self.token is not None else set()
        return set(scopes) - granted

    def sign_in(self) -> None:
        with self._session_lock:
            if self._stopped or (self._worker and self._worker.is_alive()):
                return
            self._generation += 1
            self._cancel.clear()
            self._run_async(self._device_flow)

    def recover_unauthorized(self) -> bool:
        """Refresh once after an API 401, with a cooldown against loops."""
        with self._session_lock:
            now = time.monotonic()
            if (
                self.token is None
                or now - self._last_unauthorized_recovery < 300
                or not self._run_async(self._refresh_after_unauthorized, self.token)
            ):
                return False
            self._last_unauthorized_recovery = now
            return True

    def recover_unauthorized_and_wait(
        self,
        rejected_token: TwitchToken,
    ) -> TwitchToken | None:
        """Refresh a rejected token once and return the usable current token.

        Outgoing API operations that must retry the rejected request use this
        synchronous boundary. The lock makes concurrent 401 responses for the
        same token a single refresh: later callers reuse the token published by
        the first recovery instead of starting another refresh.
        """

        with self._token_refresh_lock:
            with self._session_lock:
                current = self.token
                if (
                    current is None or self._stopped or self._cancel.is_set()
                    or self.state is TwitchAuthState.WAITING
                ):
                    return None
                if current is not rejected_token:
                    return current if current.user_id == rejected_token.user_id else None
                generation = self._generation
            return self._check_session(
                current, current, generation, refresh_due=True, rejected=True,
            )

    def reject_unauthorized_token(self, rejected_token: TwitchToken) -> None:
        """Invalidate a token that remained unauthorized after one recovery."""

        with self._token_refresh_lock, self._session_lock:
            if self._session_is_current(self._generation, rejected_token):
                self._log_credential_outcome("authorization recovery", "retry returned 401; reauthorization required")
                self._require_authorization()

    def sign_out(self) -> None:
        with self._session_lock:
            self._generation += 1
            self._cancel.set()
            self.token = self._pending_token = None
            self._last_unauthorized_recovery = 0.0
            try:
                self.store.clear()
            except _AUTH_FAILURES:
                self._set_state(
                    TwitchAuthState.ERROR,
                    "Disconnected, but saved Twitch credentials could not be cleared safely.",
                )
                return
            self._set_state(TwitchAuthState.SIGNED_OUT, "Not signed in")

    def _run_async(self, function: Any, *args: Any) -> bool:
        with self._worker_lock:
            if self._stopped or (self._worker and self._worker.is_alive()):
                return False
            self._worker = threading.Thread(target=function, args=args, daemon=True)
            self._worker.start()
        return True

    def shutdown(self) -> None:
        """Cancel owned auth work and suppress callbacks after module stop."""

        with self._session_lock, self._worker_lock:
            self._stopped = True
            self._cancel.set()
            worker = self._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=0.25)

    def _session_is_current(self, generation: int, active: TwitchToken | None) -> bool:
        return (
            self._generation == generation and self.token is active
            and not self._cancel.is_set() and not self._stopped
        )

    def _validate_saved(self, token: TwitchToken, generation: int | None = None) -> None:
        with self._token_refresh_lock:
            self._check_session(
                token, None, self._generation if generation is None else generation,
            )

    def _maintain_token(self, token: TwitchToken) -> None:
        with self._token_refresh_lock:
            self._check_session(
                token, token, self._generation,
                refresh_due=bool(token.refresh_token) and token.expires_at <= time.time() + 900,
                maintenance=True,
            )

    def _check_session(
        self,
        token: TwitchToken,
        active: TwitchToken | None,
        generation: int,
        *,
        refresh_due: bool = False,
        rejected: bool = False,
        maintenance: bool = False,
    ) -> TwitchToken | None:
        with self._session_lock:
            if not self._session_is_current(generation, active):
                return None
        candidate = token
        stage = "existing token validation"
        try:
            if not refresh_due:
                try:
                    validated = self.client.validate(token)
                except HTTPError as error:
                    if error.code != 401:
                        raise
                    rejected = refresh_due = True
            if refresh_due:
                stage = "refresh grant check"
                if not token.refresh_token:
                    raise _AuthorizationRejected("No refresh grant is available.")
                stage = "refresh request"
                candidate = self.client.refresh(token)
                stage = "replacement validation"
                validated = self.client.validate(candidate)
            if token.user_id and validated.user_id != token.user_id:
                raise _AuthorizationRejected("Twitch validated a different user.")
        except _AUTH_FAILURES as error:
            # A rotated grant may already have consumed the old refresh token.
            # Keep the replacement from the same verified grant, but do not
            # publish it or use it before /validate succeeds.
            with self._session_lock:
                if not self._session_is_current(generation, active):
                    return None
                operation = "authorization recovery" if rejected else "token renewal"
                if isinstance(error, _AuthorizationRejected) or (
                    isinstance(error, HTTPError) and error.code == 401
                ):
                    if refresh_due:
                        self._log_credential_outcome(operation, f"{stage} did not authorize the session; reauthorization required")
                    self._require_authorization()
                    return None
                if candidate is not token and token.user_id and candidate.user_id == token.user_id:
                    try:
                        self.store.save(candidate)
                    except _AUTH_FAILURES:
                        self._log_credential_outcome(operation, "replacement received; validation deferred and save failed")
                    else:
                        self._log_credential_outcome(operation, "replacement received and saved; validation deferred")
                elif refresh_due:
                    self._log_credential_outcome(operation, f"{stage} could not complete; will retry")
                self._defer_validation(candidate, active, rejected or candidate is not token)
            return None

        with self._session_lock:
            if not self._session_is_current(generation, active):
                return None
            operation = "authorization recovery" if rejected else "token renewal"
            try:
                self.store.save(validated)
            except _AUTH_FAILURES:
                if refresh_due:
                    self._log_credential_outcome(operation, "replacement validated; save failed")
                self._defer_validation(validated, active, rejected or refresh_due)
                return None
            if refresh_due:
                self._log_credential_outcome(operation, "renewed credentials validated and saved")
            elif active is None:
                operation = "pending credential retry" if self._pending_token is token else "saved credential restoration"
                self._log_credential_outcome(operation, "existing credentials validated and saved; no renewal")
            self.token, self._pending_token = validated, None
            if active is None:
                missing_scopes = set(self.scopes) - set(validated.scopes)
                if missing_scopes:
                    Logger.info(
                        "Saved Twitch login is missing newer optional permissions: "
                        + ", ".join(sorted(missing_scopes)),
                        source="TWITCH",
                    )
            self._set_state(TwitchAuthState.SIGNED_IN, validated.login)
            if maintenance:
                Events.emit(
                    "twitch_token_refreshed" if refresh_due else "twitch_token_validated",
                    account=self.account_label,
                    token=validated,
                )
            return validated

    def _log_credential_outcome(self, operation: str, outcome: str) -> None:
        # Callers supply fixed diagnostic text, never identities, credentials,
        # request details, or upstream error messages.
        role = "bot" if self.event_name == "twitch_bot_auth_changed" else "broadcaster"
        Logger.info(f"Twitch {operation} ({role}): {outcome}.", source="TWITCH")

    def _defer_validation(
        self, token: TwitchToken, active: TwitchToken | None, suspend: bool,
    ) -> None:
        Logger.warning(
            f"{self.account_label} validation or renewal could not complete; will retry.",
            source="TWITCH",
        )
        if suspend or active is None or active.expires_at <= time.time():
            self.token, self._pending_token = None, token
            self._set_state(
                TwitchAuthState.UNAVAILABLE,
                "Twitch sign-in is temporarily unavailable. Hub will retry automatically.",
            )

    def _refresh_after_unauthorized(self, token: TwitchToken) -> None:
        self.recover_unauthorized_and_wait(token)

    def _require_authorization(self) -> None:
        self.token = self._pending_token = None
        Logger.warning(
            f"{self.account_label} authorization needs attention.",
            source="TWITCH",
        )
        self._set_state(
            TwitchAuthState.ERROR,
            f"{self.account_label} authentication requires attention. Sign in again.",
        )

    def _device_flow(self) -> None:
        generation = self._generation
        try:
            values = self.client.start_device_flow(self.scopes)
            code = str(values["user_code"])
            verification_url = str(values["verification_uri"])
            interval = max(int(values.get("interval", 5)), 1)
            deadline = time.monotonic() + int(values["expires_in"])
            with self._session_lock:
                if generation != self._generation or self._cancel.is_set() or self._stopped:
                    return
                self._set_state(
                    TwitchAuthState.WAITING,
                    f"Enter {code} at twitch.tv/activate",
                )
            webbrowser.open(verification_url)
            while not self._cancel.wait(interval) and time.monotonic() < deadline:
                try:
                    token = self.client.exchange_device_code(
                        str(values["device_code"]), list(self.scopes)
                    )
                except HTTPError as error:
                    if error.code != 400:
                        raise
                    reason, description = self._device_flow_error(error)
                    if reason == "authorization_pending":
                        continue
                    if reason == "slow_down":
                        interval += 5
                        continue
                    if reason == "access_denied":
                        raise ValueError("Twitch authorization was denied.") from error
                    if reason == "expired_token":
                        raise TimeoutError(
                            "The Twitch activation code expired."
                        ) from error
                    detail = description or reason or "unknown response"
                    raise ValueError(
                        f"Twitch authorization failed: {detail}."
                    ) from error
                if self._cancel.is_set():
                    return
                validated = self.client.validate(token)
                with self._session_lock:
                    if generation != self._generation or self._cancel.is_set() or self._stopped:
                        return
                    self.store.save(validated)
                    self.token, self._pending_token = validated, None
                    self._last_unauthorized_recovery = 0.0
                    self._set_state(TwitchAuthState.SIGNED_IN, validated.login)
                return
            if not self._cancel.is_set():
                raise TimeoutError("The Twitch activation code expired.")
        except _AUTH_FAILURES as error:
            with self._session_lock:
                if generation == self._generation and not self._cancel.is_set():
                    self._set_state(TwitchAuthState.ERROR, str(error))

    @staticmethod
    def _device_flow_error(error: HTTPError) -> tuple[str, str]:
        """Extract RFC 8628 error details from Twitch's HTTP 400 response."""
        try:
            payload = json.loads(error.read().decode("utf-8"))
        except (AttributeError, json.JSONDecodeError, UnicodeDecodeError):
            return "", ""
        if not isinstance(payload, dict):
            return "", ""
        raw_reason = str(payload.get("error") or payload.get("message") or "").strip()
        reason = raw_reason.casefold().replace("-", "_").replace(" ", "_")
        description = str(
            payload.get("error_description")
            or payload.get("message")
            or payload.get("error")
            or ""
        ).strip()
        return reason, description

    def _set_state(self, state: TwitchAuthState, detail: str) -> None:
        if self._stopped:
            return
        detail = redact_secret_text(detail)
        if state is self.state:
            return
        self.state = state
        Events.emit(self.event_name, state=state, detail=detail)
