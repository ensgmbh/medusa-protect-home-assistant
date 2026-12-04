"""Entity coverage for the documented first read-only Home Assistant scope."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from tests import test_entity_platforms as platforms


class ReadOnlyTelemetryTests(unittest.TestCase):
    """Do not expose guessed units or unsupported telemetry as customer data."""

    def test_supported_entity_scope_excludes_unverified_sensor_data(self) -> None:
        self.assertEqual(
            {item.key for item in platforms.sensor.SENSOR_DESCRIPTIONS},
            {
                "water_temperature",
                "water_pressure",
                "last_pressure_test",
                "last_pressure_test_at",
                "today_water_consumption",
                "total_water_consumption",
                "last_hour_average_flow",
                "valve_state",
                "last_seen",
                "data_freshness",
                "close_command_state",
                "open_command_state",
            },
        )
        self.assertEqual(
            {item.key for item in platforms.binary_sensor.BINARY_SENSOR_DESCRIPTIONS},
            {"leak", "connectivity"},
        )

    def test_total_counter_keeps_real_liters_and_observation_time(self) -> None:
        observed = datetime.now(timezone.utc) - timedelta(minutes=1)
        device = platforms.models.parse_device(
            {
                "id": "device-1",
                "total_volume_liters": 12345.6,
                "total_volume_at": observed.isoformat(),
                "total_volume_semantics": "resettable_meter",
                "total_volume_state": "current",
                "total_volume_epoch": "11111111-1111-4111-8111-111111111111",
                "telemetry_state": "current",
            }
        )
        coordinator = platforms.FakeCoordinator([device])
        description = next(
            item
            for item in platforms.sensor.SENSOR_DESCRIPTIONS
            if item.key == "total_water_consumption"
        )
        entity = platforms.sensor.MedusaSensor(
            coordinator, device.device_id, description
        )
        self.assertEqual(entity.native_value, 12345.6)
        self.assertEqual(description.native_unit_of_measurement, "L")
        self.assertIsNone(description.state_class)
        self.assertEqual(entity._attr_unique_id, "device-1_total_water_consumption")
        self.assertEqual(
            entity.extra_state_attributes["measured_at"], observed.isoformat()
        )
        self.assertEqual(
            entity.extra_state_attributes["counter_semantics"], "resettable_meter"
        )
        self.assertEqual(
            entity.extra_state_attributes["counter_epoch"], device.total_volume_epoch
        )
        coordinator.last_update_success = False
        self.assertIsNone(entity.native_value)
        self.assertEqual(entity.extra_state_attributes, {})

    def test_hour_average_is_historical_with_explicit_window_and_unknown_gaps(
        self,
    ) -> None:
        device = platforms.models.MedusaDevice(device_id="device-1", name="Water")
        coordinator = platforms.FakeCoordinator([device])
        hour = platforms.models.HourlyConsumption(
            start=datetime(2026, 11, 1, 8, tzinfo=timezone.utc),
            end=datetime(2026, 11, 1, 9, tzinfo=timezone.utc),
            cold_liters=100.0,
            hot_liters=20.0,
            data_updated_at=datetime(2026, 11, 1, 9, 5, tzinfo=timezone.utc),
        )
        coordinator.data = replace(
            coordinator.data, hourly_consumption={"device-1": hour}
        )
        description = next(
            item
            for item in platforms.sensor.SENSOR_DESCRIPTIONS
            if item.key == "last_hour_average_flow"
        )
        entity = platforms.sensor.MedusaSensor(
            coordinator, device.device_id, description
        )
        self.assertEqual(entity.native_value, 2.0)
        self.assertEqual(description.native_unit_of_measurement, "L/min")
        self.assertEqual(description.device_class, "volume_flow_rate")
        self.assertIsNone(description.state_class)
        self.assertEqual(entity._attr_unique_id, "device-1_last_hour_average_flow")
        self.assertEqual(
            entity.extra_state_attributes["interval_start"], "2026-11-01T08:00:00+00:00"
        )
        self.assertEqual(
            entity.extra_state_attributes["interval_end"], "2026-11-01T09:00:00+00:00"
        )
        self.assertEqual(entity.extra_state_attributes["volume_liters"], 120.0)
        self.assertEqual(
            entity.extra_state_attributes["value_kind"], "historical_estimate"
        )
        self.assertEqual(
            entity.extra_state_attributes["allocation_method"],
            "linear_between_meter_observations",
        )
        zero = replace(hour, cold_liters=0.0, hot_liters=0.0)
        coordinator.data = replace(
            coordinator.data, hourly_consumption={"device-1": zero}
        )
        self.assertEqual(entity.native_value, 0.0)
        coordinator.data = replace(coordinator.data, hourly_consumption={})
        self.assertIsNone(entity.native_value)
        self.assertEqual(entity.extra_state_attributes, {})

    def test_only_water_temperature_uses_the_documented_average(self) -> None:
        device = platforms.models.parse_device(
            {"id": "device-1", "last_temperature": 20.5, "last_pressure": 3.1}
        )
        coordinator = platforms.FakeCoordinator([device])
        entities = {
            description.key: platforms.sensor.MedusaSensor(
                coordinator, device.device_id, description
            )
            for description in platforms.sensor.SENSOR_DESCRIPTIONS
        }
        self.assertEqual(entities["water_temperature"].native_value, 20.5)
        self.assertIsNone(entities["last_seen"].native_value)
        self.assertIsNone(entities["today_water_consumption"].native_value)
        self.assertIsNone(device.pressure_bar)
        self.assertIsNone(device.ambient_temperature_c)

    def test_water_pressure_exposes_bar_and_its_original_measurement_time(self) -> None:
        device = platforms.models.parse_device(
            {
                "id": "device-1",
                "last_pressure_mbar": 3500,
                "last_pressure_at": "2026-11-04T06:30:00Z",
                "last_seen": "2026-11-04T06:35:00Z",
                "telemetry_state": "fresh",
            }
        )
        coordinator = platforms.FakeCoordinator([device])
        description = next(
            item
            for item in platforms.sensor.SENSOR_DESCRIPTIONS
            if item.key == "water_pressure"
        )
        entity = platforms.sensor.MedusaSensor(
            coordinator, device.device_id, description
        )
        self.assertEqual(entity.native_value, 3.5)
        self.assertEqual(entity._attr_unique_id, "device-1_water_pressure")
        self.assertEqual(description.device_class, "pressure")
        self.assertEqual(description.native_unit_of_measurement, "bar")
        self.assertEqual(description.state_class, "measurement")
        self.assertEqual(
            entity.extra_state_attributes,
            {
                "last_pressure_at": "2026-11-04T06:30:00+00:00",
                "telemetry_state": "fresh",
            },
        )
        coordinator.last_update_success = False
        self.assertFalse(entity.available)
        self.assertIsNone(entity.native_value)
        self.assertEqual(entity.extra_state_attributes, {})

    def test_stale_pressure_is_unknown_but_preserves_measurement_provenance(
        self,
    ) -> None:
        device = platforms.models.parse_device(
            {
                "id": "device-1",
                "last_pressure_mbar": 3500,
                "last_pressure_at": "2026-11-04T06:30:00Z",
                "telemetry_state": "stale",
            }
        )
        description = next(
            item
            for item in platforms.sensor.SENSOR_DESCRIPTIONS
            if item.key == "water_pressure"
        )
        entity = platforms.sensor.MedusaSensor(
            platforms.FakeCoordinator([device]), device.device_id, description
        )
        self.assertTrue(entity.available)
        self.assertIsNone(entity.native_value)
        self.assertEqual(
            entity.extra_state_attributes,
            {
                "last_pressure_at": "2026-11-04T06:30:00+00:00",
                "telemetry_state": "stale",
            },
        )

    def test_forced_open_and_unknown_connectivity_remain_unknown(self) -> None:
        device = platforms.models.parse_device(
            {
                "id": "device-1",
                "leak_state": "forced_open",
                "status": "active",
                "is_offline": None,
            }
        )
        coordinator = platforms.FakeCoordinator([device])
        for description in platforms.binary_sensor.BINARY_SENSOR_DESCRIPTIONS:
            entity = platforms.binary_sensor.MedusaBinarySensor(
                coordinator, device.device_id, description
            )
            self.assertIsNone(entity.is_on, description.key)

    def test_old_timestamp_does_not_override_explicit_connectivity(self) -> None:
        device = platforms.models.parse_device(
            {
                "id": "device-1",
                "is_offline": False,
                "last_seen": "2000-01-01T00:00:00Z",
            }
        )
        coordinator = platforms.FakeCoordinator([device])
        description = next(
            item
            for item in platforms.binary_sensor.BINARY_SENSOR_DESCRIPTIONS
            if item.key == "connectivity"
        )
        entity = platforms.binary_sensor.MedusaBinarySensor(
            coordinator, device.device_id, description
        )
        self.assertTrue(entity.is_on)
        coordinator.last_update_success = False
        self.assertIsNone(entity.is_on)

    def test_freshness_sensor_uses_provider_state_without_renaming_existing_ids(
        self,
    ) -> None:
        for provider_state in ("current", "fresh", "stale", "unknown", None):
            with self.subTest(state=provider_state):
                device = platforms.models.parse_device(
                    {
                        "id": "device-1",
                        "telemetry_state": provider_state,
                        "last_temperature": 21,
                        "last_seen": "2000-01-01T00:00:00Z",
                    }
                )
                coordinator = platforms.FakeCoordinator([device])
                entities = {
                    item.key: platforms.sensor.MedusaSensor(
                        coordinator, device.device_id, item
                    )
                    for item in platforms.sensor.SENSOR_DESCRIPTIONS
                }
                self.assertEqual(
                    entities["data_freshness"].native_value,
                    "fresh"
                    if provider_state == "current"
                    else provider_state or "unknown",
                )
                self.assertEqual(
                    entities["water_temperature"]._attr_unique_id,
                    "device-1_water_temperature",
                )
                self.assertEqual(
                    entities["water_temperature"].native_value,
                    21 if provider_state in {"current", "fresh"} else None,
                )
                description = entities["data_freshness"].entity_description
                self.assertEqual(description.device_class, "enum")
                self.assertEqual(description.options, ["fresh", "stale", "unknown"])
                self.assertEqual(description.entity_category, "diagnostic")
                coordinator.last_update_success = False
                self.assertIsNone(entities["data_freshness"].native_value)

    def test_historical_pressure_test_entities_survive_stale_but_not_failed_reads(self):
        for result in ("passed", "failed", "inconclusive"):
            with self.subTest(result=result):
                device = platforms.models.parse_device(
                    {
                        "id": "device-1",
                        "telemetry_state": "stale",
                        "last_pressure_test": {
                            "result": result,
                            "provider_outcome": "providerOutcome",
                            "completed_at": "2026-11-09T08:00:03Z",
                        },
                    }
                )
                coordinator = platforms.FakeCoordinator([device])
                entities = {
                    item.key: platforms.sensor.MedusaSensor(
                        coordinator, device.device_id, item
                    )
                    for item in platforms.sensor.SENSOR_DESCRIPTIONS
                    if item.key in {"last_pressure_test", "last_pressure_test_at"}
                }
                result_entity = entities["last_pressure_test"]
                time_entity = entities["last_pressure_test_at"]
                self.assertTrue(result_entity.available)
                self.assertEqual(result_entity.native_value, result)
                self.assertEqual(
                    result_entity._attr_unique_id, "device-1_last_pressure_test"
                )
                self.assertEqual(
                    time_entity._attr_unique_id, "device-1_last_pressure_test_at"
                )
                self.assertEqual(result_entity.entity_description.device_class, "enum")
                self.assertEqual(
                    result_entity.entity_description.options,
                    ["passed", "failed", "inconclusive"],
                )
                self.assertEqual(
                    time_entity.entity_description.device_class, "timestamp"
                )
                self.assertIsNone(result_entity.entity_description.state_class)
                self.assertEqual(
                    time_entity.native_value, device.last_pressure_test.completed_at
                )
                self.assertEqual(
                    result_entity.extra_state_attributes,
                    {
                        "provider_outcome": "providerOutcome",
                        "completed_at": "2026-11-09T08:00:03+00:00",
                    },
                )
                coordinator.last_update_success = False
                for entity in entities.values():
                    self.assertFalse(entity.available)
                    self.assertIsNone(entity.native_value)
                    self.assertEqual(entity.extra_state_attributes, {})

    def test_new_null_or_missing_pressure_test_clears_both_entities(self):
        device = platforms.models.parse_device(
            {
                "id": "device-1",
                "last_pressure_test": {
                    "result": "passed",
                    "provider_outcome": "successNoLeak",
                    "completed_at": "2026-11-09T08:00:03Z",
                },
            }
        )
        for next_response in (
            {"id": "device-1", "last_pressure_test": None},
            {"id": "device-1"},
        ):
            with self.subTest(next_response=next_response):
                coordinator = platforms.FakeCoordinator([device])
                entities = [
                    platforms.sensor.MedusaSensor(coordinator, device.device_id, item)
                    for item in platforms.sensor.SENSOR_DESCRIPTIONS
                    if item.key in {"last_pressure_test", "last_pressure_test_at"}
                ]
                for entity in entities:
                    self.assertIsNotNone(entity.native_value)
                fresh = platforms.models.parse_device(next_response)
                coordinator.data = replace(
                    coordinator.data, devices={device.device_id: fresh}
                )
                for entity in entities:
                    self.assertTrue(entity.available)
                    self.assertIsNone(entity.native_value)
                    self.assertEqual(entity.extra_state_attributes, {})

    def test_measurement_time_never_falls_back_to_general_device_time(self) -> None:
        device = platforms.models.parse_device(
            {
                "id": "device-1",
                "last_temperature": 21,
                "last_temperature_at": "2026-11-03T11:55:00Z",
                "telemetry_state": "fresh",
                "last_seen": "2026-11-03T12:00:00Z",
            }
        )
        coordinator = platforms.FakeCoordinator([device])
        description = next(
            item
            for item in platforms.sensor.SENSOR_DESCRIPTIONS
            if item.key == "water_temperature"
        )
        entity = platforms.sensor.MedusaSensor(
            coordinator, device.device_id, description
        )
        self.assertEqual(
            entity.extra_state_attributes,
            {
                "last_temperature_at": "2026-11-03T11:55:00+00:00",
                "telemetry_state": "fresh",
            },
        )
        coordinator.last_update_success = False
        self.assertEqual(entity.extra_state_attributes, {})

    def test_stale_status_is_unknown_and_keeps_explicit_provenance(self) -> None:
        device = platforms.models.parse_device(
            {
                "id": "device-1",
                "is_offline": False,
                "connectivity_state": "stale",
                "connectivity_updated_at": "2026-11-03T11:50:00Z",
                "telemetry_state": "stale",
                "leak_state": "no_leak",
                "leak_state_updated_at": "2026-11-03T11:45:00Z",
            }
        )
        coordinator = platforms.FakeCoordinator([device])
        entities = {
            item.key: platforms.binary_sensor.MedusaBinarySensor(
                coordinator, device.device_id, item
            )
            for item in platforms.binary_sensor.BINARY_SENSOR_DESCRIPTIONS
        }
        self.assertIsNone(entities["connectivity"].is_on)
        self.assertIsNone(entities["leak"].is_on)
        self.assertEqual(
            entities["connectivity"].extra_state_attributes,
            {
                "connectivity_state": "stale",
                "connectivity_updated_at": "2026-11-03T11:50:00+00:00",
            },
        )
        self.assertEqual(
            entities["leak"].extra_state_attributes,
            {
                "leak_state_updated_at": "2026-11-03T11:45:00+00:00",
                "telemetry_state": "stale",
            },
        )

    def test_command_sensor_reports_journal_without_confirming_physical_valve(
        self,
    ) -> None:
        device = platforms.models.parse_device(
            {"id": "device-1", "valve_state": "unknown"}
        )
        coordinator = platforms.FakeCoordinator([device])
        description = next(
            item
            for item in platforms.sensor.SENSOR_DESCRIPTIONS
            if item.key == "close_command_state"
        )
        entity = platforms.sensor.MedusaSensor(
            coordinator, device.device_id, description
        )
        self.assertEqual(entity.native_value, "idle")
        self.assertEqual(entity._attr_unique_id, "device-1_close_command_state")
        for state in description.options:
            with self.subTest(state=state):
                requested_devices = []

                def get_state(device_id, *, observed=requested_devices, result=state):
                    observed.append(device_id)
                    return result

                coordinator.close_command_state = get_state
                self.assertEqual(entity.native_value, state)
                self.assertEqual(requested_devices, ["device-1"])
                self.assertIsNone(device.valve_state)
                self.assertEqual(
                    entity.extra_state_attributes,
                    {
                        "command_action": "close",
                        "progress_state": state,
                        "command_state": "unknown",
                        "diagnostic_code": None,
                        "http_status": None,
                    },
                )
        coordinator.close_command_state = lambda device_id: "unexpected-private-value"
        self.assertEqual(entity.native_value, "unknown")

        coordinator.close_command_state = lambda device_id: "unconfirmed"
        coordinator.close_journal_state = lambda device_id: "unknown"
        coordinator.close_diagnostic = lambda device_id: (
            "command_response_invalid",
            200,
        )
        coordinator.last_update_success = False
        self.assertTrue(entity.available)
        self.assertEqual(entity.native_value, "unconfirmed")
        self.assertEqual(
            entity.extra_state_attributes,
            {
                "command_action": "close",
                "progress_state": "unconfirmed",
                "command_state": "unknown",
                "diagnostic_code": "command_response_invalid",
                "http_status": 200,
            },
        )
        self.assertIsNone(device.valve_state)

    def test_open_and_close_commands_have_separate_journal_and_progress(self):
        device = platforms.models.parse_device(
            {
                "id": "device-1",
                "valve_state": "closed",
                "valve_state_updated_at": "2026-11-10T09:00:00Z",
                "telemetry_state": "fresh",
            }
        )
        coordinator = platforms.FakeCoordinator([device])
        coordinator.close_command_state = lambda _id: "confirmed"
        coordinator.close_journal_state = lambda _id: "confirmed"
        coordinator.open_command_state = lambda _id: "checking"
        coordinator.open_journal_state = lambda _id: "delivered"
        coordinator.open_diagnostic = lambda _id: ("command_unconfirmed", 202)
        entities = {
            item.key: platforms.sensor.MedusaSensor(coordinator, device.device_id, item)
            for item in platforms.sensor.SENSOR_DESCRIPTIONS
        }
        self.assertEqual(entities["close_command_state"].native_value, "confirmed")
        opening = entities["open_command_state"]
        self.assertEqual(opening._attr_unique_id, "device-1_open_command_state")
        self.assertEqual(opening.native_value, "checking")
        self.assertEqual(
            opening.extra_state_attributes,
            {
                "command_action": "open",
                "progress_state": "checking",
                "command_state": "delivered",
                "diagnostic_code": "command_unconfirmed",
                "http_status": 202,
            },
        )
        self.assertEqual(entities["valve_state"].native_value, "closed")
        coordinator.last_update_success = False
        self.assertTrue(opening.available)
        self.assertEqual(opening.native_value, "checking")
        self.assertIsNone(entities["valve_state"].native_value)
        coordinator.open_command_state = lambda _id: "unrecognized payload"
        self.assertEqual(opening.native_value, "unknown")

    def test_valve_sensor_uses_only_observed_device_state(self) -> None:
        description = next(
            item
            for item in platforms.sensor.SENSOR_DESCRIPTIONS
            if item.key == "valve_state"
        )
        self.assertEqual(description.device_class, "enum")
        self.assertEqual(description.options, ["open", "closed", "opening", "closing"])
        self.assertIsNone(description.entity_category)
        self.assertIsNone(description.state_class)
        device = platforms.models.parse_device(
            {
                "id": "device-1",
                "valve_state": "open",
                "telemetry_state": "fresh",
                "valve_state_updated_at": "2026-11-03T11:50:00Z",
                "last_seen": "2026-11-03T12:00:00Z",
            }
        )
        for observed_state in (*description.options, None):
            with self.subTest(observed_state=observed_state):
                coordinator = platforms.FakeCoordinator(
                    [replace(device, valve_state=observed_state)]
                )
                coordinator.close_command_state = lambda device_id: "confirmed"
                entity = platforms.sensor.MedusaSensor(
                    coordinator, device.device_id, description
                )
                self.assertEqual(entity.native_value, observed_state)
                self.assertEqual(entity._attr_unique_id, "device-1_valve_state")
                self.assertEqual(
                    entity.extra_state_attributes,
                    {
                        "valve_state_updated_at": "2026-11-03T11:50:00+00:00",
                        "telemetry_state": "fresh",
                    },
                )
                self.assertFalse(hasattr(entity, "async_open_valve"))
                self.assertFalse(hasattr(entity, "async_close_valve"))
                coordinator.last_update_success = False
                self.assertIsNone(entity.native_value)
                self.assertEqual(entity.extra_state_attributes, {})

    def test_valve_sensor_preserves_unknown_and_stale_provider_status(self) -> None:
        description = next(
            item
            for item in platforms.sensor.SENSOR_DESCRIPTIONS
            if item.key == "valve_state"
        )
        cases = (
            {"valve_state": "unknown", "telemetry_state": "fresh"},
            {"valve_state": None, "telemetry_state": "fresh"},
            {"valve_state": "closed", "telemetry_state": "stale"},
            {"valve_state": "open", "telemetry_state": "unknown"},
            {"valve_state": "closed", "telemetry_state": None},
            {
                "valve_state": "closed",
                "telemetry_state": "fresh",
                "valve_state_updated_at": None,
            },
        )
        for values in cases:
            with self.subTest(values=values):
                device = platforms.models.parse_device(
                    {
                        "id": "device-1",
                        "last_seen": "2026-11-03T12:00:00Z",
                        **values,
                    }
                )
                coordinator = platforms.FakeCoordinator([device])
                entity = platforms.sensor.MedusaSensor(
                    coordinator, device.device_id, description
                )
                self.assertIsNone(entity.native_value)
                self.assertEqual(
                    entity.extra_state_attributes,
                    {
                        "valve_state_updated_at": None,
                        "telemetry_state": values["telemetry_state"] or "unknown",
                    },
                )


if __name__ == "__main__":
    unittest.main()
