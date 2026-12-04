"""Isolated config-flow security tests without a Home Assistant installation."""

from __future__ import annotations

import asyncio
import importlib
import sys
import time
import types
import unittest
from dataclasses import dataclass, replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from session_store_stub import MemoryStore

INTEGRATION_PATH = Path(__file__).parents[1] / "custom_components" / "medusa_protect"


class AbortFlow(Exception):
    """Minimal equivalent of Home Assistant's config-flow abort."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Required:
    """Store a voluptuous required key and its default for assertions."""

    undefined = object()

    def __init__(self, key: str, default=undefined) -> None:
        self.schema = key
        self.default = default


class Schema:
    """Minimal voluptuous schema container."""

    def __init__(self, schema: dict) -> None:
        self.schema = schema


class Selector:
    """Base selector retaining its configuration."""

    def __init__(self, config=None) -> None:
        self.config = config


class SelectorConfig:
    """Selector configuration retaining keyword arguments."""

    def __init__(self, **kwargs) -> None:
        self.__dict__.update(kwargs)


class FlowBase:
    """Small subset of Home Assistant's data-entry flow API."""

    hass = None
    context: dict[str, str]

    def __init_subclass__(cls, domain=None, **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        cls.domain = domain

    async def async_set_unique_id(self, unique_id: str) -> None:
        self.unique_id = unique_id

    def _abort_if_unique_id_configured(self) -> None:
        if any(
            entry.unique_id == self.unique_id
            for entry in self.hass.config_entries.entries.values()
        ):
            raise AbortFlow("already_configured")

    def _get_reauth_entry(self):
        return self.hass.config_entries.async_get_entry(self.context["entry_id"])

    def _abort_if_unique_id_mismatch(self, *, reason: str) -> None:
        if self._get_reauth_entry().unique_id != self.unique_id:
            raise AbortFlow(reason)

    def async_create_entry(self, *, data: dict, title: str = "") -> dict:
        return {"type": "create_entry", "title": title, "data": data}

    def async_abort(self, *, reason: str) -> dict:
        return {"type": "abort", "reason": reason}

    def async_show_form(
        self, *, step_id: str, data_schema: Schema, errors: dict | None = None
    ) -> dict:
        return {
            "type": "form",
            "step_id": step_id,
            "data_schema": data_schema,
            "errors": errors or {},
        }

    def async_update_reload_and_abort(self, entry, *, data_updates: dict) -> dict:
        entry.data = {**entry.data, **data_updates}
        return {
            "type": "abort",
            "reason": "reauth_successful",
            "data": entry.data,
        }


class ConfigFlow(FlowBase):
    """Stub Home Assistant config flow."""


class OptionsFlow(FlowBase):
    """Stub Home Assistant options flow."""


class OptionsFlowWithReload(OptionsFlow):
    """Stub auto-reloading Home Assistant options flow."""


class TextSelectorType:
    EMAIL = "email"
    PASSWORD = "password"


class NumberSelectorMode:
    BOX = "box"


class SelectSelectorMode:
    DROPDOWN = "dropdown"


def install_dependency_stubs() -> None:
    """Install only the external modules needed to import config_flow.py."""

    aiohttp = sys.modules.setdefault("aiohttp", types.ModuleType("aiohttp"))
    aiohttp.ClientError = getattr(
        aiohttp, "ClientError", type("ClientError", (Exception,), {})
    )
    aiohttp.ClientResponse = getattr(aiohttp, "ClientResponse", object)
    aiohttp.ClientSession = getattr(aiohttp, "ClientSession", object)

    voluptuous = types.ModuleType("voluptuous")
    voluptuous.Required = Required
    voluptuous.Schema = Schema
    sys.modules["voluptuous"] = voluptuous

    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = object
    config_entries.ConfigFlow = ConfigFlow
    config_entries.ConfigFlowResult = dict
    config_entries.OptionsFlow = OptionsFlow
    config_entries.OptionsFlowWithReload = OptionsFlowWithReload

    core = types.ModuleType("homeassistant.core")
    core.callback = lambda function: function

    const = types.ModuleType("homeassistant.const")
    const.CONF_PASSWORD = "password"

    selector = types.ModuleType("homeassistant.helpers.selector")
    selector.BooleanSelector = Selector
    selector.NumberSelector = Selector
    selector.NumberSelectorConfig = SelectorConfig
    selector.NumberSelectorMode = NumberSelectorMode
    selector.TextSelector = Selector
    selector.TextSelectorConfig = SelectorConfig
    selector.TextSelectorType = TextSelectorType
    selector.SelectSelector = Selector
    selector.SelectSelectorConfig = SelectorConfig
    selector.SelectSelectorMode = SelectSelectorMode

    aiohttp_client = types.ModuleType("homeassistant.helpers.aiohttp_client")
    aiohttp_client.async_get_clientsession = lambda hass: hass.session
    storage = types.ModuleType("homeassistant.helpers.storage")
    storage.Store = MemoryStore

    homeassistant = types.ModuleType("homeassistant")
    homeassistant.config_entries = config_entries
    helpers = types.ModuleType("homeassistant.helpers")
    helpers.__path__ = []

    sys.modules["homeassistant"] = homeassistant
    sys.modules["homeassistant.config_entries"] = config_entries
    sys.modules["homeassistant.const"] = const
    sys.modules["homeassistant.core"] = core
    sys.modules["homeassistant.helpers"] = helpers
    sys.modules["homeassistant.helpers.aiohttp_client"] = aiohttp_client
    sys.modules["homeassistant.helpers.selector"] = selector
    sys.modules["homeassistant.helpers.storage"] = storage

    custom_components = sys.modules.setdefault(
        "custom_components", types.ModuleType("custom_components")
    )
    custom_components.__path__ = [str(INTEGRATION_PATH.parent)]
    package = sys.modules.get("custom_components.medusa_protect")
    if package is None:
        package = types.ModuleType("custom_components.medusa_protect")
        package.__path__ = [str(INTEGRATION_PATH)]
        sys.modules["custom_components.medusa_protect"] = package


install_dependency_stubs()
config_flow = importlib.import_module("custom_components.medusa_protect.config_flow")
models = importlib.import_module("custom_components.medusa_protect.models")


@dataclass
class FakeEntry:
    """Config entry fields used by the flow."""

    entry_id: str
    unique_id: str
    data: dict
    options: dict


class FakeConfigEntries:
    """Config-entry registry used by duplicate and reauth tests."""

    def __init__(self, *entries: FakeEntry) -> None:
        self.entries = {entry.entry_id: entry for entry in entries}

    def async_get_entry(self, entry_id: str) -> FakeEntry | None:
        return self.entries.get(entry_id)


class FakeHass:
    """Home Assistant subset needed by the config flow."""

    def __init__(self, *entries: FakeEntry) -> None:
        self.config_entries = FakeConfigEntries(*entries)
        self.session = object()
        self.data = {}


def tokens(
    access: str = "access-new",
    refresh: str = "refresh-new",
    customer_id: str = "customer-1",
):
    """Return a valid token response for config-flow tests."""

    return models.MedusaTokens(
        access,
        time.time() + 3600,
        refresh,
        session_id="new-session",
        customer_id=customer_id,
        refresh_token_expires_at=time.time() + 86400,
    )


def api_client(customer_id: str = "customer-1", name: str = "Familie Beispiel"):
    """Return a successful mocked customer API client."""

    current_tokens = tokens(customer_id=customer_id)
    return types.SimpleNamespace(
        tokens=current_tokens,
        async_login=AsyncMock(return_value=current_tokens),
        async_get_customer=AsyncMock(
            return_value=models.MedusaCustomer(customer_id, name, "user@example.test")
        ),
        async_get_devices=AsyncMock(return_value=[]),
        async_revoke_session=AsyncMock(),
    )


def schema_defaults(result: dict) -> dict[str, object]:
    """Extract required-key defaults from a stub schema result."""

    return {
        key.schema: key.default
        for key in result["data_schema"].schema
        if isinstance(key, Required)
    }


class UserFlowSecurityTests(unittest.IsolatedAsyncioTestCase):
    """Verify password handling and account uniqueness."""

    async def test_login_errors_are_reported_without_storing_credentials(
        self,
    ) -> None:
        cases = (
            (config_flow.MedusaAuthenticationError("invalid"), "invalid_auth"),
            (config_flow.MedusaConnectionError("offline"), "cannot_connect"),
        )
        for error, expected in cases:
            with self.subTest(expected=expected):
                client = api_client()
                client.async_login.side_effect = error
                flow = config_flow.MedusaProtectConfigFlow()
                flow.hass = FakeHass()

                with patch.object(config_flow, "MedusaApiClient", return_value=client):
                    result = await flow.async_step_user(
                        {
                            config_flow.CONF_EMAIL: "user@example.test",
                            "password": "secret",
                        }
                    )

                self.assertEqual(result["type"], "form")
                self.assertEqual(result["errors"], {"base": expected})
                self.assertNotIn("secret", result)

    async def test_success_stores_tokens_but_never_password(self) -> None:
        client = api_client()
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass()

        with patch.object(config_flow, "MedusaApiClient", return_value=client):
            result = await flow.async_step_user(
                {config_flow.CONF_EMAIL: " USER@EXAMPLE.TEST ", "password": "secret"}
            )

        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["title"], "Familie Beispiel")
        self.assertEqual(flow.unique_id, "customer-1")
        self.assertEqual(result["data"][config_flow.CONF_ENVIRONMENT], "production")
        self.assertEqual(result["data"][config_flow.CONF_AUTH_VERSION], 2)
        self.assertEqual(result["data"][config_flow.CONF_SESSION_ID], "new-session")
        self.assertEqual(result["data"][config_flow.CONF_CUSTOMER_ID], "customer-1")
        self.assertEqual(result["data"][config_flow.CONF_EMAIL], "user@example.test")
        self.assertNotIn("password", result["data"])
        self.assertNotIn("secret", result["data"].values())
        self.assertEqual(result["data"][config_flow.CONF_ACCESS_TOKEN], "access-new")
        client.async_get_devices.assert_awaited_once_with()
        client.async_revoke_session.assert_not_awaited()

    async def test_duplicate_customer_account_is_aborted(self) -> None:
        existing = FakeEntry(
            "entry-1",
            "customer-1",
            {config_flow.CONF_EMAIL: "user@example.test"},
            {},
        )
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass(existing)

        client = api_client()
        original = dict(existing.data)
        with patch.object(config_flow, "MedusaApiClient", return_value=client):
            with self.assertRaisesRegex(AbortFlow, "already_configured"):
                await flow.async_step_user(
                    {config_flow.CONF_EMAIL: "user@example.test", "password": "secret"}
                )
        client.async_revoke_session.assert_awaited_once_with()
        self.assertEqual(existing.data, original)

    async def test_login_retains_explicit_scopes_without_granting_device_access(self):
        client = api_client()
        client.tokens = replace(
            client.tokens,
            scopes=("customer:devices:read", "customer:valve:open"),
        )
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass()
        with patch.object(config_flow, "MedusaApiClient", return_value=client):
            result = await flow.async_step_user(
                {config_flow.CONF_EMAIL: "user@example.test", "password": "secret"}
            )
        self.assertEqual(
            result["data"]["scopes"],
            ["customer:devices:read", "customer:valve:open"],
        )
        self.assertNotIn("allowed_open_device_ids", result["data"])

    async def test_malformed_customer_response_returns_form_error(self) -> None:
        client = api_client()
        client.async_get_customer.side_effect = ValueError("missing customer id")
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass()

        with patch.object(config_flow, "MedusaApiClient", return_value=client):
            result = await flow.async_step_user(
                {config_flow.CONF_EMAIL: "user@example.test", "password": "secret"}
            )

        self.assertEqual(result["type"], "form")
        self.assertEqual(result["errors"], {"base": "unknown"})
        client.async_revoke_session.assert_awaited_once_with()

    async def test_selector_uses_only_fixed_environments_and_defaults_to_production(
        self,
    ) -> None:
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass()
        result = await flow.async_step_user()
        selectors = {
            key.schema: selector
            for key, selector in result["data_schema"].schema.items()
        }
        self.assertEqual(
            schema_defaults(result)[config_flow.CONF_ENVIRONMENT], "production"
        )
        self.assertEqual(
            set(selectors[config_flow.CONF_ENVIRONMENT].config.options),
            {"production", "development"},
        )
        self.assertEqual(
            selectors[config_flow.CONF_ENVIRONMENT].config.translation_key,
            "environment",
        )

    async def test_arbitrary_environment_cannot_receive_credentials(self) -> None:
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass()
        with patch.object(config_flow, "MedusaApiClient") as constructor:
            result = await flow.async_step_user(
                {
                    "environment": "https://attacker.example.test",
                    "email": "user@example.test",
                    "password": "secret",
                }
            )
        self.assertEqual(result, {"type": "abort", "reason": "invalid_environment"})
        constructor.assert_not_called()

    async def test_production_keeps_existing_identity_and_uses_only_production(
        self,
    ) -> None:
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass()
        with patch.object(
            config_flow, "MedusaApiClient", return_value=api_client()
        ) as constructor:
            result = await flow.async_step_user(
                {
                    "environment": "production",
                    "email": "user@example.test",
                    "password": "secret",
                }
            )
        self.assertEqual(flow.unique_id, "customer-1")
        self.assertEqual(result["title"], "Familie Beispiel")
        self.assertEqual(
            constructor.call_args.kwargs["base_url"],
            config_flow.API_ENVIRONMENTS["production"],
        )
        self.assertNotIn("tokens", constructor.call_args.kwargs)

    async def test_customer_can_have_separate_development_and_production_entries(
        self,
    ) -> None:
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass(FakeEntry("production-entry", "customer-1", {}, {}))
        with patch.object(config_flow, "MedusaApiClient", return_value=api_client()):
            result = await flow.async_step_user(
                {
                    "email": "user@example.test",
                    "password": "secret",
                    "environment": "development",
                }
            )
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(flow.unique_id, "development:customer-1")

    async def test_tokens_rotated_during_setup_replace_login_tokens(self) -> None:
        client = api_client()

        async def rotate():
            client.tokens = tokens("rotated-access", "rotated-refresh")
            return []

        client.async_get_devices.side_effect = rotate
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass()
        with patch.object(config_flow, "MedusaApiClient", return_value=client):
            result = await flow.async_step_user(
                {"email": "user@example.test", "password": "secret"}
            )
        self.assertEqual(
            result["data"][config_flow.CONF_REFRESH_TOKEN], "rotated-refresh"
        )

    async def test_cancelled_setup_revokes_only_new_session(self) -> None:
        client = api_client()
        client.async_get_devices.side_effect = asyncio.CancelledError
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass()
        with patch.object(config_flow, "MedusaApiClient", return_value=client):
            with self.assertRaises(asyncio.CancelledError):
                await flow.async_step_user(
                    {"email": "user@example.test", "password": "secret"}
                )
        client.async_revoke_session.assert_awaited_once_with()

    async def test_cleanup_failure_preserves_original_flow_error(self) -> None:
        client = api_client()
        client.async_get_customer.side_effect = ValueError("invalid profile")
        client.async_revoke_session.side_effect = config_flow.MedusaConnectionError(
            "offline"
        )
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass()
        with patch.object(config_flow, "MedusaApiClient", return_value=client):
            result = await flow.async_step_user(
                {"email": "user@example.test", "password": "secret"}
            )
        self.assertEqual(result["errors"], {"base": "unknown"})

    async def test_session_customer_must_match_profile(self) -> None:
        client = api_client()
        client.tokens = tokens(customer_id="another-customer")
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass()
        with patch.object(config_flow, "MedusaApiClient", return_value=client):
            result = await flow.async_step_user(
                {"email": "user@example.test", "password": "secret"}
            )
        self.assertEqual(result["errors"], {"base": "invalid_auth"})
        client.async_revoke_session.assert_awaited_once_with()


class ReauthSecurityTests(unittest.IsolatedAsyncioTestCase):
    """Verify reauth cannot replace an entry with another customer account."""

    def entry(self) -> FakeEntry:
        return FakeEntry(
            "entry-1",
            "customer-1",
            {
                config_flow.CONF_EMAIL: "user@example.test",
                config_flow.CONF_DEVICE_ID: "home-assistant-existing",
                config_flow.CONF_ACCESS_TOKEN: "access-old",
                config_flow.CONF_ACCESS_TOKEN_EXPIRES_AT: 0,
                config_flow.CONF_REFRESH_TOKEN: "refresh-old",
                config_flow.CONF_ENVIRONMENT: "production",
                config_flow.CONF_CUSTOMER_ID: "customer-1",
            },
            {},
        )

    async def test_wrong_account_keeps_existing_tokens(self) -> None:
        entry = self.entry()
        old_data = dict(entry.data)
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass(entry)
        flow.context = {"entry_id": entry.entry_id}
        await flow.async_step_reauth(entry.data)

        client = api_client(customer_id="different-customer")
        with patch.object(
            config_flow,
            "MedusaApiClient",
            return_value=client,
        ):
            with self.assertRaisesRegex(AbortFlow, "wrong_account"):
                await flow.async_step_reauth_confirm({"password": "secret"})

        self.assertEqual(entry.data, old_data)
        client.async_revoke_session.assert_awaited_once_with()

    async def test_success_replaces_only_tokens_and_never_stores_password(self) -> None:
        entry = self.entry()
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass(entry)
        flow.context = {"entry_id": entry.entry_id}
        await flow.async_step_reauth(entry.data)

        with patch.object(config_flow, "MedusaApiClient", return_value=api_client()):
            result = await flow.async_step_reauth_confirm({"password": "secret"})

        self.assertEqual(result["type"], "abort")
        self.assertEqual(result["reason"], "reauth_successful")
        self.assertEqual(entry.data[config_flow.CONF_EMAIL], "user@example.test")
        self.assertEqual(
            entry.data[config_flow.CONF_DEVICE_ID], "home-assistant-existing"
        )
        self.assertEqual(entry.data[config_flow.CONF_ACCESS_TOKEN], "access-new")
        self.assertEqual(entry.data[config_flow.CONF_REFRESH_TOKEN], "refresh-new")
        self.assertNotIn("password", entry.data)
        self.assertNotIn("secret", entry.data.values())
        self.assertEqual(entry.data[config_flow.CONF_ENVIRONMENT], "production")
        self.assertEqual(entry.data[config_flow.CONF_AUTH_VERSION], 2)
        self.assertEqual(entry.data[config_flow.CONF_SESSION_ID], "new-session")

    async def test_reauth_cannot_change_environment_or_use_old_tokens(self) -> None:
        entry = self.entry()
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass(entry)
        flow.context = {"entry_id": entry.entry_id}
        with patch.object(
            config_flow, "MedusaApiClient", return_value=api_client()
        ) as constructor:
            result = await flow.async_step_reauth_confirm(
                {"password": "secret", "environment": "development"}
            )
        self.assertEqual(result["reason"], "reauth_successful")
        self.assertEqual(
            constructor.call_args.kwargs["base_url"],
            config_flow.API_ENVIRONMENTS["production"],
        )
        self.assertNotIn("tokens", constructor.call_args.kwargs)
        self.assertEqual(entry.data[config_flow.CONF_ENVIRONMENT], "production")

    async def test_missing_environment_requires_repair_before_any_request(self) -> None:
        entry = self.entry()
        entry.data.pop(config_flow.CONF_ENVIRONMENT)
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass(entry)
        flow.context = {"entry_id": entry.entry_id}
        with patch.object(config_flow, "MedusaApiClient") as constructor:
            result = await flow.async_step_reauth_confirm({"password": "secret"})
        self.assertEqual(result["reason"], "invalid_environment")
        constructor.assert_not_called()

    async def test_new_production_default_does_not_move_development_reauth(self):
        entry = self.entry()
        entry.unique_id = "development:customer-1"
        entry.data[config_flow.CONF_ENVIRONMENT] = "development"
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass(entry)
        flow.context = {"entry_id": entry.entry_id}
        with patch.object(
            config_flow, "MedusaApiClient", return_value=api_client()
        ) as constructor:
            result = await flow.async_step_reauth_confirm({"password": "secret"})
        self.assertEqual(result["reason"], "reauth_successful")
        self.assertEqual(
            constructor.call_args.kwargs["base_url"],
            config_flow.API_ENVIRONMENTS["development"],
        )
        self.assertEqual(entry.data[config_flow.CONF_ENVIRONMENT], "development")

    async def test_reauth_replaces_invalid_session_store_before_entry_update(
        self,
    ) -> None:
        entry = self.entry()
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass(entry)
        flow.context = {"entry_id": entry.entry_id}
        key = f"medusa_protect.session.{entry.entry_id}"
        flow.hass.session_storage = {key: {"state": "reauth_required"}}
        original_update = flow.async_update_reload_and_abort

        def update_after_store(saved_entry, *, data_updates):
            stored = flow.hass.session_storage[key]
            self.assertEqual(stored["state"], "active")
            self.assertEqual(stored["tokens"]["session_id"], "new-session")
            self.assertEqual(stored["tokens"]["refresh_token"], "refresh-new")
            return original_update(saved_entry, data_updates=data_updates)

        flow.async_update_reload_and_abort = update_after_store
        with patch.object(config_flow, "MedusaApiClient", return_value=api_client()):
            result = await flow.async_step_reauth_confirm({"password": "secret"})
        self.assertEqual(result["reason"], "reauth_successful")
        self.assertEqual(entry.data["session_storage_version"], 1)

    async def test_reauth_disk_failure_does_not_replace_existing_entry(self) -> None:
        entry = self.entry()
        previous = dict(entry.data)
        client = api_client()
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass(entry)
        flow.hass.skip_session_save = True
        flow.context = {"entry_id": entry.entry_id}
        with patch.object(config_flow, "MedusaApiClient", return_value=client):
            result = await flow.async_step_reauth_confirm({"password": "secret"})
        self.assertEqual(result["errors"], {"base": "unknown"})
        self.assertEqual(entry.data, previous)
        client.async_revoke_session.assert_awaited_once_with()

    async def test_malformed_customer_response_keeps_existing_tokens(self) -> None:
        entry = self.entry()
        old_data = dict(entry.data)
        client = api_client()
        client.async_get_customer.side_effect = ValueError("missing customer id")
        flow = config_flow.MedusaProtectConfigFlow()
        flow.hass = FakeHass(entry)
        flow.context = {"entry_id": entry.entry_id}

        with patch.object(config_flow, "MedusaApiClient", return_value=client):
            result = await flow.async_step_reauth_confirm({"password": "secret"})

        self.assertEqual(result["type"], "form")
        self.assertEqual(result["errors"], {"base": "unknown"})
        self.assertEqual(entry.data, old_data)

    async def test_reauth_errors_keep_existing_tokens(self) -> None:
        cases = (
            (config_flow.MedusaAuthenticationError("invalid"), "invalid_auth"),
            (config_flow.MedusaConnectionError("offline"), "cannot_connect"),
        )
        for error, expected in cases:
            with self.subTest(expected=expected):
                entry = self.entry()
                old_data = dict(entry.data)
                client = api_client()
                client.async_login.side_effect = error
                flow = config_flow.MedusaProtectConfigFlow()
                flow.hass = FakeHass(entry)
                flow.context = {"entry_id": entry.entry_id}

                with patch.object(config_flow, "MedusaApiClient", return_value=client):
                    result = await flow.async_step_reauth_confirm(
                        {"password": "secret"}
                    )

                self.assertEqual(result["type"], "form")
                self.assertEqual(result["errors"], {"base": expected})
                self.assertEqual(entry.data, old_data)


class OptionsFlowTests(unittest.IsolatedAsyncioTestCase):
    """Verify polling options and fail-closed per-device shutoff permission."""

    @staticmethod
    def loaded_entry(options=None):
        entry = FakeEntry("entry-1", "customer-1", {}, options or {})
        devices = {
            key: models.MedusaDevice(device_id=key, name=name, serial_number=serial)
            for key, name, serial in (
                ("device-1", "Kitchen", "TEST-001"),
                ("device-2", "Office", "TEST-002"),
            )
        }
        entry.runtime_data = types.SimpleNamespace(
            coordinator=types.SimpleNamespace(
                data=models.MedusaData(devices=devices),
                is_device_data_fresh=lambda device_id: device_id in devices,
            )
        )
        return entry

    async def test_legacy_global_permission_never_selects_any_device(self):
        for legacy in (True, False, "true", 1):
            flow = config_flow.MedusaProtectOptionsFlow()
            flow.config_entry = self.loaded_entry({"allow_valve_close": legacy})
            form = await flow.async_step_init()
            self.assertEqual(schema_defaults(form)["allowed_close_device_ids"], [])
            result = await flow.async_step_init({"allow_valve_close": legacy})
            self.assertEqual(result["data"]["allowed_close_device_ids"], [])
            self.assertNotIn("allow_valve_close", result["data"])

    @classmethod
    def development_entry(cls, options=None, *, environment="development"):
        entry = cls.loaded_entry(options)
        entry.data = {"environment": environment}
        coordinator = entry.runtime_data.coordinator
        coordinator.data = replace(
            coordinator.data,
            devices={
                key: replace(
                    device,
                    connectivity=True,
                    connectivity_state="online",
                    telemetry_state="fresh",
                    valve_state="closed",
                    leak_detected=False,
                )
                for key, device in coordinator.data.devices.items()
            },
        )
        return entry

    async def test_development_open_choice_is_separate_explicit_and_default_off(self):
        flow = config_flow.MedusaProtectOptionsFlow()
        flow.config_entry = self.development_entry(
            {"allowed_close_device_ids": ["device-1"], "allow_valve_open": True}
        )
        form = await flow.async_step_init()
        self.assertEqual(schema_defaults(form)["allowed_open_device_ids"], [])
        selector = next(
            value
            for key, value in form["data_schema"].schema.items()
            if key.schema == "allowed_open_device_ids"
        )
        self.assertTrue(selector.config.multiple)
        self.assertFalse(selector.config.custom_value)
        self.assertEqual(selector.config.options[0]["label"], "Kitchen (SN TEST-001)")
        result = await flow.async_step_init(
            {
                "allowed_close_device_ids": ["device-1"],
                "allowed_open_device_ids": ["device-2"],
            }
        )
        self.assertEqual(result["data"]["allowed_close_device_ids"], ["device-1"])
        self.assertEqual(result["data"]["allowed_open_device_ids"], ["device-2"])
        self.assertNotIn("allow_valve_open", result["data"])

    async def test_unknown_environment_hides_and_rejects_open_permission(self):
        flow = config_flow.MedusaProtectOptionsFlow()
        flow.config_entry = self.loaded_entry({"allowed_open_device_ids": ["device-1"]})
        flow.config_entry.data = {"environment": "unknown"}
        form = await flow.async_step_init()
        self.assertNotIn("allowed_open_device_ids", schema_defaults(form))
        result = await flow.async_step_init({"allowed_open_device_ids": ["device-1"]})
        self.assertEqual(
            result["errors"], {"allowed_open_device_ids": "invalid_open_devices"}
        )
        cleared = await flow.async_step_init({})
        self.assertNotIn("allowed_open_device_ids", cleared["data"])

    async def test_production_open_opt_in_is_separate_and_saving_never_commands(self):
        flow = config_flow.MedusaProtectOptionsFlow()
        flow.config_entry = self.development_entry(
            {"allowed_close_device_ids": ["device-1"]}, environment="production"
        )
        form = await flow.async_step_init()
        self.assertEqual(schema_defaults(form)["allowed_open_device_ids"], [])
        self.assertEqual(
            schema_defaults(form)["allowed_close_device_ids"], ["device-1"]
        )
        result = await flow.async_step_init(
            {
                "allowed_close_device_ids": ["device-1"],
                "allowed_open_device_ids": ["device-2"],
            }
        )
        self.assertEqual(result["data"]["allowed_open_device_ids"], ["device-2"])
        self.assertEqual(result["data"]["allowed_close_device_ids"], ["device-1"])
        flow.config_entry.options = result["data"]
        form = await flow.async_step_init()
        self.assertEqual(schema_defaults(form)["allowed_open_device_ids"], ["device-2"])
        cleared = await flow.async_step_init({"allowed_close_device_ids": ["device-1"]})
        self.assertEqual(cleared["data"]["allowed_open_device_ids"], [])

    async def test_open_selection_rejects_malformed_foreign_and_duplicate_ids(self):
        for selected in (
            True,
            None,
            "device-1",
            [1],
            ["device-1", None],
            ["foreign-id"],
            ["device-1", "foreign-id"],
            ["device-1", "device-1"],
            [""],
        ):
            with self.subTest(selected=selected):
                flow = config_flow.MedusaProtectOptionsFlow()
                flow.config_entry = self.development_entry(environment="production")
                result = await flow.async_step_init(
                    {"allowed_open_device_ids": selected}
                )
                self.assertEqual(result["type"], "form")
                self.assertEqual(
                    result["errors"],
                    {"allowed_open_device_ids": "invalid_open_devices"},
                )

    async def test_open_selection_requires_current_online_identified_known_device(self):
        for mode in (
            "offline",
            "unknown_position",
            "stale",
            "no_serial",
            "removed",
            "failed_read",
            "unloaded",
            "leak",
            "unknown_leak",
        ):
            with self.subTest(mode=mode):
                flow = config_flow.MedusaProtectOptionsFlow()
                flow.config_entry = self.development_entry(
                    {"allowed_open_device_ids": ["device-1"]}, environment="production"
                )
                coordinator = flow.config_entry.runtime_data.coordinator
                if mode == "removed":
                    coordinator.data.devices.pop("device-1")
                elif mode == "failed_read":
                    coordinator.is_device_data_fresh = lambda _id: False
                elif mode == "unloaded":
                    flow.config_entry.runtime_data = None
                else:
                    changes = {
                        "offline": {"connectivity": False},
                        "unknown_position": {"valve_state": None},
                        "stale": {"telemetry_state": "stale"},
                        "no_serial": {"serial_number": None},
                        "leak": {"leak_detected": True},
                        "unknown_leak": {"leak_detected": None},
                    }[mode]
                    coordinator.data.devices["device-1"] = replace(
                        coordinator.data.devices["device-1"], **changes
                    )
                form = await flow.async_step_init()
                self.assertEqual(schema_defaults(form)["allowed_open_device_ids"], [])
                result = await flow.async_step_init(
                    {"allowed_open_device_ids": ["device-1"]}
                )
                self.assertEqual(
                    result["errors"],
                    {"allowed_open_device_ids": "invalid_open_devices"},
                )

    async def test_existing_close_selection_survives_empty_development_open_default(
        self,
    ):
        flow = config_flow.MedusaProtectOptionsFlow()
        flow.config_entry = self.development_entry(
            {"allowed_close_device_ids": ["device-1"]}
        )
        result = await flow.async_step_init({"allowed_close_device_ids": ["device-1"]})
        self.assertEqual(result["data"]["allowed_close_device_ids"], ["device-1"])
        self.assertEqual(result["data"]["allowed_open_device_ids"], [])

    async def test_select_exact_device_with_serial_and_do_not_select_new_devices(self):
        flow = config_flow.MedusaProtectOptionsFlow()
        flow.config_entry = self.loaded_entry(
            {"allowed_close_device_ids": ["device-1"]}
        )
        form = await flow.async_step_init()
        self.assertEqual(
            schema_defaults(form)["allowed_close_device_ids"], ["device-1"]
        )
        selector = next(
            value
            for key, value in form["data_schema"].schema.items()
            if key.schema == "allowed_close_device_ids"
        )
        self.assertTrue(selector.config.multiple)
        self.assertFalse(selector.config.custom_value)
        self.assertEqual(
            selector.config.options,
            [
                {"value": "device-1", "label": "Kitchen (SN TEST-001)"},
                {"value": "device-2", "label": "Office (SN TEST-002)"},
            ],
        )
        result = await flow.async_step_init({"allowed_close_device_ids": ["device-1"]})
        self.assertEqual(result["data"]["allowed_close_device_ids"], ["device-1"])

    async def test_foreign_malformed_or_duplicate_selection_is_rejected(self):
        for selected in (
            True,
            None,
            "device-1",
            [1],
            ["device-1", None],
            ["foreign-id"],
            ["device-1", "foreign-id"],
            ["device-1", "device-1"],
            [""],
        ):
            with self.subTest(selected=selected):
                flow = config_flow.MedusaProtectOptionsFlow()
                flow.config_entry = self.loaded_entry()
                result = await flow.async_step_init(
                    {"allowed_close_device_ids": selected}
                )
                self.assertEqual(result["type"], "form")
                self.assertEqual(
                    result["errors"],
                    {"allowed_close_device_ids": "invalid_close_devices"},
                )

    async def test_removed_unreadable_or_unloaded_devices_cannot_be_selected(self):
        for mode in ("removed", "failed_read", "unloaded", "no_serial"):
            with self.subTest(mode=mode):
                flow = config_flow.MedusaProtectOptionsFlow()
                flow.config_entry = self.loaded_entry(
                    {"allowed_close_device_ids": ["device-1"]}
                )
                coordinator = flow.config_entry.runtime_data.coordinator
                if mode == "removed":
                    coordinator.data.devices.pop("device-1")
                elif mode == "failed_read":
                    coordinator.is_device_data_fresh = lambda _id: False
                elif mode == "no_serial":
                    coordinator.data.devices["device-1"] = models.MedusaDevice(
                        device_id="device-1", name="Kitchen"
                    )
                else:
                    flow.config_entry.runtime_data = None
                form = await flow.async_step_init()
                self.assertEqual(schema_defaults(form)["allowed_close_device_ids"], [])
                rejected = await flow.async_step_init(
                    {"allowed_close_device_ids": ["device-1"]}
                )
                self.assertEqual(rejected["type"], "form")
                cleared = await flow.async_step_init({"allowed_close_device_ids": []})
                self.assertEqual(cleared["data"]["allowed_close_device_ids"], [])

    def test_config_flow_returns_reloadable_options_flow(self) -> None:
        flow = config_flow.MedusaProtectConfigFlow.async_get_options_flow(object())

        self.assertIsInstance(flow, config_flow.MedusaProtectOptionsFlow)

    async def test_form_uses_secure_defaults_and_documented_bounds(self) -> None:
        entry = FakeEntry("entry-1", "customer-1", {}, {})
        flow = config_flow.MedusaProtectOptionsFlow()
        flow.config_entry = entry

        result = await flow.async_step_init()
        defaults = schema_defaults(result)

        self.assertNotIn("allow_valve_open", defaults)
        self.assertEqual(defaults[config_flow.CONF_ALLOWED_CLOSE_DEVICE_IDS], [])
        self.assertEqual(defaults[config_flow.CONF_SCAN_INTERVAL], 120)
        self.assertEqual(defaults[config_flow.CONF_CONSUMPTION_INTERVAL], 1800)
        selectors = {
            key.schema: value
            for key, value in result["data_schema"].schema.items()
            if isinstance(key, Required)
        }
        self.assertEqual(selectors[config_flow.CONF_SCAN_INTERVAL].config.min, 60)
        self.assertEqual(selectors[config_flow.CONF_SCAN_INTERVAL].config.max, 900)
        self.assertEqual(
            selectors[config_flow.CONF_CONSUMPTION_INTERVAL].config.min, 900
        )
        self.assertEqual(
            selectors[config_flow.CONF_CONSUMPTION_INTERVAL].config.max, 3600
        )

    async def test_form_uses_existing_option_values(self) -> None:
        selected = {
            config_flow.CONF_SCAN_INTERVAL: 300,
            config_flow.CONF_CONSUMPTION_INTERVAL: 3600,
            config_flow.CONF_ALLOWED_CLOSE_DEVICE_IDS: [],
        }
        entry = FakeEntry("entry-1", "customer-1", {}, selected)
        flow = config_flow.MedusaProtectOptionsFlow()
        flow.config_entry = entry

        result = await flow.async_step_init()

        self.assertEqual(schema_defaults(result), selected)

    async def test_legacy_open_option_is_neither_shown_nor_persisted(self) -> None:
        entry = FakeEntry(
            "entry-1",
            "customer-1",
            {},
            {
                "allow_valve_open": True,
                config_flow.CONF_SCAN_INTERVAL: 300,
                config_flow.CONF_CONSUMPTION_INTERVAL: 3600,
                config_flow.CONF_ALLOWED_CLOSE_DEVICE_IDS: [],
            },
        )
        flow = config_flow.MedusaProtectOptionsFlow()
        flow.config_entry = entry

        form = await flow.async_step_init()

        self.assertEqual(
            schema_defaults(form),
            {
                config_flow.CONF_SCAN_INTERVAL: 300,
                config_flow.CONF_CONSUMPTION_INTERVAL: 3600,
                config_flow.CONF_ALLOWED_CLOSE_DEVICE_IDS: [],
            },
        )

        # A stale or crafted value is discarded even when submitted directly.
        selected = {
            "allow_valve_open": True,
            config_flow.CONF_SCAN_INTERVAL: 300,
            config_flow.CONF_CONSUMPTION_INTERVAL: 3600,
            config_flow.CONF_ALLOWED_CLOSE_DEVICE_IDS: [],
        }

        result = await flow.async_step_init(selected)

        self.assertEqual(
            result,
            {
                "type": "create_entry",
                "title": "",
                "data": {
                    config_flow.CONF_SCAN_INTERVAL: 300,
                    config_flow.CONF_CONSUMPTION_INTERVAL: 3600,
                    config_flow.CONF_ALLOWED_CLOSE_DEVICE_IDS: [],
                },
            },
        )

    async def test_submission_uses_safe_defaults_when_values_are_missing(self) -> None:
        entry = FakeEntry("entry-1", "customer-1", {}, {"allow_valve_open": True})
        flow = config_flow.MedusaProtectOptionsFlow()
        flow.config_entry = entry

        result = await flow.async_step_init({"allow_valve_open": True})

        self.assertEqual(
            result["data"],
            {
                config_flow.CONF_SCAN_INTERVAL: 120,
                config_flow.CONF_CONSUMPTION_INTERVAL: 1800,
                config_flow.CONF_ALLOWED_CLOSE_DEVICE_IDS: [],
            },
        )


if __name__ == "__main__":
    unittest.main()
