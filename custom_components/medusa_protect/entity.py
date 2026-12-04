"""Shared entity helpers for Medusa Protect."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_ENVIRONMENT, DOMAIN
from .coordinator import MedusaDataUpdateCoordinator
from .models import MedusaDevice


class MedusaEntity(CoordinatorEntity[MedusaDataUpdateCoordinator]):
    """Base entity backed by one Medusa account coordinator."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: MedusaDataUpdateCoordinator, device_id: str
    ) -> None:
        super().__init__(coordinator)
        self._device_id = device_id
        entry = getattr(coordinator, "config_entry", None)
        environment = getattr(entry, "data", {}).get(CONF_ENVIRONMENT, "production")
        self._device_identity = (
            f"development:{device_id}" if environment == "development" else device_id
        )

    @property
    def device(self) -> MedusaDevice | None:
        """Return the most recent device snapshot."""

        if not self.coordinator.is_device_data_fresh(self._device_id):
            return None
        data = self.coordinator.data
        return data.devices.get(self._device_id) if data is not None else None

    @property
    def available(self) -> bool:
        """Keep entities available for known devices when one metric is unknown."""

        return super().available and self.device is not None

    @property
    def device_info(self) -> DeviceInfo:
        """Group all entities under the physical Medusa device."""

        device = self.device
        return DeviceInfo(
            identifiers={(DOMAIN, self._device_identity)},
            name=device.name if device else "Medusa Protect",
            manufacturer="Medusa Protect",
            model="Water Intelligence",
            serial_number=device.serial_number if device else None,
            sw_version=device.firmware_version if device else None,
            hw_version=device.hardware_version if device else None,
        )
