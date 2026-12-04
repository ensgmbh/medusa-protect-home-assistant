"""Read quota survives reloads without sharing the physical-command journal."""

import asyncio
import importlib
import json
import sys
import types
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

TEST_PACKAGE = "medusa_consumption_storage_under_test"
package = sys.modules.setdefault(TEST_PACKAGE, types.ModuleType(TEST_PACKAGE))
package.__path__ = [
    str(Path(__file__).parents[1] / "custom_components" / "medusa_protect")
]
module = importlib.import_module(f"{TEST_PACKAGE}.consumption_store")


class MemoryStorage:
    def __init__(self):
        self.data = None
        self.fail_save = False
        self.skip_save = False

    async def async_save(self, value):
        if self.fail_save:
            raise OSError("private storage details")
        if not self.skip_save:
            self.data = deepcopy(value)

    async def read(self):
        return deepcopy(self.data)


def make_store(backend, *, hass=None, customer="customer-1", environment="production"):
    store = module.MedusaConsumptionStore(
        hass or types.SimpleNamespace(data={}),
        "entry-1",
        customer_id=customer,
        environment=environment,
    )
    store._store = lambda: backend
    store._read = backend.read
    return store


class ConsumptionStoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_four_attempts_survive_reload_and_process_restart(self):
        backend = MemoryStorage()
        for offset in range(4):
            store = make_store(backend)
            self.assertTrue(await store.async_reserve("device-1", 10_000 + offset))
        restarted = make_store(backend)
        self.assertFalse(await restarted.async_reserve("device-1", 13_599))
        self.assertTrue(await restarted.async_reserve("device-1", 13_600))
        self.assertTrue(await restarted.async_reserve("device-2", 13_600))

    async def test_parallel_reload_cannot_double_spend_remaining_attempt(self):
        backend = MemoryStorage()
        hass = types.SimpleNamespace(data={})
        first = make_store(backend, hass=hass)
        second = make_store(backend, hass=hass)
        for _ in range(3):
            await first.async_reserve("device-1", 10_000)
        self.assertEqual(
            sorted(
                await asyncio.gather(
                    first.async_reserve("device-1", 10_001),
                    second.async_reserve("device-1", 10_001),
                )
            ),
            [False, True],
        )

    async def test_full_retry_after_survives_restart_and_cannot_be_shortened(self):
        backend = MemoryStorage()
        store = make_store(backend)
        await store.async_reserve("device-1", 10_000)
        await store.async_block("device-1", 20_000)
        restarted = make_store(backend)
        await restarted.async_block("device-1", 14_000)
        self.assertFalse(await restarted.async_reserve("device-1", 19_999))
        self.assertTrue(await restarted.async_reserve("device-1", 20_000))

    async def test_clock_rollback_keeps_existing_attempts(self):
        backend = MemoryStorage()
        store = make_store(backend)
        for _ in range(4):
            await store.async_reserve("device-1", 10_000)
        self.assertFalse(await make_store(backend).async_reserve("device-1", 100))

    async def test_identity_change_and_corruption_fail_closed(self):
        backend = MemoryStorage()
        await make_store(backend).async_reserve("device-1", 10_000)
        for store in (
            make_store(backend, customer="customer-2"),
            make_store(backend, environment="development"),
        ):
            with self.assertRaises(module.ConsumptionStoreError):
                await store.async_reserve("device-1", 20_000)
        baseline = deepcopy(backend.data)
        for record in (
            {"attempts": [float("nan")], "retry_after": 0},
            {"attempts": [], "retry_after": True},
            {"attempts": [1, 2, 3, 4, 5], "retry_after": 0},
            {"attempts": [], "retry_after": 0, "unexpected": True},
        ):
            backend.data = deepcopy(baseline)
            backend.data["devices"]["device-1"] = record
            with self.assertRaises(module.ConsumptionStoreError):
                await make_store(backend).async_reserve("device-1", 20_000)

    async def test_failed_or_unverified_save_never_grants_request(self):
        for mode in ("fail_save", "skip_save"):
            backend = MemoryStorage()
            setattr(backend, mode, True)
            with self.assertRaisesRegex(module.ConsumptionStoreError, "unavailable"):
                await make_store(backend).async_reserve("device-1", 10_000)

    async def test_missing_after_seen_is_not_a_new_quota(self):
        backend = MemoryStorage()
        hass = types.SimpleNamespace(data={})
        await make_store(backend, hass=hass).async_reserve("device-1", 10_000)
        backend.data = None
        with self.assertRaises(module.ConsumptionStoreError):
            await make_store(backend, hass=hass).async_reserve("device-1", 10_001)


class ConsumptionDiskTests(unittest.TestCase):
    def test_strict_envelope_and_corrupt_file_never_reset_budget(self):
        with TemporaryDirectory() as temporary:
            target = Path(temporary) / "test-quota"
            self.assertIsNone(module._read(str(target), "test-quota"))
            for content in ("{broken", json.dumps({"data": {}})):
                target.write_text(content)
                with self.assertRaises(ValueError):
                    module._read(str(target), "test-quota")
            target.rename(target.with_name("test-quota.corrupt.test"))
            with self.assertRaises(ValueError):
                module._read(str(target), "test-quota")

    def test_valid_storage_envelope_preserves_quota_data(self):
        with TemporaryDirectory() as temporary:
            target = Path(temporary) / "test-quota"
            payload = {"identity": {}, "devices": {}}
            target.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "minor_version": 1,
                        "key": "test-quota",
                        "data": payload,
                    }
                )
            )
            self.assertEqual(module._read(str(target), "test-quota"), payload)
