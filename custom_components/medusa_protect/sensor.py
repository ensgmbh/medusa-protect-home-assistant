"""Sensor entities for Medusa Protect devices."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MedusaConfigEntry
from .coordinator import MedusaDataUpdateCoordinator
from .entity import MedusaEntity
from .models import MedusaData, MedusaDevice

PARALLEL_UPDATES = 0

SensorValue = float | datetime | str | None


@dataclass(frozen=True, kw_only=True)
class MedusaSensorEntityDescription(SensorEntityDescription):
    """Describe a Medusa Protect sensor."""

    value_fn: Callable[[MedusaDevice, MedusaData], SensorValue]


SENSOR_DESCRIPTIONS: tuple[MedusaSensorEntityDescription, ...] = (
    MedusaSensorEntityDescription(
        key="water_pressure",
        translation_key="water_pressure",
        device_class=SensorDeviceClass.PRESSURE,
        native_unit_of_measurement=UnitOfPressure.BAR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda device, data: device.pressure_bar,
    ),
    MedusaSensorEntityDescription(
        key="water_temperature",
        translation_key="water_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda device, data: device.water_temperature_c,
    ),
    MedusaSensorEntityDescription(
        key="last_pressure_test",
        translation_key="last_pressure_test",
        icon="mdi:clipboard-check-outline",
        device_class=SensorDeviceClass.ENUM,
        options=["passed", "failed", "inconclusive"],
        value_fn=lambda device, data: (
            device.last_pressure_test.result if device.last_pressure_test else None
        ),
    ),
    MedusaSensorEntityDescription(
        key="last_pressure_test_at",
        translation_key="last_pressure_test_at",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda device, data: (
            device.last_pressure_test.completed_at
            if device.last_pressure_test
            else None
        ),
    ),
    MedusaSensorEntityDescription(
        key="today_water_consumption",
        translation_key="today_water_consumption",
        device_class=SensorDeviceClass.WATER,
        native_unit_of_measurement=UnitOfVolume.LITERS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        value_fn=lambda device, data: data.today_consumption.get(device.device_id),
    ),
    MedusaSensorEntityDescription(
        key="total_water_consumption",
        translation_key="total_water_consumption",
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.WATER,
        native_unit_of_measurement=UnitOfVolume.LITERS,
        # A reset observation does not prove a reset to zero. Do not invent
        # consumption statistics by treating the next raw value as new usage.
        suggested_display_precision=1,
        value_fn=lambda device, data: device.total_volume_liters,
    ),
    MedusaSensorEntityDescription(
        key="last_hour_average_flow",
        translation_key="last_hour_average_flow",
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        native_unit_of_measurement=UnitOfVolumeFlowRate.LITERS_PER_MINUTE,
        # Historical interval average: do not compile it as a current measurement.
        suggested_display_precision=2,
        value_fn=lambda device, data: (
            data.hourly_consumption[device.device_id].average_liters_per_minute
            if device.device_id in data.hourly_consumption
            else None
        ),
    ),
    MedusaSensorEntityDescription(
        key="valve_state",
        translation_key="valve_state",
        icon="mdi:valve",
        device_class=SensorDeviceClass.ENUM,
        options=["open", "closed", "opening", "closing"],
        value_fn=lambda device, data: device.valve_state,
    ),
    MedusaSensorEntityDescription(
        key="last_seen",
        translation_key="last_seen",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda device, data: device.last_seen,
    ),
    MedusaSensorEntityDescription(
        key="data_freshness",
        translation_key="data_freshness",
        device_class=SensorDeviceClass.ENUM,
        options=["fresh", "stale", "unknown"],
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device, data: device.telemetry_state,
    ),
    MedusaSensorEntityDescription(
        key="close_command_state",
        translation_key="close_command_state",
        device_class=SensorDeviceClass.ENUM,
        options=[
            "idle",
            "requesting",
            "checking",
            "unconfirmed",
            "queued",
            "delivered",
            "confirmed",
            "rejected",
            "timed-out",
            "unknown",
        ],
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device, data: "idle",
    ),
    MedusaSensorEntityDescription(
        key="open_command_state",
        translation_key="open_command_state",
        device_class=SensorDeviceClass.ENUM,
        options=[
            "idle",
            "requesting",
            "checking",
            "unconfirmed",
            "queued",
            "delivered",
            "confirmed",
            "rejected",
            "timed-out",
            "unknown",
        ],
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device, data: "idle",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MedusaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Medusa Protect sensors and discover later-added devices."""

    coordinator = entry.runtime_data.coordinator
    known_device_ids: set[str] = set()

    @callback
    def add_new_entities() -> None:
        new_device_ids = coordinator.data.devices.keys() - known_device_ids
        if not new_device_ids:
            return
        async_add_entities(
            MedusaSensor(coordinator, device_id, description)
            for device_id in sorted(new_device_ids)
            for description in SENSOR_DESCRIPTIONS
        )
        known_device_ids.update(new_device_ids)

    add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(add_new_entities))


class MedusaSensor(MedusaEntity, SensorEntity):
    """Represent one value from a Medusa Protect device snapshot."""

    entity_description: MedusaSensorEntityDescription

    def __init__(
        self,
        coordinator: MedusaDataUpdateCoordinator,
        device_id: str,
        description: MedusaSensorEntityDescription,
    ) -> None:
        super().__init__(coordinator, device_id)
        self.entity_description = description
        self._attr_unique_id = f"{self._device_identity}_{description.key}"

    @property
    def available(self) -> bool:
        if self.entity_description.key in {"close_command_state", "open_command_state"}:
            return bool(
                self.coordinator.data is not None
                and self._device_id in self.coordinator.data.devices
            )
        return super().available

    @property
    def native_value(self) -> SensorValue:
        """Return the value already held by the account coordinator."""

        if self.entity_description.key in {"close_command_state", "open_command_state"}:
            if (
                self.coordinator.data is None
                or self._device_id not in self.coordinator.data.devices
            ):
                return None
            get_state = getattr(self.coordinator, self.entity_description.key, None)
            if callable(get_state):
                state = get_state(self._device_id)
                return (
                    state
                    if isinstance(state, str)
                    and state in self.entity_description.options
                    else "unknown"
                )
        device = self.device
        if device is None:
            return None
        return self.entity_description.value_fn(device, self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, str | int | float | None]:
        """Expose explicit measurement time without reusing the device timestamp."""

        if self.entity_description.key in {"close_command_state", "open_command_state"}:
            action = self.entity_description.key.removesuffix("_command_state")
            journal = getattr(self.coordinator, f"{action}_journal_state", None)
            diagnostic = getattr(self.coordinator, f"{action}_diagnostic", None)
            code, status = (
                diagnostic(self._device_id) if callable(diagnostic) else (None, None)
            )
            return {
                "command_action": action,
                "progress_state": self.native_value,
                "command_state": journal(self._device_id)
                if callable(journal)
                else "unknown",
                "diagnostic_code": code,
                "http_status": status,
            }
        device = self.device
        if device is None:
            return {}
        if self.entity_description.key == "total_water_consumption":
            return {
                "measured_at": (
                    device.total_volume_at.isoformat()
                    if device.total_volume_at is not None
                    else None
                ),
                "counter_state": device.total_volume_state,
                "counter_semantics": "resettable_meter",
                "counter_epoch": device.total_volume_epoch,
                "reset_observed_at": (
                    device.total_volume_reset_observed_at.isoformat()
                    if device.total_volume_reset_observed_at is not None
                    else None
                ),
            }
        if self.entity_description.key == "last_hour_average_flow":
            hour = self.coordinator.data.hourly_consumption.get(self._device_id)
            if hour is None:
                return {}
            return {
                "interval_start": hour.start.isoformat(),
                "interval_end": hour.end.isoformat(),
                "volume_liters": hour.total_liters,
                "data_updated_at": hour.data_updated_at.isoformat(),
                "calculation": "reported_interval_volume_divided_by_minutes",
                "allocation_method": hour.allocation_method,
                "value_kind": "historical_estimate",
            }
        if self.entity_description.key == "last_pressure_test":
            test = device.last_pressure_test
            if test is None:
                return {}
            return {
                "provider_outcome": test.provider_outcome,
                "completed_at": test.completed_at.isoformat(),
            }
        if self.entity_description.key == "water_pressure":
            timestamp_key = "last_pressure_at"
            timestamp = device.last_pressure_at
        elif self.entity_description.key == "water_temperature":
            timestamp_key = "last_temperature_at"
            timestamp = device.last_temperature_at
        elif self.entity_description.key == "valve_state":
            timestamp_key = "valve_state_updated_at"
            timestamp = device.valve_state_updated_at
        else:
            return {}
        return {
            timestamp_key: timestamp.isoformat() if timestamp is not None else None,
            "telemetry_state": device.telemetry_state,
        }
