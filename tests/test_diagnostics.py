"""Tests for privacy-preserving downloadable diagnostics."""

from __future__ import annotations

import importlib
import json
import sys
import types
import unittest
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

INTEGRATION_PATH = Path(__file__).parents[1] / "custom_components" / "medusa_protect"


def _redact(data: dict, keys: set[str]) -> dict:
    return {
        key: "**REDACTED**" if key in keys else value for key, value in data.items()
    }


def install_stubs() -> None:
    """Install the one Home Assistant helper needed by diagnostics.py."""

    homeassistant = sys.modules.setdefault(
        "homeassistant", types.ModuleType("homeassistant")
    )
    components = sys.modules.setdefault(
        "homeassistant.components", types.ModuleType("homeassistant.components")
    )
    components.__path__ = []
    homeassistant.components = components
    diagnostics = types.ModuleType("homeassistant.components.diagnostics")
    diagnostics.async_redact_data = _redact
    sys.modules["homeassistant.components.diagnostics"] = diagnostics

    custom_components = sys.modules.setdefault(
        "custom_components", types.ModuleType("custom_components")
    )
    custom_components.__path__ = [str(INTEGRATION_PATH.parent)]
    package = sys.modules.get("custom_components.medusa_protect")
    if package is None:
        package = types.ModuleType("custom_components.medusa_protect")
        package.__path__ = [str(INTEGRATION_PATH)]
        sys.modules["custom_components.medusa_protect"] = package


install_stubs()
diagnostics_module = importlib.import_module(
    "custom_components.medusa_protect.diagnostics"
)
models = importlib.import_module("custom_components.medusa_protect.models")


@dataclass
class FakeCoordinator:
    data: object
    last_update_success: bool = True
    last_exception: Exception | None = None


class DiagnosticsPrivacyTests(unittest.IsolatedAsyncioTestCase):
    """Ensure support diagnostics never reveal identity or water usage."""

    async def test_refresh_diagnostics_export_only_bounded_operational_metadata(self):
        coordinator = FakeCoordinator(None, last_update_success=False)
        coordinator.client = types.SimpleNamespace(
            refresh_diagnostics={
                "state": "retry_pending",
                "reason": "server_error",
                "http_status": 503,
                "retry_after": 120,
                "refresh_token": "secret-refresh",
                "idempotency_key": "secret-key",
                "pending_refresh": {"customer": "private-account"},
            }
        )
        entry = types.SimpleNamespace(
            data={},
            options={},
            runtime_data=types.SimpleNamespace(coordinator=coordinator),
        )
        result = await diagnostics_module.async_get_config_entry_diagnostics(
            None, entry
        )
        self.assertEqual(
            result["authentication"],
            {
                "state": "retry_pending",
                "reason": "server_error",
                "http_status": 503,
                "retry_after": 120,
            },
        )
        for secret in ("secret-refresh", "secret-key", "private-account"):
            self.assertNotIn(secret, json.dumps(result))

    async def test_refresh_diagnostics_reject_unexpected_types_and_values(self):
        for raw in (
            None,
            "secret-refresh",
            {
                "state": "secret-key",
                "reason": "secret-refresh",
                "http_status": True,
                "retry_after": float("inf"),
            },
            {"state": {}, "reason": [], "http_status": 700, "retry_after": -1},
        ):
            with self.subTest(raw=raw):
                coordinator = types.SimpleNamespace(
                    client=types.SimpleNamespace(refresh_diagnostics=raw)
                )
                self.assertEqual(
                    diagnostics_module._refresh_diagnostics(coordinator),
                    {
                        "state": "unknown",
                        "reason": None,
                        "http_status": None,
                        "retry_after": None,
                    },
                )

    async def test_redacts_account_and_anonymizes_devices(self) -> None:
        device = models.MedusaDevice(
            device_id="secret-device-id",
            name="Familie Privat",
            serial_number="SECRET-SERIAL",
            connectivity=True,
            valve_state="closed",
            leak_detected=False,
            active_alarm_count=0,
            last_seen=datetime(2026, 9, 9, tzinfo=timezone.utc),
            pressure_bar=4.2,
            total_volume_liters=9876.5,
            firmware_version="1.2.3",
            connectivity_state="online",
            connectivity_updated_at=datetime(2026, 9, 9, 11, 4, tzinfo=timezone.utc),
            telemetry_state="fresh",
            last_temperature_at=datetime(2026, 9, 9, 11, 5, tzinfo=timezone.utc),
            last_pressure_mbar=4321.9,
            last_pressure_at=datetime(2026, 9, 9, 11, 6, tzinfo=timezone.utc),
            valve_state_updated_at=datetime(2026, 9, 9, 11, 7, tzinfo=timezone.utc),
            leak_state_updated_at=datetime(2026, 9, 9, 11, 8, tzinfo=timezone.utc),
            last_pressure_test=models.MedusaPressureTest(
                result="passed",
                provider_outcome="private-provider-outcome",
                completed_at=datetime(2026, 9, 9, 8, 0, tzinfo=timezone.utc),
            ),
        )
        data = models.MedusaData(
            devices={device.device_id: device},
            today_consumption={device.device_id: 123.4},
        )
        entry = types.SimpleNamespace(
            data={
                "email": "private@example.test",
                "device_id": "home-assistant-secret",
                "access_token": "secret-access",
                "access_token_expires_at": 123456789,
                "refresh_token": "secret-refresh",
                "session_id": "secret-session-id",
                "customer_id": "secret-customer-id",
                "refresh_token_expires_at": 2345678910,
            },
            options={
                "allowed_close_device_ids": ["secret-device-id"],
                "allowed_open_device_ids": ["private-open-device-id"],
            },
            runtime_data=types.SimpleNamespace(coordinator=FakeCoordinator(data)),
        )

        result = await diagnostics_module.async_get_config_entry_diagnostics(
            object(), entry
        )
        serialized = json.dumps(result)

        for private_value in (
            "private@example.test",
            "home-assistant-secret",
            "secret-access",
            "secret-refresh",
            "secret-session-id",
            "secret-customer-id",
            "2345678910",
            "secret-device-id",
            "private-open-device-id",
            "Familie Privat",
            "SECRET-SERIAL",
            "9876.5",
            "123.4",
            "4321.9",
            "2026-09-09",
            "private-provider-outcome",
        ):
            self.assertNotIn(private_value, serialized)
        self.assertEqual(result["devices"][0]["reference"], "device_1")
        self.assertTrue(result["devices"][0]["connectivity"])
        self.assertTrue(result["devices"][0]["pressure_available"])
        self.assertTrue(result["devices"][0]["today_consumption_available"])
        self.assertEqual(result["devices"][0]["connectivity_state"], "online")
        self.assertEqual(result["devices"][0]["telemetry_state"], "fresh")
        self.assertEqual(result["devices"][0]["last_pressure_test_result"], "passed")
        for key in (
            "connectivity_updated_at_available",
            "last_temperature_at_available",
            "last_pressure_at_available",
            "raw_pressure_mbar_available",
            "valve_state_updated_at_available",
            "leak_state_updated_at_available",
            "last_pressure_test_available",
            "last_pressure_test_completed_at_available",
        ):
            self.assertTrue(result["devices"][0][key], key)

    async def test_missing_pressure_test_exposes_no_result_or_raw_provider_data(self):
        device = models.MedusaDevice(device_id="secret-device-id", name="Private")
        data = models.MedusaData(devices={device.device_id: device})
        result = diagnostics_module._anonymized_devices(data)[0]
        self.assertFalse(result["last_pressure_test_available"])
        self.assertFalse(result["last_pressure_test_completed_at_available"])
        self.assertIsNone(result["last_pressure_test_result"])
        self.assertNotIn("provider_outcome", result)
        self.assertNotIn("completed_at", result)
