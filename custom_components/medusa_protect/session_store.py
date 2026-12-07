"""Authoritative, awaited storage for rotating Home Assistant sessions."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, replace
from math import isfinite
from typing import Any
from uuid import uuid4

from homeassistant.helpers.storage import Store

from .api import MedusaApiError, MedusaAuthenticationError
from .const import DOMAIN, HA_AUTH_VERSION
from .models import MedusaTokens
from .refresh_models import MedusaRefreshAttempt, validate_refresh_attempt

CONF_SESSION_STORAGE_VERSION = "session_storage_version"
SESSION_STORAGE_VERSION = 1
_READ_CLOSE_SCOPES = frozenset(
    {
        "customer:profile:read",
        "customer:devices:read",
        "customer:consumption:read",
        "customer:valve:close",
    }
)


def normalize_session_scopes(value: Any) -> tuple[str, ...]:
    """Restore confirmed scopes; legacy sessions gain no inferred permission."""

    if (
        not isinstance(value, (list, tuple))
        or any(not isinstance(scope, str) for scope in value)
        or len(value) != len(set(value))
        or (
            value
            and set(value)
            not in (
                _READ_CLOSE_SCOPES,
                _READ_CLOSE_SCOPES | {"customer:valve:open"},
            )
        )
    ):
        raise MedusaAuthenticationError("Medusa session requires a new login")
    return tuple(value)


class MedusaSessionStoreError(MedusaApiError):
    """Session state could not be written and verified locally."""


def _decode_tokens(value: Any, customer_id: str) -> MedusaTokens:
    if not isinstance(value, dict):
        raise MedusaAuthenticationError("Medusa session requires a new login")
    try:
        tokens = MedusaTokens(
            **{**value, "scopes": normalize_session_scopes(value.get("scopes", ()))}
        )
        if (
            any(
                not isinstance(part, str) or not part.strip()
                for part in (
                    tokens.access_token,
                    tokens.refresh_token,
                    tokens.session_id,
                    tokens.customer_id,
                )
            )
            or tokens.customer_id != customer_id
        ):
            raise ValueError
        for expiry, minimum in (
            (tokens.access_token_expires_at, 0),
            (tokens.refresh_token_expires_at, 1),
        ):
            if (
                isinstance(expiry, bool)
                or not isinstance(expiry, (int, float))
                or not isfinite(float(expiry))
                or float(expiry) < minimum
            ):
                raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise MedusaAuthenticationError("Medusa session requires a new login") from None
    return tokens


def _encode_tokens(tokens: MedusaTokens) -> dict[str, Any]:
    data = asdict(tokens)
    data["scopes"] = list(tokens.scopes)
    return data


def _decode_refresh_attempt(value: Any, customer_id: str) -> MedusaRefreshAttempt:
    required = {
        "tokens",
        "idempotency_key",
        "started_at",
        "recovery_expires_at",
    }
    if not isinstance(value, dict) or not (
        required <= set(value) <= required | {"retry_not_before"}
    ):
        raise MedusaAuthenticationError("Medusa renewal requires a new login")
    try:
        attempt = MedusaRefreshAttempt(
            tokens=_decode_tokens(value["tokens"], customer_id),
            idempotency_key=value["idempotency_key"],
            started_at=value["started_at"],
            recovery_expires_at=value["recovery_expires_at"],
            retry_not_before=value.get("retry_not_before", 0),
        )
        validate_refresh_attempt(attempt)
    except (TypeError, ValueError):
        raise MedusaAuthenticationError("Medusa renewal requires a new login") from None
    return attempt


def _same_generation(first: MedusaTokens, second: MedusaTokens) -> bool:
    """A 401 may shorten the access expiry locally, but changes no credential."""

    return (
        first.access_token == second.access_token
        and first.refresh_token == second.refresh_token
        and first.session_id == second.session_id
        and first.customer_id == second.customer_id
        and first.refresh_token_expires_at == second.refresh_token_expires_at
        and first.scopes == second.scopes
        and first.access_token_expires_at <= second.access_token_expires_at
    )


class MedusaSessionStore:
    """Store active tokens, an exact pending renewal, or a durable login marker.

    Home Assistant config entries save on a delay. They are only a mirror once
    this store exists. Legacy refresh awaits ``async_save(None)``; the recoverable
    protocol awaits ``async_save_refresh_attempt``. Neither pending state nor a
    login marker can reactivate stale config-entry credentials after a restart.
    """

    def __init__(
        self, hass, entry_id: str, *, environment: str, customer_id: str, device_id: str
    ) -> None:
        self._hass = hass
        self._key = f"{DOMAIN}.session.{entry_id}"
        locks = hass.data.setdefault(f"{DOMAIN}.session_store_locks", {})
        self._lock = locks.setdefault(self._key, asyncio.Lock())
        self._session_id: str | None = None
        self._revision: str | None = None
        self._identity = {
            "auth_version": HA_AUTH_VERSION,
            "environment": environment,
            "customer_id": customer_id,
            "device_id": device_id,
        }

    def _store(self):
        return Store(
            self._hass,
            SESSION_STORAGE_VERSION,
            self._key,
            private=True,
            atomic_writes=True,
        )

    async def async_load(
        self, fallback: MedusaTokens | None = None
    ) -> MedusaTokens | MedusaRefreshAttempt:
        """Read authoritative state; import a fresh entry at most once."""

        async with self._lock:
            try:
                data = await self._store().async_load()
            except Exception:
                raise MedusaSessionStoreError(
                    "Medusa session storage is unavailable"
                ) from None
            if data is None:
                if fallback is None:
                    raise MedusaAuthenticationError(
                        "Medusa session requires a new login"
                    )
                self._session_id = fallback.session_id
                await self._async_save_locked(fallback)
                return fallback
            if (
                not isinstance(data, dict)
                or any(data.get(key) != value for key, value in self._identity.items())
                or data.get("state") not in ("active", "refresh_pending")
                or not isinstance(data.get("revision"), str)
                or not data["revision"]
            ):
                raise MedusaAuthenticationError("Medusa session requires a new login")
            if data["state"] == "refresh_pending":
                if data.get("tokens") is not None:
                    raise MedusaAuthenticationError(
                        "Medusa renewal requires a new login"
                    )
                result = _decode_refresh_attempt(
                    data.get("refresh_attempt"), self._identity["customer_id"]
                )
                tokens = result.tokens
            else:
                result = tokens = _decode_tokens(
                    data.get("tokens"), self._identity["customer_id"]
                )
            if data.get("session_id") != tokens.session_id:
                raise MedusaAuthenticationError("Medusa session requires a new login")
            self._session_id = tokens.session_id
            self._revision = data["revision"]
            return result

    async def async_save(self, tokens: MedusaTokens | None) -> None:
        """Await an atomic write and verify it before any token is consumed.

        HA Store can suppress disk write errors or defer writes during shutdown.
        Reading with a fresh Store and a unique revision detects both cases.
        """

        async with self._lock:
            await self._async_save_locked(tokens)

    async def async_save_refresh_attempt(self, attempt: MedusaRefreshAttempt) -> None:
        """Confirm one purpose-bound renewal identity on disk before sending it."""

        async with self._lock:
            try:
                validate_refresh_attempt(attempt)
            except ValueError:
                raise MedusaAuthenticationError(
                    "Medusa renewal requires a new login"
                ) from None
            attempt_data = asdict(attempt)
            attempt_data["tokens"] = _encode_tokens(attempt.tokens)
            validated = _decode_refresh_attempt(
                attempt_data, self._identity["customer_id"]
            )
            existing = await self._read_existing()
            if (
                self._same_identity(existing)
                and existing.get("state") == "refresh_pending"
                and existing.get("tokens") is None
                and existing.get("refresh_attempt") == attempt_data
                and isinstance(existing.get("revision"), str)
                and existing["revision"]
            ):
                # The pending write may have succeeded before its read-back
                # failed. Confirm this exact purpose/key/window only; never
                # replace another attempt or reactivate its old credentials.
                self._revision = existing["revision"]
                return
            self._assert_binding(existing)
            if existing is None or validated.tokens.session_id != self._session_id:
                raise MedusaAuthenticationError("Medusa renewal binding changed")
            if existing.get("state") == "refresh_pending":
                previous = _decode_refresh_attempt(
                    existing.get("refresh_attempt"), self._identity["customer_id"]
                )
                if (
                    replace(previous, retry_not_before=0)
                    != replace(validated, retry_not_before=0)
                    or validated.retry_not_before < previous.retry_not_before
                ):
                    raise MedusaAuthenticationError("Medusa renewal binding changed")
                if validated.retry_not_before == previous.retry_not_before:
                    return
            elif existing.get("state") != "active" or not _same_generation(
                validated.tokens,
                _decode_tokens(existing.get("tokens"), self._identity["customer_id"]),
            ):
                raise MedusaAuthenticationError("Medusa renewal binding changed")
            await self._commit(
                {
                    **self._identity,
                    "session_id": self._session_id,
                    "revision": uuid4().hex,
                    "state": "refresh_pending",
                    "tokens": None,
                    "refresh_attempt": attempt_data,
                }
            )

    async def async_replace(self, tokens: MedusaTokens) -> None:
        """Bind an explicitly reauthenticated entry to its new session."""

        async with self._lock:
            self._session_id = tokens.session_id
            await self._async_save_locked(tokens, replace_session=True)

    async def _async_save_locked(
        self, tokens: MedusaTokens | None, *, replace_session: bool = False
    ) -> None:
        if tokens is not None:
            _decode_tokens(asdict(tokens), self._identity["customer_id"])
            if tokens.session_id != self._session_id:
                raise MedusaAuthenticationError("Medusa session binding changed")
        existing = await self._read_existing()
        token_data = _encode_tokens(tokens) if tokens is not None else None
        if not replace_session:
            # A committed write followed by a failed read-back can be confirmed
            # later only if the exact active result is still authoritative. This
            # is a read, not an overwrite of another rotation or pending attempt.
            if (
                tokens is not None
                and self._same_identity(existing)
                and existing.get("revision") != self._revision
                and existing.get("state") == "active"
                and existing.get("tokens") == token_data
                and isinstance(existing.get("revision"), str)
                and existing["revision"]
            ):
                self._revision = existing["revision"]
                return
            self._assert_binding(existing)
            if (
                tokens is not None
                and existing is not None
                and (existing.get("state") == "refresh_pending")
            ):
                pending = _decode_refresh_attempt(
                    existing.get("refresh_attempt"), self._identity["customer_id"]
                )
                if (
                    tokens.access_token == pending.tokens.access_token
                    or tokens.refresh_token == pending.tokens.refresh_token
                ):
                    raise MedusaAuthenticationError("Medusa renewal was not completed")
        data = {
            **self._identity,
            "session_id": self._session_id,
            "revision": uuid4().hex,
            "state": "active" if tokens is not None else "reauth_required",
            "tokens": token_data,
        }
        await self._commit(data)

    async def _read_existing(self) -> dict[str, Any] | None:
        try:
            return await self._store().async_load()
        except Exception:
            raise MedusaSessionStoreError(
                "Medusa session storage is unavailable"
            ) from None

    def _same_identity(self, existing: Any) -> bool:
        return bool(
            isinstance(existing, dict)
            and existing.get("session_id") == self._session_id
            and all(existing.get(key) == value for key, value in self._identity.items())
        )

    def _assert_binding(self, existing: Any) -> None:
        if (existing is None and self._revision is not None) or (
            existing is not None
            and (
                not self._same_identity(existing)
                or existing.get("revision") != self._revision
            )
        ):
            # Generation/revision CAS also blocks late callbacks after another
            # instance has completed the same pending renewal after a restart.
            raise MedusaAuthenticationError("Medusa session binding changed")

    async def _commit(self, data: dict[str, Any]) -> None:
        task = asyncio.create_task(self._write_and_verify(data))
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                # The executor write cannot be cancelled. Keep the shared lock
                # until it finishes so a later tombstone is always written last.
                cancelled = True
        if cancelled:
            # Retrieve a possible write error without replacing cancellation.
            try:
                task.result()
            except Exception:
                pass
            raise asyncio.CancelledError
        task.result()

    async def _write_and_verify(self, data: dict[str, Any]) -> None:
        try:
            await self._store().async_save(data)
            if await self._store().async_load() != data:
                raise MedusaSessionStoreError(
                    "Medusa session storage write was not confirmed"
                )
            self._revision = data["revision"]
        except Exception:
            raise MedusaSessionStoreError(
                "Medusa session storage write was not confirmed"
            ) from None

    async def async_remove(self) -> None:
        """Remove the private session file after explicit entry removal."""

        async with self._lock:
            await self._store().async_remove()
