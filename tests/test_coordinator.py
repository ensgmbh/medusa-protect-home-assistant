"""Isolated tests for the real Medusa data coordinator module."""

from __future__ import annotations

import asyncio
import importlib
import sys
import time
import types
import unittest
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

from test_consumption_store import MemoryStorage

INTEGRATION_PATH = Path(__file__).parents[1] / "custom_components" / "medusa_protect"
TEST_PACKAGE = "medusa_coordinator_under_test"


class ConfigEntryAuthFailed(Exception):
    """Stub Home Assistant authentication setup failure."""


class UpdateFailed(Exception):
    """Stub Home Assistant coordinator update failure."""


class DataUpdateCoordinator:
    """Small Home Assistant coordinator base used by the real module."""

    def __class_getitem__(cls, _item):
        return cls

    def __init__(
        self,
        hass,
        _logger,
        *,
        config_entry,
        name,
        update_interval,
        always_update,
    ) -> None:
        self.hass = hass
        self.config_entry = config_entry
        self.name = name
        self.update_interval = update_interval
        self.always_update = always_update
        self.data = None
        self.last_update_success = True

    def async_set_updated_data(self, data) -> None:
        self.data = data
        self.last_update_success = True


def _module(name: str) -> types.ModuleType:
    """Return an existing dependency stub or create an empty one."""

    return sys.modules.setdefault(name, types.ModuleType(name))


def install_dependency_stubs() -> None:
    """Install only dependencies needed to import the real coordinator."""

    aiohttp = _module("aiohttp")
    if not hasattr(aiohttp, "ClientError"):
        aiohttp.ClientError = type("ClientError", (Exception,), {})
    aiohttp.ClientResponse = getattr(aiohttp, "ClientResponse", object)
    aiohttp.ClientSession = getattr(aiohttp, "ClientSession", object)

    homeassistant = _module("homeassistant")
    config_entries = _module("homeassistant.config_entries")
    config_entries.ConfigEntry = getattr(config_entries, "ConfigEntry", object)

    core = _module("homeassistant.core")
    core.HomeAssistant = getattr(core, "HomeAssistant", object)

    exceptions = _module("homeassistant.exceptions")
    exceptions.ConfigEntryAuthFailed = ConfigEntryAuthFailed

    helpers = _module("homeassistant.helpers")
    helpers.__path__ = []
    update_coordinator = _module("homeassistant.helpers.update_coordinator")
    update_coordinator.DataUpdateCoordinator = DataUpdateCoordinator
    update_coordinator.UpdateFailed = UpdateFailed

    homeassistant.config_entries = config_entries
    homeassistant.helpers = helpers
    util = _module("homeassistant.util")
    util.__path__ = []
    dt_util = _module("homeassistant.util.dt")
    dt_util.get_default_time_zone = lambda: timezone.utc
    util.dt = dt_util
    homeassistant.util = util

    package = types.ModuleType(TEST_PACKAGE)
    package.__path__ = [str(INTEGRATION_PATH)]
    sys.modules[TEST_PACKAGE] = package


install_dependency_stubs()
api = importlib.import_module(f"{TEST_PACKAGE}.api")
models = importlib.import_module(f"{TEST_PACKAGE}.models")
coordinator_module = importlib.import_module(f"{TEST_PACKAGE}.coordinator")
command_models = importlib.import_module(f"{TEST_PACKAGE}.command_models")


class FakeHass:
    """Home Assistant fields used by consumption aggregation."""

    config = types.SimpleNamespace(time_zone="UTC")


class FakeEntry:
    """Config entry options used by the coordinator."""

    options = {"consumption_interval": 900}


def device(device_id: str = "device-1", **updates):
    """Return a device with an explicitly safe default valve state."""

    values = {
        "device_id": device_id,
        "name": f"Device {device_id}",
        "connectivity": True,
        "valve_state": "closed",
        "leak_detected": False,
        "active_alarm_count": 0,
        **updates,
    }
    return models.MedusaDevice(**values)


def data(
    *devices,
    consumption: dict[str, float] | None = None,
    hourly_consumption=None,
    fresh_device_ids: set[str] | None = None,
):
    """Return coordinator data keyed by device id."""

    device_map = {item.device_id: item for item in devices}
    return models.MedusaData(
        devices=device_map,
        today_consumption=consumption or {},
        hourly_consumption=hourly_consumption or {},
        fresh_device_ids=frozenset(
            device_map if fresh_device_ids is None else fresh_device_ids
        ),
    )


def make_coordinator(client):
    """Construct the real coordinator with lightweight surroundings."""

    return coordinator_module.MedusaDataUpdateCoordinator(
        FakeHass(),
        FakeEntry(),
        client,
        update_interval=timedelta(seconds=60),
    )


@contextmanager
def consumption_clock(now: datetime):
    """Control wall/monotonic time without changing asyncio's event-loop clock."""

    clock = types.SimpleNamespace(now=now, monotonic=1000.0)
    with (
        patch.object(coordinator_module, "datetime", wraps=datetime) as patched,
        patch.object(
            coordinator_module,
            "time",
            types.SimpleNamespace(monotonic=lambda: clock.monotonic),
        ),
    ):
        patched.now.side_effect = lambda tz: clock.now.astimezone(tz)
        yield clock


def hourly_point(now: datetime, *, liters: float = 60.0):
    """A normalized complete UTC-hour fixture, never a partial interval."""

    end = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    return models.HourlyConsumption(
        start=end - timedelta(hours=1),
        end=end,
        cold_liters=liters,
        hot_liters=0.0,
        data_updated_at=now,
    )


def current_device(device_id="device-1", **updates):
    """Explicitly current device state used only in intentional-close tests."""

    return device(
        device_id,
        **{
            "valve_state": "open",
            "connectivity_state": "online",
            "telemetry_state": "fresh",
            "valve_state_updated_at": datetime(
                2026, 11, 3, 12, 0, 1, tzinfo=timezone.utc
            ),
            **updates,
        },
    )


def command(state="confirmed", device_id="device-1"):
    """Synthetic normalized command, without invoking the API or storage."""

    timestamp = datetime(2026, 11, 3, 12, tzinfo=timezone.utc)
    return command_models.MedusaCommand(
        command_id="command-1",
        correlation_id="command-1",
        device_id=device_id,
        state=state,
        created_at=timestamp,
        updated_at=timestamp,
        delivered_at=None,
        confirmed_at=timestamp if state == "confirmed" else None,
        terminal_at=timestamp if state in {"confirmed", "rejected"} else None,
    )


def make_close_coordinator(client, *, result=None):
    """Enable close with a mocked controller boundary and a known own device."""

    coordinator = make_coordinator(client)
    coordinator._entry.options = {"allowed_close_device_ids": ["device-1"]}
    coordinator._close_controller = types.SimpleNamespace(
        async_load=AsyncMock(),
        async_close=AsyncMock(return_value=result or command()),
        async_reconcile=AsyncMock(),
        state=Mock(return_value="idle"),
    )
    coordinator.data = data(current_device())
    coordinator.async_update_listeners = Mock()
    return coordinator


class PressureTestSnapshotTests(unittest.IsolatedAsyncioTestCase):
    """Historical tests come from the latest successful detail response only."""

    @staticmethod
    def confirmed_device():
        return device(
            name="Kitchen",
            serial_number="MED-123",
            last_pressure_test=models.MedusaPressureTest(
                result="passed",
                provider_outcome="successNoLeak",
                completed_at=datetime(2026, 11, 1, 8, tzinfo=timezone.utc),
            ),
        )

    async def test_detail_null_or_missing_pressure_test_clears_list_and_cache(
        self,
    ) -> None:
        for fields in ({"last_pressure_test": None}, {}):
            with self.subTest(fields=fields):
                listed = self.confirmed_device()
                detailed = models.parse_device({"id": "device-1", **fields})
                client = types.SimpleNamespace(
                    async_get_device=AsyncMock(return_value=detailed)
                )
                coordinator = make_coordinator(client)
                coordinator.data = data(listed)

                enriched = await coordinator._async_enrich_devices([listed])

                self.assertIsNone(enriched[0].last_pressure_test)
                self.assertEqual(enriched[0].name, "Kitchen")
                self.assertEqual(enriched[0].serial_number, "MED-123")
                client.async_get_device.assert_awaited_once_with("device-1")

    async def test_targeted_null_or_missing_pressure_test_clears_cached_result(
        self,
    ) -> None:
        for fields in ({"last_pressure_test": None}, {}):
            with self.subTest(fields=fields):
                detailed = models.parse_device({"id": "device-1", **fields})
                client = types.SimpleNamespace(
                    async_get_device=AsyncMock(return_value=detailed)
                )
                coordinator = make_coordinator(client)
                coordinator.data = data(self.confirmed_device())

                fresh = await coordinator.async_refresh_device("device-1")

                self.assertIsNone(fresh.last_pressure_test)
                visible = coordinator.data.devices["device-1"]
                self.assertIsNone(visible.last_pressure_test)
                self.assertEqual(visible.name, "Kitchen")
                self.assertEqual(visible.serial_number, "MED-123")

    async def test_unavailable_or_mismatched_detail_never_retains_pressure_test(
        self,
    ) -> None:
        for response in (
            api.MedusaConnectionError("detail unavailable"),
            device("other-device"),
        ):
            with self.subTest(response=type(response).__name__):
                detail_read = AsyncMock()
                if isinstance(response, Exception):
                    detail_read.side_effect = response
                else:
                    detail_read.return_value = response
                coordinator = make_coordinator(
                    types.SimpleNamespace(async_get_device=detail_read)
                )
                listed = self.confirmed_device()
                coordinator.data = data(listed)

                enriched = await coordinator._async_enrich_devices([listed])

                self.assertIsNone(enriched[0].last_pressure_test)
                self.assertEqual(enriched[0].device_id, "device-1")
                detail_read.assert_awaited_once_with("device-1")

    async def test_stale_telemetry_keeps_only_the_reported_historical_test(
        self,
    ) -> None:
        detailed = models.parse_device(
            {
                "id": "device-1",
                "telemetry_state": "stale",
                "leak_state": "no_leak",
                "valve_state": "closed",
                "last_pressure_test": {
                    "result": "inconclusive",
                    "provider_outcome": "inconclusive",
                    "completed_at": "2026-11-09T08:00:03.000Z",
                },
            }
        )
        coordinator = make_coordinator(
            types.SimpleNamespace(async_get_device=AsyncMock(return_value=detailed))
        )
        listed = self.confirmed_device()
        coordinator.data = data(listed)

        enriched = await coordinator._async_enrich_devices([listed])
        await coordinator.async_refresh_device("device-1")

        for snapshot in (enriched[0], coordinator.data.devices["device-1"]):
            self.assertEqual(snapshot.last_pressure_test, detailed.last_pressure_test)
            self.assertEqual(snapshot.last_pressure_test.result, "inconclusive")
            self.assertEqual(
                snapshot.last_pressure_test.completed_at,
                datetime(2026, 11, 9, 8, 0, 3, tzinfo=timezone.utc),
            )
            self.assertIsNone(snapshot.leak_detected)
            self.assertIsNone(snapshot.valve_state)


class ValveCoordinatorSafetyTests(unittest.IsolatedAsyncioTestCase):
    """Verify the coordinator exposes and serializes only close commands."""

    async def test_public_coordinator_has_no_generic_command_and_open_is_disabled(
        self,
    ) -> None:
        client = types.SimpleNamespace(async_close_valve=AsyncMock())
        coordinator = make_coordinator(client)

        self.assertFalse(hasattr(coordinator, "async_set_valve"))
        self.assertFalse(coordinator.is_open_enabled_for("device-1"))
        with self.assertRaises(api.MedusaForbiddenError):
            await coordinator.async_open_valve("device-1")
        with self.assertRaises(TypeError):
            await coordinator.async_close_valve("device-1", "open")  # type: ignore[call-arg]

        client.async_close_valve.assert_not_awaited()

    async def test_readonly_close_never_calls_client(self) -> None:
        client = types.SimpleNamespace(async_close_valve=AsyncMock())
        coordinator = make_coordinator(client)
        with self.assertRaises(api.MedusaForbiddenError):
            await coordinator.async_close_valve("device-1")
        client.async_close_valve.assert_not_awaited()

    async def test_new_unknown_detail_does_not_fall_back_to_known_list_state(self):
        listed = device(valve_state="closed", connectivity=True, leak_detected=False)
        detail = models.MedusaDevice(device_id="device-1", name="Medusa Protect")
        merged = coordinator_module.MedusaDataUpdateCoordinator._merge_device(
            listed, detail
        )
        self.assertIsNone(merged.valve_state)
        self.assertIsNone(merged.connectivity)
        self.assertIsNone(merged.leak_detected)
        self.assertEqual(merged.name, listed.name)

    async def test_targeted_refresh_rejects_different_device_id(self) -> None:
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(return_value=device("other-device"))
        )
        coordinator = make_coordinator(client)
        original = data(device(), consumption={"device-1": 12.5})
        coordinator.data = original

        with self.assertRaisesRegex(api.MedusaApiError, "different device"):
            await coordinator.async_refresh_device("device-1")

        self.assertIs(coordinator.data, original)

    async def test_targeted_refresh_rate_limit_sets_shared_read_cooldown(self) -> None:
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(
                side_effect=api.MedusaRateLimitError("slow down", retry_after=15)
            )
        )
        coordinator = make_coordinator(client)
        coordinator.data = data(device())

        with self.assertRaises(api.MedusaRateLimitError):
            await coordinator.async_refresh_device("device-1")

        self.assertGreater(coordinator._rate_limited_until, time.monotonic())

    async def test_targeted_refresh_requires_initialized_account_data(self) -> None:
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(return_value=device("device-1"))
        )
        coordinator = make_coordinator(client)

        with self.assertRaisesRegex(api.MedusaApiError, "not initialized"):
            await coordinator.async_refresh_device("device-1")

    async def test_targeted_refresh_never_confirms_from_cached_valve_state(
        self,
    ) -> None:
        fresh_without_valve = models.MedusaDevice(
            device_id="device-1", name="Device device-1"
        )
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(return_value=fresh_without_valve)
        )
        coordinator = make_coordinator(client)
        coordinator.data = data(device(valve_state="closed"))

        confirmation = await coordinator.async_refresh_device("device-1")

        self.assertIsNone(confirmation.valve_state)
        self.assertIsNone(coordinator.data.devices["device-1"].valve_state)

    async def test_targeted_refresh_keeps_only_static_cached_identity(self) -> None:
        fresh = models.MedusaDevice(
            device_id="device-1",
            name="Medusa Protect",
            connectivity=False,
        )
        client = types.SimpleNamespace(async_get_device=AsyncMock(return_value=fresh))
        coordinator = make_coordinator(client)
        coordinator.data = data(
            device(
                name="Kitchen",
                serial_number="MED-123",
                water_type="cold",
                valve_state="closed",
                leak_detected=False,
                active_alarm_count=0,
                pressure_bar=3.5,
                total_volume_liters=100.0,
            ),
            consumption={"device-1": 42.0},
        )
        coordinator._published_consumption_day = "1900-01-01"
        coordinator.last_update_success = False

        await coordinator.async_refresh_device("device-1")

        visible = coordinator.data.devices["device-1"]
        self.assertEqual(visible.name, "Kitchen")
        self.assertEqual(visible.serial_number, "MED-123")
        self.assertEqual(visible.water_type, "cold")
        self.assertFalse(visible.connectivity)
        self.assertIsNone(visible.valve_state)
        self.assertIsNone(visible.leak_detected)
        self.assertIsNone(visible.active_alarm_count)
        self.assertIsNone(visible.pressure_bar)
        self.assertIsNone(visible.total_volume_liters)
        self.assertEqual(coordinator.data.today_consumption, {})

    async def test_targeted_refresh_restores_only_that_device_after_poll_failure(
        self,
    ) -> None:
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(return_value=device("device-1"))
        )
        coordinator = make_coordinator(client)
        coordinator.data = data(device("device-1"), device("device-2"))
        coordinator.last_update_success = False

        await coordinator.async_refresh_device("device-1")

        self.assertTrue(coordinator.last_update_success)
        self.assertTrue(coordinator.is_device_data_fresh("device-1"))
        self.assertFalse(coordinator.is_device_data_fresh("device-2"))

    async def test_targeted_refresh_preserves_current_day_consumption(self) -> None:
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(return_value=device("device-1"))
        )
        coordinator = make_coordinator(client)
        coordinator.data = data(device(), consumption={"device-1": 12.5})
        coordinator._published_consumption_day = (
            coordinator_module.datetime.now(timezone.utc).date().isoformat()
        )

        await coordinator.async_refresh_device("device-1")

        self.assertEqual(coordinator.data.today_consumption, {"device-1": 12.5})

    async def test_full_poll_freshness_change_makes_equal_values_unequal(self) -> None:
        first = device("device-1")
        second = device("device-2")
        client = types.SimpleNamespace(
            async_get_devices=AsyncMock(return_value=[first, second])
        )
        coordinator = make_coordinator(client)
        coordinator.data = data(
            first,
            second,
            fresh_device_ids={"device-1"},
        )
        coordinator._async_enrich_devices = AsyncMock(return_value=[first, second])
        coordinator._async_update_consumption = AsyncMock(return_value={})

        recovered = await coordinator._async_update_data()

        self.assertEqual(recovered.devices, coordinator.data.devices)
        self.assertNotEqual(recovered, coordinator.data)
        self.assertEqual(
            recovered.fresh_device_ids,
            frozenset({"device-1", "device-2"}),
        )


class DeliberateCloseCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    """Keep permission, preflight, journal, and physical confirmation distinct."""

    async def test_only_selected_current_device_is_enabled(self):
        client = types.SimpleNamespace(async_get_device=AsyncMock())
        coordinator = make_close_coordinator(client)
        coordinator.data = data(current_device(), current_device("device-2"))
        self.assertTrue(coordinator.is_close_enabled_for("device-1"))
        self.assertFalse(coordinator.is_close_enabled_for("device-2"))
        with self.assertRaises(api.MedusaForbiddenError):
            await coordinator.async_close_valve("device-2")
        coordinator.data = data(current_device("device-2"))
        self.assertFalse(coordinator.is_close_enabled_for("device-1"))
        with self.assertRaises(api.MedusaForbiddenError):
            await coordinator.async_close_valve("device-1")
        client.async_get_device.assert_not_awaited()
        coordinator._close_controller.async_close.assert_not_awaited()

    async def test_failed_unload_does_not_restart_followup_or_clear_uncertainty(self):
        coordinator = make_close_coordinator(types.SimpleNamespace())
        coordinator._close_controller.state.return_value = "unknown"
        coordinator._close_progress["device-1"] = "unconfirmed"
        await coordinator.async_shutdown()
        await coordinator.async_resume_after_failed_unload()
        self.assertTrue(coordinator.is_close_enabled_for("device-1"))
        self.assertEqual(coordinator.close_journal_state("device-1"), "unknown")
        self.assertEqual(coordinator.close_command_state("device-1"), "unconfirmed")
        self.assertEqual(coordinator._close_followups, {})
        coordinator._close_controller.async_close.assert_not_awaited()
        coordinator._close_controller.async_reconcile.assert_not_awaited()

    async def test_malformed_or_missing_allowlist_never_authorizes_legacy_global(self):
        for value in (
            None,
            True,
            "device-1",
            [1],
            ["device-1", None],
            [" device-1"],
            ["device-1", ""],
            [],
            ["foreign-id"],
        ):
            with self.subTest(value=value):
                client = types.SimpleNamespace(async_get_device=AsyncMock())
                coordinator = make_close_coordinator(client)
                coordinator._entry.options = {
                    "allow_valve_close": True,
                    "allowed_close_device_ids": value,
                }
                self.assertFalse(coordinator.is_close_enabled_for("device-1"))
                with self.assertRaises(api.MedusaForbiddenError):
                    await coordinator.async_close_valve("device-1")
                client.async_get_device.assert_not_awaited()
                coordinator._close_controller.async_close.assert_not_awaited()

    async def test_permission_revoked_during_preflight_prevents_command(self):
        client = types.SimpleNamespace(async_get_device=AsyncMock())
        coordinator = make_close_coordinator(client)

        async def read_and_revoke(_device_id):
            coordinator._entry.options = {"allowed_close_device_ids": []}
            return current_device()

        client.async_get_device.side_effect = read_and_revoke
        with self.assertRaises(api.MedusaForbiddenError):
            await coordinator.async_close_valve("device-1")
        client.async_get_device.assert_awaited_once()
        coordinator._close_controller.async_close.assert_not_awaited()

    async def test_permission_revoked_while_waiting_for_lock_prevents_read_and_command(
        self,
    ):
        client = types.SimpleNamespace(async_get_device=AsyncMock())
        coordinator = make_close_coordinator(client)
        await coordinator._api_lock.acquire()
        task = asyncio.create_task(coordinator.async_close_valve("device-1"))
        await asyncio.sleep(0)
        coordinator._entry.options = {"allowed_close_device_ids": []}
        coordinator._api_lock.release()
        with self.assertRaises(api.MedusaForbiddenError):
            await task
        client.async_get_device.assert_not_awaited()
        coordinator._close_controller.async_close.assert_not_awaited()

    async def test_no_store_without_real_entry_identity_and_no_truthy_opt_in(self):
        client = types.SimpleNamespace(async_get_device=AsyncMock())
        with patch.object(coordinator_module, "MedusaCommandStore") as store:
            coordinator = make_coordinator(client)
        store.assert_not_called()
        self.assertFalse(coordinator.close_enabled)
        self.assertEqual(coordinator.close_command_state("device-1"), "idle")
        coordinator._close_controller = types.SimpleNamespace()
        for option in (True, False, None, "true", 1):
            coordinator._entry.options = {"allow_valve_close": option}
            with self.subTest(option=option):
                self.assertFalse(coordinator.close_enabled)
                with self.assertRaises(api.MedusaForbiddenError):
                    await coordinator.async_close_valve("device-1")
        client.async_get_device.assert_not_awaited()

    async def test_store_binds_real_entry_customer_and_environment(self):
        hass = FakeHass()
        entry = FakeEntry()
        entry.entry_id = "entry-1"
        entry.data = {"customer_id": "customer-1", "environment": "development"}
        client = types.SimpleNamespace()
        with (
            patch.object(coordinator_module, "MedusaCommandStore") as store,
            patch.object(coordinator_module, "MedusaCloseController") as controller,
        ):
            coordinator_module.MedusaDataUpdateCoordinator(
                hass, entry, client, update_interval=timedelta(seconds=120)
            )
        store.assert_called_once_with(
            hass, "entry-1", customer_id="customer-1", environment="development"
        )
        controller.assert_called_once_with(client, store.return_value)

    async def test_foreign_or_unavailable_cached_device_never_reads_or_submits(self):
        client = types.SimpleNamespace(async_get_device=AsyncMock())
        coordinator = make_close_coordinator(client)
        with self.assertRaises(api.MedusaForbiddenError):
            await coordinator.async_close_valve("foreign-device")
        coordinator.last_update_success = False
        with self.assertRaises(api.MedusaForbiddenError):
            await coordinator.async_close_valve("device-1")
        client.async_get_device.assert_not_awaited()
        coordinator._close_controller.async_close.assert_not_awaited()

    async def test_preflight_mismatched_identity_never_submits(self):
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(return_value=current_device("different-device"))
        )
        coordinator = make_close_coordinator(client)
        original = coordinator.data
        with self.assertRaisesRegex(api.MedusaApiError, "different device"):
            await coordinator.async_close_valve("device-1")
        coordinator._close_controller.async_close.assert_not_awaited()
        self.assertIs(coordinator.data, original)

    async def test_unknown_offline_or_stale_preflight_never_submits(self):
        cases = (
            {"connectivity": None},
            {"connectivity": False, "connectivity_state": "offline"},
            {"connectivity_state": "stale"},
            {"connectivity_state": "unknown"},
            {"telemetry_state": "stale"},
            {"telemetry_state": "unknown"},
            {"valve_state": None},
        )
        for updates in cases:
            with self.subTest(updates=updates):
                client = types.SimpleNamespace(
                    async_get_device=AsyncMock(return_value=current_device(**updates))
                )
                coordinator = make_close_coordinator(client)
                with self.assertRaises(api.MedusaForbiddenError):
                    await coordinator.async_close_valve("device-1")
                coordinator._close_controller.async_close.assert_not_awaited()

    async def test_already_closed_preflight_updates_view_without_submission(self):
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(
                return_value=current_device(valve_state="closed")
            )
        )
        coordinator = make_close_coordinator(client)
        self.assertIsNone(await coordinator.async_close_valve("device-1"))
        coordinator._close_controller.async_close.assert_not_awaited()
        self.assertEqual(coordinator.data.devices["device-1"].valve_state, "closed")

    async def test_success_requires_command_confirmation_and_another_fresh_read(self):
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(
                side_effect=[current_device(), current_device(valve_state="closed")]
            )
        )
        confirmed = command()
        coordinator = make_close_coordinator(client, result=confirmed)
        with patch.object(coordinator_module, "_DEVICE_READ_MIN_SECONDS", 0):
            result = await coordinator.async_close_valve("device-1")
            self.assertEqual(coordinator.close_command_state("device-1"), "checking")
            await coordinator._close_followups["device-1"]
        self.assertIs(result, confirmed)
        self.assertEqual(client.async_get_device.await_count, 2)
        coordinator._close_controller.async_close.assert_awaited_once_with(
            "device-1", poll_attempts=0
        )
        self.assertEqual(coordinator.data.devices["device-1"].valve_state, "closed")
        self.assertEqual(coordinator._close_inflight, set())
        coordinator.async_update_listeners.assert_called()

    async def test_pending_or_uncertain_commands_never_imply_closed(self):
        for state in ("queued", "delivered", "timed-out", "unknown"):
            with self.subTest(state=state):
                client = types.SimpleNamespace(
                    async_get_device=AsyncMock(return_value=current_device())
                )
                coordinator = make_close_coordinator(client, result=command(state))
                coordinator._close_controller.state.return_value = state
                await coordinator.async_close_valve("device-1")
                self.assertEqual(
                    coordinator.close_command_state("device-1"), "checking"
                )
                self.assertEqual(coordinator.close_journal_state("device-1"), state)
                await coordinator.async_shutdown()
                self.assertEqual(
                    coordinator.data.devices["device-1"].valve_state, "open"
                )
                client.async_get_device.assert_awaited_once_with("device-1")

    async def test_rejected_command_reports_definite_failure(self):
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(return_value=current_device())
        )
        coordinator = make_close_coordinator(client, result=command("rejected"))
        with self.assertRaisesRegex(api.MedusaApiError, "rejected") as raised:
            await coordinator.async_close_valve("device-1")
        self.assertNotIsInstance(raised.exception, api.MedusaCommandOutcomeUnknownError)

    async def test_confirmed_command_with_unknown_actual_state_stays_unconfirmed(self):
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(
                side_effect=[current_device(), current_device(valve_state=None)]
            )
        )
        coordinator = make_close_coordinator(client)
        with patch.object(coordinator_module, "_DEVICE_READ_MIN_SECONDS", 0):
            await coordinator.async_close_valve("device-1")
            await coordinator._close_followups["device-1"]
        self.assertEqual(coordinator.close_command_state("device-1"), "unconfirmed")
        self.assertIsNone(coordinator.data.devices["device-1"].valve_state)

    async def test_double_click_is_rejected_while_first_waits_for_api_lock(self):
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(
                return_value=current_device(valve_state="closed")
            )
        )
        coordinator = make_close_coordinator(client)
        await coordinator._api_lock.acquire()
        first = asyncio.create_task(coordinator.async_close_valve("device-1"))
        try:
            await asyncio.sleep(0)
            with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
                await coordinator.async_close_valve("device-1")
            client.async_get_device.assert_not_awaited()
        finally:
            coordinator._api_lock.release()
        await first
        client.async_get_device.assert_awaited_once_with("device-1")

    async def test_cancellation_releases_inflight_without_resubmitting(self):
        entered = asyncio.Event()

        async def blocked_close(_device_id, **_kwargs):
            entered.set()
            await asyncio.Event().wait()

        client = types.SimpleNamespace(
            async_get_device=AsyncMock(return_value=current_device())
        )
        coordinator = make_close_coordinator(client)
        coordinator._close_controller.async_close.side_effect = blocked_close
        task = asyncio.create_task(coordinator.async_close_valve("device-1"))
        await entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(coordinator._close_inflight, set())
        coordinator._close_controller.async_close.assert_awaited_once()

    async def test_opt_in_removed_while_waiting_prevents_any_device_request(self):
        client = types.SimpleNamespace(async_get_device=AsyncMock())
        coordinator = make_close_coordinator(client)
        await coordinator._api_lock.acquire()
        task = asyncio.create_task(coordinator.async_close_valve("device-1"))
        await asyncio.sleep(0)
        coordinator._entry.options = {"allow_valve_close": False}
        coordinator._api_lock.release()
        with self.assertRaises(api.MedusaForbiddenError):
            await task
        client.async_get_device.assert_not_awaited()
        coordinator._close_controller.async_close.assert_not_awaited()
        self.assertEqual(coordinator._close_inflight, set())

    async def test_preflight_and_post_rate_limits_apply_shared_cooldown(self):
        for before_submit in (True, False):
            with self.subTest(before_submit=before_submit):
                client = types.SimpleNamespace(
                    async_get_device=AsyncMock(return_value=current_device())
                )
                coordinator = make_close_coordinator(client)
                if before_submit:
                    client.async_get_device.side_effect = api.MedusaRateLimitError(
                        "slow down", retry_after=30
                    )
                    error_type = api.MedusaRateLimitError
                else:
                    coordinator._close_controller.async_close.side_effect = (
                        api.MedusaCommandOutcomeUnknownError(
                            "uncertain", rate_limited=True, retry_after=30
                        )
                    )
                    error_type = api.MedusaCommandOutcomeUnknownError
                if before_submit:
                    with self.assertRaises(error_type):
                        await coordinator.async_close_valve("device-1")
                else:
                    await coordinator.async_close_valve("device-1")
                    task = coordinator._close_followups["device-1"]
                    await asyncio.sleep(0)
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                self.assertGreater(coordinator._rate_limited_until, time.monotonic())
                with self.assertRaises(api.MedusaRateLimitError):
                    await coordinator.async_close_valve("device-1")
                self.assertEqual(client.async_get_device.await_count, 1)

    async def test_journal_load_error_blocks_close_but_does_not_break_reading(self):
        client = types.SimpleNamespace(
            async_get_devices=AsyncMock(return_value=[current_device()]),
            async_get_device=AsyncMock(return_value=current_device()),
        )
        coordinator = make_close_coordinator(client)
        coordinator._async_update_consumption = AsyncMock(return_value={"device-1": 1})
        coordinator._close_controller.async_load.side_effect = (
            coordinator_module.MedusaCommandStoreError("private error")
        )
        result = await coordinator._async_update_data()
        self.assertTrue(result.devices["device-1"].connectivity)
        self.assertFalse(coordinator.close_enabled)
        self.assertEqual(coordinator.close_journal_state("device-1"), "unknown")
        with self.assertRaises(api.MedusaForbiddenError):
            await coordinator.async_close_valve("device-1")
        coordinator._close_controller.async_close.assert_not_awaited()

    async def test_journal_write_error_remains_uncertain_and_blocks_more_commands(self):
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(return_value=current_device())
        )
        coordinator = make_close_coordinator(client)
        coordinator._close_controller.async_close.side_effect = (
            coordinator_module.MedusaCommandStoreError("write failed")
        )
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await coordinator.async_close_valve("device-1")
        self.assertFalse(coordinator.close_enabled)
        self.assertEqual(coordinator.close_journal_state("device-1"), "unknown")
        with self.assertRaises(api.MedusaForbiddenError):
            await coordinator.async_close_valve("device-1")
        coordinator._close_controller.async_close.assert_awaited_once()
        self.assertEqual(coordinator.data.devices["device-1"].valve_state, "open")

    async def test_poll_reconciles_only_pending_current_own_devices_without_close(self):
        client = types.SimpleNamespace(
            async_get_devices=AsyncMock(return_value=[current_device()]),
            async_get_device=AsyncMock(return_value=current_device()),
        )
        coordinator = make_close_coordinator(client)
        coordinator._entry.options = {"allow_valve_close": False}
        coordinator._async_update_consumption = AsyncMock(return_value={})
        coordinator._close_controller.state.side_effect = lambda device_id: (
            "queued" if device_id == "device-1" else "unknown"
        )
        await coordinator._async_update_data()
        coordinator._close_controller.async_reconcile.assert_awaited_once_with(
            "device-1"
        )
        coordinator._close_controller.async_close.assert_not_awaited()


class CloseFollowupTests(unittest.IsolatedAsyncioTestCase):
    """Finite, cancellable read-only confirmation independent of valve state."""

    async def test_later_regular_poll_resolves_timeout_without_submission(self):
        for state in ("confirmed", "rejected"):
            with self.subTest(state=state):
                actual = current_device(valve_state="closed")
                client = types.SimpleNamespace(
                    async_get_devices=AsyncMock(return_value=[actual]),
                    async_get_device=AsyncMock(return_value=actual),
                )
                coordinator = make_close_coordinator(client)
                coordinator._close_progress["device-1"] = "unconfirmed"
                coordinator._close_controller.state.return_value = "unknown"
                coordinator._close_controller.async_reconcile.return_value = command(
                    state
                )
                coordinator._async_update_consumption = AsyncMock(return_value={})
                result = await coordinator._async_update_data()
                self.assertEqual(coordinator.close_command_state("device-1"), state)
                self.assertEqual(result.devices["device-1"].valve_state, "closed")
                self.assertEqual(coordinator._close_followups, {})
                coordinator._close_controller.async_close.assert_not_awaited()

    async def test_shutdown_during_preflight_prevents_post(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def read(_device_id):
            entered.set()
            await release.wait()
            return current_device()

        client = types.SimpleNamespace(async_get_device=AsyncMock(side_effect=read))
        coordinator = make_close_coordinator(client)
        action = asyncio.create_task(coordinator.async_close_valve("device-1"))
        await asyncio.wait_for(entered.wait(), 1)
        await coordinator.async_shutdown()
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await action
        coordinator._close_controller.async_close.assert_not_awaited()

    async def test_shutdown_during_real_reservation_cancels_before_any_post(self):
        # Exercise the real controller/store cancellation boundary, not a mock
        # returning before the durable reservation could be written.
        from test_command_store import CUSTOMER_ID, DEVICE_ID, SESSION_ID, MemoryStorage

        controller_module = importlib.import_module(f"{TEST_PACKAGE}.close_controller")
        store_module = importlib.import_module(f"{TEST_PACKAGE}.command_store")
        backend = MemoryStorage()
        backend.block_saves.add(1)
        store = store_module.MedusaCommandStore(
            types.SimpleNamespace(data={}),
            "test-entry",
            customer_id=CUSTOMER_ID,
            environment="development",
        )
        store._store = lambda: backend
        store._read_storage = backend.async_load
        client = types.SimpleNamespace(
            tokens=types.SimpleNamespace(session_id=SESSION_ID),
            async_get_device=AsyncMock(return_value=current_device(DEVICE_ID)),
            async_close_valve=AsyncMock(),
        )
        coordinator = make_close_coordinator(client)
        coordinator._entry.options = {"allowed_close_device_ids": [DEVICE_ID]}
        coordinator.data = data(current_device(DEVICE_ID))
        coordinator._close_controller = controller_module.MedusaCloseController(
            client, store
        )
        action = asyncio.create_task(coordinator.async_close_valve(DEVICE_ID))
        await asyncio.wait_for(backend.save_entered.wait(), 1)
        shutdown = asyncio.create_task(coordinator.async_shutdown())
        await asyncio.sleep(0)
        self.assertFalse(shutdown.done())
        client.async_close_valve.assert_not_awaited()
        backend.save_release.set()
        await asyncio.wait_for(shutdown, 1)
        with self.assertRaises(asyncio.CancelledError):
            await action
        self.assertEqual(backend.data["records"][DEVICE_ID]["state"], "unknown")
        self.assertEqual(coordinator._close_requests, {})
        self.assertEqual(coordinator._close_followups, {})
        client.async_close_valve.assert_not_awaited()

    async def test_existing_unknown_read_reports_only_fixed_diagnostics_without_post(
        self,
    ):
        client = types.SimpleNamespace(
            async_get_devices=AsyncMock(return_value=[current_device()]),
            async_get_device=AsyncMock(return_value=current_device()),
        )
        coordinator = make_close_coordinator(client)
        coordinator._close_controller.state.return_value = "unknown"
        coordinator._close_controller.async_reconcile.side_effect = api.MedusaApiError(
            "PRIVATE TOKEN OR BODY",
            diagnostic_code="command_response_invalid",
            http_status=200,
        )
        coordinator._async_update_consumption = AsyncMock(return_value={})
        with self.assertLogs(coordinator_module._LOGGER, level="WARNING") as logs:
            await coordinator._async_update_data()
            await coordinator._async_update_data()
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn("PRIVATE", str(logs.output))
        self.assertEqual(
            coordinator.close_diagnostic("device-1"), ("command_response_invalid", 200)
        )
        self.assertEqual(coordinator._close_followups, {})
        coordinator._close_controller.async_close.assert_not_awaited()

    async def test_request_progress_is_visible_before_any_io_and_never_closes_sensor(
        self,
    ):
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(return_value=current_device())
        )
        coordinator = make_close_coordinator(client, result=command("queued"))
        await coordinator._api_lock.acquire()
        action = asyncio.create_task(coordinator.async_close_valve("device-1"))
        await asyncio.sleep(0)
        self.assertEqual(coordinator.close_command_state("device-1"), "requesting")
        self.assertEqual(coordinator.data.devices["device-1"].valve_state, "open")
        client.async_get_device.assert_not_awaited()
        coordinator._api_lock.release()
        await action
        self.assertEqual(coordinator.close_command_state("device-1"), "checking")
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await coordinator.async_close_valve("device-1")
        coordinator._close_controller.async_close.assert_awaited_once()
        await coordinator.async_shutdown()
        self.assertEqual(coordinator._close_followups, {})

    async def test_pending_to_confirmed_reads_position_once_without_second_submission(
        self,
    ):
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(
                side_effect=[current_device(), current_device(valve_state="closed")]
            )
        )
        coordinator = make_close_coordinator(client, result=command("queued"))
        coordinator._close_controller.async_reconcile.side_effect = [
            command("delivered"),
            command(),
        ]
        coordinator._close_controller.state.return_value = "queued"
        with (
            patch.object(coordinator_module, "_CLOSE_POLL_SECONDS", 0),
            patch.object(coordinator_module, "_DEVICE_READ_MIN_SECONDS", 0),
        ):
            await coordinator.async_close_valve("device-1")
            await coordinator._close_followups["device-1"]
        self.assertEqual(coordinator.close_command_state("device-1"), "confirmed")
        self.assertEqual(coordinator.data.devices["device-1"].valve_state, "closed")
        self.assertEqual(client.async_get_device.await_count, 2)
        coordinator._close_controller.async_close.assert_awaited_once_with(
            "device-1", poll_attempts=0
        )

    async def test_unknown_times_out_without_any_post_or_optimistic_position(self):
        client = types.SimpleNamespace(async_get_device=AsyncMock())
        coordinator = make_close_coordinator(client)
        coordinator._close_controller.state.return_value = "unknown"
        coordinator._close_controller.async_reconcile.return_value = command("unknown")
        with (
            patch.object(coordinator_module, "_CLOSE_FOLLOWUP_SECONDS", 0.02),
            patch.object(coordinator_module, "_CLOSE_POLL_SECONDS", 0.001),
        ):
            coordinator._start_close_followup("device-1")
            await coordinator._close_followups["device-1"]
        self.assertEqual(coordinator.close_command_state("device-1"), "unconfirmed")
        self.assertEqual(coordinator.data.devices["device-1"].valve_state, "open")
        self.assertEqual(coordinator._close_followups, {})
        coordinator._close_controller.async_close.assert_not_awaited()
        client.async_get_device.assert_not_awaited()

    async def test_confirmation_at_second_59_can_use_detail_slot_at_second_60(self):
        clock = [0.0]
        reads = []

        async def read(_device_id):
            reads.append(clock[0])
            return current_device(valve_state="closed")

        async def sleep(seconds):
            clock[0] += seconds

        async def reconcile(_device_id):
            clock[0] = 59.0
            return command()

        client = types.SimpleNamespace(async_get_device=AsyncMock(side_effect=read))
        coordinator = make_close_coordinator(client)
        coordinator._close_controller.async_reconcile.side_effect = reconcile
        coordinator._device_read_at["device-1"] = 0.0
        fake_time = types.SimpleNamespace(monotonic=lambda: clock[0])
        with (
            patch.object(coordinator_module, "time", fake_time),
            patch.object(coordinator_module.asyncio, "sleep", sleep),
        ):
            await coordinator._async_follow_close("device-1", None)
        self.assertEqual(reads, [60.0])
        self.assertEqual(coordinator.close_command_state("device-1"), "confirmed")
        coordinator._close_controller.async_close.assert_not_awaited()

    async def test_confirmed_but_open_stale_or_old_observation_stays_unconfirmed(self):
        for updates in (
            {"valve_state": "open"},
            {"telemetry_state": "stale"},
            {"valve_state_updated_at": None},
            {"valve_state_updated_at": datetime(2026, 11, 3, 11, tzinfo=timezone.utc)},
        ):
            with self.subTest(updates=updates):
                actual = current_device(**{"valve_state": "closed", **updates})
                client = types.SimpleNamespace(
                    async_get_device=AsyncMock(return_value=actual)
                )
                coordinator = make_close_coordinator(client)
                coordinator._close_controller.state.return_value = "confirmed"
                with patch.object(coordinator_module, "_DEVICE_READ_MIN_SECONDS", 0):
                    await coordinator._async_follow_close("device-1", command())
                self.assertEqual(
                    coordinator.close_command_state("device-1"), "unconfirmed"
                )
                self.assertEqual(
                    coordinator.close_journal_state("device-1"), "confirmed"
                )

    async def test_rate_limit_stops_reads_and_keeps_retry_after(self):
        client = types.SimpleNamespace(async_get_device=AsyncMock())
        coordinator = make_close_coordinator(client)
        coordinator._close_controller.async_reconcile.side_effect = (
            api.MedusaRateLimitError("private detail", retry_after=120)
        )
        with patch.object(coordinator_module, "_CLOSE_POLL_SECONDS", 0):
            await coordinator._async_follow_close("device-1", None)
        self.assertEqual(coordinator.close_command_state("device-1"), "unconfirmed")
        self.assertGreater(coordinator._rate_limited_until, time.monotonic() + 110)
        coordinator._close_controller.async_reconcile.assert_awaited_once()
        coordinator._close_controller.async_close.assert_not_awaited()
        client.async_get_device.assert_not_awaited()

    async def test_other_device_session_error_and_removed_ownership_never_confirm(self):
        for mode in ("other_device", "session_changed", "removed"):
            with self.subTest(mode=mode):
                client = types.SimpleNamespace(async_get_device=AsyncMock())
                coordinator = make_close_coordinator(client)
                if mode == "other_device":
                    coordinator._close_controller.async_reconcile.return_value = (
                        command(device_id="device-2")
                    )
                elif mode == "session_changed":
                    coordinator._close_controller.async_reconcile.side_effect = (
                        api.MedusaCommandOutcomeUnknownError(
                            "private session", diagnostic_code="session_mismatch"
                        )
                    )
                else:
                    coordinator.data = data(current_device("device-2"))
                with patch.object(coordinator_module, "_CLOSE_POLL_SECONDS", 0):
                    await coordinator._async_follow_close("device-1", None)
                self.assertEqual(
                    coordinator.close_command_state("device-1"), "unconfirmed"
                )
                coordinator._close_controller.async_close.assert_not_awaited()
                client.async_get_device.assert_not_awaited()

    async def test_unload_cancels_reads_and_cannot_restart_requests(self):
        entered = asyncio.Event()

        async def reconcile(_device_id):
            entered.set()
            await asyncio.Event().wait()

        client = types.SimpleNamespace(async_get_device=AsyncMock())
        coordinator = make_close_coordinator(client)
        coordinator._close_controller.async_reconcile.side_effect = reconcile
        with patch.object(coordinator_module, "_CLOSE_POLL_SECONDS", 0):
            coordinator._start_close_followup("device-1")
            await asyncio.wait_for(entered.wait(), 1)
            await coordinator.async_shutdown()
        self.assertEqual(coordinator._close_followups, {})
        self.assertEqual(coordinator.close_command_state("device-1"), "unconfirmed")
        coordinator._start_close_followup("device-1")
        self.assertEqual(coordinator._close_followups, {})
        with self.assertRaises(api.MedusaForbiddenError):
            await coordinator.async_close_valve("device-1")
        coordinator._close_controller.async_close.assert_not_awaited()


class OpenCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    """Opening requires separate per-device permission and a shared safety lock."""

    def make_open(self, *, actual=None, result=None):
        actual = actual or current_device(valve_state="closed")
        client = types.SimpleNamespace(
            can_open_valve=True, async_get_device=AsyncMock(return_value=actual)
        )
        coordinator = make_close_coordinator(client)
        coordinator._entry.data = {"environment": "development"}
        coordinator._entry.options = {
            "allowed_open_device_ids": ["device-1"],
            "allowed_close_device_ids": ["device-1"],
        }
        coordinator.data = data(current_device(valve_state="closed"))
        coordinator._close_controller.action = Mock(return_value="open")
        coordinator._close_controller.async_open = AsyncMock(
            return_value=result or command()
        )
        return coordinator, client

    async def test_shutdown_cancels_open_preflight_and_never_posts_later(self):
        coordinator, client = self.make_open()
        entered = asyncio.Event()

        async def preflight(_device_id):
            entered.set()
            await asyncio.Event().wait()

        client.async_get_device.side_effect = preflight
        task = asyncio.create_task(coordinator.async_open_valve("device-1"))
        await asyncio.wait_for(entered.wait(), 1)
        await coordinator.async_shutdown()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(coordinator.open_command_state("device-1"), "unconfirmed")
        coordinator._close_controller.async_open.assert_not_awaited()
        coordinator._close_controller.async_close.assert_not_awaited()
        await coordinator.async_resume_after_failed_unload()
        self.assertEqual(coordinator._close_followups, {})

    async def test_open_requires_separate_opt_in_scope_environment_and_current_membership(
        self,
    ):
        for blocked in (
            "unknown_environment",
            "missing_environment",
            "no_scope",
            "no_opt_in",
            "other_device",
            "failed_read",
        ):
            with self.subTest(blocked=blocked):
                coordinator, client = self.make_open()
                if blocked == "unknown_environment":
                    coordinator._entry.data["environment"] = "unknown"
                elif blocked == "missing_environment":
                    coordinator._entry.data = {}
                elif blocked == "no_scope":
                    client.can_open_valve = False
                elif blocked == "no_opt_in":
                    coordinator._entry.options.pop("allowed_open_device_ids")
                elif blocked == "other_device":
                    coordinator.data = data(current_device("other"))
                else:
                    coordinator.last_update_success = False
                with self.assertRaises(api.MedusaForbiddenError):
                    await coordinator.async_open_valve("device-1")
                client.async_get_device.assert_not_awaited()
                coordinator._close_controller.async_open.assert_not_awaited()

    async def test_open_fresh_preflight_blocks_leak_unknown_stale_or_offline(self):
        for update in (
            {"leak_detected": True},
            {"leak_detected": None},
            {"telemetry_state": "stale"},
            {"connectivity": False},
            {"valve_state": None},
        ):
            with self.subTest(update=update):
                coordinator, client = self.make_open(
                    actual=current_device(**{"valve_state": "closed", **update})
                )
                with self.assertRaises(api.MedusaForbiddenError):
                    await coordinator.async_open_valve("device-1")
                client.async_get_device.assert_awaited_once()
                coordinator._close_controller.async_open.assert_not_awaited()
                coordinator._close_controller.async_close.assert_not_awaited()

    async def test_open_confirmation_needs_target_position_and_post_request_observation(
        self,
    ):
        for updates, expected in (
            ({"valve_state": "open"}, "confirmed"),
            ({"valve_state": "closed"}, "unconfirmed"),
            ({"valve_state": "open", "telemetry_state": "stale"}, "unconfirmed"),
            ({"valve_state": "open", "valve_state_updated_at": None}, "unconfirmed"),
        ):
            with self.subTest(updates=updates):
                coordinator, client = self.make_open()
                client.async_get_device.side_effect = [
                    current_device(valve_state="closed"),
                    current_device(**updates),
                ]
                with patch.object(coordinator_module, "_DEVICE_READ_MIN_SECONDS", 0):
                    await coordinator.async_open_valve("device-1")
                    self.assertEqual(
                        coordinator.open_command_state("device-1"), "checking"
                    )
                    self.assertEqual(
                        coordinator.data.devices["device-1"].valve_state, "closed"
                    )
                    await coordinator._close_followups["device-1"]
                self.assertEqual(coordinator.open_command_state("device-1"), expected)
                self.assertEqual(coordinator.close_command_state("device-1"), "idle")
                coordinator._close_controller.async_open.assert_awaited_once_with(
                    "device-1", poll_attempts=0
                )
                coordinator._close_controller.async_close.assert_not_awaited()

    async def test_open_pending_blocks_both_buttons_and_no_reverse_post(self):
        coordinator, _client = self.make_open(result=command("queued"))
        coordinator._close_controller.state.return_value = "queued"
        await coordinator.async_open_valve("device-1")
        self.assertFalse(coordinator.valve_action_available("device-1"))
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await coordinator.async_close_valve("device-1")
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await coordinator.async_open_valve("device-1")
        await coordinator.async_shutdown()
        self.assertEqual(coordinator.open_command_state("device-1"), "unconfirmed")
        coordinator._close_controller.async_open.assert_awaited_once()
        coordinator._close_controller.async_close.assert_not_awaited()

    async def test_old_confirmed_close_cannot_become_open_confirmation(self):
        coordinator, client = self.make_open()
        coordinator._close_controller.action.return_value = "close"
        coordinator._close_controller.state.return_value = "confirmed"
        coordinator._close_controller.records = {
            "device-1": {"requested_at": "2026-11-03T12:00:00+00:00"}
        }
        coordinator._update_reconciled_progress(
            current_device(valve_state="closed"), command()
        )
        self.assertEqual(coordinator.close_command_state("device-1"), "confirmed")
        self.assertEqual(coordinator.open_command_state("device-1"), "idle")
        self.assertIsNone(
            coordinator._confirmed_request_time("device-1", command(), "open")
        )
        coordinator._start_close_followup("device-1", command(), "open")
        self.assertEqual(coordinator._close_followups, {})
        self.assertEqual(coordinator.open_command_state("device-1"), "unconfirmed")
        client.async_get_device.assert_not_awaited()

    async def test_old_uncertain_direction_blocks_shared_ui_guard(self):
        coordinator, _client = self.make_open()
        coordinator._close_controller.action.return_value = "close"
        for state in ("unknown", "queued", "delivered", "timed-out"):
            coordinator._close_controller.state.return_value = state
            self.assertFalse(coordinator.valve_action_available("device-1"))
            self.assertEqual(coordinator.open_journal_state("device-1"), "idle")
            self.assertEqual(coordinator.close_journal_state("device-1"), state)

    async def test_periodic_reads_resolve_open_history_without_startup_command(self):
        coordinator, client = self.make_open()
        actual = current_device(valve_state="open")
        client.async_get_devices = AsyncMock(return_value=[actual])
        client.async_get_device.return_value = actual
        coordinator._close_controller.state.return_value = "unknown"
        coordinator._close_controller.async_reconcile.return_value = command()
        coordinator._async_update_consumption = AsyncMock(return_value={})
        coordinator._open_progress["device-1"] = "unconfirmed"
        await coordinator._async_update_data()
        self.assertEqual(coordinator.open_command_state("device-1"), "confirmed")
        coordinator._close_controller.async_open.assert_not_awaited()
        coordinator._close_controller.async_close.assert_not_awaited()
        self.assertEqual(coordinator._close_followups, {})


class ProductionOpenCoordinatorTests(OpenCoordinatorTests):
    """Run the same opt-in, stale, leak and recovery guards for production."""

    def make_open(self, **kwargs):
        coordinator, client = super().make_open(**kwargs)
        coordinator._entry.data["environment"] = "production"
        return coordinator, client


class CoordinatorFailureTests(unittest.IsolatedAsyncioTestCase):
    """Verify account polling preserves Home Assistant failure semantics."""

    async def test_authentication_failure_requests_reauthentication(self) -> None:
        client = types.SimpleNamespace(
            async_get_devices=AsyncMock(
                side_effect=api.MedusaAuthenticationError("expired")
            )
        )
        coordinator = make_coordinator(client)

        with self.assertRaises(ConfigEntryAuthFailed):
            await coordinator._async_update_data()

    async def test_connection_failure_is_reported_without_internal_details(
        self,
    ) -> None:
        client = types.SimpleNamespace(
            async_get_devices=AsyncMock(
                side_effect=api.MedusaConnectionError("socket detail")
            )
        )
        coordinator = make_coordinator(client)

        with self.assertRaisesRegex(UpdateFailed, "currently unavailable") as raised:
            await coordinator._async_update_data()

        self.assertNotIn("socket detail", str(raised.exception))

    async def test_unexpected_response_is_wrapped_as_update_failure(self) -> None:
        client = types.SimpleNamespace(
            async_get_devices=AsyncMock(side_effect=ValueError("bad schema"))
        )
        coordinator = make_coordinator(client)

        with self.assertRaisesRegex(UpdateFailed, "Unexpected Medusa response"):
            await coordinator._async_update_data()

    async def test_enrichment_rejects_mismatch_and_tolerates_one_read_failure(
        self,
    ) -> None:
        listed = device("device-1", name="Kitchen")

        mismatch_client = types.SimpleNamespace(
            async_get_device=AsyncMock(return_value=device("other-device"))
        )
        mismatch_coordinator = make_coordinator(mismatch_client)
        self.assertEqual(
            await mismatch_coordinator._async_enrich_devices([listed]),
            [models.MedusaDevice(device_id=listed.device_id, name=listed.name)],
        )

        fallback_client = types.SimpleNamespace(
            async_get_device=AsyncMock(
                side_effect=api.MedusaConnectionError("detail unavailable")
            )
        )
        fallback_coordinator = make_coordinator(fallback_client)
        self.assertEqual(
            await fallback_coordinator._async_enrich_devices([listed]),
            [models.MedusaDevice(device_id=listed.device_id, name=listed.name)],
        )

    async def test_enrichment_authentication_failure_is_not_hidden(self) -> None:
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(
                side_effect=api.MedusaAuthenticationError("expired")
            )
        )
        coordinator = make_coordinator(client)

        with self.assertRaises(api.MedusaAuthenticationError):
            await coordinator._async_enrich_devices([device()])

    async def test_enrichment_keeps_list_name_when_detail_uses_default(self) -> None:
        listed = device("device-1", name="Kitchen")
        detailed = device("device-1", name="Medusa Protect")
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(return_value=detailed)
        )
        coordinator = make_coordinator(client)

        enriched = await coordinator._async_enrich_devices([listed])

        self.assertEqual(enriched[0].name, "Kitchen")


class ConsumptionCacheTests(unittest.IsolatedAsyncioTestCase):
    """Verify a new day cannot reuse stale consumption from yesterday."""

    async def test_daily_read_reuses_loaded_ha_timezone_through_midnight(self):
        local_timezone = ZoneInfo("Europe/Vienna")
        now = datetime(2026, 3, 29, 22, 30, tzinfo=timezone.utc)
        client = types.SimpleNamespace(
            async_get_consumption=AsyncMock(
                return_value=[models.DailyConsumption(date(2026, 3, 30), 12.5)]
            )
        )
        coordinator = make_coordinator(client)
        coordinator.hass.config = types.SimpleNamespace(time_zone="Europe/Vienna")
        coordinator._known_day = "2026-03-29"
        coordinator._consumption_cache = {"device-1": 100.0}

        with (
            consumption_clock(now),
            patch.object(
                coordinator_module.dt_util,
                "get_default_time_zone",
                return_value=local_timezone,
            ),
        ):
            result = await coordinator._async_update_consumption([device()])

        request = client.async_get_consumption.await_args.kwargs
        self.assertIs(request["local_timezone"], local_timezone)
        self.assertIs(request["start"].tzinfo, local_timezone)
        self.assertIs(request["end"].tzinfo, local_timezone)
        self.assertEqual(request["timezone_name"], "Europe/Vienna")
        self.assertEqual(request["start"].isoformat(), "2026-03-30T00:00:00+02:00")
        self.assertEqual(request["end"].isoformat(), "2026-03-30T00:30:00+02:00")
        self.assertEqual(result, {"device-1": 12.5})

    async def test_targeted_refresh_obeys_current_ha_timezone_after_change(self):
        now = datetime(2026, 3, 29, 22, 30, tzinfo=timezone.utc)
        coordinator = make_coordinator(types.SimpleNamespace())
        snapshot = data(device(), consumption={"device-1": 42.0})
        coordinator._published_consumption_day = "2026-03-29"
        with consumption_clock(now):
            same_day = coordinator._targeted_update_data(snapshot, device())
            self.assertEqual(same_day.today_consumption, {"device-1": 42.0})
            coordinator.hass.config = types.SimpleNamespace(time_zone="Europe/Vienna")
            with patch.object(
                coordinator_module.dt_util,
                "get_default_time_zone",
                return_value=ZoneInfo("Europe/Vienna"),
            ):
                new_day = coordinator._targeted_update_data(same_day, device())
        self.assertEqual(new_day.today_consumption, {})
        self.assertEqual(coordinator._published_consumption_day, "2026-03-30")

    async def test_new_empty_or_invalid_response_clears_existing_same_day_value(self):
        for response in ([], api.MedusaApiError("Malformed data")):
            with self.subTest(response=type(response).__name__):
                client = types.SimpleNamespace(async_get_consumption=AsyncMock())
                if isinstance(response, Exception):
                    client.async_get_consumption.side_effect = response
                else:
                    client.async_get_consumption.return_value = response
                coordinator = make_coordinator(client)
                coordinator._known_day = date.today().isoformat()
                coordinator._consumption_cache = {"device-1": 100.0}
                result = await coordinator._async_update_consumption([device()])
                self.assertEqual(result, {})
                self.assertEqual(coordinator._consumption_cache, {})

    async def test_day_change_failure_clears_cache_without_marking_fresh(self) -> None:
        client = types.SimpleNamespace(
            async_get_consumption=AsyncMock(
                side_effect=api.MedusaConnectionError("offline")
            )
        )
        coordinator = make_coordinator(client)
        coordinator._known_day = "1900-01-01"
        coordinator._consumption_cache = {"device-1": 42.0}

        now = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
        with consumption_clock(now) as clock:
            clock.monotonic = 10_000.0
            coordinator._consumption_attempted_at = clock.monotonic - 1800.0
            result = await coordinator._async_update_consumption([device()])
            immediate_retry = await coordinator._async_update_consumption([device()])

        self.assertEqual(result, {})
        self.assertEqual(immediate_retry, {})
        self.assertEqual(coordinator._consumption_cache, {})
        self.assertEqual(coordinator._consumption_attempted_at, clock.monotonic)
        self.assertEqual(coordinator._known_day, now.date().isoformat())
        client.async_get_consumption.assert_awaited_once()

    async def test_wrong_response_day_is_unknown_instead_of_zero(self) -> None:
        client = types.SimpleNamespace(
            async_get_consumption=AsyncMock(
                return_value=[
                    models.DailyConsumption(day=date(1900, 1, 1), cold_liters=12.0)
                ]
            )
        )
        coordinator = make_coordinator(client)

        result = await coordinator._async_update_consumption([device()])

        self.assertEqual(result, {})
        self.assertGreater(coordinator._consumption_attempted_at, 0.0)

    async def test_empty_current_day_series_remains_unknown(self) -> None:
        client = types.SimpleNamespace(async_get_consumption=AsyncMock(return_value=[]))
        coordinator = make_coordinator(client)

        result = await coordinator._async_update_consumption([device()])

        self.assertEqual(result, {})
        client.async_get_consumption.assert_awaited_once()


class TotalVolumeContinuityTests(unittest.IsolatedAsyncioTestCase):
    """A missing/rejected reading cannot reset a known physical counter."""

    observed = datetime(2026, 11, 18, 10, tzinfo=timezone.utc)

    def counter(
        self,
        value,
        minutes=0,
        *,
        device_id="device-1",
        serial="MED-123",
        epoch="11111111-1111-4111-8111-111111111111",
        reset=None,
    ):
        return device(
            device_id,
            serial_number=serial,
            total_volume_liters=value,
            total_volume_epoch=epoch,
            total_volume_reset_observed_at=reset,
            total_volume_state="current",
            total_volume_at=(
                self.observed + timedelta(minutes=minutes)
                if value is not None
                else None
            ),
        )

    async def test_full_read_retains_baseline_across_regression_and_unknown(self):
        responses = [
            self.counter(1000),
            self.counter(100, 1),
            self.counter(None, 2),
            self.counter(1010, 3),
        ]
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(side_effect=responses)
        )
        coordinator = make_coordinator(client)
        values = []
        for _response in responses:
            result = await coordinator._async_enrich_devices([device()])
            values.append(result[0].total_volume_liters)
        self.assertEqual(values, [1000, None, None, 1010])
        self.assertEqual(
            coordinator._total_volume_baselines[("serial", "MED-123")],
            (
                1010,
                self.observed + timedelta(minutes=3),
                "11111111-1111-4111-8111-111111111111",
            ),
        )

    async def test_targeted_refresh_applies_same_guard_without_rewriting_raw_response(
        self,
    ):
        responses = [
            self.counter(1000),
            self.counter(100, 1),
            self.counter(None, 2),
            self.counter(1010, 3),
        ]
        client = types.SimpleNamespace(
            async_get_device=AsyncMock(side_effect=responses)
        )
        coordinator = make_coordinator(client)
        coordinator.data = data(device())
        for response, expected in zip(responses, (1000, None, None, 1010), strict=True):
            returned = await coordinator.async_refresh_device("device-1")
            self.assertIs(returned, response)
            self.assertEqual(
                coordinator.data.devices["device-1"].total_volume_liters, expected
            )

    async def test_counter_and_observation_time_must_not_regress(self):
        for rejected in (
            self.counter(999, 1),
            self.counter(1001, -1),
            self.counter(1001, 0),
        ):
            with self.subTest(rejected=rejected):
                coordinator = make_coordinator(types.SimpleNamespace())
                first = self.counter(1000)
                self.assertEqual(coordinator._guard_total_volume(first), first)
                unknown = coordinator._guard_total_volume(rejected)
                self.assertIsNone(unknown.total_volume_liters)
                self.assertIsNone(unknown.total_volume_at)
                self.assertEqual(coordinator._guard_total_volume(first), first)
                higher = self.counter(1010, 3)
                self.assertEqual(coordinator._guard_total_volume(higher), higher)

    async def test_serial_identity_survives_missing_serial_and_device_reappearance(
        self,
    ):
        coordinator = make_coordinator(types.SimpleNamespace())
        coordinator._guard_total_volume(self.counter(1000))
        missing_serial = coordinator._guard_total_volume(
            self.counter(100, 1, serial=None)
        )
        self.assertIsNone(missing_serial.total_volume_liters)
        self.assertEqual(await coordinator._async_enrich_devices([]), [])
        reappeared = coordinator._guard_total_volume(
            self.counter(100, 2, device_id="device-2")
        )
        self.assertIsNone(reappeared.total_volume_liters)
        different_hardware = self.counter(10, 3, serial="MED-456")
        replacement = coordinator._guard_total_volume(different_hardware)
        self.assertIsNone(replacement.total_volume_liters)
        self.assertEqual(coordinator._total_volume_serials["device-1"], "MED-123")
        self.assertIsNone(
            coordinator._guard_total_volume(
                self.counter(1010, 4, serial=None)
            ).total_volume_liters
        )
        new_identity = self.counter(10, 3, device_id="device-3", serial="MED-456")
        self.assertEqual(coordinator._guard_total_volume(new_identity), new_identity)

    async def test_serial_learned_later_keeps_device_identity_baseline(self):
        coordinator = make_coordinator(types.SimpleNamespace())
        coordinator._guard_total_volume(self.counter(1000, serial=None))
        low = coordinator._guard_total_volume(self.counter(100, 1))
        self.assertIsNone(low.total_volume_liters)
        higher = self.counter(1010, 2)
        self.assertEqual(coordinator._guard_total_volume(higher), higher)

    async def test_only_new_epoch_with_later_reset_observation_accepts_lower_value(
        self,
    ):
        new_epoch = "22222222-2222-4222-8222-222222222222"
        for reset in (None, self.observed, self.observed + timedelta(minutes=3)):
            with self.subTest(reset=reset):
                coordinator = make_coordinator(types.SimpleNamespace())
                coordinator._guard_total_volume(self.counter(1000))
                rejected = coordinator._guard_total_volume(
                    self.counter(5, 2, epoch=new_epoch, reset=reset)
                )
                self.assertIsNone(rejected.total_volume_liters)
        coordinator = make_coordinator(types.SimpleNamespace())
        coordinator._guard_total_volume(self.counter(1000))
        reset = self.observed + timedelta(minutes=1)
        new = self.counter(5, 2, epoch=new_epoch, reset=reset)
        self.assertEqual(coordinator._guard_total_volume(new), new)
        increasing = self.counter(8, 3, epoch=new_epoch, reset=reset)
        self.assertEqual(coordinator._guard_total_volume(increasing), increasing)
        old_epoch = self.counter(1001, 4, reset=self.observed + timedelta(minutes=4))
        self.assertIsNone(
            coordinator._guard_total_volume(old_epoch).total_volume_liters
        )
        self.assertEqual(coordinator._guard_total_volume(increasing), increasing)

    async def test_epoch_metadata_does_not_bypass_hardware_identity_guard(self):
        coordinator = make_coordinator(types.SimpleNamespace())
        coordinator._guard_total_volume(self.counter(1000))
        other = self.counter(
            5,
            2,
            serial="MED-456",
            epoch="22222222-2222-4222-8222-222222222222",
            reset=self.observed + timedelta(minutes=1),
        )
        self.assertIsNone(coordinator._guard_total_volume(other).total_volume_liters)


class HourlyConsumptionCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    """Completed-hour values share the daily route's four-read hourly budget."""

    @staticmethod
    def client(now, hourly=None):
        return types.SimpleNamespace(
            async_get_devices=AsyncMock(return_value=[device()]),
            async_get_device=AsyncMock(return_value=device()),
            async_get_consumption=AsyncMock(
                return_value=[models.DailyConsumption(now.date(), 125.0, 5.0)]
            ),
            async_get_hourly_consumption=AsyncMock(
                return_value=[hourly or hourly_point(now)]
            ),
        )

    @staticmethod
    def persistent_quota(backend):
        store = coordinator_module.MedusaConsumptionStore(
            types.SimpleNamespace(data={}),
            "entry-1",
            customer_id="customer-1",
            environment="production",
        )
        store._read = backend.read
        store._store = lambda: backend
        return store

    async def test_repeated_bootstrap_uses_persisted_shared_route_budget(self):
        now = datetime(2026, 12, 4, 12, 5, tzinfo=timezone.utc)
        backend = MemoryStorage()
        for restart in range(3):
            client = self.client(now)
            coordinator = make_coordinator(client)
            coordinator._consumption_store = self.persistent_quota(backend)

            async def get_consumption(*_args, expected=restart * 2 + 1, **_kwargs):
                # Reservation has already reached durable storage before HTTP.
                self.assertEqual(
                    len(backend.data["devices"]["device-1"]["attempts"]),
                    expected,
                )
                return [models.DailyConsumption(now.date(), 42.0)]

            client.async_get_consumption.side_effect = get_consumption
            with consumption_clock(now):
                result = await coordinator._async_update_data()
            self.assertIn("device-1", result.devices)
            if restart == 2:
                client.async_get_consumption.assert_not_awaited()
                client.async_get_hourly_consumption.assert_not_awaited()
                self.assertEqual(result.today_consumption, {})
                self.assertEqual(result.hourly_consumption, {})
            else:
                self.assertEqual(result.today_consumption, {"device-1": 42.0})
                client.async_get_hourly_consumption.assert_awaited_once()

    async def test_consumption_cooldown_survives_coordinator_restart(self):
        now = datetime(2026, 12, 4, 12, 5, tzinfo=timezone.utc)
        backend = MemoryStorage()
        client = self.client(now)
        client.async_get_consumption.side_effect = api.MedusaRateLimitError(
            "limited", retry_after=4000
        )
        first = make_coordinator(client)
        first._consumption_store = self.persistent_quota(backend)
        with consumption_clock(now):
            await first._async_update_data()
        for elapsed in (1, 3999, 4000):
            client = self.client(now + timedelta(seconds=elapsed))
            coordinator = make_coordinator(client)
            coordinator._consumption_store = self.persistent_quota(backend)
            with consumption_clock(now + timedelta(seconds=elapsed)):
                result = await coordinator._async_update_data()
            self.assertIn("device-1", result.devices)
            if elapsed < 4000:
                client.async_get_consumption.assert_not_awaited()
                client.async_get_hourly_consumption.assert_not_awaited()
                self.assertEqual(result.today_consumption, {})
            else:
                client.async_get_consumption.assert_awaited_once()

    async def test_full_poll_publishes_exact_completed_utc_hour(self):
        now = datetime(2026, 11, 18, 12, 14, 23, tzinfo=timezone.utc)
        client = self.client(now)
        coordinator = make_coordinator(client)
        with consumption_clock(now):
            result = await coordinator._async_update_data()
        point = result.hourly_consumption["device-1"]
        self.assertEqual(result.today_consumption, {"device-1": 130.0})
        self.assertEqual(point.average_liters_per_minute, 1.0)
        client.async_get_hourly_consumption.assert_awaited_once_with(
            "device-1",
            start=datetime(2026, 11, 18, 11, tzinfo=timezone.utc),
            end=datetime(2026, 11, 18, 12, tzinfo=timezone.utc),
        )

    async def test_fifteen_minute_option_cannot_double_route_quota(self):
        now = datetime(2026, 11, 18, 12, 5, tzinfo=timezone.utc)
        client = self.client(now)
        coordinator = make_coordinator(client)
        coordinator._entry.options = {"consumption_interval": 900}
        with consumption_clock(now) as clock:
            await coordinator._async_update_consumption([device()])
            for elapsed in (120, 900, 1799):
                clock.monotonic = 1000 + elapsed
                clock.now = now + timedelta(seconds=elapsed)
                await coordinator._async_update_consumption([device()])
            client.async_get_consumption.assert_awaited_once()
            client.async_get_hourly_consumption.assert_awaited_once()
            # The same completed hour may be corrected by a later eligible read.
            clock.monotonic = 2800
            clock.now = now + timedelta(minutes=30)
            corrected = hourly_point(clock.now, liters=120)
            client.async_get_hourly_consumption.return_value = [corrected]
            await coordinator._async_update_consumption([device()])
        self.assertEqual(client.async_get_consumption.await_count, 2)
        self.assertEqual(client.async_get_hourly_consumption.await_count, 2)
        self.assertEqual(coordinator._hourly_consumption_cache["device-1"], corrected)
        self.assertEqual(len(coordinator._consumption_requests["device-1"]), 4)

    async def test_day_and_hour_rollover_clear_values_without_extra_requests(self):
        now = datetime(2026, 11, 18, 23, 55, tzinfo=timezone.utc)
        client = self.client(now)
        coordinator = make_coordinator(client)
        with consumption_clock(now) as clock:
            original = await coordinator._async_update_data()
            self.assertTrue(original.hourly_consumption)
            clock.monotonic += 600
            clock.now += timedelta(minutes=10)
            # A command refresh must not revive yesterday's daily or hourly data.
            targeted = coordinator._targeted_update_data(original, device())
            self.assertEqual(targeted.today_consumption, {})
            self.assertEqual(targeted.hourly_consumption, {})
            result = await coordinator._async_update_data()
            self.assertEqual(result.today_consumption, {})
            self.assertEqual(result.hourly_consumption, {})
            self.assertEqual(coordinator._hourly_consumption_cache, {})
        client.async_get_consumption.assert_awaited_once()
        client.async_get_hourly_consumption.assert_awaited_once()

    async def test_targeted_refresh_preserves_only_current_hour(self):
        now = datetime(2026, 11, 18, 12, 15, tzinfo=timezone.utc)
        coordinator = make_coordinator(self.client(now))
        current = hourly_point(now)
        previous = hourly_point(now - timedelta(hours=1))
        snapshot = data(
            device(),
            device("device-2"),
            hourly_consumption={"device-1": current, "device-2": previous},
        )
        with consumption_clock(now):
            result = coordinator._targeted_update_data(snapshot, device())
        self.assertEqual(result.hourly_consumption, {"device-1": current})

    async def test_local_dst_never_changes_utc_interval_duration(self):
        for now in (
            datetime(2026, 3, 29, 1, 10, tzinfo=timezone.utc),
            datetime(2026, 10, 25, 1, 10, tzinfo=timezone.utc),
        ):
            with self.subTest(now=now):
                client = self.client(now)
                coordinator = make_coordinator(client)
                coordinator.hass.config = types.SimpleNamespace(
                    time_zone="Europe/Vienna"
                )
                with (
                    consumption_clock(now),
                    patch.object(
                        coordinator_module.dt_util,
                        "get_default_time_zone",
                        return_value=ZoneInfo("Europe/Vienna"),
                    ),
                ):
                    await coordinator._async_update_consumption([device()])
                requested = client.async_get_hourly_consumption.await_args.kwargs
                self.assertEqual(requested["start"].tzinfo, timezone.utc)
                self.assertEqual(requested["end"].tzinfo, timezone.utc)
                self.assertEqual(
                    (requested["end"] - requested["start"]).total_seconds(), 3600
                )

    async def test_empty_invalid_or_unsupported_hour_keeps_daily_usable(self):
        now = datetime(2026, 11, 18, 12, 5, tzinfo=timezone.utc)
        for response in (
            [],
            api.MedusaApiError("unsupported hourly response"),
            [hourly_point(now - timedelta(hours=1))],
            [hourly_point(now), hourly_point(now)],
            "missing_method",
        ):
            with self.subTest(response=type(response).__name__):
                client = self.client(now)
                coordinator = make_coordinator(client)
                with consumption_clock(now) as clock:
                    await coordinator._async_update_consumption([device()])
                    self.assertTrue(coordinator._hourly_consumption_cache)
                    if response == "missing_method":
                        del client.async_get_hourly_consumption
                    elif isinstance(response, Exception):
                        client.async_get_hourly_consumption.side_effect = response
                    else:
                        client.async_get_hourly_consumption.return_value = response
                    clock.monotonic += 1800
                    clock.now += timedelta(minutes=30)
                    result = await coordinator._async_update_consumption([device()])
                self.assertEqual(result, {"device-1": 130.0})
                self.assertEqual(coordinator._hourly_consumption_cache, {})

    async def test_rolling_budget_counts_failures_and_survives_clock_rollover(self):
        now = datetime(2026, 11, 18, 23, 25, tzinfo=timezone.utc)
        client = self.client(now)
        client.async_get_consumption.side_effect = api.MedusaConnectionError("offline")
        client.async_get_hourly_consumption.side_effect = api.MedusaApiError("missing")
        coordinator = make_coordinator(client)
        with consumption_clock(now) as clock:
            await coordinator._async_update_consumption([device()])
            clock.monotonic += 1800
            clock.now += timedelta(minutes=30)
            await coordinator._async_update_consumption([device()])
            self.assertEqual(client.async_get_consumption.await_count, 2)
            self.assertEqual(client.async_get_hourly_consumption.await_count, 2)
            # Even a reset of the batch timer plus a local-day boundary cannot
            # evade the independent rolling per-device attempt accounting.
            coordinator._consumption_attempted_at = 0.0
            clock.monotonic += 600
            clock.now += timedelta(minutes=10)
            await coordinator._async_update_consumption([device()])
            self.assertEqual(client.async_get_consumption.await_count, 2)
            self.assertEqual(client.async_get_hourly_consumption.await_count, 2)
            coordinator._consumption_attempted_at = 0.0
            clock.monotonic = 4600
            clock.now = now + timedelta(hours=1)
            await coordinator._async_update_consumption([device()])
        self.assertEqual(client.async_get_consumption.await_count, 3)
        self.assertEqual(client.async_get_hourly_consumption.await_count, 3)
        self.assertEqual(len(coordinator._consumption_requests["device-1"]), 4)

    async def test_hourly_auth_failure_still_requests_reauthentication(self):
        now = datetime(2026, 11, 18, 12, 5, tzinfo=timezone.utc)
        client = self.client(now)
        client.async_get_hourly_consumption.side_effect = api.MedusaAuthenticationError(
            "expired"
        )
        coordinator = make_coordinator(client)
        with consumption_clock(now):
            with self.assertRaises(ConfigEntryAuthFailed):
                await coordinator._async_update_data()

    async def test_consumption_429_keeps_devices_and_reconciliation_usable(self):
        now = datetime(2026, 12, 4, 12, 5, tzinfo=timezone.utc)
        for route in ("async_get_consumption", "async_get_hourly_consumption"):
            with self.subTest(route=route):
                client = self.client(now)
                getattr(client, route).side_effect = api.MedusaRateLimitError(
                    "slow down", retry_after=4000
                )
                coordinator = make_coordinator(client)
                coordinator._async_reconcile_pending_commands = AsyncMock()
                with consumption_clock(now) as clock:
                    result = await coordinator._async_update_data()
                    self.assertIn("device-1", result.devices)
                    self.assertEqual(result.today_consumption, {})
                    self.assertEqual(result.hourly_consumption, {})
                    self.assertEqual(coordinator._rate_limited_until, 0)
                    self.assertEqual(
                        coordinator._consumption_limited_until, {"device-1": 5000}
                    )
                    coordinator._async_reconcile_pending_commands.assert_awaited_once()
                    coordinator.async_set_updated_data(result)
                    await coordinator.async_refresh_device("device-1")
                    # Even a manually reset batch timer cannot bypass Retry-After.
                    clock.monotonic += 2000
                    clock.now += timedelta(seconds=2000)
                    coordinator._consumption_attempted_at = 0
                    await coordinator._async_update_data()
                    getattr(client, route).assert_awaited_once()

    async def test_unavailable_quota_store_blocks_only_consumption(self):
        now = datetime(2026, 12, 4, 12, 5, tzinfo=timezone.utc)
        client = self.client(now)
        coordinator = make_coordinator(client)
        coordinator._consumption_store = types.SimpleNamespace(
            async_reserve=AsyncMock(
                side_effect=coordinator_module.ConsumptionStoreError()
            )
        )
        with consumption_clock(now):
            result = await coordinator._async_update_data()
        self.assertIn("device-1", result.devices)
        self.assertEqual(result.today_consumption, {})
        self.assertEqual(result.hourly_consumption, {})
        client.async_get_consumption.assert_not_awaited()
        client.async_get_hourly_consumption.assert_not_awaited()
        self.assertTrue(coordinator._consumption_store_failed)

    async def test_failed_cooldown_save_cannot_block_device_bootstrap(self):
        now = datetime(2026, 12, 4, 12, 5, tzinfo=timezone.utc)
        client = self.client(now)
        client.async_get_consumption.side_effect = api.MedusaRateLimitError("limited")
        coordinator = make_coordinator(client)
        coordinator._consumption_store = types.SimpleNamespace(
            async_reserve=AsyncMock(return_value=True),
            async_block=AsyncMock(
                side_effect=coordinator_module.ConsumptionStoreError()
            ),
        )
        with consumption_clock(now):
            result = await coordinator._async_update_data()
            self.assertEqual(coordinator._consumption_limited_until, {"device-1": 1300})
        self.assertIn("device-1", result.devices)
        self.assertTrue(coordinator._consumption_store_failed)
        client.async_get_hourly_consumption.assert_not_awaited()

    async def test_removed_device_hourly_value_is_discarded_during_cache_hit(self):
        now = datetime(2026, 11, 18, 12, 5, tzinfo=timezone.utc)
        coordinator = make_coordinator(self.client(now))
        with consumption_clock(now):
            await coordinator._async_update_consumption([device()])
            self.assertTrue(coordinator._hourly_consumption_cache)
            result = await coordinator._async_update_consumption([])
        self.assertEqual(result, {})
        self.assertEqual(coordinator._hourly_consumption_cache, {})


class RateLimitTests(unittest.IsolatedAsyncioTestCase):
    """Verify 429 cooldown and cancellation of sibling fan-out requests."""

    async def test_retry_after_zero_does_not_use_default_backoff(self) -> None:
        coordinator = make_coordinator(types.SimpleNamespace())

        coordinator._remember_rate_limit(
            api.MedusaRateLimitError("retry now", retry_after=0)
        )

        remaining = coordinator._rate_limited_until - time.monotonic()
        self.assertGreater(remaining, 0)
        self.assertLessEqual(remaining, 1)

    async def test_detail_429_sets_cooldown_and_cancels_siblings(self) -> None:
        listed = [device(f"device-{index}") for index in range(5)]
        started: set[str] = set()
        cancelled: set[str] = set()
        enough_started = asyncio.Event()
        never_finish = asyncio.Event()

        async def get_device(device_id: str):
            started.add(device_id)
            if len(started) >= 4:
                enough_started.set()
            if device_id == "device-0":
                await enough_started.wait()
                raise api.MedusaRateLimitError("slow down", retry_after=60)
            try:
                await never_finish.wait()
            except asyncio.CancelledError:
                cancelled.add(device_id)
                raise

        client = types.SimpleNamespace(
            async_get_devices=AsyncMock(return_value=listed),
            async_get_device=AsyncMock(side_effect=get_device),
        )
        coordinator = make_coordinator(client)

        with self.assertRaises(UpdateFailed):
            await coordinator._async_update_data()

        self.assertGreater(coordinator._rate_limited_until, time.monotonic())
        self.assertGreaterEqual(len(started), 4)
        self.assertEqual(cancelled, started - {"device-0"})

        with self.assertRaises(UpdateFailed):
            await coordinator._async_update_data()
        client.async_get_devices.assert_awaited_once_with()

    async def test_consumption_429_does_not_cancel_other_devices(self) -> None:
        now = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
        devices = [device(f"device-{index}") for index in range(5)]

        async def get_consumption(device_id: str, **_kwargs):
            if device_id == "device-0":
                raise api.MedusaRateLimitError("slow down", retry_after=60)
            return [models.DailyConsumption(now.date(), 42.0)]

        client = types.SimpleNamespace(
            async_get_devices=AsyncMock(return_value=devices),
            async_get_device=AsyncMock(side_effect=lambda device_id: device(device_id)),
            async_get_consumption=AsyncMock(side_effect=get_consumption),
        )
        coordinator = make_coordinator(client)
        with consumption_clock(now):
            result = await coordinator._async_update_data()
        self.assertEqual(set(result.devices), {item.device_id for item in devices})
        self.assertNotIn("device-0", result.today_consumption)
        self.assertEqual(len(result.today_consumption), 4)
        self.assertEqual(client.async_get_consumption.await_count, 5)
        self.assertEqual(coordinator._rate_limited_until, 0)


if __name__ == "__main__":
    unittest.main()
