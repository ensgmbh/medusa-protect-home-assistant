"""Mock-only close-button tests for direct calls and changing device state."""

from __future__ import annotations

import asyncio
import importlib
import sys
import types
import unittest
from dataclasses import dataclass, replace

import test_entity_platforms as entities


@dataclass(frozen=True, kw_only=True)
class ButtonEntityDescription:
    """Home Assistant's description fields used by this button."""

    key: str
    translation_key: str | None = None
    icon: str | None = None


button_stub = types.ModuleType("homeassistant.components.button")
button_stub.ButtonEntity = type("ButtonEntity", (), {})
button_stub.ButtonEntityDescription = ButtonEntityDescription
sys.modules[button_stub.__name__] = button_stub
button = importlib.import_module("custom_components.medusa_protect.button")

DEVICE_ID = "11111111-1111-4111-8111-111111111111"
SECOND_DEVICE_ID = "44444444-4444-4444-8444-444444444444"


def current_device(**changes):
    """Use known, current online telemetry unless explicitly changed."""

    return entities.device(
        DEVICE_ID,
        **{
            "valve_state": "open",
            "connectivity": True,
            "connectivity_state": "online",
            "telemetry_state": "fresh",
            **changes,
        },
    )


class CloseButtonTests(unittest.IsolatedAsyncioTestCase):
    """The entity and direct service path enforce the same prerequisites."""

    def setUp(self) -> None:
        self.coordinator = entities.FakeCoordinator([current_device()])
        self.coordinator.close_enabled = True
        self.coordinator.allowed_close_device_ids = {DEVICE_ID}
        self.entity = button.MedusaCloseButton(self.coordinator, DEVICE_ID)

    async def test_valid_press_delegates_exactly_once(self) -> None:
        self.assertTrue(self.entity.available)
        await self.entity.async_press()
        self.coordinator.client.async_close_valve.assert_awaited_once_with(DEVICE_ID)
        self.assertEqual(self.entity._attr_unique_id, f"{DEVICE_ID}_close_water")
        self.assertEqual(self.entity.entity_description.translation_key, "close_water")
        self.assertEqual(self.entity.entity_description.icon, "mdi:water-off")
        self.assertFalse(hasattr(self.entity, "async_open_valve"))
        self.assertFalse(hasattr(self.entity, "async_toggle"))
        self.assertEqual(button.PARALLEL_UPDATES, 0)

    async def test_opt_in_must_remain_enabled_at_press_time(self) -> None:
        self.assertTrue(self.entity.available)
        for value in (False, None, "true", 1):
            with self.subTest(close_enabled=value):
                self.coordinator.close_enabled = value
                self.assertFalse(self.entity.available)
                with self.assertRaises(button.ServiceValidationError) as raised:
                    await self.entity.async_press()
                self.assertEqual(raised.exception.translation_key, "close_disabled")
        self.coordinator.client.async_close_valve.assert_not_awaited()

    async def test_other_device_and_revoked_selection_block_direct_press(self):
        second = replace(current_device(), device_id=SECOND_DEVICE_ID)
        self.coordinator.data = replace(
            self.coordinator.data,
            devices={DEVICE_ID: current_device(), SECOND_DEVICE_ID: second},
            fresh_device_ids=frozenset({DEVICE_ID, SECOND_DEVICE_ID}),
        )
        self.assertTrue(self.entity.available)
        other = button.MedusaCloseButton(self.coordinator, SECOND_DEVICE_ID)
        self.assertFalse(other.available)
        with self.assertRaises(button.ServiceValidationError):
            await other.async_press()
        self.coordinator.allowed_close_device_ids.clear()
        self.assertFalse(self.entity.available)
        with self.assertRaises(button.ServiceValidationError):
            await self.entity.async_press()
        self.coordinator.client.async_close_valve.assert_not_awaited()

    async def test_unsafe_device_snapshots_block_direct_press(self) -> None:
        for changes in (
            {"connectivity": False},
            {"connectivity": None},
            {"connectivity_state": "offline"},
            {"connectivity_state": "unknown"},
            {"telemetry_state": "stale"},
            {"telemetry_state": "unknown"},
            {"valve_state": "unknown"},
            {"valve_state": "opening"},
            {"valve_state": "closing"},
            {"valve_state": None},
        ):
            with self.subTest(changes=changes):
                self.coordinator.data = replace(
                    self.coordinator.data,
                    devices={DEVICE_ID: current_device(**changes)},
                )
                self.assertFalse(self.entity.available)
                with self.assertRaises(button.ServiceValidationError) as raised:
                    await self.entity.async_press()
                self.assertEqual(raised.exception.translation_key, "close_failed")
        self.coordinator.client.async_close_valve.assert_not_awaited()

    async def test_failed_refresh_and_missing_fresh_device_block_direct_press(self):
        for mode in ("failed_refresh", "stale_device", "missing_device"):
            with self.subTest(mode=mode):
                coordinator = entities.FakeCoordinator([current_device()])
                coordinator.close_enabled = True
                coordinator.allowed_close_device_ids = {DEVICE_ID}
                entity = button.MedusaCloseButton(coordinator, DEVICE_ID)
                if mode == "failed_refresh":
                    coordinator.last_update_success = False
                elif mode == "stale_device":
                    coordinator.data = replace(
                        coordinator.data, fresh_device_ids=frozenset()
                    )
                else:
                    coordinator.data = replace(coordinator.data, devices={})
                self.assertFalse(entity.available)
                with self.assertRaises(button.ServiceValidationError):
                    await entity.async_press()
                coordinator.client.async_close_valve.assert_not_awaited()

    async def test_closed_state_uses_coordinator_without_optimistic_change(self):
        self.coordinator.data = replace(
            self.coordinator.data,
            devices={DEVICE_ID: current_device(valve_state="closed")},
        )
        before = self.coordinator.data
        self.assertTrue(self.entity.available)
        await self.entity.async_press()
        self.assertIs(self.coordinator.data, before)
        self.coordinator.client.async_close_valve.assert_awaited_once_with(DEVICE_ID)

    async def test_coordinator_errors_are_sanitized_and_never_retried(self):
        for exception, key in (
            (button.MedusaApiError("sensitive response"), "close_failed"),
            (
                button.MedusaCommandOutcomeUnknownError("sensitive response"),
                "close_unconfirmed",
            ),
        ):
            with self.subTest(key=key):
                action = self.coordinator.client.async_close_valve
                action.reset_mock()
                action.side_effect = exception
                with self.assertRaises(button.HomeAssistantError) as raised:
                    await self.entity.async_press()
                self.assertEqual(raised.exception.translation_key, key)
                self.assertNotIn("sensitive", str(raised.exception))
                self.assertIsNone(raised.exception.__cause__)
                action.assert_awaited_once_with(DEVICE_ID)

    async def test_cancellation_propagates_without_resubmission(self):
        action = self.coordinator.client.async_close_valve
        action.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.entity.async_press()
        action.assert_awaited_once_with(DEVICE_ID)

    async def test_development_identity_is_separate(self):
        self.coordinator.config_entry = types.SimpleNamespace(
            data={"environment": "development"}
        )
        entity = button.MedusaCloseButton(self.coordinator, DEVICE_ID)
        self.assertEqual(entity._attr_unique_id, f"development:{DEVICE_ID}_close_water")

    async def test_new_devices_are_added_once_and_listener_is_removed(self):
        entry = entities.FakeEntry(self.coordinator)
        added = []
        await button.async_setup_entry(None, entry, lambda values: added.extend(values))
        self.assertEqual([entity._device_id for entity in added], [DEVICE_ID])
        second = replace(current_device(), device_id=SECOND_DEVICE_ID)
        self.coordinator.data = replace(
            self.coordinator.data,
            devices={DEVICE_ID: current_device(), SECOND_DEVICE_ID: second},
        )
        self.coordinator.notify()
        self.coordinator.notify()
        self.assertEqual(
            [entity._device_id for entity in added], [DEVICE_ID, SECOND_DEVICE_ID]
        )
        for remove_listener in entry.unload_callbacks:
            remove_listener()
        self.assertEqual(self.coordinator.listeners, [])


class OpenButtonTests(unittest.IsolatedAsyncioTestCase):
    """A separate device opt-in and safe shared journal gate every opening path."""

    def setUp(self):
        self.coordinator = entities.FakeCoordinator(
            [current_device(valve_state="closed", leak_detected=False)]
        )
        self.coordinator.config_entry = types.SimpleNamespace(
            data={"environment": "development"}
        )
        self.coordinator.close_enabled = True
        self.coordinator.allowed_close_device_ids = {DEVICE_ID}
        self.entity = button.MedusaOpenButton(self.coordinator, DEVICE_ID)

    def enable_opening(self):
        self.coordinator.open_enabled = True
        self.coordinator.allowed_open_device_ids = {DEVICE_ID}

    async def test_shutoff_permission_never_inherits_open_permission(self):
        self.assertFalse(self.entity.available)
        with self.assertRaises(button.ServiceValidationError) as raised:
            await self.entity.async_press()
        self.assertEqual(raised.exception.translation_key, "open_disabled")
        self.coordinator.client.async_open_valve.assert_not_awaited()

    async def test_reported_leak_blocks_opening_without_blocking_authorized_shutoff(
        self,
    ):
        self.enable_opening()
        self.coordinator.data = replace(
            self.coordinator.data,
            devices={DEVICE_ID: current_device(leak_detected=True)},
        )
        self.assertFalse(self.entity.available)
        close = button.MedusaCloseButton(self.coordinator, DEVICE_ID)
        self.assertTrue(close.available)
        await close.async_press()
        self.coordinator.client.async_close_valve.assert_awaited_once_with(DEVICE_ID)
        self.coordinator.client.async_open_valve.assert_not_awaited()

    async def test_explicit_open_delegates_once_and_preserves_observed_position(self):
        self.enable_opening()
        before = self.coordinator.data
        self.assertTrue(self.entity.available)
        await self.entity.async_press()
        self.coordinator.client.async_open_valve.assert_awaited_once_with(DEVICE_ID)
        self.coordinator.client.async_close_valve.assert_not_awaited()
        self.assertIs(self.coordinator.data, before)
        self.assertEqual(self.entity.device.valve_state, "closed")
        self.assertEqual(
            self.entity._attr_unique_id,
            (
                f"development:{DEVICE_ID}_open_water"
                if self.coordinator.config_entry.data["environment"] == "development"
                else f"{DEVICE_ID}_open_water"
            ),
        )
        self.assertEqual(self.entity.entity_description.translation_key, "open_water")
        self.assertFalse(hasattr(self.entity, "async_toggle"))

    async def test_unknown_and_missing_environment_block_direct_open(self):
        self.enable_opening()
        for environment in ("unknown", None):
            with self.subTest(environment=environment):
                self.coordinator.config_entry.data = {"environment": environment}
                self.assertFalse(self.entity.available)
                with self.assertRaises(button.ServiceValidationError) as raised:
                    await self.entity.async_press()
                self.assertEqual(raised.exception.translation_key, "open_disabled")
        self.coordinator.client.async_open_valve.assert_not_awaited()

    async def test_revoked_and_different_device_permission_blocks_direct_open(self):
        self.enable_opening()
        for allowed in (set(), {SECOND_DEVICE_ID}):
            self.coordinator.allowed_open_device_ids = allowed
            self.assertFalse(self.entity.available)
            with self.assertRaises(button.ServiceValidationError):
                await self.entity.async_press()
        self.coordinator.client.async_open_valve.assert_not_awaited()

    async def test_unknown_journal_or_inflight_command_blocks_both_buttons(self):
        self.enable_opening()
        self.coordinator.blocked_command_device_ids = {DEVICE_ID}
        for entity in (
            self.entity,
            button.MedusaCloseButton(self.coordinator, DEVICE_ID),
        ):
            self.assertFalse(entity.available)
            with self.assertRaises(button.ServiceValidationError):
                await entity.async_press()
        self.coordinator.client.async_open_valve.assert_not_awaited()
        self.coordinator.client.async_close_valve.assert_not_awaited()

    async def test_unsafe_snapshot_or_failed_read_blocks_direct_open(self):
        self.enable_opening()
        for changes in (
            {"connectivity": False},
            {"connectivity": None},
            {"connectivity_state": "unknown"},
            {"connectivity_state": "offline"},
            {"telemetry_state": "stale"},
            {"telemetry_state": "unknown"},
            {"valve_state": None},
            {"valve_state": "opening"},
            {"valve_state": "closing"},
            {"leak_detected": True},
            {"leak_detected": None},
        ):
            with self.subTest(changes=changes):
                self.coordinator.data = replace(
                    self.coordinator.data,
                    devices={
                        DEVICE_ID: current_device(**{"leak_detected": False, **changes})
                    },
                )
                self.assertFalse(self.entity.available)
                with self.assertRaises(button.ServiceValidationError):
                    await self.entity.async_press()
        self.coordinator.data = replace(
            self.coordinator.data,
            devices={DEVICE_ID: current_device(leak_detected=False)},
        )
        for mode in ("failed_read", "stale_device", "missing_device"):
            with self.subTest(mode=mode):
                if mode == "failed_read":
                    self.coordinator.last_update_success = False
                elif mode == "stale_device":
                    self.coordinator.last_update_success = True
                    self.coordinator.data = replace(
                        self.coordinator.data, fresh_device_ids=frozenset()
                    )
                else:
                    self.coordinator.data = replace(self.coordinator.data, devices={})
                self.assertFalse(self.entity.available)
                with self.assertRaises(button.ServiceValidationError):
                    await self.entity.async_press()
        self.coordinator.client.async_open_valve.assert_not_awaited()

    async def test_open_errors_are_sanitized_without_retry(self):
        self.enable_opening()
        for error, key in (
            (button.MedusaApiError("private response"), "open_failed"),
            (
                button.MedusaCommandOutcomeUnknownError("private response"),
                "open_unconfirmed",
            ),
        ):
            with self.subTest(key=key):
                action = self.coordinator.client.async_open_valve
                action.reset_mock()
                action.side_effect = error
                with self.assertRaises(button.HomeAssistantError) as raised:
                    await self.entity.async_press()
                self.assertEqual(raised.exception.translation_key, key)
                self.assertNotIn("private", str(raised.exception))
                self.assertIsNone(raised.exception.__cause__)
                action.assert_awaited_once_with(DEVICE_ID)

    async def test_known_environment_discovers_separate_buttons_without_activating_open(
        self,
    ):
        entry = entities.FakeEntry(self.coordinator)
        added = []
        await button.async_setup_entry(None, entry, lambda values: added.extend(values))
        self.coordinator.notify()
        self.assertEqual(
            [entity.entity_description.key for entity in added],
            ["close_water", "open_water"],
        )
        self.assertTrue(added[0].available)
        self.assertFalse(added[1].available)
        self.coordinator.client.async_open_valve.assert_not_awaited()
        self.coordinator.client.async_close_valve.assert_not_awaited()


class ProductionOpenButtonTests(OpenButtonTests):
    """Production exposes the same separate button and enforces every guard."""

    def setUp(self):
        super().setUp()
        self.coordinator.config_entry.data["environment"] = "production"
        self.entity = button.MedusaOpenButton(self.coordinator, DEVICE_ID)


if __name__ == "__main__":
    unittest.main()
