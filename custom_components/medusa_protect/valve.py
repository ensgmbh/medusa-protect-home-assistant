"""Disabled legacy valve entities retained for existing identity and history."""

from __future__ import annotations

from homeassistant.components.valve import (
    ValveDeviceClass,
    ValveEntity,
    ValveEntityDescription,
    ValveEntityFeature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MedusaConfigEntry
from .api import MedusaApiError, MedusaCommandOutcomeUnknownError
from .const import DOMAIN
from .coordinator import MedusaDataUpdateCoordinator
from .entity import MedusaEntity

PARALLEL_UPDATES = 0

VALVE_DESCRIPTION = ValveEntityDescription(
    key="water_valve",
    translation_key="water_valve",
    device_class=ValveDeviceClass.WATER,
    entity_registry_enabled_default=False,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MedusaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Medusa Protect valves and discover later-added devices."""

    coordinator = entry.runtime_data.coordinator
    known_device_ids: set[str] = set()

    @callback
    def add_new_entities() -> None:
        new_device_ids = coordinator.data.devices.keys() - known_device_ids
        if not new_device_ids:
            return
        async_add_entities(
            MedusaValve(coordinator, device_id) for device_id in sorted(new_device_ids)
        )
        known_device_ids.update(new_device_ids)

    add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(add_new_entities))


class MedusaValve(MedusaEntity, ValveEntity):
    """Represent a Medusa Protect water valve without optimistic state."""

    _attr_reports_position = False
    _attr_entity_registry_enabled_default = False
    entity_description = VALVE_DESCRIPTION

    def __init__(
        self,
        coordinator: MedusaDataUpdateCoordinator,
        device_id: str,
    ) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{self._device_identity}_{VALVE_DESCRIPTION.key}"
        self._attr_supported_features = (
            ValveEntityFeature.CLOSE
            if getattr(coordinator, "close_enabled", False)
            else 0
        )

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        """Expose the time of the valve reading separately from connectivity."""

        device = self.device
        if device and device.valve_state_updated_at is not None:
            return {"measured_at": device.valve_state_updated_at.isoformat()}
        return {}

    @property
    def is_closed(self) -> bool | None:
        """Return the last state confirmed by Medusa Core."""

        device = self.device if self.coordinator.last_update_success else None
        if device is None:
            return None
        if device.valve_state == "closed":
            return True
        if device.valve_state == "open":
            return False
        return None

    @property
    def is_opening(self) -> bool:
        """Return whether Medusa Core reports that the valve is opening."""

        return bool(
            self.coordinator.last_update_success
            and self.device
            and self.device.valve_state == "opening"
        )

    @property
    def is_closing(self) -> bool:
        """Return whether Medusa Core reports that the valve is closing."""

        return bool(
            self.coordinator.last_update_success
            and self.device
            and self.device.valve_state == "closing"
        )

    async def async_close_valve(self) -> None:
        """Submit an explicit close intent through the durable command journal."""

        if not getattr(self.coordinator, "close_enabled", False):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="close_disabled",
            )
        try:
            await self.coordinator.async_close_valve(self._device_id)
        except MedusaCommandOutcomeUnknownError:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="close_unconfirmed",
            ) from None
        except MedusaApiError:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="close_failed",
            ) from None
