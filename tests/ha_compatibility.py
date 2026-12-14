"""Exercise the installed HA framework in an isolated temporary configuration.

Run this file separately from unittest discovery: those unit tests deliberately
replace Home Assistant modules. This probe uses real config flows, registries,
platforms, coordinators and file stores. Only the Medusa HTTP transport is replaced
with synthetic responses. All other HTTP calls fail; no device command is allowed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from aiohttp.resolver import AsyncResolver
from homeassistant import auth, bootstrap, config_entries, loader
from homeassistant.auth import auth_store
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import METRIC_SYSTEM

ROOT = Path(__file__).resolve().parents[1]
DOMAIN = "medusa_protect"
DEVICE = "synthetic-device"
CUSTOMER = "customer-compatibility"
SCOPES = [
    "customer:profile:read",
    "customer:devices:read",
    "customer:consumption:read",
    "customer:valve:close",
    "customer:valve:open",
]


def device_payload() -> dict:
    """Return no real identity, location or customer measurements."""
    observed = datetime.now(timezone.utc).isoformat()
    return {
        "id": DEVICE,
        "name": "Medusa compatibility fixture",
        "serial_number": "SYNTHETIC-DEVICE",
        "is_offline": False,
        "connectivity_state": "online",
        "connectivity_updated_at": observed,
        "telemetry_state": "current",
        "valve_state": "open",
        "valve_state_updated_at": observed,
        "leak_state": "no_leak",
        "leak_state_updated_at": observed,
        "last_pressure_mbar": 4250,
        "last_pressure_at": observed,
        "last_temperature": 18.5,
        "last_temperature_at": observed,
        "last_seen": observed,
        "last_pressure_test": {
            "result": "failed",
            "provider_outcome": "syntheticFailedTest",
            "completed_at": observed,
        },
    }


async def exercise(config_dir: str) -> dict:
    """Set up, reload and unload actual HA entities with persistent local state."""
    hass = HomeAssistant(config_dir)
    hass.config.units = METRIC_SYSTEM
    hass.config.skip_pip = True
    hass.config.skip_pip_packages = []
    await hass.config.async_set_time_zone("Europe/Vienna")
    hass.auth = auth.AuthManager(hass, auth_store.AuthStore(hass), {}, {})
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    loader.async_setup(hass)
    calls: list[tuple[str, str]] = []
    background_errors: list[str] = []
    old_exception_handler = hass.loop.get_exception_handler()

    def capture_error(_loop, context) -> None:
        background_errors.append(str(context.get("exception", context.get("message"))))

    hass.loop.set_exception_handler(capture_error)
    entry = None
    with ExitStack() as stack:
        # Match HA's own mock_zeroconf_resolver fixture: retain the real HA
        # ClientSession/connector lifecycle without starting LAN discovery.
        # HTTP is separately forbidden below; this resolver performs no queries.
        resolver = AsyncResolver()
        resolver.real_close = resolver.close
        stack.enter_context(
            patch(
                "homeassistant.helpers.aiohttp_client._async_make_resolver",
                return_value=resolver,
            )
        )
        external_http = stack.enter_context(
            patch(
                "aiohttp.ClientSession._request",
                new=AsyncMock(side_effect=AssertionError("External HTTP is forbidden")),
            )
        )
        try:
            assert await bootstrap.async_load_base_functionality(hass)
            assert await async_setup_component(hass, "persistent_notification", {})
            assert await async_setup_component(hass, "homeassistant", {})
            integration = await loader.async_get_integration(hass, DOMAIN)
            await integration.async_get_component()
            # Import only after the actual HA loader has mounted the isolated copy.
            from custom_components.medusa_protect.api import (
                MedusaApiClient,
                MedusaRateLimitError,
            )

            async def transport(method: str, path: str, **_kwargs):
                calls.append((method, path))
                if (method, path) == ("POST", "/auth/home-assistant/login"):
                    return {
                        "access_token": "access-test",
                        "refresh_token": "refresh-test",
                        "token_type": "Bearer",
                        "access_token_expires_in": 3600,
                        "refresh_token_expires_in": 86400,
                        "session_id": "session-compatibility",
                        "customer": {"id": CUSTOMER},
                        "scopes": SCOPES,
                    }
                if (method, path) == (
                    "GET",
                    "/auth/home-assistant/refresh-capabilities",
                ):
                    return {
                        "protocol": "medusa-ha-refresh-v1",
                        "enabled": True,
                        "recovery_window_seconds": 86400,
                    }
                if (method, path) == (
                    "POST",
                    "/auth/home-assistant/refresh/recoverable",
                ):
                    assert _kwargs["headers"]["Idempotency-Key"]
                    assert _kwargs["json"] == {"refresh_token": "refresh-test"}
                    now = int(time.time())
                    return {
                        "protocol": "medusa-ha-refresh-v1",
                        "access_token": "access-rotated",
                        "refresh_token": "refresh-rotated",
                        "token_type": "Bearer",
                        "access_token_expires_in": 900,
                        "refresh_token_expires_in": 86400,
                        "access_token_expires_at": now + 900,
                        "refresh_token_expires_at": now + 86400,
                        "session_id": "session-compatibility",
                        "customer": {"id": CUSTOMER},
                        "scopes": SCOPES,
                    }
                if (method, path) == ("GET", "/home-assistant/profile"):
                    return {"id": CUSTOMER, "name": "Synthetic Medusa account"}
                if (method, path) == ("GET", "/home-assistant/devices"):
                    return [device_payload()]
                if (method, path) == ("GET", f"/home-assistant/devices/{DEVICE}"):
                    return device_payload()
                if (method, path) == (
                    "GET",
                    f"/home-assistant/devices/{DEVICE}/consumption",
                ):
                    # A quota response must not block setup, other entities or reload.
                    raise MedusaRateLimitError("Synthetic quota", retry_after=3600)
                raise AssertionError(f"Unexpected API operation: {method} {path}")

            class Response:
                status = 200
                headers = {}

                def __init__(self, method, url, kwargs):
                    assert url.startswith("https://api.medusa-protect.com/v1/")
                    self.method = method
                    self.path = url.removeprefix("https://api.medusa-protect.com/v1")
                    self.kwargs = kwargs

                async def __aenter__(self):
                    self.payload = await transport(
                        self.method, self.path, **self.kwargs
                    )
                    return self

                async def text(self):
                    return json.dumps(self.payload)

                async def __aexit__(self, *_args):
                    pass

            class Session:
                def request(self, method, url, **kwargs):
                    return Response(method, url, kwargs)

            original_client_init = MedusaApiClient.__init__

            def synthetic_client_init(client, _session, **kwargs):
                # Replace only HTTP transport. Real auth/refresh logic and the
                # real Home Assistant Store/coordinator remain under test.
                original_client_init(client, Session(), **kwargs)

            stack.enter_context(
                patch.object(MedusaApiClient, "__init__", synthetic_client_init)
            )
            form = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": "user"}
            )
            assert form["type"] == "form" and form["step_id"] == "user", form
            data = {
                "email": "customer@example.test",
                "password": "password-test",
                "environment": "production",
            }
            # Exercise real selectors and the schema before submitting.
            assert form["data_schema"](data) == data
            created = await hass.config_entries.flow.async_configure(
                form["flow_id"], user_input=data
            )
            assert created["type"] == "create_entry", created
            entry = created["result"]
            await hass.async_block_till_done()
            assert entry.state is ConfigEntryState.LOADED, entry.state
            assert entry.unique_id == CUSTOMER
            assert "password" not in entry.data
            assert entry.runtime_data.client.tokens.customer_id == CUSTOMER

            registry = er.async_get(hass)
            registered = er.async_entries_for_config_entry(registry, entry.entry_id)
            by_key = {
                item.unique_id.removeprefix(f"{DEVICE}_"): item for item in registered
            }
            assert {item.domain for item in registered} == {
                "sensor",
                "binary_sensor",
                "button",
            }
            assert len(registered) == len(by_key), "Duplicate entity identities"

            def state(key: str) -> str:
                item = hass.states.get(by_key[key].entity_id)
                assert item is not None, f"No HA state for {key}"
                return item.state

            assert state("water_pressure") == "4.25"
            assert state("water_temperature") == "18.5"
            assert state("valve_state") == "open"
            assert state("connectivity") == "on"
            assert state("leak") == "off"
            assert state("last_pressure_test") == "failed"
            assert state("today_water_consumption") == STATE_UNKNOWN
            assert state("close_water") == STATE_UNAVAILABLE
            assert state("open_water") == STATE_UNAVAILABLE
            assert not entry.runtime_data.coordinator.is_close_enabled_for(DEVICE)
            assert not entry.runtime_data.coordinator.is_open_enabled_for(DEVICE)
            devices = dr.async_entries_for_config_entry(
                dr.async_get(hass), entry.entry_id
            )
            assert len(devices) == 1 and devices[0].manufacturer == "Medusa Protect"
            identities = {item.unique_id: item.entity_id for item in registered}

            options = await hass.config_entries.options.async_init(entry.entry_id)
            assert options["type"] == "form", options
            saved = await hass.config_entries.options.async_configure(
                options["flow_id"],
                user_input={
                    "allowed_close_device_ids": [],
                    "allowed_open_device_ids": [],
                    "scan_interval": 120,
                    "consumption_interval": 1800,
                },
            )
            assert saved["type"] == "create_entry", saved
            await hass.async_block_till_done()
            assert entry.state is ConfigEntryState.LOADED, entry.state
            assert state("water_pressure") == "4.25"
            assert {
                item.unique_id: item.entity_id
                for item in er.async_entries_for_config_entry(registry, entry.entry_id)
            } == identities
            # The stored cooldown survives options-triggered teardown/reload.
            consumption_calls = [
                path for _, path in calls if path.endswith("/consumption")
            ]
            assert len(consumption_calls) == 1, consumption_calls

            from custom_components.medusa_protect.refresh_models import (
                MedusaRefreshAttempt,
            )

            current_client = entry.runtime_data.client
            old_tokens = current_client.tokens
            started = time.time()
            pending = MedusaRefreshAttempt(
                tokens=replace(old_tokens, access_token_expires_at=0),
                idempotency_key="11111111-1111-4111-8111-111111111111",
                started_at=started,
                recovery_expires_at=min(
                    started + 86400, old_tokens.refresh_token_expires_at
                ),
            )
            await current_client._refresh_attempt_callback(pending)
            assert "access_token" not in entry.data
            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert entry.state is ConfigEntryState.LOADED, entry.state
            assert entry.runtime_data.client.tokens.access_token == "access-rotated"
            assert entry.runtime_data.client.refresh_diagnostics["state"] == "idle"
            assert state("water_pressure") == "4.25"
            assert {
                item.unique_id: item.entity_id
                for item in er.async_entries_for_config_entry(registry, entry.entry_id)
            } == identities
            assert sum(path.endswith("/refresh/recoverable") for _, path in calls) == 1

            # Use the real framework's already loaded timezone in both the API
            # parser and targeted snapshot path. This UTC date is still March 29
            # while the configured local day is March 30 after the DST switch.
            local_timezone = dt_util.get_default_time_zone()
            now = datetime(2026, 3, 29, 22, 30, tzinfo=timezone.utc)
            local_now = now.astimezone(local_timezone)
            current_client = entry.runtime_data.client
            coordinator = entry.runtime_data.coordinator
            from custom_components.medusa_protect import (
                coordinator as coordinator_module,
            )
            from custom_components.medusa_protect.models import MedusaData

            fake_read = AsyncMock(
                return_value=[
                    {
                        "timestamp": int(now.timestamp()),
                        "cold": 12.5,
                        "hot": 0,
                    }
                ]
            )
            with patch.object(current_client, "_request", new=fake_read):
                points = await current_client.async_get_consumption(
                    DEVICE,
                    start=local_now.replace(hour=0, minute=0),
                    end=local_now,
                    timezone_name=hass.config.time_zone,
                    local_timezone=local_timezone,
                )
            assert points[0].day.isoformat() == "2026-03-30"
            assert points[0].total_liters == 12.5
            assert fake_read.await_args.kwargs["params"]["timezone"] == "Europe/Vienna"

            snapshot = MedusaData(
                devices=coordinator.data.devices,
                today_consumption={DEVICE: 42.0},
            )
            coordinator._published_consumption_day = "2026-03-29"
            with patch.object(coordinator_module, "datetime", wraps=datetime) as clock:
                clock.now.side_effect = lambda tz: now.astimezone(tz)
                updated = coordinator._targeted_update_data(
                    snapshot, snapshot.devices[DEVICE]
                )
            assert updated.today_consumption == {}
            assert coordinator._published_consumption_day == "2026-03-30"

            assert await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()
            assert entry.state is ConfigEntryState.NOT_LOADED
            assert all(
                method == "GET"
                or path
                in {
                    "/auth/home-assistant/login",
                    "/auth/home-assistant/refresh/recoverable",
                }
                for method, path in calls
            ), "Setup or reload must never submit a valve command"
            assert external_http.await_count == 0
            assert not background_errors, background_errors
            return {
                "home_assistant": version("homeassistant"),
                "config_flow": "passed",
                "setup_entities": "passed",
                "options_reload": "passed",
                "persisted_consumption_cooldown": "passed",
                "persisted_session_recovery": "passed",
                "loaded_timezone_consumption_and_targeted_update": "passed",
                "unload": "passed",
                "entity_registry_entries": len(registered),
                "physical_commands": 0,
                "external_http_requests": 0,
            }
        finally:
            if entry is not None and entry.state is ConfigEntryState.LOADED:
                await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_stop(force=True)
            hass.loop.set_exception_handler(old_exception_handler)


def main() -> None:
    """Run independently from the stubbed unit tests."""
    logging.basicConfig(level=logging.WARNING)
    with TemporaryDirectory(prefix="medusa-ha-compatibility-") as temporary:
        source = ROOT / "custom_components" / DOMAIN
        target = Path(temporary) / "custom_components" / DOMAIN
        shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
        result = asyncio.run(asyncio.wait_for(exercise(temporary), timeout=120))
        print(json.dumps(deepcopy(result), indent=2))


if __name__ == "__main__":
    main()
