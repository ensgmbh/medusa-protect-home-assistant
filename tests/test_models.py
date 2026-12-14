"""Contract tests for the dedicated Home Assistant response schema."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

MODULE_PATH = (
    Path(__file__).parents[1] / "custom_components" / "medusa_protect" / "models.py"
)
SPEC = importlib.util.spec_from_file_location("medusa_models_under_test", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
models = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = models
SPEC.loader.exec_module(models)


def epoch(value: str) -> int:
    """Build a synthetic Unix-second bucket boundary."""

    return int(datetime.fromisoformat(value).timestamp())


class OpeningPermissionTests(unittest.TestCase):
    """An absent, legacy or malformed selection never grants opening access."""

    def test_only_explicit_device_lists_are_accepted(self):
        self.assertEqual(
            models.allowed_open_device_ids(["device-1", "device-2"]),
            frozenset({"device-1", "device-2"}),
        )
        for value in (
            None,
            True,
            False,
            "device-1",
            {"device-1"},
            [1],
            [""],
            ["device-1", None],
            [" device-1"],
            ["device-1\n"],
            ["a" * 129],
        ):
            with self.subTest(value=value):
                self.assertEqual(models.allowed_open_device_ids(value), frozenset())

    def test_tokens_without_documented_scope_do_not_grant_opening(self):
        self.assertEqual(models.MedusaTokens("access", 123).scopes, ())


class DeviceParserTests(unittest.TestCase):
    """Keep connectivity and each documented measurement truthful."""

    def test_current_provider_state_normalizes_only_the_known_freshness_alias(self):
        sample = {
            "id": "device-1",
            "is_offline": False,
            "connectivity_state": "online",
            "connectivity_updated_at": "2026-11-09T09:53:18Z",
            "valve_state": "open",
            "valve_state_updated_at": "2026-11-09T09:53:18Z",
            "leak_state": "no_leak",
            "leak_state_updated_at": "2026-11-09T09:53:18Z",
            "last_temperature": 19.1328125,
            "last_temperature_at": "2026-11-09T09:53:18Z",
            "last_pressure_mbar": 3720,
            "last_pressure_at": "2026-11-09T09:53:18Z",
        }
        for state in ("current", "fresh"):
            with self.subTest(state=state):
                device = models.parse_device({**sample, "telemetry_state": state})
                self.assertEqual(device.telemetry_state, "fresh")
                self.assertEqual(device.pressure_bar, 3.72)
                self.assertEqual(device.water_temperature_c, 19.1328125)
                self.assertEqual(device.valve_state, "open")
                self.assertIs(device.leak_detected, False)
        for state in ("CURRENT", "current ", "recent", "unknown", None, True, []):
            with self.subTest(state=state):
                device = models.parse_device({**sample, "telemetry_state": state})
                self.assertEqual(device.telemetry_state, "unknown")
                self.assertIsNone(device.pressure_bar)
                self.assertIsNone(device.water_temperature_c)
                self.assertIsNone(device.valve_state)
                self.assertIsNone(device.leak_detected)

    def test_pressure_test_keeps_historical_result_and_completion_atomically(self):
        for result in ("passed", "failed", "inconclusive"):
            with self.subTest(result=result):
                device = models.parse_device(
                    {
                        "id": "device-1",
                        "telemetry_state": "stale",
                        "leak_state": "no_leak",
                        "last_pressure_test": {
                            "result": result,
                            "provider_outcome": "providerSpecificOutcome",
                            "completed_at": "2026-11-09T08:00:03.000Z",
                        },
                    }
                )
                test = device.last_pressure_test
                self.assertIsNotNone(test)
                self.assertEqual(test.result, result)
                self.assertEqual(test.provider_outcome, "providerSpecificOutcome")
                self.assertEqual(
                    test.completed_at,
                    datetime(2026, 11, 9, 8, 0, 3, tzinfo=timezone.utc),
                )
                self.assertIsNone(device.leak_detected)

    def test_pressure_test_rejects_invalid_or_incomplete_objects_as_a_whole(self):
        valid = {
            "result": "passed",
            "provider_outcome": "successNoLeak",
            "completed_at": "2026-11-09T08:00:03Z",
        }
        invalid_objects = [None, False, "passed", [], {}]
        for field, invalid_values in (
            ("result", (None, True, "successNoLeak", "PASSED", "unknown", [])),
            (
                "completed_at",
                (
                    None,
                    True,
                    "not-a-date",
                    "2026-11-09T08:00:03",
                    "2026-11-09T09:00:03+01:00",
                ),
            ),
            (
                "provider_outcome",
                (None, True, "", "   ", "x" * 129, "success\nNoLeak", []),
            ),
        ):
            invalid_objects.extend({**valid, field: value} for value in invalid_values)
            invalid_objects.append(
                {key: value for key, value in valid.items() if key != field}
            )
        for value in invalid_objects:
            with self.subTest(value=value):
                device = models.parse_device(
                    {
                        "id": "device-1",
                        "telemetry_state": "current",
                        "last_pressure_test": value,
                    }
                )
                self.assertIsNone(device.last_pressure_test)
        self.assertIsNone(models.parse_device({"id": "device-1"}).last_pressure_test)

    def test_pressure_test_never_overrides_current_leak_or_uses_pressure_value(self):
        device = models.parse_device(
            {
                "id": "device-1",
                "telemetry_state": "current",
                "leak_state": "major_leak",
                "leak_state_updated_at": "2026-11-09T09:53:18Z",
                "last_pressure_mbar": 3720,
                "last_pressure_at": "2026-11-09T09:53:18Z",
                "last_pressure_test": {
                    "result": "passed",
                    "provider_outcome": "successNoLeak",
                    "completed_at": "2026-11-09T08:00:03Z",
                },
            }
        )
        self.assertTrue(device.leak_detected)
        self.assertEqual(device.last_pressure_test.result, "passed")
        no_test = models.parse_device(
            {
                "id": "device-1",
                "telemetry_state": "current",
                "leak_state": "no_leak",
                "last_pressure_mbar": 3720,
                "last_pressure_at": "2026-11-09T09:53:18Z",
            }
        )
        self.assertIsNone(no_test.last_pressure_test)

    def test_parses_the_dedicated_ha_example_without_pressure_inference(self) -> None:
        device = models.parse_device(
            {
                "id": "device-1",
                "name": "Kalt",
                "serial_number": "TEST-123",
                "status": "active",
                "is_offline": False,
                "valve_state": "open",
                "leak_state": "no_leak",
                "live_status": "automatic",
                "last_seen": "2026-10-27T08:00:00.000Z",
                "last_temperature": 20.5,
                "last_pressure": 3.1,
            }
        )
        self.assertEqual(device.device_id, "device-1")
        self.assertEqual(device.name, "Kalt")
        self.assertEqual(device.serial_number, "TEST-123")
        self.assertTrue(device.connectivity)
        self.assertEqual(device.valve_state, "open")
        self.assertFalse(device.leak_detected)
        self.assertEqual(device.status, "automatic")
        self.assertEqual(device.water_temperature_c, 20.5)
        self.assertEqual(
            device.last_seen, datetime(2026, 10, 27, 8, tzinfo=timezone.utc)
        )
        self.assertIsNone(device.pressure_bar)
        self.assertIsNone(device.last_synced_at)

    def test_connectivity_uses_only_explicit_boolean_even_with_old_data(self) -> None:
        for offline in (True, False):
            with self.subTest(offline=offline):
                device = models.parse_device(
                    {
                        "id": "device-1",
                        "is_offline": offline,
                        "status": "active",
                        "live_status": "automatic",
                        "last_seen": "2000-01-01T00:00:00Z",
                    }
                )
                self.assertIs(device.connectivity, not offline)

    def test_missing_or_malformed_offline_status_is_not_safe_online(self) -> None:
        for value in (None, "false", "unknown", 0, 1, [], {}):
            with self.subTest(value=value):
                parsed = models.parse_device(
                    {"id": "device-1", "status": "active", "is_offline": value}
                )
                self.assertIsNone(parsed.connectivity)
        self.assertIsNone(models.parse_device({"id": "device-1"}).connectivity)

    def test_only_documented_leak_states_produce_a_binary_value(self) -> None:
        expected = {
            "no_leak": False,
            "minor_leak": True,
            "medium_leak": True,
            "major_leak": True,
            "forced_open": None,
            "no_leak_maybe": None,
            "leak_detection_deactivated": None,
            "unknown": None,
        }
        for state, result in expected.items():
            with self.subTest(state=state):
                self.assertIs(
                    models.parse_device(
                        {"id": "device-1", "leak_state": state}
                    ).leak_detected,
                    result,
                )
        for malformed in (None, False, 0, [], {}):
            with self.subTest(malformed=malformed):
                self.assertIsNone(
                    models.parse_device(
                        {"id": "device-1", "leak_state": malformed}
                    ).leak_detected
                )

    def test_unknown_and_legacy_valve_values_do_not_become_confirmed_state(
        self,
    ) -> None:
        for value in (None, "unknown", "OPEN", "opened", "closing", True, [], {}):
            with self.subTest(value=value):
                self.assertIsNone(
                    models.parse_device(
                        {"id": "device-1", "valve_state": value}
                    ).valve_state
                )
        for value in ("open", "closed"):
            self.assertEqual(
                models.parse_device(
                    {"id": "device-1", "valve_state": value}
                ).valve_state,
                value,
            )

    def test_zero_water_temperature_is_preserved_without_populating_room_temp(
        self,
    ) -> None:
        device = models.parse_device({"id": "device-1", "last_temperature": 0})
        self.assertEqual(device.water_temperature_c, 0.0)
        self.assertIsNone(device.ambient_temperature_c)

    def test_malformed_numeric_telemetry_stays_unknown(self) -> None:
        for value in (None, "13.5", True, "inf", float("nan"), float("inf"), [], {}):
            with self.subTest(value=value):
                self.assertIsNone(
                    models.parse_device(
                        {"id": "device-1", "last_temperature": value}
                    ).water_temperature_c
                )

    def test_pressure_unit_and_unsupported_sensor_values_are_not_guessed(self) -> None:
        for raw_pressure in (0, 3.1, 3100):
            with self.subTest(raw_pressure=raw_pressure):
                device = models.parse_device(
                    {
                        "id": "device-1",
                        "last_pressure": raw_pressure,
                        "ambient_temperature": 22,
                        "rssi": -60,
                        "total_volume": 900,
                        "active_alarm_count": 0,
                        "last_synced_at": "2026-10-27T08:00:00Z",
                        "firmware_version": "1.0",
                        "hardware_version": "2",
                    }
                )
                for field in (
                    "pressure_bar",
                    "ambient_temperature_c",
                    "rssi_dbm",
                    "total_volume_liters",
                    "active_alarm_count",
                    "last_synced_at",
                    "firmware_version",
                    "hardware_version",
                ):
                    self.assertIsNone(getattr(device, field), field)

    def test_confirmed_mbar_pressure_converts_to_bar_without_legacy_fallback(
        self,
    ) -> None:
        for millibar, bar in ((3500, 3.5), (4321.9, 4.3219), (0, 0.0)):
            with self.subTest(millibar=millibar):
                device = models.parse_device(
                    {
                        "id": "device-1",
                        "last_pressure_mbar": millibar,
                        "last_pressure": 99,
                        "last_pressure_at": "2026-11-04T06:30:00Z",
                        "telemetry_state": "fresh",
                    }
                )
                self.assertEqual(device.last_pressure_mbar, millibar)
                self.assertAlmostEqual(device.pressure_bar, bar)

    def test_pressure_requires_a_finite_json_number(self) -> None:
        for value in (
            None,
            "3500",
            True,
            False,
            float("nan"),
            float("inf"),
            float("-inf"),
            [],
            {},
        ):
            with self.subTest(value=value):
                device = models.parse_device(
                    {
                        "id": "device-1",
                        "last_pressure_mbar": value,
                        "last_pressure": 3.5,
                        "last_pressure_at": "2026-11-04T06:30:00Z",
                        "telemetry_state": "fresh",
                    }
                )
                self.assertIsNone(device.last_pressure_mbar)
                self.assertIsNone(device.pressure_bar)

    def test_pressure_requires_explicit_freshness_and_its_own_measurement_time(
        self,
    ) -> None:
        for override in (
            {"telemetry_state": "stale"},
            {"telemetry_state": "unknown"},
            {"telemetry_state": None},
            {"telemetry_state": True},
            {"last_pressure_at": None},
            {"last_pressure_at": "invalid"},
            {"last_pressure_at": "2026-11-04T07:30:00+01:00"},
        ):
            with self.subTest(override=override):
                device = models.parse_device(
                    {
                        "id": "device-1",
                        "last_pressure_mbar": 3500,
                        "last_pressure_at": "2026-11-04T06:30:00Z",
                        "telemetry_state": "fresh",
                        "last_seen": "2026-11-04T06:35:00Z",
                        **override,
                    }
                )
                self.assertIsNone(device.last_pressure_mbar)
                self.assertIsNone(device.pressure_bar)
        for missing in ("telemetry_state", "last_pressure_at"):
            with self.subTest(missing=missing):
                payload = {
                    "id": "device-1",
                    "last_pressure_mbar": 3500,
                    "last_pressure_at": "2026-11-04T06:30:00Z",
                    "telemetry_state": "fresh",
                    "last_seen": "2026-11-04T06:35:00Z",
                }
                del payload[missing]
                device = models.parse_device(payload)
                self.assertIsNone(device.last_pressure_mbar)
                self.assertIsNone(device.pressure_bar)

    def test_legacy_aliases_do_not_override_unknown_new_contract_fields(self) -> None:
        device = models.parse_device(
            {
                "id": "device-1",
                "last_temperature": None,
                "isOffline": False,
                "valveState": "closed",
                "leakState": "no_leak",
                "lastTemperature": 21,
                "lastSeen": "2026-10-27T08:00:00Z",
                "serialNumber": "OLD",
                "lastPressure": 3100,
                "metrics": {"temperature": 22, "isOffline": False},
            }
        )
        for field in (
            "connectivity",
            "valve_state",
            "leak_detected",
            "water_temperature_c",
            "last_seen",
            "serial_number",
            "pressure_bar",
        ):
            self.assertIsNone(getattr(device, field), field)

    def test_last_seen_requires_explicit_utc_iso_timestamp(self) -> None:
        for value in (
            None,
            1793088000,
            "2026-10-27",
            "2026-10-27T08:00:00",
            "2026-10-27T08:00:00+01:00",
            "yesterday",
            False,
        ):
            with self.subTest(value=value):
                self.assertIsNone(
                    models.parse_device(
                        {"id": "device-1", "last_seen": value}
                    ).last_seen
                )

    def test_device_requires_current_top_level_identifier(self) -> None:
        for value in ({"deviceId": "old"}, {"data": {"id": "old"}}, [], None):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "id"):
                models.parse_device(value)

    def test_explicit_stale_metadata_cannot_show_online_or_safe_telemetry(self) -> None:
        device = models.parse_device(
            {
                "id": "device-1",
                "is_offline": False,
                "connectivity_state": "stale",
                "telemetry_state": "stale",
                "last_seen": "2026-11-03T12:00:00Z",
                "last_temperature": 21,
                "last_temperature_at": "2026-11-03T12:00:00Z",
                "last_pressure_mbar": 3100,
                "last_pressure_at": "2026-11-03T12:00:00Z",
                "valve_state": "closed",
                "leak_state": "no_leak",
                "live_status": "protected",
            }
        )
        self.assertEqual(device.connectivity_state, "stale")
        self.assertEqual(device.telemetry_state, "stale")
        for field in (
            "connectivity",
            "water_temperature_c",
            "last_pressure_mbar",
            "pressure_bar",
            "valve_state",
            "leak_detected",
        ):
            self.assertIsNone(getattr(device, field), field)
        self.assertIsNotNone(device.last_temperature_at)

    def test_connectivity_state_must_agree_with_explicit_boolean(self) -> None:
        cases = (
            ("online", False, True),
            ("offline", True, False),
            ("online", True, None),
            ("offline", False, None),
            ("online", None, None),
            ("offline", None, None),
            ("stale", True, None),
        )
        for state, offline, expected in cases:
            with self.subTest(state=state, offline=offline):
                device = models.parse_device(
                    {
                        "id": "device-1",
                        "connectivity_state": state,
                        "is_offline": offline,
                        "last_seen": "2000-01-01T00:00:00Z",
                    }
                )
                self.assertIs(device.connectivity, expected)

    def test_explicit_unknown_null_and_malformed_freshness_clear_values(self) -> None:
        for invalid in (None, "unknown", "FRESH", "online", True, 0, [], {}):
            with self.subTest(invalid=invalid):
                device = models.parse_device(
                    {
                        "id": "device-1",
                        "connectivity_state": invalid,
                        "telemetry_state": invalid,
                        "is_offline": False,
                        "last_temperature": 20,
                        "valve_state": "open",
                        "leak_state": "major_leak",
                    }
                )
                self.assertEqual(device.telemetry_state, "unknown")
                self.assertIs(
                    device.connectivity, True if invalid == "online" else None
                )
                self.assertIsNone(device.water_temperature_c)
                self.assertIsNone(device.valve_state)
                self.assertIsNone(device.leak_detected)

    def test_explicit_per_field_timestamp_gaps_clear_only_affected_field(self) -> None:
        fields = {
            "connectivity_updated_at": "connectivity",
            "last_temperature_at": "water_temperature_c",
            "last_pressure_at": "last_pressure_mbar",
            "valve_state_updated_at": "valve_state",
            "leak_state_updated_at": "leak_detected",
        }
        for timestamp_key, result_field in fields.items():
            for invalid in (None, "invalid", "2026-11-03T12:00:00+01:00"):
                with self.subTest(field=timestamp_key, invalid=invalid):
                    payload = {
                        "id": "device-1",
                        "connectivity_state": "online",
                        "is_offline": False,
                        "telemetry_state": "fresh",
                        "last_temperature": 20,
                        "last_pressure_mbar": 3100,
                        "valve_state": "closed",
                        "leak_state": "no_leak",
                        **dict.fromkeys(fields, "2026-11-03T12:00:00Z"),
                    }
                    payload[timestamp_key] = invalid
                    device = models.parse_device(payload)
                    self.assertIsNone(getattr(device, result_field))
                    for other in set(fields.values()) - {result_field}:
                        self.assertIsNotNone(getattr(device, other), other)

    def test_per_field_times_are_preserved_with_confirmed_pressure_conversion(
        self,
    ) -> None:
        device = models.parse_device(
            {
                "id": "device-1",
                "telemetry_state": "fresh",
                "last_seen": "2026-11-03T12:00:00Z",
                "last_temperature": 0,
                "last_temperature_at": "2026-11-03T11:58:00Z",
                "last_pressure_mbar": 3100,
                "last_pressure": 3.1,
                "last_pressure_at": "2026-11-03T11:57:00Z",
                "valve_state_updated_at": "2026-11-03T11:56:00Z",
                "leak_state_updated_at": "2026-11-03T11:55:00Z",
                "connectivity_updated_at": "2026-11-03T11:54:00Z",
            }
        )
        self.assertEqual(device.water_temperature_c, 0)
        self.assertEqual(device.last_pressure_mbar, 3100)
        self.assertEqual(device.pressure_bar, 3.1)
        for field, minute in (
            ("last_temperature_at", 58),
            ("last_pressure_at", 57),
            ("valve_state_updated_at", 56),
            ("leak_state_updated_at", 55),
            ("connectivity_updated_at", 54),
        ):
            self.assertEqual(
                getattr(device, field),
                datetime(2026, 11, 3, 11, minute, tzinfo=timezone.utc),
            )

    def test_missing_extensions_do_not_invent_freshness_or_measurement_time(
        self,
    ) -> None:
        device = models.parse_device(
            {
                "id": "device-1",
                "is_offline": False,
                "last_temperature": 20,
                "last_seen": "2026-11-03T12:00:00Z",
            }
        )
        self.assertEqual(device.telemetry_state, "unknown")
        self.assertEqual(device.connectivity_state, "unknown")
        self.assertEqual(device.water_temperature_c, 20)
        self.assertTrue(device.connectivity)
        self.assertIsNone(device.last_temperature_at)
        self.assertIsNone(device.connectivity_updated_at)


class ConsumptionParserTests(unittest.TestCase):
    """Prevent wrong units, timezone drift and silent under/over-counting."""

    def test_sums_documented_buckets_by_requested_local_day(self) -> None:
        result = models.parse_daily_consumption(
            [
                {"timestamp": epoch("2026-10-27T10:00:00+00:00"), "hot": 2, "cold": 4},
                {
                    "timestamp": epoch("2026-10-26T23:00:00+00:00"),
                    "hot": 0,
                    "cold": 1.5,
                },
                {"timestamp": epoch("2026-10-27T23:00:00+00:00"), "hot": 0, "cold": 7},
            ],
            local_timezone=ZoneInfo("Europe/Vienna"),
        )
        self.assertEqual(
            [item.day for item in result], [date(2026, 10, 27), date(2026, 10, 28)]
        )
        self.assertEqual(result[0].total_liters, 7.5)
        self.assertEqual(result[1].total_liters, 7)

    def test_dst_repeated_local_hour_uses_distinct_absolute_buckets(self) -> None:
        result = models.parse_daily_consumption(
            [
                {"timestamp": epoch("2026-10-25T00:00:00+00:00"), "hot": 0, "cold": 3},
                {"timestamp": epoch("2026-10-25T01:00:00+00:00"), "hot": 0, "cold": 5},
            ],
            local_timezone=ZoneInfo("Europe/Vienna"),
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].day, date(2026, 10, 25))
        self.assertEqual(result[0].total_liters, 8)

    def test_spring_dst_day_keeps_buckets_with_loaded_timezone(self) -> None:
        local_timezone = ZoneInfo("Europe/Vienna")
        result = models.parse_daily_consumption(
            [
                {"timestamp": epoch("2026-03-28T23:00:00+00:00"), "hot": 0, "cold": 2},
                {"timestamp": epoch("2026-03-29T01:00:00+00:00"), "hot": 0, "cold": 3},
                {"timestamp": epoch("2026-03-29T21:59:59+00:00"), "hot": 0, "cold": 5},
                {"timestamp": epoch("2026-03-29T22:00:00+00:00"), "hot": 0, "cold": 7},
            ],
            local_timezone=local_timezone,
        )
        self.assertEqual(
            [(item.day, item.total_liters) for item in result],
            [(date(2026, 3, 29), 10), (date(2026, 3, 30), 7)],
        )

    def test_explicit_zero_and_empty_array_are_valid(self) -> None:
        result = models.parse_daily_consumption(
            [{"timestamp": 1793088000, "hot": 0, "cold": 0}]
        )
        self.assertEqual(result[0].total_liters, 0)
        self.assertEqual(models.parse_daily_consumption([]), [])

    def test_missing_null_and_invalid_amounts_do_not_become_zero(self) -> None:
        for key in ("hot", "cold"):
            for invalid in (None, True, "0", -1, float("inf"), [], {}):
                with (
                    self.subTest(key=key, invalid=invalid),
                    self.assertRaises(ValueError),
                ):
                    item = {"timestamp": 1793088000, "hot": 0, "cold": 1}
                    item[key] = invalid
                    models.parse_daily_consumption([item])
            item = {"timestamp": 1793088000, "hot": 0, "cold": 1}
            del item[key]
            with self.assertRaises(ValueError):
                models.parse_daily_consumption([item])

    def test_legacy_shapes_and_malformed_items_are_rejected(self) -> None:
        for value in (
            {"data": []},
            {"items": []},
            None,
            [None],
            [{"ts": 1793088000, "value": 4, "type": "hot"}],
            [{"timestamp": 1793088000, "total": 4}],
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                models.parse_daily_consumption(value)

    def test_invalid_or_millisecond_timestamps_are_not_guessed(self) -> None:
        for value in (None, True, "1793088000", 1793088000000, -1, 1.5, float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                models.parse_daily_consumption(
                    [{"timestamp": value, "hot": 0, "cold": 1}]
                )

    def test_duplicate_buckets_are_rejected_instead_of_double_counted(self) -> None:
        with self.assertRaisesRegex(ValueError, "duplicate"):
            models.parse_daily_consumption(
                [{"timestamp": 1793088000, "hot": 0, "cold": 3}] * 2
            )


class ResettableCounterTests(unittest.TestCase):
    """A raw counter needs its own epoch, semantics and current observation."""

    def setUp(self):
        self.observed = datetime.now(timezone.utc) - timedelta(minutes=5)

    def sample(self, **changes):
        return {
            "id": "device-1",
            "telemetry_state": "current",
            "total_volume_liters": 1200.5,
            "total_volume_at": self.observed.isoformat(),
            "total_volume_semantics": "resettable_meter",
            "total_volume_state": "current",
            "total_volume_epoch": "11111111-1111-4111-8111-111111111111",
            "total_volume_reset_observed_at": None,
            **changes,
        }

    def test_explicit_counter_including_zero_keeps_observation(self):
        for amount in (0, 0.0, 1200.5):
            with self.subTest(amount=amount):
                device = models.parse_device(self.sample(total_volume_liters=amount))
                self.assertEqual(device.total_volume_liters, amount)
                self.assertEqual(
                    device.total_volume_at,
                    self.observed,
                )

    def test_missing_malformed_stale_future_or_legacy_counter_is_atomic_unknown(self):
        changes = [
            {"total_volume_liters": invalid}
            for invalid in (None, True, False, -1, "12", float("inf"), float("nan"))
        ]
        changes += [
            {"total_volume_at": invalid}
            for invalid in (
                None,
                True,
                1794218400,
                "invalid",
                "2026-11-09T10:00:00",
                "2026-11-09T10:00:00+01:00",
                (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            )
        ]
        changes += [
            {"total_volume_state": state} for state in (None, "unknown", "stale", True)
        ]
        changes += [
            {"total_volume_semantics": value} for value in (None, "lifetime", True)
        ]
        changes += [
            {"total_volume_epoch": value} for value in (None, "", "epoch-1", True)
        ]
        changes += [
            {"total_volume_at": (self.observed - timedelta(minutes=70)).isoformat()}
        ]
        changes += [
            {"total_volume_reset_observed_at": value}
            for value in (
                "invalid",
                False,
                (self.observed + timedelta(seconds=1)).isoformat(),
            )
        ]
        changes += [
            {"total_volume_reset_at": value}
            for value in ("2026-11-09T09:00:00Z", "invalid", False, 0)
        ]
        for change in changes:
            with self.subTest(change=change):
                device = models.parse_device(self.sample(**change))
                self.assertIsNone(device.total_volume_liters)
                self.assertIsNone(device.total_volume_at)
        for missing in (
            "total_volume_liters",
            "total_volume_at",
            "total_volume_epoch",
            "total_volume_semantics",
            "total_volume_state",
        ):
            sample = self.sample()
            sample.pop(missing)
            device = models.parse_device(sample)
            self.assertIsNone(device.total_volume_liters)
            self.assertIsNone(device.total_volume_at)

    def test_reset_observation_is_kept_without_claiming_lifetime(self):
        reset = self.observed - timedelta(minutes=1)
        device = models.parse_device(
            self.sample(
                total_volume_liters=5, total_volume_reset_observed_at=reset.isoformat()
            )
        )
        self.assertEqual(device.total_volume_liters, 5)
        self.assertEqual(device.total_volume_reset_observed_at, reset)
        self.assertEqual(
            device.total_volume_epoch, "11111111-1111-4111-8111-111111111111"
        )

    def test_counter_freshness_is_independent_of_other_telemetry(self):
        device = models.parse_device(self.sample(telemetry_state="stale"))
        self.assertEqual(device.total_volume_liters, 1200.5)

    def test_legacy_aliases_and_last_seen_are_not_counter_evidence(self):
        device = models.parse_device(
            {
                "id": "device-1",
                "telemetry_state": "current",
                "total_volume": 1200,
                "total_liters": 1200,
                "last_seen": "2026-11-09T10:00:00Z",
                "last_synced_at": "2026-11-09T10:00:00Z",
                "total_volume_at": "2026-11-09T10:00:00Z",
            }
        )
        self.assertIsNone(device.total_volume_liters)
        self.assertIsNone(device.total_volume_at)

    def test_counter_allows_only_small_observation_clock_skew(self):
        now = datetime.now(timezone.utc)
        for seconds, expected in ((30, 1200.5), (120, None)):
            with self.subTest(seconds=seconds):
                device = models.parse_device(
                    self.sample(
                        total_volume_at=(now + timedelta(seconds=seconds)).isoformat()
                    )
                )
                self.assertEqual(device.total_volume_liters, expected)


class HourlyConsumptionParserTests(unittest.TestCase):
    """Never turn partial hourly provider data into measured zero or a rate."""

    start = datetime(2026, 11, 9, 9, tzinfo=timezone.utc)
    end = datetime(2026, 11, 9, 10, tzinfo=timezone.utc)

    def bucket(self, **changes):
        return {
            "timestamp": int(self.start.timestamp()),
            "interval_end": int(self.end.timestamp()),
            "cold": 120,
            "hot": 30,
            "cold_state": "known",
            "hot_state": "known",
            "cold_complete": True,
            "hot_complete": True,
            "telemetry_state": "current",
            "data_updated_at": "2026-11-09T10:03:00Z",
            "allocation_method": "linear_between_meter_observations",
            **changes,
        }

    def parse(self, value):
        return models.parse_hourly_consumption(value, start=self.start, end=self.end)

    def test_complete_hour_uses_allocated_volume_and_historical_average(self):
        result = self.parse([self.bucket()])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].start, self.start)
        self.assertEqual(result[0].end, self.end)
        self.assertEqual(result[0].total_liters, 150)
        self.assertEqual(result[0].average_liters_per_minute, 2.5)
        self.assertEqual(
            result[0].data_updated_at,
            datetime(2026, 11, 9, 10, 3, tzinfo=timezone.utc),
        )

    def test_explicit_complete_zero_is_distinct_from_no_observation(self):
        result = self.parse([self.bucket(cold=0, hot=0)])
        self.assertEqual(result[0].total_liters, 0)
        self.assertEqual(result[0].average_liters_per_minute, 0)
        self.assertEqual(self.parse([]), [])

    def test_legacy_partial_and_missing_fields_do_not_create_values(self):
        for field in (
            "interval_end",
            "cold",
            "hot",
            "cold_state",
            "hot_state",
            "cold_complete",
            "hot_complete",
            "telemetry_state",
            "data_updated_at",
            "allocation_method",
        ):
            with self.subTest(field=field):
                bucket = self.bucket()
                bucket.pop(field)
                self.assertEqual(self.parse([bucket]), [])
                self.assertEqual(self.parse([self.bucket(**{field: None})]), [])
        for changes in (
            {"cold_complete": False},
            {"hot_complete": False},
            {"cold_complete": 1},
            {"hot_complete": "true"},
            {"cold_state": "unknown"},
            {"hot_state": "unknown"},
            {"telemetry_state": "stale"},
            {"telemetry_state": "fresh"},
            {"data_updated_at": "2026-11-09T09:30:00Z"},
            {"allocation_method": "instantaneous"},
            {"allocation_method": True},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.parse([self.bucket(**changes)]), [])
        # Existing provider points without coverage must not be extrapolated.
        self.assertEqual(
            self.parse(
                [{"timestamp": int(self.start.timestamp()), "cold": 60, "hot": 0}]
            ),
            [],
        )

    def test_malformed_amounts_and_overflow_never_yield_measurements(self):
        for field in ("cold", "hot"):
            for invalid in (True, False, "0", -1, float("nan"), float("inf"), []):
                with self.subTest(field=field, invalid=invalid):
                    with self.assertRaises(ValueError):
                        self.parse([self.bucket(**{field: invalid})])
        with self.assertRaises(ValueError):
            self.parse([self.bucket(cold=1e308, hot=1e308)])

    def test_wrong_bucket_period_duplicate_and_malformed_shapes_fail(self):
        for payload in (
            None,
            {},
            {"data": [self.bucket()]},
            [None],
            [{}],
            [self.bucket(), self.bucket()],
            [self.bucket(cold_complete=False), self.bucket()],
            [self.bucket(timestamp=True)],
            [self.bucket(timestamp=int(self.start.timestamp()) + 1)],
            [self.bucket(interval_end="2026-11-09T10:01:00Z")],
            [self.bucket(interval_end="2026-11-09T10:00:00")],
            [self.bucket(interval_end=int(self.end.timestamp()) + 1)],
            [self.bucket(interval_end=True)],
            [self.bucket(data_updated_at="2026-11-09T10:03:00")],
            [self.bucket(data_updated_at="2026-11-09T10:03:00+01:00")],
            [self.bucket(data_updated_at=True)],
            [
                self.bucket(
                    data_updated_at=(
                        datetime.now(timezone.utc) + timedelta(days=1)
                    ).isoformat()
                )
            ],
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    self.parse(payload)

    def test_request_must_be_exact_completed_utc_hour(self):
        tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).replace(
            minute=0, second=0, microsecond=0
        )
        for start, end in (
            (self.start.replace(tzinfo=None), self.end),
            (self.start, self.end.replace(tzinfo=None)),
            (self.start, self.end + timedelta(seconds=1)),
            (self.start, self.end + timedelta(hours=1)),
            (self.end, self.start),
            (self.start + timedelta(minutes=1), self.end + timedelta(minutes=1)),
            (tomorrow, tomorrow + timedelta(hours=1)),
            (
                self.start.astimezone(timezone(timedelta(hours=1))),
                self.end.astimezone(timezone(timedelta(hours=1))),
            ),
        ):
            with self.subTest(start=start, end=end):
                with self.assertRaises(ValueError):
                    models.parse_hourly_consumption([], start=start, end=end)

    def test_hourly_observation_allows_only_small_clock_skew(self):
        now = datetime.now(timezone.utc)
        result = self.parse(
            [self.bucket(data_updated_at=(now + timedelta(seconds=30)).isoformat())]
        )
        self.assertEqual(result[0].total_liters, 150)
        with self.assertRaises(ValueError):
            self.parse(
                [
                    self.bucket(
                        data_updated_at=(now + timedelta(seconds=120)).isoformat()
                    )
                ]
            )


class CustomerParserTests(unittest.TestCase):
    """Read only the documented Home Assistant profile object."""

    def test_parses_profile_and_nullable_email(self) -> None:
        customer = models.parse_customer(
            {"id": "customer-1", "name": "Test", "email": None}
        )
        self.assertEqual(customer.customer_id, "customer-1")
        self.assertEqual(customer.name, "Test")
        self.assertIsNone(customer.email)

    def test_legacy_aliases_and_envelopes_do_not_identify_a_customer(self) -> None:
        for value in ({"customerId": "old"}, {"data": {"id": "old"}}, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                models.parse_customer(value)


if __name__ == "__main__":
    unittest.main()
