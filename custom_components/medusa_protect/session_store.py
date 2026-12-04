"""Authoritative, awaited storage for rotating Home Assistant sessions."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from math import isfinite
from typing import Any
from uuid import uuid4

from homeassistant.helpers.storage import Store

from .api import MedusaApiError, MedusaAuthenticationError
from .const import DOMAIN, HA_AUTH_VERSION
from .models import MedusaTokens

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
        for expiry in (tokens.access_token_expires_at, tokens.refresh_token_expires_at):
            if (
                isinstance(expiry, bool)
                or not isfinite(float(expiry))
                or float(expiry) <= 0
            ):
                raise ValueError
    except (TypeError, ValueError):
        raise MedusaAuthenticationError("Medusa session requires a new login") from None
    return tokens


class MedusaSessionStore:
    """Store current tokens or a durable reauthentication marker per entry.

    Home Assistant config entries save on a delay. They are only a mirror once
    this store exists. Before consuming a refresh token, the client must await
    ``async_save(None)``. A process restart then cannot reuse stale entry tokens.
    """

    def __init__(
        self, hass, entry_id: str, *, environment: str, customer_id: str, device_id: str
    ) -> None:
        self._hass = hass
        self._key = f"{DOMAIN}.session.{entry_id}"
        locks = hass.data.setdefault(f"{DOMAIN}.session_store_locks", {})
        self._lock = locks.setdefault(self._key, asyncio.Lock())
        self._session_id: str | None = None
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

    async def async_load(self, fallback: MedusaTokens | None = None) -> MedusaTokens:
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
                or data.get("state") != "active"
            ):
                raise MedusaAuthenticationError("Medusa session requires a new login")
            tokens = _decode_tokens(data.get("tokens"), self._identity["customer_id"])
            if data.get("session_id") != tokens.session_id:
                raise MedusaAuthenticationError("Medusa session requires a new login")
            self._session_id = tokens.session_id
            return tokens

    async def async_save(self, tokens: MedusaTokens | None) -> None:
        """Await an atomic write and verify it before any token is consumed.

        HA Store can suppress disk write errors or defer writes during shutdown.
        Reading with a fresh Store and a unique revision detects both cases.
        """

        async with self._lock:
            await self._async_save_locked(tokens)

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
        existing = await self._store().async_load()
        if (
            not replace_session
            and existing is not None
            and (
                not isinstance(existing, dict)
                or existing.get("session_id") != self._session_id
                or any(
                    existing.get(key) != value for key, value in self._identity.items()
                )
            )
        ):
            # A new login can replace the store while the old coordinator is
            # unloading. Its late callbacks must never overwrite the new login.
            raise MedusaAuthenticationError("Medusa session binding changed")
        token_data = asdict(tokens) if tokens is not None else None
        if token_data is not None:
            # HA Store uses JSON: canonical lists keep read-back verification exact.
            token_data["scopes"] = list(tokens.scopes)
        data = {
            **self._identity,
            "session_id": self._session_id,
            "revision": uuid4().hex,
            "state": "active" if tokens is not None else "reauth_required",
            "tokens": token_data,
        }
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
        except Exception:
            raise MedusaSessionStoreError(
                "Medusa session storage write was not confirmed"
            ) from None

    async def async_remove(self) -> None:
        """Remove the private session file after explicit entry removal."""

        async with self._lock:
            await self._store().async_remove()
