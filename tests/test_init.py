"""Isolated lifecycle tests for the real integration setup module."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import time
import types
import unittest
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from unittest.mock import AsyncMock, patch

from session_store_stub import MemoryStore

INTEGRATION_PATH = Path(__file__).parents[1] / "custom_components" / "medusa_protect"
TEST_PACKAGE = "medusa_init_under_test"


class ConfigEntry:
    """Minimal generic config entry used by the production type alias."""

    def __class_getitem__(cls, _item):
        return cls


class ConfigEntryAuthFailed(Exception):
    """HA requests a new personal login before setup can continue."""


class ConfigEntryNotReady(Exception):
    """HA can retry unavailable local session storage."""


class MedusaApiError(Exception):
    """API base error for isolated session-store imports."""


class MedusaAuthenticationError(MedusaApiError):
    """Stored authentication is no longer usable."""


class Platform:
    """Platform values used by the production setup module."""

    BINARY_SENSOR = "binary_sensor"
    BUTTON = "button"
    SENSOR = "sensor"
    VALVE = "valve"


@dataclass(frozen=True)
class MedusaTokens:
    """Token value object expected by the production setup module."""

    access_token: str
    access_token_expires_at: float
    refresh_token: str | None = None
    session_id: str | None = None
    customer_id: str | None = None
    refresh_token_expires_at: float | None = None
    scopes: tuple[str, ...] = ()


class FakeApiClient:
    """Capture API client construction and its token callback."""

    instances: list["FakeApiClient"] = []

    def __init__(self, session, **kwargs) -> None:
        self.session = session
        self.kwargs = kwargs
        self.token_callback = kwargs.get("token_callback")
        self.async_revoke_session = AsyncMock()
        self.instances.append(self)


class FakeCoordinator:
    """Capture first refresh behaviour without importing Home Assistant."""

    instances: list["FakeCoordinator"] = []
    first_refresh_error: Exception | None = None

    def __init__(self, hass, entry, client, *, update_interval) -> None:
        self.hass = hass
        self.entry = entry
        self.client = client
        self.update_interval = update_interval
        self.first_refresh_count = 0
        self.instances.append(self)

    async def async_config_entry_first_refresh(self) -> None:
        self.first_refresh_count += 1
        if self.first_refresh_error is not None:
            raise self.first_refresh_error


class FakeConfigEntries:
    """Record Home Assistant config-entry lifecycle calls."""

    def __init__(self) -> None:
        self.updated: list[tuple[object, dict]] = []
        self.forwarded: list[tuple[object, list[str]]] = []
        self.unloaded: list[tuple[object, list[str]]] = []

    def async_update_entry(
        self, entry, *, data: dict, version: int | None = None
    ) -> None:
        entry.data = data
        if version is not None:
            entry.version = version
        self.updated.append((entry, data))

    async def async_forward_entry_setups(self, entry, platforms: list[str]) -> None:
        self.forwarded.append((entry, platforms))

    async def async_unload_platforms(self, entry, platforms: list[str]) -> bool:
        self.unloaded.append((entry, platforms))
        return True


class FakeHass:
    """Home Assistant surface needed by setup and unload."""

    def __init__(self) -> None:
        self.session = object()
        self.config_entries = FakeConfigEntries()
        self.data = {}
        self.entity_registry = FakeEntityRegistry()


class RegistryEntryDisabler(StrEnum):
    """Disable reasons preserved by the migration."""

    INTEGRATION = "integration"
    USER = "user"
    DEVICE = "device"


@dataclass(frozen=True)
class FakeRegistryEntry:
    """Stable identity and user customizations of a registered entity."""

    entity_id: str = "valve.synthetic_water_valve"
    config_entry_id: str = "entry-1"
    platform: str = "medusa_protect"
    unique_id: str = "synthetic-device_water_valve"
    name: str = "Custom water valve"
    device_id: str = "synthetic-registry-device"
    disabled_by: RegistryEntryDisabler | None = None

    @property
    def domain(self) -> str:
        return self.entity_id.split(".", 1)[0]


class FakeEntityRegistry:
    """Capture exact registry updates without permitting entity deletion."""

    def __init__(self, entries=()) -> None:
        self.entities = {entry.entity_id: entry for entry in entries}
        self.updates: list[tuple[str, dict]] = []

    def async_update_entity(self, entity_id: str, **updates):
        self.updates.append((entity_id, updates))
        updated = replace(self.entities[entity_id], **updates)
        self.entities[entity_id] = updated
        return updated


class FakeEntry:
    """Config entry fields read and written by the integration."""

    def __init__(self) -> None:
        self.data = {
            "access_token": "access-old",
            "access_token_expires_at": 1000.0,
            "refresh_token": "refresh-old",
            "device_id": "home-assistant-test",
            "email": "user@example.test",
            "environment": "development",
            "auth_version": 2,
            "session_id": "session-original",
            "customer_id": "customer-1",
            "refresh_token_expires_at": time.time() + 86400,
        }
        self.unique_id = "development:customer-1"
        self.entry_id = "entry-1"
        self.version = 2
        self.options = {"scan_interval": 120}
        self.runtime_data = None


def load_integration_module():
    """Load the real __init__.py against a small dependency surface."""

    homeassistant = types.ModuleType("homeassistant")
    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = ConfigEntry
    const = types.ModuleType("homeassistant.const")
    const.Platform = Platform
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = object
    exceptions = types.ModuleType("homeassistant.exceptions")
    exceptions.ConfigEntryAuthFailed = ConfigEntryAuthFailed
    exceptions.ConfigEntryNotReady = ConfigEntryNotReady
    helpers = types.ModuleType("homeassistant.helpers")
    helpers.__path__ = []
    aiohttp_client = types.ModuleType("homeassistant.helpers.aiohttp_client")
    aiohttp_client.async_get_clientsession = lambda hass: hass.session
    entity_registry = types.ModuleType("homeassistant.helpers.entity_registry")
    entity_registry.async_get = lambda hass: hass.entity_registry
    entity_registry.async_entries_for_config_entry = lambda registry, entry_id: [
        entity
        for entity in registry.entities.values()
        if entity.config_entry_id == entry_id
    ]
    entity_registry.RegistryEntryDisabler = RegistryEntryDisabler
    helpers.entity_registry = entity_registry
    storage = types.ModuleType("homeassistant.helpers.storage")
    storage.Store = MemoryStore
    homeassistant.config_entries = config_entries
    homeassistant.helpers = helpers

    sys.modules["homeassistant"] = homeassistant
    sys.modules["homeassistant.config_entries"] = config_entries
    sys.modules["homeassistant.const"] = const
    sys.modules["homeassistant.core"] = core
    sys.modules["homeassistant.exceptions"] = exceptions
    sys.modules["homeassistant.helpers"] = helpers
    sys.modules["homeassistant.helpers.aiohttp_client"] = aiohttp_client
    sys.modules["homeassistant.helpers.entity_registry"] = entity_registry
    sys.modules["homeassistant.helpers.storage"] = storage

    api = types.ModuleType(f"{TEST_PACKAGE}.api")
    api.MedusaApiClient = FakeApiClient
    api.MedusaApiError = MedusaApiError
    api.MedusaAuthenticationError = MedusaAuthenticationError
    constants = types.ModuleType(f"{TEST_PACKAGE}.const")
    constants.API_ENVIRONMENTS = {
        "production": "https://api.example.test/v1",
        "development": "https://dev-api.example.test/v1",
    }
    constants.HA_AUTH_VERSION = 2
    constants.DOMAIN = "medusa_protect"
    constants.CONF_ACCESS_TOKEN = "access_token"
    constants.CONF_ACCESS_TOKEN_EXPIRES_AT = "access_token_expires_at"
    constants.CONF_AUTH_VERSION = "auth_version"
    constants.CONF_CUSTOMER_ID = "customer_id"
    constants.CONF_ENVIRONMENT = "environment"
    constants.CONF_SESSION_ID = "session_id"
    constants.CONF_REFRESH_TOKEN_EXPIRES_AT = "refresh_token_expires_at"
    constants.CONF_DEVICE_ID = "device_id"
    constants.CONF_REFRESH_TOKEN = "refresh_token"
    constants.CONF_SCAN_INTERVAL = "scan_interval"
    constants.CONF_SCOPES = "scopes"
    constants.DEFAULT_SCAN_INTERVAL = 60
    coordinator = types.ModuleType(f"{TEST_PACKAGE}.coordinator")
    coordinator.MedusaDataUpdateCoordinator = FakeCoordinator
    models = types.ModuleType(f"{TEST_PACKAGE}.models")
    models.MedusaTokens = MedusaTokens

    sys.modules[api.__name__] = api
    sys.modules[constants.__name__] = constants
    sys.modules[coordinator.__name__] = coordinator
    sys.modules[models.__name__] = models

    spec = importlib.util.spec_from_file_location(
        TEST_PACKAGE,
        INTEGRATION_PATH / "__init__.py",
        submodule_search_locations=[str(INTEGRATION_PATH)],
    )
    if spec is None or spec.loader is None:
        raise AssertionError("Unable to load Medusa integration setup module")
    module = importlib.util.module_from_spec(spec)
    sys.modules[TEST_PACKAGE] = module
    spec.loader.exec_module(module)
    return module


integration = load_integration_module()


class IntegrationLifecycleTests(unittest.IsolatedAsyncioTestCase):
    """Verify setup, token persistence, first-refresh failure and unload."""

    def setUp(self) -> None:
        FakeApiClient.instances.clear()
        FakeCoordinator.instances.clear()
        FakeCoordinator.first_refresh_error = None

    async def test_confirmed_open_scope_survives_json_storage_and_restart(self) -> None:
        hass = FakeHass()
        entry = FakeEntry()
        scopes = [
            "customer:profile:read",
            "customer:devices:read",
            "customer:consumption:read",
            "customer:valve:close",
            "customer:valve:open",
        ]
        entry.data["scopes"] = scopes
        original_save = MemoryStore.async_save

        async def json_save(store, data):
            await original_save(store, json.loads(json.dumps(data)))

        with patch.object(MemoryStore, "async_save", new=json_save):
            await integration.async_setup_entry(hass, entry)
            tokens = entry.runtime_data.client.kwargs["tokens"]
            self.assertEqual(tokens.scopes, tuple(scopes))
            await entry.runtime_data.client.token_callback(
                replace(
                    tokens,
                    access_token="rotated-access",
                    refresh_token="rotated-refresh",
                )
            )
            self.assertEqual(entry.data["scopes"], scopes)
            # The authoritative store wins over an outdated entry mirror.
            entry.data.pop("scopes")
            await integration.async_setup_entry(hass, entry)
            restored = entry.runtime_data.client.kwargs["tokens"]
            self.assertEqual(restored.scopes, tuple(scopes))
            self.assertEqual(restored.access_token, "rotated-access")
            await entry.runtime_data.client.token_callback(None)
            self.assertNotIn("scopes", entry.data)

    async def test_legacy_session_does_not_gain_open_scope(self) -> None:
        hass = FakeHass()
        entry = FakeEntry()
        await integration.async_setup_entry(hass, entry)
        self.assertEqual(entry.runtime_data.client.kwargs["tokens"].scopes, ())
        for data in hass.session_storage.values():
            if isinstance(data, dict) and data.get("tokens"):
                data["tokens"].pop("scopes", None)
        await integration.async_setup_entry(hass, entry)
        self.assertEqual(entry.runtime_data.client.kwargs["tokens"].scopes, ())

    async def test_invalid_scope_metadata_never_grants_open_permission(self) -> None:
        for scopes in (
            None,
            "customer:valve:open",
            ["customer:valve:open"],
            ["customer:valve:open"] * 2,
            [False],
            {"customer:valve:open": True},
        ):
            with self.subTest(scopes=scopes):
                hass = FakeHass()
                entry = FakeEntry()
                entry.data["scopes"] = scopes
                with self.assertRaises(ConfigEntryAuthFailed):
                    await integration.async_setup_entry(hass, entry)
                self.assertFalse(hasattr(entry, "runtime_data") and entry.runtime_data)

    async def test_setup_builds_runtime_and_persists_refreshed_tokens(self) -> None:
        hass = FakeHass()
        entry = FakeEntry()

        result = await integration.async_setup_entry(hass, entry)

        self.assertTrue(result)
        self.assertEqual(len(FakeApiClient.instances), 1)
        client = FakeApiClient.instances[0]
        self.assertIs(client.session, hass.session)
        self.assertEqual(client.kwargs["base_url"], "https://dev-api.example.test/v1")
        self.assertEqual(client.kwargs["device_id"], "home-assistant-test")
        self.assertEqual(client.kwargs["tokens"].access_token, "access-old")

        coordinator = FakeCoordinator.instances[0]
        self.assertIs(entry.runtime_data.client, client)
        self.assertIs(entry.runtime_data.coordinator, coordinator)
        self.assertEqual(coordinator.first_refresh_count, 1)
        self.assertEqual(coordinator.update_interval.total_seconds(), 120)
        self.assertEqual(
            hass.config_entries.forwarded,
            [(entry, ["binary_sensor", "button", "sensor"])],
        )

        await client.token_callback(
            MedusaTokens(
                "access-new",
                2000.0,
                "refresh-new",
                "session-original",
                "customer-1",
                5000.0,
            )
        )

        self.assertEqual(entry.data["access_token"], "access-new")
        self.assertEqual(entry.data["access_token_expires_at"], 2000.0)
        self.assertEqual(entry.data["refresh_token"], "refresh-new")
        self.assertEqual(entry.data["email"], "user@example.test")
        self.assertEqual(entry.data["session_id"], "session-original")
        self.assertEqual(entry.data["refresh_token_expires_at"], 5000.0)
        self.assertEqual(entry.data["auth_version"], 2)
        self.assertEqual(len(hass.config_entries.updated), 2)

    async def test_first_refresh_failure_stops_platform_setup(self) -> None:
        hass = FakeHass()
        entry = FakeEntry()
        FakeCoordinator.first_refresh_error = RuntimeError("refresh failed")

        with self.assertRaisesRegex(RuntimeError, "refresh failed"):
            await integration.async_setup_entry(hass, entry)

        self.assertIsNone(entry.runtime_data)
        self.assertEqual(hass.config_entries.forwarded, [])

    async def test_unload_forwards_all_platforms(self) -> None:
        hass = FakeHass()
        entry = FakeEntry()
        await integration.async_setup_entry(hass, entry)
        client = entry.runtime_data.client
        entry.runtime_data.coordinator.async_shutdown = AsyncMock()

        result = await integration.async_unload_entry(hass, entry)

        self.assertTrue(result)
        entry.runtime_data.coordinator.async_shutdown.assert_awaited_once()
        self.assertEqual(
            hass.config_entries.unloaded,
            [(entry, ["binary_sensor", "button", "sensor"])],
        )
        client.async_revoke_session.assert_not_awaited()

    async def test_failed_unload_resumes_existing_coordinator_without_new_setup(self):
        for failure in (False, RuntimeError("unload failed")):
            with self.subTest(failure=failure):
                hass = FakeHass()
                entry = FakeEntry()
                await integration.async_setup_entry(hass, entry)
                coordinator = entry.runtime_data.coordinator
                coordinator.async_shutdown = AsyncMock()
                coordinator.async_resume_after_failed_unload = AsyncMock()
                hass.config_entries.async_unload_platforms = AsyncMock(
                    return_value=False,
                    side_effect=failure if isinstance(failure, Exception) else None,
                )
                if isinstance(failure, Exception):
                    with self.assertRaisesRegex(RuntimeError, "unload failed"):
                        await integration.async_unload_entry(hass, entry)
                else:
                    self.assertFalse(await integration.async_unload_entry(hass, entry))
                coordinator.async_shutdown.assert_awaited_once()
                coordinator.async_resume_after_failed_unload.assert_awaited_once()
                self.assertIs(entry.runtime_data.coordinator, coordinator)
                entry.runtime_data.client.async_revoke_session.assert_not_awaited()

    async def test_old_entry_migrates_to_production_and_reauth_without_http(
        self,
    ) -> None:
        hass = FakeHass()
        entry = FakeEntry()
        entry.version = 1
        entry.unique_id = "customer-1"
        entry.data.pop("environment")
        entry.data.pop("customer_id")
        self.assertTrue(await integration.async_migrate_entry(hass, entry))
        self.assertEqual(entry.version, 2)
        self.assertEqual(entry.unique_id, "customer-1")
        self.assertEqual(entry.data["environment"], "production")
        self.assertEqual(entry.data["customer_id"], "customer-1")
        for key in integration._AUTH_KEYS:
            self.assertNotIn(key, entry.data)
        self.assertEqual(entry.data["email"], "user@example.test")
        self.assertEqual(entry.data["device_id"], "home-assistant-test")
        self.assertEqual(entry.options, {"scan_interval": 120})
        with self.assertRaises(ConfigEntryAuthFailed):
            await integration.async_setup_entry(hass, entry)
        self.assertEqual(FakeApiClient.instances, [])

    async def test_future_entry_version_is_not_downgraded(self) -> None:
        entry = FakeEntry()
        entry.version = 3
        hass = FakeHass()
        self.assertFalse(await integration.async_migrate_entry(hass, entry))
        self.assertEqual(hass.config_entries.updated, [])

    async def test_incomplete_or_mismatched_session_never_constructs_http_client(
        self,
    ) -> None:
        cases = (
            ("auth_version", None),
            ("auth_version", 1),
            ("environment", None),
            ("environment", "https://untrusted.example.test"),
            ("customer_id", "another-customer"),
            ("session_id", None),
            ("session_id", ""),
            ("refresh_token", None),
            ("access_token", None),
            ("refresh_token_expires_at", None),
            ("refresh_token_expires_at", float("nan")),
            ("access_token_expires_at", float("inf")),
        )
        for key, value in cases:
            with self.subTest(key=key, value=value):
                entry = FakeEntry()
                entry.data[key] = value
                with self.assertRaises(ConfigEntryAuthFailed):
                    await integration.async_setup_entry(FakeHass(), entry)
        self.assertEqual(FakeApiClient.instances, [])

    async def test_production_entry_never_sends_credentials_to_development(
        self,
    ) -> None:
        entry = FakeEntry()
        entry.data["environment"] = "production"
        entry.unique_id = "customer-1"
        await integration.async_setup_entry(FakeHass(), entry)
        self.assertEqual(
            entry.runtime_data.client.kwargs["base_url"], "https://api.example.test/v1"
        )

    async def test_token_invalidation_persists_and_prevents_restart_replay(
        self,
    ) -> None:
        entry = FakeEntry()
        hass = FakeHass()
        await integration.async_setup_entry(hass, entry)
        client = entry.runtime_data.client
        await client.token_callback(None)
        for key in integration._AUTH_KEYS:
            self.assertNotIn(key, entry.data)
        self.assertEqual(entry.data["customer_id"], "customer-1")
        self.assertEqual(entry.data["environment"], "development")
        self.assertEqual(entry.data["email"], "user@example.test")
        self.assertEqual(entry.unique_id, "development:customer-1")
        count = len(FakeApiClient.instances)
        with self.assertRaises(ConfigEntryAuthFailed):
            await integration.async_setup_entry(hass, entry)
        self.assertEqual(len(FakeApiClient.instances), count)

    async def test_rotated_pair_can_be_persisted_after_pre_refresh_invalidation(
        self,
    ) -> None:
        entry = FakeEntry()
        hass = FakeHass()
        await integration.async_setup_entry(hass, entry)
        client = entry.runtime_data.client
        await client.token_callback(None)
        await client.token_callback(
            MedusaTokens(
                "access-rotated",
                2000.0,
                "refresh-rotated",
                "session-original",
                "customer-1",
                5000.0,
            )
        )
        self.assertEqual(entry.data["access_token"], "access-rotated")
        self.assertEqual(entry.data["refresh_token"], "refresh-rotated")
        self.assertEqual(entry.data["auth_version"], 2)
        self.assertEqual(hass.config_entries.updated[-2][1].get("refresh_token"), None)
        self.assertEqual(
            hass.config_entries.updated[-1][1]["refresh_token"], "refresh-rotated"
        )

    async def test_customer_change_cannot_be_persisted(self) -> None:
        entry = FakeEntry()
        hass = FakeHass()
        await integration.async_setup_entry(hass, entry)
        original = dict(entry.data)
        with self.assertRaises(ConfigEntryAuthFailed):
            await entry.runtime_data.client.token_callback(
                MedusaTokens(
                    "access-other",
                    2000.0,
                    "refresh-other",
                    "other-session",
                    "customer-2",
                    5000.0,
                )
            )
        self.assertEqual(entry.data, original)

    async def test_removal_revokes_only_active_runtime_session(self) -> None:
        entry = FakeEntry()
        hass = FakeHass()
        await integration.async_setup_entry(hass, entry)
        await integration.async_remove_entry(hass, entry)
        entry.runtime_data.client.async_revoke_session.assert_awaited_once_with()
        self.assertEqual(len(FakeApiClient.instances), 1)

    async def test_removal_of_unloaded_entry_uses_bound_session(self) -> None:
        entry = FakeEntry()
        await integration.async_remove_entry(FakeHass(), entry)
        client = FakeApiClient.instances[0]
        client.async_revoke_session.assert_awaited_once_with()
        self.assertEqual(client.kwargs["tokens"].session_id, "session-original")
        self.assertEqual(client.kwargs["base_url"], "https://dev-api.example.test/v1")

    async def test_removal_does_not_transmit_legacy_tokens(self) -> None:
        entry = FakeEntry()
        entry.data["auth_version"] = 1
        await integration.async_remove_entry(FakeHass(), entry)
        self.assertEqual(FakeApiClient.instances, [])

    async def test_removal_still_completes_if_revoke_unreachable(self) -> None:
        entry = FakeEntry()
        hass = FakeHass()
        await integration.async_setup_entry(hass, entry)
        entry.runtime_data.client.async_revoke_session.side_effect = RuntimeError(
            "offline"
        )
        await integration.async_remove_entry(hass, entry)
        entry.runtime_data.client.async_revoke_session.assert_awaited_once_with()

    async def test_restart_with_stale_entry_cannot_replay_consumed_refresh(
        self,
    ) -> None:
        entry = FakeEntry()
        hass = FakeHass()
        await integration.async_setup_entry(hass, entry)
        stale_entry_data = deepcopy(entry.data)
        await entry.runtime_data.client.token_callback(None)
        restart_hass = FakeHass()
        restart_hass.session_storage = deepcopy(hass.session_storage)
        restarted_entry = FakeEntry()
        restarted_entry.data = stale_entry_data
        count = len(FakeApiClient.instances)
        with self.assertRaises(ConfigEntryAuthFailed):
            await integration.async_setup_entry(restart_hass, restarted_entry)
        self.assertEqual(len(FakeApiClient.instances), count)

    async def test_restart_recovers_new_pair_even_when_entry_save_was_delayed(
        self,
    ) -> None:
        entry = FakeEntry()
        hass = FakeHass()
        await integration.async_setup_entry(hass, entry)
        stale_entry_data = deepcopy(entry.data)
        client = entry.runtime_data.client
        await client.token_callback(None)
        await client.token_callback(
            MedusaTokens(
                "after-crash-access",
                2000.0,
                "after-crash-refresh",
                "session-original",
                "customer-1",
                5000.0,
            )
        )
        restart_hass = FakeHass()
        restart_hass.session_storage = deepcopy(hass.session_storage)
        restarted_entry = FakeEntry()
        restarted_entry.data = stale_entry_data
        await integration.async_setup_entry(restart_hass, restarted_entry)
        restored = restarted_entry.runtime_data.client.kwargs["tokens"]
        self.assertEqual(restored.refresh_token, "after-crash-refresh")
        self.assertEqual(restarted_entry.data["refresh_token"], "after-crash-refresh")

    async def test_failed_or_deferred_tombstone_write_is_detected(self) -> None:
        for fault in ("fail_session_save", "skip_session_save"):
            with self.subTest(fault=fault):
                entry = FakeEntry()
                hass = FakeHass()
                await integration.async_setup_entry(hass, entry)
                previous = deepcopy(entry.data)
                setattr(hass, fault, True)
                with self.assertRaises(integration.MedusaSessionStoreError):
                    await entry.runtime_data.client.token_callback(None)
                self.assertEqual(entry.data, previous)

    async def test_failed_new_pair_write_keeps_restart_tombstone(self) -> None:
        entry = FakeEntry()
        hass = FakeHass()
        await integration.async_setup_entry(hass, entry)
        stale_entry_data = deepcopy(entry.data)
        client = entry.runtime_data.client
        await client.token_callback(None)
        hass.skip_session_save = True
        with self.assertRaises(integration.MedusaSessionStoreError):
            await client.token_callback(
                MedusaTokens(
                    "not-saved",
                    2000.0,
                    "not-saved-refresh",
                    "session-original",
                    "customer-1",
                    5000.0,
                )
            )
        restart_hass = FakeHass()
        restart_hass.session_storage = deepcopy(hass.session_storage)
        restarted_entry = FakeEntry()
        restarted_entry.data = stale_entry_data
        with self.assertRaises(ConfigEntryAuthFailed):
            await integration.async_setup_entry(restart_hass, restarted_entry)

    async def test_missing_authoritative_store_does_not_import_old_entry(self) -> None:
        entry = FakeEntry()
        entry.data["session_storage_version"] = 1
        with self.assertRaises(ConfigEntryAuthFailed):
            await integration.async_setup_entry(FakeHass(), entry)
        self.assertEqual(FakeApiClient.instances, [])

    async def test_removed_entry_cannot_reimport_old_tokens_after_restart(self) -> None:
        entry = FakeEntry()
        hass = FakeHass()
        await integration.async_setup_entry(hass, entry)
        stale_entry_data = deepcopy(entry.data)
        await integration.async_remove_entry(hass, entry)
        self.assertEqual(hass.session_storage, {})
        restarted_entry = FakeEntry()
        restarted_entry.data = stale_entry_data
        with self.assertRaises(ConfigEntryAuthFailed):
            await integration.async_setup_entry(hass, restarted_entry)

    async def test_authoritative_store_cannot_move_between_environments(self) -> None:
        entry = FakeEntry()
        hass = FakeHass()
        await integration.async_setup_entry(hass, entry)
        entry.data["environment"] = "production"
        entry.unique_id = "customer-1"
        with self.assertRaises(ConfigEntryAuthFailed):
            await integration.async_setup_entry(hass, entry)

    async def test_initial_store_write_failure_stops_setup_before_http(self) -> None:
        hass = FakeHass()
        hass.skip_session_save = True
        with self.assertRaises(ConfigEntryNotReady):
            await integration.async_setup_entry(hass, FakeEntry())
        self.assertEqual(FakeApiClient.instances, [])

    async def test_existing_store_write_failure_remains_retryable_before_http(
        self,
    ) -> None:
        hass = FakeHass()
        entry = FakeEntry()
        await integration.async_setup_entry(hass, entry)
        hass.skip_session_save = True
        count = len(FakeApiClient.instances)
        with self.assertRaises(ConfigEntryNotReady):
            await integration.async_setup_entry(hass, entry)
        self.assertEqual(len(FakeApiClient.instances), count)

    async def test_cancelled_write_finishes_before_following_tombstone(self) -> None:
        hass = FakeHass()
        entry = FakeEntry()
        await integration.async_setup_entry(hass, entry)
        client = entry.runtime_data.client
        stale_entry_data = deepcopy(entry.data)
        await client.token_callback(None)
        started = asyncio.Event()
        release = asyncio.Event()
        original_save = MemoryStore.async_save

        async def delayed_save(store, data):
            if (data.get("tokens") or {}).get("access_token") == "delayed-access":
                started.set()
                await release.wait()
            await original_save(store, data)

        with patch.object(MemoryStore, "async_save", new=delayed_save):
            writing = asyncio.create_task(
                client.token_callback(
                    MedusaTokens(
                        "delayed-access",
                        2000.0,
                        "delayed-refresh",
                        "session-original",
                        "customer-1",
                        5000.0,
                    )
                )
            )
            await started.wait()
            writing.cancel()
            await asyncio.sleep(0)
            writing.cancel()
            await asyncio.sleep(0)
            self.assertFalse(writing.done())
            clearing = asyncio.create_task(client.token_callback(None))
            await asyncio.sleep(0)
            self.assertFalse(clearing.done())
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await writing
            await clearing

        restart_hass = FakeHass()
        restart_hass.session_storage = deepcopy(hass.session_storage)
        restarted_entry = FakeEntry()
        restarted_entry.data = stale_entry_data
        with self.assertRaises(ConfigEntryAuthFailed):
            await integration.async_setup_entry(restart_hass, restarted_entry)

    async def test_old_client_cannot_overwrite_store_after_new_login(self) -> None:
        hass = FakeHass()
        entry = FakeEntry()
        await integration.async_setup_entry(hass, entry)
        old_client = entry.runtime_data.client
        new_store = integration._session_store(hass, entry)
        new_session = MedusaTokens(
            "new-login-access",
            2000.0,
            "new-login-refresh",
            "new-session",
            "customer-1",
            5000.0,
        )
        await new_store.async_replace(new_session)
        saved = deepcopy(hass.session_storage)
        for update in (
            None,
            MedusaTokens(
                "late-access",
                2000.0,
                "late-refresh",
                "session-original",
                "customer-1",
                5000.0,
            ),
        ):
            with self.assertRaises(MedusaAuthenticationError):
                await old_client.token_callback(update)
        self.assertEqual(hass.session_storage, saved)
        await integration.async_setup_entry(hass, entry)
        self.assertEqual(
            entry.runtime_data.client.kwargs["tokens"].session_id, "new-session"
        )


if __name__ == "__main__":
    unittest.main()
