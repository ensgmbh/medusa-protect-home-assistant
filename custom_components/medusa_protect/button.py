"""Separate explicitly permitted shutoff and opening actions."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MedusaConfigEntry
from .api import MedusaApiError, MedusaCommandOutcomeUnknownError
from .const import API_ENVIRONMENTS, CONF_ENVIRONMENT, DOMAIN
from .coordinator import MedusaDataUpdateCoordinator
from .entity import MedusaEntity

PARALLEL_UPDATES = 0

CLOSE_DESCRIPTION = ButtonEntityDescription(
    key="close_water",
    translation_key="close_water",
    icon="mdi:water-off",
)
OPEN_DESCRIPTION = ButtonEntityDescription(
    key="open_water",
    translation_key="open_water",
    icon="mdi:water",
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MedusaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Discover separate buttons without granting either device permission."""

    coordinator = entry.runtime_data.coordinator
    known_device_ids: set[str] = set()
    known_environment = (
        getattr(entry, "data", {}).get(CONF_ENVIRONMENT) in API_ENVIRONMENTS
    )
    button_types = (
        (MedusaCloseButton, MedusaOpenButton)
        if known_environment
        else (MedusaCloseButton,)
    )

    @callback
    def add_new_entities() -> None:
        new_device_ids = coordinator.data.devices.keys() - known_device_ids
        if not new_device_ids:
            return
        async_add_entities(
            button_type(coordinator, device_id)
            for device_id in sorted(new_device_ids)
            for button_type in button_types
        )
        known_device_ids.update(new_device_ids)

    add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(add_new_entities))


class MedusaValveActionButton(MedusaEntity, ButtonEntity):
    """Apply identical current-state and journal guards to UI and direct calls."""

    action: str

    def __init__(
        self,
        coordinator: MedusaDataUpdateCoordinator,
        device_id: str,
    ) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{self._device_identity}_{self.entity_description.key}"

    def _enabled(self) -> bool:
        if self.action == "open":
            entry = getattr(self.coordinator, "config_entry", None)
            if getattr(entry, "data", {}).get(CONF_ENVIRONMENT) not in API_ENVIRONMENTS:
                return False
        enabled = getattr(self.coordinator, f"is_{self.action}_enabled_for")
        return enabled(self._device_id) is True

    @property
    def available(self) -> bool:
        """Offer the action only for opted-in, current and known online state."""

        if not self._enabled():
            return False
        device = self.device
        return bool(
            super().available
            and self.coordinator.valve_action_available(self._device_id)
            and device is not None
            and device.connectivity is True
            and device.connectivity_state == "online"
            and device.telemetry_state == "fresh"
            and device.valve_state in {"open", "closed"}
            and (self.action != "open" or device.leak_detected is False)
        )

    async def async_press(self) -> None:
        """Recheck guards even when invoked directly by a service or automation."""

        if not self._enabled():
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key=f"{self.action}_disabled",
            )
        if not self.available:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key=f"{self.action}_failed",
            )
        try:
            action = getattr(self.coordinator, f"async_{self.action}_valve")
            await action(self._device_id)
        except MedusaCommandOutcomeUnknownError:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=f"{self.action}_unconfirmed",
            ) from None
        except MedusaApiError:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=f"{self.action}_failed",
            ) from None


class MedusaCloseButton(MedusaValveActionButton):
    """Submit a separately opted-in close intent with its stable entity ID."""

    entity_description = CLOSE_DESCRIPTION
    action = "close"


class MedusaOpenButton(MedusaValveActionButton):
    """Submit an explicit, separately opted-in device opening intent."""

    entity_description = OPEN_DESCRIPTION
    action = "open"
