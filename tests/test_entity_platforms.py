"""Isolated entity-platform tests without a Home Assistant installation."""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from dataclasses import dataclass, replace
from enum import IntFlag
from pathlib import Path
from unittest.mock import AsyncMock

INTEGRATION_PATH = Path(__file__).parents[1] / "custom_components" / "medusa_protect"


@dataclass(frozen=True, kw_only=True)
class SensorEntityDescription:
    """Subset of Home Assistant's sensor entity description."""

    key: str
    translation_key: str | None = None
    icon: str | None = None
    device_class: object | None = None
    native_unit_of_measurement: object | None = None
    state_class: object | None = None
    suggested_display_precision: int | None = None
    entity_category: object | None = None
    entity_registry_enabled_default: bool = True
    options: list[str] | None = None


@dataclass(frozen=True, kw_only=True)
class BinarySensorEntityDescription:
    """Subset of Home Assistant's binary-sensor description."""

    key: str
    translation_key: str | None = None
    device_class: object | None = None
    entity_category: object | None = None


@dataclass(frozen=True, kw_only=True)
class ValveEntityDescription:
    """Subset of Home Assistant's valve entity description."""

    key: str
    translation_key: str | None = None
    device_class: object | None = None
    entity_registry_enabled_default: bool = True


class CoordinatorEntity:
    """Minimal coordinator entity implementing shared availability."""

    def __class_getitem__(cls, _item):
        return cls

    def __init__(self, coordinator) -> None:
        self.coordinator = coordinator

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success


class ValveEntityFeature(IntFlag):
    """Valve feature flags used by the production entity."""

    OPEN = 1
    CLOSE = 2


class ValveEntity:
    """Minimal valve base exposing attribute-backed properties."""

    @property
    def supported_features(self):
        return self._attr_supported_features


class HomeAssistantError(Exception):
    """Stub user-facing Home Assistant action error."""

    def __init__(self, message: str = "", **kwargs) -> None:
        super().__init__(message or kwargs.get("translation_key", ""))
        self.translation_domain = kwargs.get("translation_domain")
        self.translation_key = kwargs.get("translation_key")


class DeviceInfo(dict):
    """Keep device-registry fields available for assertions."""

    def __init__(self, **kwargs) -> None:
        super().__init__(kwargs)


def _module(name: str) -> types.ModuleType:
    """Return an existing dependency stub or create an empty one."""

    return sys.modules.setdefault(name, types.ModuleType(name))


def install_home_assistant_stubs() -> None:
    """Install the small Home Assistant surface imported by entity modules."""

    homeassistant = _module("homeassistant")
    components = _module("homeassistant.components")
    components.__path__ = []
    helpers = _module("homeassistant.helpers")
    helpers.__path__ = []

    sensor = _module("homeassistant.components.sensor")
    sensor.SensorDeviceClass = types.SimpleNamespace(
        PRESSURE="pressure",
        TEMPERATURE="temperature",
        WATER="water",
        VOLUME_FLOW_RATE="volume_flow_rate",
        SIGNAL_STRENGTH="signal_strength",
        TIMESTAMP="timestamp",
        ENUM="enum",
    )
    sensor.SensorEntity = type("SensorEntity", (), {})
    sensor.SensorEntityDescription = SensorEntityDescription
    sensor.SensorStateClass = types.SimpleNamespace(
        MEASUREMENT="measurement", TOTAL="total", TOTAL_INCREASING="total_increasing"
    )

    binary_sensor = _module("homeassistant.components.binary_sensor")
    binary_sensor.BinarySensorDeviceClass = types.SimpleNamespace(
        MOISTURE="moisture", CONNECTIVITY="connectivity", PROBLEM="problem"
    )
    binary_sensor.BinarySensorEntity = type("BinarySensorEntity", (), {})
    binary_sensor.BinarySensorEntityDescription = BinarySensorEntityDescription

    valve = _module("homeassistant.components.valve")
    valve.ValveDeviceClass = types.SimpleNamespace(WATER="water")
    valve.ValveEntity = ValveEntity
    valve.ValveEntityDescription = ValveEntityDescription
    valve.ValveEntityFeature = ValveEntityFeature

    const = _module("homeassistant.const")
    const.EntityCategory = types.SimpleNamespace(DIAGNOSTIC="diagnostic")
    const.SIGNAL_STRENGTH_DECIBELS_MILLIWATT = "dBm"
    const.UnitOfPressure = types.SimpleNamespace(BAR="bar")
    const.UnitOfTemperature = types.SimpleNamespace(CELSIUS="°C")
    const.UnitOfVolume = types.SimpleNamespace(LITERS="L")
    const.UnitOfVolumeFlowRate = types.SimpleNamespace(LITERS_PER_MINUTE="L/min")

    core = _module("homeassistant.core")
    core.HomeAssistant = object
    core.callback = lambda function: function

    exceptions = _module("homeassistant.exceptions")
    exceptions.HomeAssistantError = HomeAssistantError
    exceptions.ServiceValidationError = HomeAssistantError

    entity_platform = _module("homeassistant.helpers.entity_platform")
    entity_platform.AddConfigEntryEntitiesCallback = object

    device_registry = _module("homeassistant.helpers.device_registry")
    device_registry.DeviceInfo = DeviceInfo

    update_coordinator = _module("homeassistant.helpers.update_coordinator")
    update_coordinator.CoordinatorEntity = CoordinatorEntity

    homeassistant.components = components
    homeassistant.helpers = helpers

    custom_components = _module("custom_components")
    custom_components.__path__ = [str(INTEGRATION_PATH.parent)]
    package = _module("custom_components.medusa_protect")
    package.__path__ = [str(INTEGRATION_PATH)]
    package.MedusaConfigEntry = object

    api = _module("custom_components.medusa_protect.api")
    if not hasattr(api, "MedusaApiError"):
        api.MedusaApiError = type("MedusaApiError", (Exception,), {})
    if not hasattr(api, "MedusaConnectionError"):
        api.MedusaConnectionError = type(
            "MedusaConnectionError", (api.MedusaApiError,), {}
        )
    if not hasattr(api, "MedusaRateLimitError"):
        api.MedusaRateLimitError = type(
            "MedusaRateLimitError", (api.MedusaApiError,), {}
        )
    if not hasattr(api, "MedusaCommandOutcomeUnknownError"):
        api.MedusaCommandOutcomeUnknownError = type(
            "MedusaCommandOutcomeUnknownError", (api.MedusaApiError,), {}
        )

    coordinator = _module("custom_components.medusa_protect.coordinator")
    coordinator.MedusaDataUpdateCoordinator = object


install_home_assistant_stubs()
models = importlib.import_module("custom_components.medusa_protect.models")
sensor = importlib.import_module("custom_components.medusa_protect.sensor")
binary_sensor = importlib.import_module(
    "custom_components.medusa_protect.binary_sensor"
)
valve = importlib.import_module("custom_components.medusa_protect.valve")


class FakeCoordinator:
    """Coordinator surface shared by all platform tests."""

    def __init__(self, devices: list) -> None:
        self.data = models.MedusaData(
            devices={device.device_id: device for device in devices},
            fresh_device_ids=frozenset(device.device_id for device in devices),
        )
        self.last_update_success = True
        self.client = types.SimpleNamespace(
            async_close_valve=AsyncMock(), async_open_valve=AsyncMock()
        )
        self.listeners: list = []
        self.refresh_count = 0
        self.refresh_target: str | None = None
        self.raw_confirmation_device = None

    def is_device_data_fresh(self, device_id: str) -> bool:
        return bool(
            self.last_update_success and device_id in self.data.fresh_device_ids
        )

    def is_close_enabled_for(self, device_id: str) -> bool:
        return getattr(self, "close_enabled", False) is True and device_id in getattr(
            self, "allowed_close_device_ids", set()
        )

    def is_open_enabled_for(self, device_id: str) -> bool:
        return getattr(self, "open_enabled", False) is True and device_id in getattr(
            self, "allowed_open_device_ids", set()
        )

    def valve_action_available(self, device_id: str) -> bool:
        return device_id not in getattr(self, "blocked_command_device_ids", set())

    def async_add_listener(self, callback):
        self.listeners.append(callback)

        def remove_listener() -> None:
            self.listeners.remove(callback)

        return remove_listener

    def notify(self) -> None:
        for callback in tuple(self.listeners):
            callback()

    async def async_request_refresh(self) -> None:
        self.refresh_count += 1
        if self.refresh_target is None:
            return
        device = self.data.devices["device-1"]
        updated = replace(device, valve_state=self.refresh_target)
        self.data = replace(self.data, devices={updated.device_id: updated})

    async def async_refresh_device(self, device_id: str):
        if self.raw_confirmation_device is not None:
            self.refresh_count += 1
            return self.raw_confirmation_device
        await self.async_request_refresh()
        return self.data.devices[device_id]

    async def async_close_valve(self, device_id: str) -> None:
        await self.client.async_close_valve(device_id)

    async def async_open_valve(self, device_id: str) -> None:
        await self.client.async_open_valve(device_id)


class FakeEntry:
    """Config entry surface needed by platform setup."""

    def __init__(
        self, coordinator: FakeCoordinator, *, options: dict | None = None
    ) -> None:
        self.runtime_data = types.SimpleNamespace(coordinator=coordinator)
        self.data = getattr(getattr(coordinator, "config_entry", None), "data", {})
        self.options = options or {}
        self.unload_callbacks: list = []

    def async_on_unload(self, callback) -> None:
        self.unload_callbacks.append(callback)


def device(device_id: str = "device-1", **updates):
    """Return a representative Medusa device snapshot."""

    values = {
        "device_id": device_id,
        "name": f"Device {device_id}",
        "valve_state": "closed",
        **updates,
    }
    return models.MedusaDevice(**values)


class DynamicEntityTests(unittest.IsolatedAsyncioTestCase):
    """Verify entities are added for devices discovered after setup."""

    def test_platforms_explicitly_keep_async_updates_unlimited(self) -> None:
        self.assertEqual(sensor.PARALLEL_UPDATES, 0)
        self.assertEqual(binary_sensor.PARALLEL_UPDATES, 0)
        self.assertEqual(valve.PARALLEL_UPDATES, 0)

    def test_legacy_valve_is_disabled_by_default_without_changing_identity(self):
        coordinator = FakeCoordinator([device()])
        entity = valve.MedusaValve(coordinator, "device-1")
        self.assertFalse(entity._attr_entity_registry_enabled_default)
        self.assertFalse(entity.entity_description.entity_registry_enabled_default)
        self.assertEqual(entity._attr_unique_id, "device-1_water_valve")

    async def test_all_platforms_add_each_new_device_only_once(self) -> None:
        coordinator = FakeCoordinator([device()])
        entry = FakeEntry(coordinator)
        added: dict[str, list] = {"sensor": [], "binary": [], "valve": []}

        def collector(platform: str):
            return lambda entities: added[platform].extend(list(entities))

        await sensor.async_setup_entry(None, entry, collector("sensor"))
        await binary_sensor.async_setup_entry(None, entry, collector("binary"))
        await valve.async_setup_entry(None, entry, collector("valve"))

        self.assertEqual(len(added["sensor"]), len(sensor.SENSOR_DESCRIPTIONS))
        self.assertEqual(
            len(added["binary"]), len(binary_sensor.BINARY_SENSOR_DESCRIPTIONS)
        )
        self.assertEqual(len(added["valve"]), 1)
        self.assertEqual(len(entry.unload_callbacks), 3)

        second = device("device-2")
        coordinator.data = replace(
            coordinator.data,
            devices={**coordinator.data.devices, second.device_id: second},
        )
        coordinator.notify()
        coordinator.notify()

        self.assertEqual(len(added["sensor"]), 2 * len(sensor.SENSOR_DESCRIPTIONS))
        self.assertEqual(
            len(added["binary"]), 2 * len(binary_sensor.BINARY_SENSOR_DESCRIPTIONS)
        )
        self.assertEqual(len(added["valve"]), 2)

    async def test_entity_availability_combines_coordinator_and_device_presence(
        self,
    ) -> None:
        coordinator = FakeCoordinator([device()])
        entity = sensor.MedusaSensor(
            coordinator, "device-1", sensor.SENSOR_DESCRIPTIONS[0]
        )

        self.assertTrue(entity.available)
        coordinator.data = replace(
            coordinator.data,
            devices={},
            fresh_device_ids=frozenset(),
        )
        self.assertFalse(entity.available)
        coordinator.data = replace(
            coordinator.data,
            devices={"device-1": device()},
            fresh_device_ids=frozenset({"device-1"}),
        )
        coordinator.last_update_success = False
        self.assertFalse(entity.available)

    async def test_targeted_refresh_does_not_restore_other_cached_device(self) -> None:
        coordinator = FakeCoordinator([device("device-1"), device("device-2")])
        coordinator.last_update_success = True
        coordinator.data = replace(
            coordinator.data,
            fresh_device_ids=frozenset({"device-1"}),
        )
        first = sensor.MedusaSensor(
            coordinator, "device-1", sensor.SENSOR_DESCRIPTIONS[0]
        )
        second = sensor.MedusaSensor(
            coordinator, "device-2", sensor.SENSOR_DESCRIPTIONS[0]
        )
        first_valve = valve.MedusaValve(coordinator, "device-1")
        second_valve = valve.MedusaValve(coordinator, "device-2")

        self.assertTrue(first.available)
        self.assertFalse(second.available)
        self.assertTrue(first_valve.is_closed)
        self.assertIsNone(second_valve.is_closed)


class ReadOnlyEntityTests(unittest.IsolatedAsyncioTestCase):
    """Default-off actions and explicit close intents retain accurate state."""

    async def test_opt_in_exposes_only_close_and_does_not_invent_state(self):
        coordinator = FakeCoordinator([device(valve_state="open")])
        coordinator.close_enabled = True
        entity = valve.MedusaValve(coordinator, "device-1")
        self.assertEqual(entity.supported_features, ValveEntityFeature.CLOSE)
        await entity.async_close_valve()
        coordinator.client.async_close_valve.assert_awaited_once_with("device-1")
        self.assertFalse(entity.is_closed)
        self.assertFalse(hasattr(entity, "async_open_valve"))

    async def test_uncertain_action_has_distinct_error_without_success_state(self):
        coordinator = FakeCoordinator([device(valve_state="open")])
        coordinator.close_enabled = True
        coordinator.client.async_close_valve.side_effect = (
            valve.MedusaCommandOutcomeUnknownError("Uncertain")
        )
        entity = valve.MedusaValve(coordinator, "device-1")
        with self.assertRaises(HomeAssistantError) as caught:
            await entity.async_close_valve()
        self.assertEqual(caught.exception.translation_key, "close_unconfirmed")
        self.assertFalse(entity.is_closed)

    async def test_provider_failure_is_generic_and_does_not_expose_payload(self):
        coordinator = FakeCoordinator([device(valve_state="open")])
        coordinator.close_enabled = True
        coordinator.client.async_close_valve.side_effect = valve.MedusaApiError(
            "sensitive provider payload"
        )
        entity = valve.MedusaValve(coordinator, "device-1")
        with self.assertRaises(HomeAssistantError) as caught:
            await entity.async_close_valve()
        self.assertEqual(caught.exception.translation_key, "close_failed")
        self.assertNotIn("sensitive", str(caught.exception))

    async def test_revoked_option_blocks_even_previously_created_entity(self):
        coordinator = FakeCoordinator([device(valve_state="open")])
        coordinator.close_enabled = True
        entity = valve.MedusaValve(coordinator, "device-1")
        coordinator.close_enabled = False
        with self.assertRaises(HomeAssistantError):
            await entity.async_close_valve()
        coordinator.client.async_close_valve.assert_not_awaited()

    async def test_valve_action_is_blocked_for_every_known_and_unknown_state(self):
        for state in ("closed", "open", None):
            coordinator = FakeCoordinator([device(valve_state=state)])
            entity = valve.MedusaValve(coordinator, "device-1")
            self.assertEqual(entity.supported_features, 0)
            with self.assertRaises(HomeAssistantError) as caught:
                await entity.async_close_valve()
            self.assertEqual(caught.exception.translation_key, "close_disabled")
            coordinator.client.async_close_valve.assert_not_awaited()
            self.assertEqual(coordinator.refresh_count, 0)

    async def test_direct_action_stays_blocked_after_poll_failure(self):
        coordinator = FakeCoordinator([device()])
        coordinator.last_update_success = False
        entity = valve.MedusaValve(coordinator, "device-1")
        self.assertFalse(entity.available)
        self.assertIsNone(entity.is_closed)
        with self.assertRaises(HomeAssistantError):
            await entity.async_close_valve()
        coordinator.client.async_close_valve.assert_not_awaited()

    def test_device_removal_makes_readonly_valve_unavailable(self):
        coordinator = FakeCoordinator([device()])
        entity = valve.MedusaValve(coordinator, "device-1")
        coordinator.data = models.MedusaData()
        self.assertFalse(entity.available)
        self.assertIsNone(entity.is_closed)

    def test_device_and_entity_identity_are_isolated_between_environments(self):
        production = FakeCoordinator([device()])
        development = FakeCoordinator([device()])
        development.config_entry = types.SimpleNamespace(
            data={"environment": "development"}
        )
        prod = valve.MedusaValve(production, "device-1")
        dev = valve.MedusaValve(development, "device-1")
        self.assertNotEqual(prod._attr_unique_id, dev._attr_unique_id)
        self.assertNotEqual(
            prod.device_info["identifiers"], dev.device_info["identifiers"]
        )

    def test_valve_reports_only_current_provider_state(self):
        for state, expected in (("closed", True), ("open", False), (None, None)):
            entity = valve.MedusaValve(
                FakeCoordinator([device(valve_state=state)]), "device-1"
            )
            self.assertIs(entity.is_closed, expected)


if __name__ == "__main__":
    unittest.main()
