"""Medusa Protect Home Assistant integration."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from math import isfinite
from typing import TypeAlias

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import MedusaApiClient, MedusaAuthenticationError
from .command_store import MedusaCommandStore
from .const import (
    API_ENVIRONMENTS,
    CONF_ACCESS_TOKEN,
    CONF_ACCESS_TOKEN_EXPIRES_AT,
    CONF_AUTH_VERSION,
    CONF_CUSTOMER_ID,
    CONF_DEVICE_ID,
    CONF_ENVIRONMENT,
    CONF_REFRESH_TOKEN,
    CONF_REFRESH_TOKEN_EXPIRES_AT,
    CONF_SCAN_INTERVAL,
    CONF_SCOPES,
    CONF_SESSION_ID,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    HA_AUTH_VERSION,
)
from .coordinator import MedusaDataUpdateCoordinator
from .models import MedusaTokens
from .refresh_models import MedusaRefreshAttempt
from .session_store import (
    CONF_SESSION_STORAGE_VERSION,
    SESSION_STORAGE_VERSION,
    MedusaSessionStore,
    MedusaSessionStoreError,
    normalize_session_scopes,
)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SENSOR,
]


@dataclass(slots=True)
class MedusaRuntimeData:
    """Runtime objects associated with one customer account."""

    client: MedusaApiClient
    coordinator: MedusaDataUpdateCoordinator


MedusaConfigEntry: TypeAlias = ConfigEntry[MedusaRuntimeData]

_AUTH_KEYS = frozenset(
    {
        CONF_AUTH_VERSION,
        CONF_ACCESS_TOKEN,
        CONF_ACCESS_TOKEN_EXPIRES_AT,
        CONF_REFRESH_TOKEN,
        CONF_REFRESH_TOKEN_EXPIRES_AT,
        CONF_SESSION_ID,
        CONF_SCOPES,
    }
)


def _session_store(hass: HomeAssistant, entry: MedusaConfigEntry) -> MedusaSessionStore:
    """Validate the stable entry identity before opening its session store."""

    data = entry.data
    environment = data.get(CONF_ENVIRONMENT)
    if environment not in API_ENVIRONMENTS:
        raise ConfigEntryAuthFailed("Please sign in to Medusa Protect again")
    for key in (CONF_CUSTOMER_ID, CONF_DEVICE_ID):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ConfigEntryAuthFailed("Please sign in to Medusa Protect again")
    customer_id = data[CONF_CUSTOMER_ID]
    expected_unique_id = (
        customer_id if environment == "production" else f"{environment}:{customer_id}"
    )
    if entry.unique_id != expected_unique_id:
        raise ConfigEntryAuthFailed("Please sign in to Medusa Protect again")
    return MedusaSessionStore(
        hass,
        entry.entry_id,
        environment=environment,
        customer_id=customer_id,
        device_id=data[CONF_DEVICE_ID],
    )


def _session_tokens(entry: MedusaConfigEntry) -> MedusaTokens:
    """Import a fresh dedicated HA session; never accept legacy Core tokens."""

    data = entry.data
    if data.get(CONF_AUTH_VERSION) != HA_AUTH_VERSION:
        raise ConfigEntryAuthFailed("Please sign in to Medusa Protect again")
    for key in (CONF_ACCESS_TOKEN, CONF_REFRESH_TOKEN, CONF_SESSION_ID):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ConfigEntryAuthFailed("Please sign in to Medusa Protect again")
    try:
        access_expiry = float(data[CONF_ACCESS_TOKEN_EXPIRES_AT])
        refresh_expiry = float(data[CONF_REFRESH_TOKEN_EXPIRES_AT])
        scopes = normalize_session_scopes(data.get(CONF_SCOPES, ()))
        if not all(
            isfinite(value) and value > 0 for value in (access_expiry, refresh_expiry)
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError, MedusaAuthenticationError):
        raise ConfigEntryAuthFailed("Please sign in to Medusa Protect again") from None
    return MedusaTokens(
        access_token=data[CONF_ACCESS_TOKEN],
        access_token_expires_at=access_expiry,
        refresh_token=data[CONF_REFRESH_TOKEN],
        session_id=data[CONF_SESSION_ID],
        customer_id=data[CONF_CUSTOMER_ID],
        refresh_token_expires_at=refresh_expiry,
        scopes=scopes,
    )


async def async_migrate_entry(hass: HomeAssistant, entry: MedusaConfigEntry) -> bool:
    """Retain existing account identity, but never reuse legacy Core tokens."""

    if entry.version > 2:
        return False
    if entry.version == 1:
        data = {
            key: value for key, value in entry.data.items() if key not in _AUTH_KEYS
        }
        data[CONF_ENVIRONMENT] = "production"
        if entry.unique_id:
            data[CONF_CUSTOMER_ID] = entry.unique_id
        hass.config_entries.async_update_entry(entry, data=data, version=2)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: MedusaConfigEntry) -> bool:
    """Set up Medusa Protect from a UI config entry."""

    _disable_legacy_valves(hass, entry)
    store = _session_store(hass, entry)
    fallback = (
        _session_tokens(entry)
        if CONF_SESSION_STORAGE_VERSION not in entry.data
        else None
    )
    try:
        session = await store.async_load(fallback)
    except MedusaAuthenticationError:
        raise ConfigEntryAuthFailed("Please sign in to Medusa Protect again") from None
    except MedusaSessionStoreError:
        raise ConfigEntryNotReady("Medusa session storage is unavailable") from None

    pending = session if isinstance(session, MedusaRefreshAttempt) else None
    tokens = None if pending is not None else session
    customer_id = entry.data[CONF_CUSTOMER_ID]

    def clear_entry_tokens() -> None:
        # A pending rotation is owned by the private store, never by delayed
        # config-entry writes. Old mirrored tokens must not look usable.
        data = {
            key: value for key, value in entry.data.items() if key not in _AUTH_KEYS
        }
        data[CONF_SESSION_STORAGE_VERSION] = SESSION_STORAGE_VERSION
        hass.config_entries.async_update_entry(entry, data=data)

    async def save_tokens(updated: MedusaTokens | None) -> None:
        data = {
            key: value for key, value in entry.data.items() if key not in _AUTH_KEYS
        }
        if updated is not None:
            if updated.customer_id != customer_id:
                raise ConfigEntryAuthFailed("Please sign in to Medusa Protect again")
            data.update(
                {
                    CONF_AUTH_VERSION: HA_AUTH_VERSION,
                    CONF_ACCESS_TOKEN: updated.access_token,
                    CONF_ACCESS_TOKEN_EXPIRES_AT: updated.access_token_expires_at,
                    CONF_REFRESH_TOKEN: updated.refresh_token,
                    CONF_REFRESH_TOKEN_EXPIRES_AT: updated.refresh_token_expires_at,
                    CONF_SESSION_ID: updated.session_id,
                    CONF_SCOPES: list(updated.scopes),
                }
            )
        # Config-entry writes are delayed. The private store is authoritative
        # and must confirm its write before the API may consume a rotating token.
        await store.async_save(updated)
        data[CONF_SESSION_STORAGE_VERSION] = SESSION_STORAGE_VERSION
        hass.config_entries.async_update_entry(
            entry,
            data=data,
        )

    async def save_refresh_attempt(attempt: MedusaRefreshAttempt) -> None:
        if attempt.tokens.customer_id != customer_id:
            raise ConfigEntryAuthFailed("Please sign in to Medusa Protect again")
        await store.async_save_refresh_attempt(attempt)
        clear_entry_tokens()

    try:
        if pending is not None:
            # Do not replace a durable pending rotation with a reauth marker or
            # resurrect its old token generation during Home Assistant startup.
            clear_entry_tokens()
        else:
            await save_tokens(tokens)
    except MedusaAuthenticationError:
        # A concurrent reauthentication can supersede this startup generation.
        # Reload the authoritative store instead of discarding the new session.
        raise ConfigEntryNotReady("Medusa session changed during setup") from None
    except MedusaSessionStoreError:
        raise ConfigEntryNotReady("Medusa session storage is unavailable") from None

    client = MedusaApiClient(
        async_get_clientsession(hass),
        base_url=API_ENVIRONMENTS[entry.data[CONF_ENVIRONMENT]],
        device_id=entry.data[CONF_DEVICE_ID],
        tokens=tokens,
        token_callback=save_tokens,
        pending_refresh=pending,
        refresh_attempt_callback=save_refresh_attempt,
    )
    scan_interval = int(entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
    coordinator = MedusaDataUpdateCoordinator(
        hass,
        entry,
        client,
        update_interval=timedelta(seconds=scan_interval),
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = MedusaRuntimeData(client=client, coordinator=coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


def _disable_legacy_valves(hass: HomeAssistant, entry: MedusaConfigEntry) -> None:
    """Retain legacy valve identities/history without misleading UI controls."""

    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if (
            entity.config_entry_id == entry.entry_id
            and entity.platform == DOMAIN
            and entity.domain == Platform.VALVE
            and entity.disabled_by is None
        ):
            registry.async_update_entity(
                entity.entity_id, disabled_by=er.RegistryEntryDisabler.INTEGRATION
            )


async def async_unload_entry(hass: HomeAssistant, entry: MedusaConfigEntry) -> bool:
    """Unload an account and all of its platforms."""

    runtime = getattr(entry, "runtime_data", None)
    coordinator = getattr(runtime, "coordinator", None)
    shutdown = getattr(coordinator, "async_shutdown", None)
    if callable(shutdown):
        await shutdown()
    unloaded = False
    try:
        unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
        return unloaded
    finally:
        if not unloaded:
            resume = getattr(coordinator, "async_resume_after_failed_unload", None)
            if callable(resume):
                await resume()


async def async_remove_entry(hass: HomeAssistant, entry: MedusaConfigEntry) -> None:
    """Best-effort revoke of this HA session on explicit integration removal."""

    try:
        store = _session_store(hass, entry)
    except ConfigEntryAuthFailed:
        return
    try:
        runtime = getattr(entry, "runtime_data", None)
        if runtime is not None:
            client = runtime.client
        else:
            fallback = (
                _session_tokens(entry)
                if CONF_SESSION_STORAGE_VERSION not in entry.data
                else None
            )
            session = await store.async_load(fallback)
            pending = session if isinstance(session, MedusaRefreshAttempt) else None
            client = MedusaApiClient(
                async_get_clientsession(hass),
                base_url=API_ENVIRONMENTS[entry.data[CONF_ENVIRONMENT]],
                device_id=entry.data[CONF_DEVICE_ID],
                tokens=None if pending is not None else session,
                token_callback=store.async_save,
                pending_refresh=pending,
                refresh_attempt_callback=store.async_save_refresh_attempt,
            )
        await client.async_revoke_session()
    except Exception:
        # Removal also works offline. The user can revoke the session in Medusa
        # if the server could not be reached. Never log credential-bearing errors.
        pass
    finally:
        try:
            await store.async_remove()
        except Exception:
            pass
        try:
            await MedusaCommandStore(
                hass,
                entry.entry_id,
                customer_id=entry.data[CONF_CUSTOMER_ID],
                environment=entry.data[CONF_ENVIRONMENT],
            ).async_remove()
        except Exception:
            pass
