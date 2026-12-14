"""Asynchronous client for the customer-scoped Medusa Core API."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import datetime, timezone, tzinfo
from email.utils import parsedate_to_datetime
from inspect import isawaitable
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import aiohttp
from aiohttp import ClientError, ClientResponse, ClientSession

from .command_models import MedusaCommand, command_uuid, parse_command
from .const import (
    API_BASE_URL,
    API_CLIENT_HEADER,
    API_ENVIRONMENTS,
    DEFAULT_REQUEST_TIMEOUT,
)
from .models import (
    DailyConsumption,
    HourlyConsumption,
    MedusaCustomer,
    MedusaDevice,
    MedusaTokens,
    parse_customer,
    parse_daily_consumption,
    parse_device,
    parse_hourly_consumption,
)
from .refresh_models import MedusaRefreshAttempt, validate_refresh_attempt

TokenCallback = Callable[[MedusaTokens | None], Awaitable[None] | None]
RefreshAttemptCallback = Callable[[MedusaRefreshAttempt], Awaitable[None] | None]
_LOGGER = logging.getLogger(__name__)
_REFRESH_PROTOCOL = "medusa-ha-refresh-v1"
_REFRESH_WINDOW_MAX = 86400
_REFRESH_REASONS = frozenset(
    {
        "capability_unavailable",
        "capability_invalid",
        "connection_not_sent",
        "tls_error",
        "transport_error",
        "server_error",
        "rate_limited",
        "unexpected_http_status",
        "authentication_required",
        "invalid_token_response",
        "invalid_rotation",
        "recovery_expired",
        "storage_unavailable",
        "access_expired",
    }
)
_HA_SCOPES = frozenset(
    {
        "customer:profile:read",
        "customer:devices:read",
        "customer:consumption:read",
        "customer:valve:close",
    }
)
_OPEN_SCOPE = "customer:valve:open"
_COMMAND_DIAGNOSTIC_CODES = frozenset(
    {
        "command_response_invalid",
        "command_not_found",
        "authentication_required",
        "access_denied",
        "rate_limited",
        "transport_error",
        "server_error",
        "unexpected_http_status",
        "session_mismatch",
        "recovery_identity_mismatch",
        "journal_unavailable",
        "outcome_unknown",
    }
)


def _diagnostic_code(value: Any) -> str:
    return (
        value
        if type(value) is str and value in _COMMAND_DIAGNOSTIC_CODES
        else "outcome_unknown"
    )


def _http_status(value: Any) -> int | None:
    return value if type(value) is int and 100 <= value <= 599 else None


def _unix_timestamp(value: datetime) -> str:
    """Return the numeric Unix timestamp expected by Medusa Core."""

    if value.tzinfo is None:
        raise ValueError("Medusa API datetimes must be timezone-aware")
    return str(int(value.astimezone(timezone.utc).timestamp()))


class MedusaApiError(Exception):
    """Base error returned by Medusa Core."""

    def __init__(
        self,
        message: str,
        *,
        diagnostic_code: str = "outcome_unknown",
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.diagnostic_code = _diagnostic_code(diagnostic_code)
        self.http_status = _http_status(http_status)


class MedusaAuthenticationError(MedusaApiError):
    """Authentication or refresh failed."""


class MedusaForbiddenError(MedusaApiError):
    """The authenticated customer may not access the resource."""


class MedusaRateLimitError(MedusaApiError):
    """Medusa Core asked the client to reduce its request rate."""

    def __init__(
        self,
        message: str,
        retry_after: int | None = None,
        *,
        diagnostic_code: str = "outcome_unknown",
        http_status: int | None = None,
    ) -> None:
        super().__init__(
            message, diagnostic_code=diagnostic_code, http_status=http_status
        )
        self.retry_after = retry_after


class MedusaCommandOutcomeUnknownError(MedusaApiError):
    """A valve request left the caller without a definitive physical outcome."""

    def __init__(
        self,
        message: str,
        *,
        rate_limited: bool = False,
        retry_after: int | None = None,
        diagnostic_code: str = "outcome_unknown",
        http_status: int | None = None,
    ) -> None:
        super().__init__(
            message, diagnostic_code=diagnostic_code, http_status=http_status
        )
        self.rate_limited = rate_limited
        self.retry_after = retry_after


class MedusaCommandNotFoundError(MedusaApiError):
    """A command lookup found no record; this never authorizes a new POST."""


class MedusaConnectionError(MedusaApiError):
    """Medusa Core could not be reached."""


class MedusaServerError(MedusaConnectionError):
    """Medusa Core failed after receiving the request."""


class MedusaRequestNotSentError(MedusaConnectionError):
    """Connection establishment failed before an HTTP request was sent."""


class MedusaTLSConnectionError(MedusaConnectionError):
    """TLS verification or negotiation failed; never weaken verification."""


def command_diagnostic(error: BaseException) -> tuple[str, int | None]:
    """Return a fixed class and numeric status, never exception or provider text."""

    code = "outcome_unknown"
    status = None
    if isinstance(error, MedusaApiError):
        code = _diagnostic_code(error.diagnostic_code)
        status = _http_status(error.http_status)
    if code != "outcome_unknown":
        return code, status
    if isinstance(error, MedusaCommandNotFoundError):
        code = "command_not_found"
    elif isinstance(error, MedusaAuthenticationError):
        code = "authentication_required"
    elif isinstance(error, MedusaForbiddenError):
        code = "access_denied"
    elif isinstance(error, MedusaRateLimitError) or (
        isinstance(error, MedusaCommandOutcomeUnknownError)
        and error.rate_limited is True
    ):
        code = "rate_limited"
    elif isinstance(error, MedusaServerError):
        code = "server_error"
    elif isinstance(error, (MedusaConnectionError, TimeoutError, ClientError, OSError)):
        code = "transport_error"
    return code, status


class MedusaApiClient:
    """Customer-scoped Medusa API client with serialized token refresh."""

    def __init__(
        self,
        session: ClientSession,
        *,
        base_url: str = API_BASE_URL,
        device_id: str,
        tokens: MedusaTokens | None = None,
        token_callback: TokenCallback | None = None,
        pending_refresh: MedusaRefreshAttempt | None = None,
        refresh_attempt_callback: RefreshAttemptCallback | None = None,
        request_timeout: int = DEFAULT_REQUEST_TIMEOUT,
    ) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._device_id = device_id
        self._tokens = None if pending_refresh is not None else tokens
        self._token_callback = token_callback
        self._pending_refresh = pending_refresh
        self._pending_refresh_result: MedusaTokens | None = None
        self._refresh_attempt_callback = refresh_attempt_callback
        self._pending_refresh_persisted = pending_refresh is not None
        self._request_timeout = request_timeout
        self._refresh_lock = asyncio.Lock()
        self._refresh_retry_at = 0.0
        self._refresh_failures = 0
        self._refresh_state = "retry_pending" if pending_refresh else "idle"
        self._refresh_reason: str | None = None
        self._refresh_http_status: int | None = None
        self._restore_refresh_cooldown()

    @property
    def tokens(self) -> MedusaTokens | None:
        """Return the current in-memory token state."""

        return self._tokens

    @property
    def refresh_diagnostics(self) -> dict[str, str | int | None]:
        """Expose fixed categories only, never session or request identities."""

        return {
            "state": self._refresh_state,
            "reason": self._refresh_reason,
            "http_status": self._refresh_http_status,
            "retry_after": max(0, math.ceil(self._refresh_retry_at - time.monotonic())),
        }

    @property
    def environment(self) -> str | None:
        """Only the exact configured Medusa API origins establish an environment."""
        return next(
            (name for name, url in API_ENVIRONMENTS.items() if url == self._base_url),
            None,
        )

    def _assert_recovery_identity(
        self, customer_id: str | None, environment: str | None
    ) -> None:
        identity = self._tokens or (
            self._pending_refresh.tokens if self._pending_refresh else None
        )
        if (
            not isinstance(customer_id, str)
            or not customer_id
            or not isinstance(environment, str)
            or environment not in API_ENVIRONMENTS
            or self.environment != environment
            or identity is None
            or identity.customer_id != customer_id
        ):
            raise MedusaCommandOutcomeUnknownError(
                "Command recovery identity is not confirmed",
                diagnostic_code="recovery_identity_mismatch",
            )

    @property
    def can_open_valve(self) -> bool:
        """Opening capability for a known API, never inferred from close scope."""
        return bool(
            self.environment in API_ENVIRONMENTS
            and self._tokens is not None
            and _OPEN_SCOPE in self._tokens.scopes
        )

    async def async_login(self, email: str, password: str) -> MedusaTokens:
        """Exchange customer credentials for API tokens."""

        async with self._refresh_lock:
            await self._invalidate_tokens()
            payload = await self._request(
                "POST",
                "/auth/home-assistant/login",
                json_body={"email": email.strip().lower(), "password": password},
                authenticated=False,
            )
            tokens = self._parse_tokens(payload)
            await self._set_tokens(tokens)
            self._reset_refresh_diagnostics()
            return tokens

    async def async_refresh_tokens(self) -> MedusaTokens:
        """Serialize rotation and recover only a durably recorded transaction."""

        async with self._refresh_lock:
            if (
                self._pending_refresh is None
                and self._tokens
                and self._tokens.access_token_expires_at > time.time() + 60
            ):
                return self._tokens
            if self._pending_refresh is not None:
                await self._validate_pending_refresh()
                self._restore_refresh_cooldown()
                if (
                    not self._pending_refresh_persisted
                    and self._pending_refresh_result is None
                ):
                    await self._persist_refresh_attempt(self._pending_refresh)
            if self._refresh_retry_at > time.monotonic():
                raise MedusaConnectionError(
                    "Medusa session refresh is waiting to retry"
                )

            # A recovered response can contain an already expired access token.
            # Commit it without extending its lifetime, then rotate at most once
            # more before allowing any customer read or deliberate valve action.
            recovery_supported = self._pending_refresh is not None
            for _generation in range(2):
                if self._pending_refresh is not None:
                    tokens = await self._recover_pending_refresh()
                else:
                    previous = self._tokens
                    if previous is None:
                        await self._require_refresh_login("authentication_required")
                        raise MedusaAuthenticationError(
                            "Medusa account is not authenticated"
                        )
                    if (
                        not previous.refresh_token
                        or not previous.session_id
                        or not previous.customer_id
                        or previous.refresh_token_expires_at is None
                        or previous.refresh_token_expires_at <= time.time()
                    ):
                        await self._require_refresh_login("authentication_required")
                        raise MedusaAuthenticationError(
                            "Medusa requires a new customer login"
                        )
                    if not recovery_supported and self._refresh_attempt_callback:
                        recovery_supported = await self._refresh_capability()
                    if not recovery_supported:
                        return await self._legacy_refresh(previous)
                    now = time.time()
                    attempt = MedusaRefreshAttempt(
                        tokens=previous,
                        idempotency_key=str(uuid4()),
                        started_at=now,
                        recovery_expires_at=min(
                            now + _REFRESH_WINDOW_MAX,
                            previous.refresh_token_expires_at,
                        ),
                    )
                    self._pending_refresh = attempt
                    self._pending_refresh_result = None
                    self._pending_refresh_persisted = False
                    self._tokens = None
                    tokens = await self._recover_pending_refresh()
                if tokens.access_token_expires_at > time.time() + 60:
                    return tokens
            raise self._refresh_temporary_failure("access_expired")

    def _refresh_temporary_failure(
        self,
        reason: str,
        *,
        http_status: int | None = None,
        retry_after: int | None = None,
    ) -> MedusaConnectionError:
        """Bound concurrent retries without retaining raw exception details."""

        self._refresh_failures += 1
        delay = min(300, 30 * 2 ** min(self._refresh_failures - 1, 4))
        if type(retry_after) is int and retry_after > 0:
            delay = max(delay, retry_after)
        self._refresh_retry_at = time.monotonic() + delay
        self._refresh_state = "retry_pending"
        self._refresh_reason = (
            reason if reason in _REFRESH_REASONS else "unexpected_http_status"
        )
        self._refresh_http_status = _http_status(http_status)
        return MedusaConnectionError(
            f"Medusa session refresh is temporarily unavailable ({self._refresh_reason})",
            http_status=self._refresh_http_status,
        )

    def _reset_refresh_diagnostics(self) -> None:
        self._refresh_retry_at = 0.0
        self._refresh_failures = 0
        self._refresh_state = "idle"
        self._refresh_reason = None
        self._refresh_http_status = None

    def _restore_refresh_cooldown(self) -> None:
        """Honor the stored UTC deadline after a restart without exposing it."""

        if self._pending_refresh is None:
            return
        deadline = self._pending_refresh.retry_not_before
        if type(deadline) in (int, float) and math.isfinite(deadline) and deadline > 0:
            self._refresh_retry_at = max(
                self._refresh_retry_at,
                time.monotonic() + max(0, deadline - time.time()),
            )

    async def _pending_refresh_failure(
        self,
        reason: str,
        *,
        http_status: int | None = None,
        retry_after: int | None = None,
    ) -> MedusaConnectionError:
        error = self._refresh_temporary_failure(
            reason, http_status=http_status, retry_after=retry_after
        )
        attempt = self._pending_refresh
        if attempt is not None:
            deadline = min(
                attempt.recovery_expires_at,
                time.time() + max(0, self._refresh_retry_at - time.monotonic()),
            )
            attempt = replace(
                attempt, retry_not_before=max(attempt.retry_not_before, deadline)
            )
            self._pending_refresh = attempt
            self._pending_refresh_persisted = False
            await self._persist_refresh_attempt(attempt)
        return error

    async def _require_refresh_login(
        self, reason: str, *, http_status: int | None = None
    ) -> None:
        self._refresh_retry_at = 0.0
        self._refresh_state = "reauth_required"
        self._refresh_reason = (
            reason if reason in _REFRESH_REASONS else "authentication_required"
        )
        self._refresh_http_status = _http_status(http_status)
        await self._invalidate_tokens()

    async def _refresh_capability(self) -> bool:
        """Never interpret an unavailable discovery endpoint as legacy support."""

        try:
            payload = await self._request(
                "GET", "/auth/home-assistant/refresh-capabilities", authenticated=False
            )
        except MedusaApiError as err:
            if err.http_status == 404:
                return False
            raise self._refresh_temporary_failure(
                "capability_unavailable",
                http_status=err.http_status,
                retry_after=getattr(err, "retry_after", None),
            ) from None
        if (
            not isinstance(payload, dict)
            or payload.get("protocol") != _REFRESH_PROTOCOL
            or type(payload.get("enabled")) is not bool
            or type(payload.get("recovery_window_seconds")) is not int
            or payload["recovery_window_seconds"] != _REFRESH_WINDOW_MAX
        ):
            raise self._refresh_temporary_failure("capability_invalid")
        return payload["enabled"]

    async def _validate_pending_refresh(self) -> None:
        attempt = self._pending_refresh
        try:
            validate_refresh_attempt(attempt)
            if any(
                not isinstance(value, str) or not value.strip()
                for value in (
                    attempt.tokens.access_token,
                    attempt.tokens.refresh_token,
                    attempt.tokens.customer_id,
                    attempt.tokens.session_id,
                )
            ):
                raise ValueError
        except (TypeError, ValueError, AttributeError):
            await self._require_refresh_login("recovery_expired")
            raise MedusaAuthenticationError(
                "Medusa session recovery has expired"
            ) from None

    async def _persist_refresh_attempt(self, attempt: MedusaRefreshAttempt) -> None:
        if self._pending_refresh_persisted:
            return
        if self._refresh_attempt_callback is None:
            raise self._refresh_temporary_failure("storage_unavailable")
        try:
            result = self._refresh_attempt_callback(attempt)
            if isawaitable(result):
                await result
        except asyncio.CancelledError:
            self._refresh_temporary_failure("storage_unavailable")
            raise
        except Exception:
            raise self._refresh_temporary_failure("storage_unavailable") from None
        self._pending_refresh_persisted = True

    async def _recover_pending_refresh(self) -> MedusaTokens:
        await self._validate_pending_refresh()
        attempt = self._pending_refresh
        assert attempt is not None
        if self._pending_refresh_result is not None:
            return await self._commit_recovered_tokens()
        await self._persist_refresh_attempt(attempt)
        await self._validate_pending_refresh()
        try:
            payload = await self._request(
                "POST",
                "/auth/home-assistant/refresh/recoverable",
                json_body={"refresh_token": attempt.tokens.refresh_token},
                extra_headers={"Idempotency-Key": attempt.idempotency_key},
                authenticated=False,
            )
        except asyncio.CancelledError:
            await self._pending_refresh_failure("transport_error")
            raise
        except MedusaApiError as err:
            if err.http_status in (401, 403):
                await self._require_refresh_login(
                    "authentication_required", http_status=err.http_status
                )
                raise MedusaAuthenticationError(
                    "Medusa session recovery was rejected; sign in again",
                    http_status=err.http_status,
                ) from None
            reason = "unexpected_http_status"
            if isinstance(err, MedusaRateLimitError):
                reason = "rate_limited"
            elif isinstance(err, MedusaServerError):
                reason = "server_error"
            elif isinstance(err, MedusaRequestNotSentError):
                reason = "connection_not_sent"
            elif isinstance(err, MedusaTLSConnectionError):
                reason = "tls_error"
            elif isinstance(err, MedusaConnectionError):
                reason = "transport_error"
            raise await self._pending_refresh_failure(
                reason,
                http_status=err.http_status,
                retry_after=getattr(err, "retry_after", None),
            ) from None
        try:
            tokens = self._parse_tokens(payload, recovery=True)
        except MedusaAuthenticationError:
            raise await self._pending_refresh_failure(
                "invalid_token_response"
            ) from None
        if not self._valid_token_rotation(attempt.tokens, tokens):
            raise await self._pending_refresh_failure("invalid_rotation")
        self._pending_refresh_result = tokens
        return await self._commit_recovered_tokens()

    async def _commit_recovered_tokens(self) -> MedusaTokens:
        # A failed/uncertain local write must not discard the recoverable key.
        # Retry this exact local commit first: it may already be active on disk.
        # Never overwrite that newer pair with an older pending transaction.
        tokens = self._pending_refresh_result
        assert tokens is not None
        try:
            await self._notify_tokens(tokens)
        except asyncio.CancelledError:
            self._refresh_temporary_failure("storage_unavailable")
            raise
        except Exception:
            raise self._refresh_temporary_failure("storage_unavailable") from None
        self._tokens = tokens
        self._pending_refresh = None
        self._pending_refresh_result = None
        self._pending_refresh_persisted = False
        self._reset_refresh_diagnostics()
        return tokens

    @staticmethod
    def _valid_token_rotation(previous: MedusaTokens, tokens: MedusaTokens) -> bool:
        return bool(
            tokens.session_id == previous.session_id
            and tokens.customer_id == previous.customer_id
            and tokens.refresh_token != previous.refresh_token
            and tokens.access_token != previous.access_token
        )

    async def _legacy_refresh(self, previous: MedusaTokens) -> MedusaTokens:
        """Legacy rotation remains fail-closed after any possible transmission."""

        await self._invalidate_tokens()
        try:
            payload = await self._request(
                "POST",
                "/auth/home-assistant/refresh",
                json_body={"refresh_token": previous.refresh_token},
                authenticated=False,
            )
            tokens = self._parse_tokens(payload)
            if not self._valid_token_rotation(previous, tokens):
                raise MedusaAuthenticationError("Invalid Medusa token rotation")
        except MedusaRequestNotSentError:
            await self._set_tokens(previous)
            raise self._refresh_temporary_failure("connection_not_sent") from None
        except MedusaApiError as err:
            self._refresh_state = "reauth_required"
            self._refresh_reason = (
                "tls_error"
                if isinstance(err, MedusaTLSConnectionError)
                else "authentication_required"
            )
            self._refresh_http_status = _http_status(err.http_status)
            raise MedusaAuthenticationError(
                "Medusa refresh could not be confirmed; sign in again",
                http_status=err.http_status,
            ) from None
        await self._set_tokens(tokens)
        self._reset_refresh_diagnostics()
        return tokens

    async def async_revoke_session(self) -> None:
        """Revoke only this Home Assistant session, without retrying the POST."""

        try:
            await self._request(
                "POST", "/auth/home-assistant/revoke", expected_status=204
            )
        finally:
            await self._invalidate_tokens()

    async def async_get_customer(self) -> MedusaCustomer:
        """Return the customer represented by the current token."""

        payload = await self._request("GET", "/home-assistant/profile")
        try:
            customer = parse_customer(payload)
        except ValueError:
            raise MedusaApiError(
                "Medusa returned an invalid customer profile"
            ) from None
        if self._tokens is None or customer.customer_id != self._tokens.customer_id:
            await self._invalidate_tokens()
            raise MedusaAuthenticationError("Medusa customer identity did not match")
        return customer

    async def async_get_devices(self) -> list[MedusaDevice]:
        """Return only devices belonging to the authenticated customer."""

        payload = await self._request("GET", "/home-assistant/devices")
        if not self._has_list_shape(payload):
            raise MedusaApiError("Medusa returned an invalid device list response")
        raw_devices = payload
        devices: list[MedusaDevice] = []
        invalid_count = 0
        for raw in raw_devices:
            try:
                devices.append(parse_device(raw))
            except ValueError:
                invalid_count += 1
        if raw_devices and not devices:
            raise MedusaApiError("Medusa returned no valid devices")
        if invalid_count:
            _LOGGER.warning(
                "Ignored %s malformed Medusa device response(s)", invalid_count
            )
        return devices

    async def async_get_device(self, device_id: str) -> MedusaDevice:
        """Read a single customer device."""

        payload = await self._request(
            "GET", f"/home-assistant/devices/{quote(device_id, safe='')}"
        )
        try:
            device = parse_device(payload)
            if device.device_id != device_id:
                raise ValueError("Unexpected device identity")
            return device
        except ValueError:
            raise MedusaApiError(
                "Medusa returned an invalid device detail response"
            ) from None

    async def async_get_consumption(
        self,
        device_id: str,
        *,
        start: datetime,
        end: datetime,
        timezone_name: str,
        local_timezone: tzinfo,
        truncate: str = "day",
    ) -> list[DailyConsumption]:
        """Return water consumption aggregated by the requested interval."""

        payload = await self._request(
            "GET",
            f"/home-assistant/devices/{quote(device_id, safe='')}/consumption",
            params={
                # Medusa Core validates both bounds as numeric strings. Use
                # absolute Unix seconds while retaining the IANA timezone for
                # the server-side day aggregation.
                "from": _unix_timestamp(start),
                "to": _unix_timestamp(end),
                "truncate": truncate,
                "timezone": timezone_name,
            },
        )
        if not self._has_list_shape(payload):
            raise MedusaApiError("Medusa returned an invalid consumption response")
        try:
            return parse_daily_consumption(payload, local_timezone=local_timezone)
        except (ValueError, KeyError):
            raise MedusaApiError("Medusa returned malformed consumption data") from None

    async def async_get_hourly_consumption(
        self, device_id: str, *, start: datetime, end: datetime
    ) -> list[HourlyConsumption]:
        """Read one completed UTC hour only when its coverage is confirmed."""

        # Validate the requested interval before making an authenticated request.
        parse_hourly_consumption([], start=start, end=end)
        payload = await self._request(
            "GET",
            f"/home-assistant/devices/{quote(device_id, safe='')}/consumption",
            params={
                "from": _unix_timestamp(start),
                "to": _unix_timestamp(end),
                "truncate": "hour",
                "timezone": "UTC",
            },
        )
        if not self._has_list_shape(payload):
            raise MedusaApiError(
                "Medusa returned an invalid hourly consumption response"
            )
        try:
            return parse_hourly_consumption(payload, start=start, end=end)
        except (ValueError, KeyError):
            raise MedusaApiError(
                "Medusa returned malformed hourly consumption data"
            ) from None

    async def async_close_valve(
        self, device_id: str, *, idempotency_key: str
    ) -> MedusaCommand:
        return await self._async_valve_action(
            device_id, idempotency_key=idempotency_key, action="close"
        )

    async def async_open_valve(
        self, device_id: str, *, idempotency_key: str
    ) -> MedusaCommand:
        if not self.can_open_valve:
            raise MedusaForbiddenError(
                "Valve opening requires a separately authorized customer session"
            )
        return await self._async_valve_action(
            device_id, idempotency_key=idempotency_key, action="open"
        )

    async def _async_valve_action(
        self, device_id: str, *, idempotency_key: str, action: str
    ) -> MedusaCommand:
        """Submit one intentional directional action once, without any POST retry.

        The caller persists its new key before entry and retains it on every
        error or cancellation. Recover uncertainty using the read-only lookup;
        never submit a replacement key as an automatic retry.
        """

        if action not in {"close", "open"}:
            raise MedusaForbiddenError("Invalid valve direction")
        if action == "open" and not self.can_open_valve:
            raise MedusaForbiddenError(
                "Valve opening requires a separately authorized customer session"
            )
        device_id = self._command_identifier(device_id)
        headers = self._idempotency_headers(idempotency_key)
        try:
            payload = await self._request(
                "POST",
                f"/home-assistant/devices/{quote(device_id, safe='')}/valve/{action}",
                json_body={},
                extra_headers=headers,
                retry_on_unauthorized=False,
                expected_status=202,
                invalid_response_code="command_response_invalid",
                required_scope=_OPEN_SCOPE if action == "open" else None,
            )
        except MedusaRateLimitError as err:
            code, status = command_diagnostic(err)
            raise MedusaCommandOutcomeUnknownError(
                "Medusa close result is unknown; read the existing command",
                rate_limited=True,
                retry_after=err.retry_after,
                diagnostic_code=code,
                http_status=status,
            ) from None
        except MedusaApiError as err:
            code, status = command_diagnostic(err)
            raise MedusaCommandOutcomeUnknownError(
                "Medusa close result is unknown; read the existing command",
                diagnostic_code=code,
                http_status=status,
            ) from None
        try:
            return parse_command(payload, device_id=device_id)
        except ValueError:
            raise MedusaCommandOutcomeUnknownError(
                "Medusa close result is unknown; read the existing command",
                diagnostic_code="command_response_invalid",
                http_status=202,
            ) from None

    async def async_get_command(
        self,
        command_id: str,
        *,
        device_id: str,
        expected_customer_id: str | None = None,
        expected_environment: str | None = None,
    ) -> MedusaCommand:
        """Read one command and reject a different device or command identity."""

        command_id = self._command_identifier(command_id)
        device_id = self._command_identifier(device_id)
        payload = await self._request(
            "GET",
            f"/home-assistant/commands/{quote(command_id, safe='')}",
            not_found_error=MedusaCommandNotFoundError,
            invalid_response_code="command_response_invalid",
            expected_customer_id=expected_customer_id,
            expected_environment=expected_environment,
        )
        if expected_customer_id is not None or expected_environment is not None:
            self._assert_recovery_identity(expected_customer_id, expected_environment)
        try:
            return parse_command(payload, device_id=device_id, command_id=command_id)
        except ValueError:
            raise MedusaApiError(
                "Medusa returned an invalid command response",
                diagnostic_code="command_response_invalid",
                http_status=200,
            ) from None

    async def async_get_command_by_key(
        self,
        device_id: str,
        *,
        idempotency_key: str,
        expected_customer_id: str | None = None,
        expected_environment: str | None = None,
    ) -> MedusaCommand:
        """Look up a possibly accepted action without submitting another one."""

        device_id = self._command_identifier(device_id)
        payload = await self._request(
            "GET",
            f"/home-assistant/devices/{quote(device_id, safe='')}/commands/by-idempotency-key",
            extra_headers=self._idempotency_headers(idempotency_key),
            not_found_error=MedusaCommandNotFoundError,
            invalid_response_code="command_response_invalid",
            expected_customer_id=expected_customer_id,
            expected_environment=expected_environment,
        )
        if expected_customer_id is not None or expected_environment is not None:
            self._assert_recovery_identity(expected_customer_id, expected_environment)
        try:
            return parse_command(payload, device_id=device_id)
        except ValueError:
            raise MedusaApiError(
                "Medusa returned an invalid command response",
                diagnostic_code="command_response_invalid",
                http_status=200,
            ) from None

    @staticmethod
    def _command_identifier(value: str) -> str:
        try:
            return command_uuid(value)
        except ValueError:
            raise MedusaApiError("Invalid Medusa command identifier") from None

    @staticmethod
    def _idempotency_headers(value: str) -> dict[str, str]:
        try:
            return {"Idempotency-Key": command_uuid(value)}
        except ValueError:
            raise MedusaApiError("Invalid Medusa idempotency key") from None

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json_body: Mapping[str, Any] | None = None,
        authenticated: bool = True,
        retry_on_unauthorized: bool = True,
        expected_status: int = 200,
        extra_headers: Mapping[str, str] | None = None,
        not_found_error: type[MedusaApiError] = MedusaApiError,
        invalid_response_code: str = "outcome_unknown",
        required_scope: str | None = None,
        expected_customer_id: str | None = None,
        expected_environment: str | None = None,
    ) -> Any:
        recovery_bound = (
            expected_customer_id is not None or expected_environment is not None
        )
        if recovery_bound:
            self._assert_recovery_identity(expected_customer_id, expected_environment)
        command_headers: dict[str, str] = {}
        if extra_headers is not None:
            # Only this documented header may supplement the fixed auth/client
            # headers. Callers cannot override credentials or request identity.
            if set(extra_headers) != {"Idempotency-Key"}:
                raise MedusaApiError("Unsupported Medusa request header")
            command_headers = self._idempotency_headers(
                extra_headers["Idempotency-Key"]
            )
        request_tokens: MedusaTokens | None = None
        if authenticated:
            if self._pending_refresh is not None or (
                self._tokens is None and self._refresh_lock.locked()
            ):
                await self.async_refresh_tokens()
            if self._tokens is None:
                raise MedusaAuthenticationError("Medusa account is not authenticated")
            if self._tokens.access_token_expires_at <= time.time() + 60:
                await self.async_refresh_tokens()
            if (
                self._tokens is None
                or self._tokens.access_token_expires_at <= time.time()
            ):
                raise self._refresh_temporary_failure("access_expired")
            request_tokens = self._tokens
        if recovery_bound:
            # Refresh may await authentication/persistence. Pin the same account
            # again immediately before the GET and retain it on a 401 retry.
            self._assert_recovery_identity(expected_customer_id, expected_environment)
        if required_scope is not None and (
            required_scope != _OPEN_SCOPE
            or self.environment not in API_ENVIRONMENTS
            or request_tokens is None
            or required_scope not in request_tokens.scopes
        ):
            raise MedusaForbiddenError(
                "Valve opening requires a separately authorized customer session"
            )

        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "x-medusa-client": API_CLIENT_HEADER,
            **command_headers,
        }
        if request_tokens:
            headers["Authorization"] = f"Bearer {request_tokens.access_token}"

        request_options: dict[str, Any] = {}
        if path in (
            "/auth/home-assistant/refresh-capabilities",
            "/auth/home-assistant/refresh",
            "/auth/home-assistant/refresh/recoverable",
        ):
            connect_timeout = min(5.0, self._request_timeout / 2)
            request_options["timeout"] = aiohttp.ClientTimeout(
                total=None,
                connect=connect_timeout,
                sock_connect=connect_timeout,
            )
        response_started = False
        try:
            async with asyncio.timeout(self._request_timeout):
                async with self._session.request(
                    method,
                    f"{self._base_url}{path}",
                    headers=headers,
                    params=params,
                    json=json_body,
                    allow_redirects=False,
                    **request_options,
                ) as response:
                    response_started = True
                    try:
                        payload = await self._read_payload(response)
                    except MedusaApiError:
                        if response.status == expected_status:
                            raise MedusaApiError(
                                "Medusa returned an unreadable response",
                                diagnostic_code=invalid_response_code,
                                http_status=response.status,
                            ) from None
                        # Error handling depends on the status, not on an
                        # optional provider body or its declared character set.
                        payload = None
                    if response.status == 401:
                        # A slower request may return an unauthorized response for
                        # a token that another concurrent request has already
                        # refreshed. Only expire the exact token generation sent
                        # with this request, never a newer in-memory token.
                        if (
                            request_tokens is not None
                            and self._tokens is request_tokens
                        ):
                            self._tokens = replace(
                                request_tokens, access_token_expires_at=0
                            )
                        if authenticated and method == "GET" and retry_on_unauthorized:
                            await self.async_refresh_tokens()
                            return await self._request(
                                method,
                                path,
                                params=params,
                                json_body=json_body,
                                authenticated=True,
                                retry_on_unauthorized=False,
                                expected_status=expected_status,
                                extra_headers=extra_headers,
                                not_found_error=not_found_error,
                                invalid_response_code=invalid_response_code,
                                required_scope=required_scope,
                                expected_customer_id=expected_customer_id,
                                expected_environment=expected_environment,
                            )
                        if request_tokens is not None and (
                            self._tokens is request_tokens
                            or (
                                self._tokens is not None
                                and self._tokens.access_token
                                == request_tokens.access_token
                            )
                        ):
                            await self._require_refresh_login(
                                "authentication_required", http_status=401
                            )
                        raise MedusaAuthenticationError(
                            self._error_message(payload, response),
                            http_status=response.status,
                        )
                    if response.status == 403:
                        raise MedusaForbiddenError(
                            self._error_message(payload, response),
                            http_status=response.status,
                        )
                    if response.status == 404:
                        raise not_found_error(
                            self._error_message(payload, response),
                            diagnostic_code=(
                                "command_not_found"
                                if not_found_error is MedusaCommandNotFoundError
                                else "unexpected_http_status"
                            ),
                            http_status=response.status,
                        )
                    if response.status == 429:
                        retry_after = self._retry_after(response)
                        raise MedusaRateLimitError(
                            self._error_message(payload, response),
                            retry_after=retry_after,
                            http_status=response.status,
                        )
                    if 300 <= response.status < 400:
                        raise MedusaApiError(
                            "Medusa Core returned an unexpected redirect",
                            diagnostic_code="unexpected_http_status",
                            http_status=response.status,
                        )
                    if response.status >= 500:
                        raise MedusaServerError(
                            self._error_message(payload, response),
                            http_status=response.status,
                        )
                    if response.status >= 400:
                        raise MedusaApiError(
                            self._error_message(payload, response),
                            diagnostic_code="unexpected_http_status",
                            http_status=response.status,
                        )
                    if response.status != expected_status:
                        raise MedusaApiError(
                            "Medusa returned an unexpected HTTP status",
                            diagnostic_code="unexpected_http_status",
                            http_status=response.status,
                        )
                    if authenticated:
                        if self._pending_refresh is not None or (
                            self._tokens is None and self._refresh_lock.locked()
                        ):
                            await self.async_refresh_tokens()
                        if recovery_bound:
                            self._assert_recovery_identity(
                                expected_customer_id, expected_environment
                            )
                        if (
                            self._tokens is None
                            or request_tokens is None
                            or self._tokens.session_id != request_tokens.session_id
                            or self._tokens.customer_id != request_tokens.customer_id
                        ):
                            raise MedusaAuthenticationError(
                                "Medusa account is not authenticated",
                                diagnostic_code="session_mismatch",
                                http_status=response.status,
                            )
                    return payload
        except (MedusaApiError, MedusaAuthenticationError):
            raise
        except (TimeoutError, ClientError, OSError) as err:
            # Only connector-stage exceptions prove that the POST was not sent.
            # Generic timeouts, resets and disconnections have an unknown outcome.
            tls_types = tuple(
                error_type
                for name in (
                    "ClientConnectorCertificateError",
                    "ClientConnectorSSLError",
                    "ServerFingerprintMismatch",
                )
                if isinstance(error_type := getattr(aiohttp, name, None), type)
            )
            unsent_types = tuple(
                error_type
                for name in ("ClientConnectorError", "ConnectionTimeoutError")
                if isinstance(error_type := getattr(aiohttp, name, None), type)
            )
            if tls_types and isinstance(err, tls_types):
                raise MedusaTLSConnectionError(
                    "Medusa TLS connection could not be verified"
                ) from None
            if not response_started and unsent_types and isinstance(err, unsent_types):
                raise MedusaRequestNotSentError(
                    "Medusa connection failed before request transmission"
                ) from None
            raise MedusaConnectionError(
                "Medusa Core is currently unavailable"
            ) from None

    async def _set_tokens(self, tokens: MedusaTokens) -> None:
        try:
            await self._notify_tokens(tokens)
        except (Exception, asyncio.CancelledError):
            self._tokens = None
            await self._invalidate_tokens(force=True)
            raise MedusaAuthenticationError(
                "Medusa credentials could not be stored"
            ) from None
        self._tokens = tokens
        self._pending_refresh = None
        self._pending_refresh_result = None
        self._pending_refresh_persisted = False

    async def _invalidate_tokens(self, *, force: bool = False) -> None:
        had_tokens = self._tokens is not None or self._pending_refresh is not None
        self._tokens = None
        self._pending_refresh = None
        self._pending_refresh_result = None
        self._pending_refresh_persisted = False
        if had_tokens or force:
            try:
                await self._notify_tokens(None)
            except Exception:
                raise MedusaAuthenticationError(
                    "Medusa credentials could not be cleared"
                ) from None

    async def _notify_tokens(self, tokens: MedusaTokens | None) -> None:
        if self._token_callback is not None:
            result = self._token_callback(tokens)
            if isawaitable(result):
                await result

    @staticmethod
    async def _read_payload(response: ClientResponse) -> Any:
        try:
            text = await response.text()
        except (UnicodeError, LookupError):
            # Decoding exceptions may include raw response bytes. Never retain
            # them as a visible exception cause or expose credential echoes.
            raise MedusaApiError("Medusa returned an unreadable response") from None
        if not text:
            return {}
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None

    @staticmethod
    def _parse_tokens(value: Any, *, recovery: bool = False) -> MedusaTokens:
        source = value if isinstance(value, dict) else {}
        access_token = source.get("access_token")
        refresh_token = source.get("refresh_token")
        session_id = source.get("session_id")
        customer = source.get("customer")
        customer_id = customer.get("id") if isinstance(customer, dict) else None
        scopes = source.get("scopes")

        def lifetime_for(key: str) -> float:
            raw = source.get(key)
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                return 0
            try:
                return float(raw)
            except OverflowError:
                return 0

        now = time.time()
        if recovery:
            access_expiry = lifetime_for("access_token_expires_at")
            refresh_expiry = lifetime_for("refresh_token_expires_at")
            expiry_valid = (
                source.get("protocol") == _REFRESH_PROTOCOL
                and math.isfinite(access_expiry)
                and access_expiry > 0
                and math.isfinite(refresh_expiry)
                and refresh_expiry > now
                and access_expiry < refresh_expiry
            )
        else:
            lifetime = lifetime_for("access_token_expires_in")
            refresh_lifetime = lifetime_for("refresh_token_expires_in")
            expiry_valid = (
                math.isfinite(lifetime)
                and lifetime > 0
                and math.isfinite(refresh_lifetime)
                and refresh_lifetime > 0
            )
            access_expiry = now + lifetime
            refresh_expiry = now + refresh_lifetime
        if (
            any(
                not isinstance(item, str) or not item.strip()
                for item in (access_token, refresh_token, session_id, customer_id)
            )
            or any(
                isinstance(item, str) and any(char.isspace() for char in item)
                for item in (access_token, refresh_token)
            )
            or source.get("token_type") != "Bearer"
            or not isinstance(scopes, list)
            or any(not isinstance(scope, str) for scope in scopes)
            or len(scopes) != len(set(scopes))
            or set(scopes) not in (_HA_SCOPES, _HA_SCOPES | {_OPEN_SCOPE})
            or not expiry_valid
        ):
            raise MedusaAuthenticationError("Medusa returned an invalid token response")
        return MedusaTokens(
            access_token=access_token,
            access_token_expires_at=access_expiry,
            refresh_token=refresh_token,
            session_id=session_id,
            customer_id=customer_id,
            refresh_token_expires_at=refresh_expiry,
            scopes=tuple(scopes),
        )

    @staticmethod
    def _error_message(payload: Any, response: ClientResponse) -> str:
        return f"Medusa Core returned HTTP {response.status}"

    @staticmethod
    def _has_list_shape(payload: Any) -> bool:
        """Distinguish a valid empty device list from an unknown API schema."""

        return isinstance(payload, list)

    @staticmethod
    def _retry_after(response: ClientResponse) -> int | None:
        value = response.headers.get("Retry-After")
        if not value:
            return None
        try:
            return max(int(value), 0)
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(value)
                now = datetime.now(retry_at.tzinfo)
            except (TypeError, ValueError, OverflowError):
                return None
            return max(math.ceil((retry_at - now).total_seconds()), 0)
