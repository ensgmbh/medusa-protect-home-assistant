"""Binary sensor entities for Medusa Protect devices."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MedusaConfigEntry
from .coordinator import MedusaDataUpdateCoordinator
from .entity import MedusaEntity
from .models import MedusaDevice

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class MedusaBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describe a Medusa Protect binary sensor."""

    value_fn: Callable[[MedusaDevice], bool | None]


BINARY_SENSOR_DESCRIPTIONS: tuple[MedusaBinarySensorEntityDescription, ...] = (
    MedusaBinarySensorEntityDescription(
        key="leak",
        translation_key="leak",
        device_class=BinarySensorDeviceClass.MOISTURE,
        value_fn=lambda device: device.leak_detected,
    ),
    MedusaBinarySensorEntityDescription(
        key="connectivity",
        translation_key="connectivity",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: device.connectivity,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MedusaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Medusa Protect binary sensors and discover new devices."""

    coordinator = entry.runtime_data.coordinator
    known_device_ids: set[str] = set()

    @callback
    def add_new_entities() -> None:
        new_device_ids = coordinator.data.devices.keys() - known_device_ids
        if not new_device_ids:
            return
        async_add_entities(
            MedusaBinarySensor(coordinator, device_id, description)
            for device_id in sorted(new_device_ids)
            for description in BINARY_SENSOR_DESCRIPTIONS
        )
        known_device_ids.update(new_device_ids)

    add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(add_new_entities))


class MedusaBinarySensor(MedusaEntity, BinarySensorEntity):
    """Represent one binary state from a Medusa Protect device."""

    entity_description: MedusaBinarySensorEntityDescription

    def __init__(
        self,
        coordinator: MedusaDataUpdateCoordinator,
        device_id: str,
        description: MedusaBinarySensorEntityDescription,
    ) -> None:
        super().__init__(coordinator, device_id)
        self.entity_description = description
        self._attr_unique_id = f"{self._device_identity}_{description.key}"

    @property
    def is_on(self) -> bool | None:
        """Return the state already held by the account coordinator."""

        device = self.device
        if device is None:
            return None
        return self.entity_description.value_fn(device)

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Show provider provenance without inferring freshness from elapsed time."""

        device = self.device
        if device is None:
            return {}
        if self.entity_description.key == "connectivity":
            return {
                "connectivity_state": device.connectivity_state,
                "connectivity_updated_at": (
                    device.connectivity_updated_at.isoformat()
                    if device.connectivity_updated_at is not None
                    else None
                ),
            }
        return {
            "leak_state_updated_at": (
                device.leak_state_updated_at.isoformat()
                if device.leak_state_updated_at is not None
                else None
            ),
            "telemetry_state": device.telemetry_state,
        }
