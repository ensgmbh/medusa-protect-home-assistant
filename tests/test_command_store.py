"""Durability and cancellation tests with an in-memory HA storage substitute."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import types
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

INTEGRATION_PATH = Path(__file__).parents[1] / "custom_components" / "medusa_protect"
TEST_PACKAGE = "medusa_command_storage_under_test"
package = sys.modules.setdefault(TEST_PACKAGE, types.ModuleType(TEST_PACKAGE))
package.__path__ = [str(INTEGRATION_PATH)]
aiohttp = sys.modules.setdefault("aiohttp", types.ModuleType("aiohttp"))
aiohttp.ClientError = getattr(
    aiohttp, "ClientError", type("ClientError", (Exception,), {})
)
aiohttp.ClientResponse = getattr(aiohttp, "ClientResponse", object)
aiohttp.ClientSession = getattr(aiohttp, "ClientSession", object)

store_module = importlib.import_module(f"{TEST_PACKAGE}.command_store")
api = importlib.import_module(f"{TEST_PACKAGE}.api")
command_models = importlib.import_module(f"{TEST_PACKAGE}.command_models")

DEVICE_ID = "11111111-1111-4111-8111-111111111111"
COMMAND_ID = "22222222-2222-4222-8222-222222222222"
KEY = "33333333-3333-4333-8333-333333333333"
OTHER_KEY = "44444444-4444-4444-8444-444444444444"
CUSTOMER_ID = "55555555-5555-4555-8555-555555555555"
SESSION_ID = "66666666-6666-4666-8666-666666666666"
OTHER_DEVICE = "77777777-7777-4777-8777-777777777777"
AT = "2026-01-01T10:00:00+00:00"


def record(**updates):
    value = {
        "key": KEY,
        "session_id": SESSION_ID,
        "command_id": None,
        "state": "unknown",
        "requested_at": AT,
        "confirmed_at": None,
    }
    value.update(updates)
    return value


def command(state="queued", *, device_id=DEVICE_ID, command_id=COMMAND_ID):
    return command_models.parse_command(
        {
            "command_id": command_id,
            "correlation_id": command_id,
            "device_id": device_id,
            "state": state,
            "created_at": AT,
            "updated_at": "2026-01-01T10:00:10+00:00",
            "delivered_at": None,
            "confirmed_at": "2026-01-01T10:00:09+00:00"
            if state == "confirmed"
            else None,
            "terminal_at": None,
        },
        device_id=device_id,
    )


class MemoryStorage:
    """Storage writes can block/fail; no network or physical devices exist."""

    def __init__(self):
        self.data = None
        self.save_count = 0
        self.fail_saves: set[int] = set()
        self.fail_load = False
        self.bad_readback = False
        self.block_saves: set[int] = set()
        self.save_entered = asyncio.Event()
        self.save_release = asyncio.Event()
        self.block_remove = False
        self.remove_entered = asyncio.Event()
        self.remove_release = asyncio.Event()

    async def async_load(self):
        if self.fail_load:
            raise OSError("secret-storage-content")
        if self.bad_readback and self.save_count:
            return {}
        return deepcopy(self.data)

    async def async_save(self, value):
        self.save_count += 1
        if self.save_count in self.block_saves:
            self.save_entered.set()
            await self.save_release.wait()
        if self.save_count in self.fail_saves:
            raise OSError("secret-storage-content")
        self.data = deepcopy(value)

    async def async_remove(self):
        if self.block_remove:
            self.remove_entered.set()
            await self.remove_release.wait()
        self.data = None


def make_store(
    backend, *, hass=None, customer_id=CUSTOMER_ID, environment="development"
):
    hass = hass or types.SimpleNamespace(data={})
    store = store_module.MedusaCommandStore(
        hass, "test-entry", customer_id=customer_id, environment=environment
    )
    store._store = lambda: backend
    store._read_storage = backend.async_load
    return store


class FileStorage:
    """Write HA-format test JSON; its permissive loader must never be called."""

    def __init__(self, path: Path, key: str):
        self.path = str(path)
        self.key = key
        self.saves = 0
        self.skip_save = False

    async def async_save(self, data):
        self.saves += 1
        if not self.skip_save:
            await asyncio.to_thread(
                Path(self.path).write_text,
                json.dumps(
                    {"version": 1, "minor_version": 1, "key": self.key, "data": data}
                ),
                encoding="utf-8",
            )

    async def async_load(self):
        raise AssertionError("HA's permissive/cached loader must not be used")

    async def async_remove(self):
        await asyncio.to_thread(Path(self.path).unlink, missing_ok=True)


def make_file_store(directory):
    async def executor(function, *args):
        return await asyncio.to_thread(function, *args)

    hass = types.SimpleNamespace(
        data={}, async_add_executor_job=executor, is_stopping=False
    )
    store = store_module.MedusaCommandStore(
        hass, "test-entry", customer_id=CUSTOMER_ID, environment="development"
    )
    storage = FileStorage(Path(directory) / store._key, store._key)
    store._store = lambda: storage
    return store, storage, hass


class CommandStoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_direction_is_validated_immutable_and_legacy_close_is_preserved(self):
        for action in ("close", "open"):
            backend = MemoryStorage()
            store = make_store(backend)
            original = record(action=action)
            await store.async_reserve(DEVICE_ID, original)
            self.assertEqual((await store.async_load())[DEVICE_ID], original)
            with self.assertRaises(store_module.MedusaCommandStoreError):
                await store.async_put(
                    DEVICE_ID,
                    {**original, "action": "close" if action == "open" else "open"},
                )
            with self.assertRaises(store_module.MedusaCommandStoreError):
                await store.async_reserve(
                    DEVICE_ID, record(key=OTHER_KEY, action="open")
                )
        backend = MemoryStorage()
        store = make_store(backend)
        await store.async_reserve(DEVICE_ID, record())
        self.assertNotIn("action", (await store.async_load())[DEVICE_ID])
        with self.assertRaises(store_module.MedusaCommandStoreError):
            await store.async_put(DEVICE_ID, record(action="open"))
        for invalid in (None, True, "toggle", "OPEN", []):
            with self.assertRaises(store_module.MedusaCommandStoreError):
                await make_store(MemoryStorage()).async_reserve(
                    DEVICE_ID, record(action=invalid)
                )

    async def test_real_json_write_and_readback_bypass_ha_load_cache(self):
        with TemporaryDirectory() as directory:
            store, storage, _hass = make_file_store(directory)
            self.assertEqual(await store.async_load(), {})
            await store.async_reserve(DEVICE_ID, record())
            wrapper = json.loads(
                await asyncio.to_thread(Path(storage.path).read_text, encoding="utf-8")
            )
            self.assertEqual(wrapper["data"]["records"][DEVICE_ID], record())
            self.assertEqual((await store.async_load())[DEVICE_ID], record())

    async def test_real_malformed_json_remains_an_error_without_rename_or_reset(self):
        for raw in ('{"data":', "null", "{}", "", '["secret-file-content"]'):
            with self.subTest(raw=raw), TemporaryDirectory() as directory:
                store, storage, _hass = make_file_store(directory)
                target = Path(storage.path)
                await asyncio.to_thread(target.write_text, raw, encoding="utf-8")
                for action in (
                    store.async_load,
                    lambda store=store: store.async_reserve(DEVICE_ID, record()),
                ):
                    with self.assertRaises(
                        store_module.MedusaCommandStoreError
                    ) as raised:
                        await action()
                    self.assertNotIn("secret-file-content", str(raised.exception))
                    self.assertNotIn(directory, str(raised.exception))
                self.assertEqual(
                    await asyncio.to_thread(target.read_text, encoding="utf-8"), raw
                )
                self.assertEqual(storage.saves, 0)

    async def test_ha_corruption_sidecar_is_not_treated_as_first_install(self):
        with TemporaryDirectory() as directory:
            store, storage, _hass = make_file_store(directory)
            await asyncio.to_thread(
                Path(storage.path + ".corrupt.test").write_text,
                "broken",
                encoding="utf-8",
            )
            with self.assertRaises(store_module.MedusaCommandStoreError):
                await store.async_reserve(DEVICE_ID, record())
            self.assertEqual(storage.saves, 0)

    async def test_existing_file_disappearance_does_not_unlock_empty_history(self):
        with TemporaryDirectory() as directory:
            store, storage, _hass = make_file_store(directory)
            await store.async_reserve(DEVICE_ID, record())
            await asyncio.to_thread(Path(storage.path).unlink)
            with self.assertRaises(store_module.MedusaCommandStoreError):
                await store.async_load()
            with self.assertRaises(store_module.MedusaCommandStoreError):
                await store.async_reserve(DEVICE_ID, record(key=OTHER_KEY))
            self.assertEqual(storage.saves, 1)

    async def test_silently_skipped_ha_write_fails_direct_file_verification(self):
        with TemporaryDirectory() as directory:
            store, storage, _hass = make_file_store(directory)
            storage.skip_save = True
            with self.assertRaises(store_module.MedusaCommandStoreError):
                await store.async_reserve(DEVICE_ID, record())
            self.assertFalse(await asyncio.to_thread(Path(storage.path).exists))

    async def test_shutdown_refuses_to_schedule_a_deferred_write(self):
        with TemporaryDirectory() as directory:
            store, storage, hass = make_file_store(directory)
            hass.is_stopping = True
            with self.assertRaises(store_module.MedusaCommandStoreError):
                await store.async_reserve(DEVICE_ID, record())
            self.assertEqual(storage.saves, 0)
            self.assertFalse(await asyncio.to_thread(Path(storage.path).exists))

    async def test_reservation_survives_new_store_and_returns_detached_data(self):
        backend = MemoryStorage()
        first = make_store(backend)
        await first.async_reserve(DEVICE_ID, record())
        loaded = await make_store(backend).async_load()
        self.assertEqual(loaded, {DEVICE_ID: record()})
        loaded[DEVICE_ID]["state"] = "confirmed"
        self.assertEqual((await first.async_load())[DEVICE_ID]["state"], "unknown")

    async def test_unknown_or_timed_out_cannot_be_replaced_with_a_new_key(self):
        for state in ("unknown", "queued", "delivered", "timed-out"):
            with self.subTest(state=state):
                store = make_store(MemoryStorage())
                await store.async_reserve(DEVICE_ID, record())
                if state != "unknown":
                    await store.async_put(
                        DEVICE_ID, record(state=state, command_id=COMMAND_ID)
                    )
                with self.assertRaises(store_module.MedusaCommandStoreError):
                    await store.async_reserve(DEVICE_ID, record(key=OTHER_KEY))
                self.assertEqual((await store.async_load())[DEVICE_ID]["key"], KEY)

    async def test_confirmed_or_rejected_allows_only_a_fresh_intention(self):
        for state in ("confirmed", "rejected"):
            with self.subTest(state=state):
                store = make_store(MemoryStorage())
                await store.async_reserve(DEVICE_ID, record())
                await store.async_put(
                    DEVICE_ID,
                    record(
                        state=state,
                        command_id=COMMAND_ID,
                        confirmed_at=AT if state == "confirmed" else None,
                    ),
                )
                with self.assertRaises(store_module.MedusaCommandStoreError):
                    await store.async_reserve(DEVICE_ID, record())
                await store.async_reserve(DEVICE_ID, record(key=OTHER_KEY))
                self.assertEqual(
                    (await store.async_load())[DEVICE_ID]["key"], OTHER_KEY
                )

    async def test_same_key_update_cannot_change_command_session_or_request_time(self):
        store = make_store(MemoryStorage())
        await store.async_reserve(DEVICE_ID, record())
        queued = record(state="queued", command_id=COMMAND_ID)
        await store.async_put(DEVICE_ID, queued)
        for updates in (
            {"key": OTHER_KEY},
            {"session_id": OTHER_KEY},
            {"requested_at": "2026-01-01T10:01:00+00:00"},
            {"command_id": OTHER_KEY},
        ):
            with (
                self.subTest(updates=updates),
                self.assertRaises(store_module.MedusaCommandStoreError),
            ):
                await store.async_put(DEVICE_ID, {**queued, **updates})

    async def test_identity_mismatch_fails_closed_without_overwriting(self):
        backend = MemoryStorage()
        await make_store(backend).async_reserve(DEVICE_ID, record())
        before = deepcopy(backend.data)
        for store in (
            make_store(backend, customer_id=OTHER_KEY),
            make_store(backend, environment="production"),
        ):
            with self.assertRaises(store_module.MedusaCommandStoreError):
                await store.async_load()
            with self.assertRaises(store_module.MedusaCommandStoreError):
                await store.async_reserve(OTHER_DEVICE, record())
        self.assertEqual(backend.data, before)

    async def test_invalid_records_and_unproven_confirmation_are_rejected(self):
        for bad in (
            {},
            record(extra="secret-storage-content"),
            record(key="secret-storage-content"),
            record(state="confirmed", command_id=COMMAND_ID),
            record(state="queued"),
            record(state=[]),
            record(session_id=""),
            record(requested_at="2026-01-01T10:00:00"),
        ):
            with self.subTest(bad=bad):
                backend = MemoryStorage()
                store = make_store(backend)
                with self.assertRaises(store_module.MedusaCommandStoreError) as raised:
                    await store.async_reserve(DEVICE_ID, bad)
                self.assertNotIn("secret-storage-content", str(raised.exception))
                self.assertEqual(backend.save_count, 0)

    async def test_corrupt_existing_history_never_becomes_an_empty_journal(self):
        for value in (
            {},
            [],
            {"identity": {}, "records": {}},
            "secret-storage-content",
        ):
            backend = MemoryStorage()
            backend.data = value
            store = make_store(backend)
            with (
                self.subTest(value=value),
                self.assertRaises(store_module.MedusaCommandStoreError),
            ):
                await store.async_reserve(DEVICE_ID, record())
            self.assertEqual(backend.save_count, 0)

    async def test_failed_save_or_mismatching_readback_never_reports_success(self):
        for mismatch in (False, True):
            backend = MemoryStorage()
            if mismatch:
                backend.bad_readback = True
            else:
                backend.fail_saves.add(1)
            with (
                self.subTest(mismatch=mismatch),
                self.assertRaises(store_module.MedusaCommandStoreError) as raised,
            ):
                await make_store(backend).async_reserve(DEVICE_ID, record())
            self.assertNotIn("secret-storage-content", str(raised.exception))

    async def test_cancellation_keeps_shared_lock_until_write_has_settled(self):
        backend = MemoryStorage()
        backend.block_saves.add(1)
        hass = types.SimpleNamespace(data={})
        first, second = make_store(backend, hass=hass), make_store(backend, hass=hass)
        task = asyncio.create_task(first.async_reserve(DEVICE_ID, record()))
        await asyncio.wait_for(backend.save_entered.wait(), 1)
        task.cancel()
        await asyncio.sleep(0)
        waiting_read = asyncio.create_task(second.async_load())
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.assertFalse(waiting_read.done())
        task.cancel()
        backend.save_release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual((await waiting_read)[DEVICE_ID]["key"], KEY)

    async def test_cancelled_failed_write_still_preserves_cancellation(self):
        backend = MemoryStorage()
        backend.block_saves.add(1)
        backend.fail_saves.add(1)
        store = make_store(backend)
        task = asyncio.create_task(store.async_reserve(DEVICE_ID, record()))
        await asyncio.wait_for(backend.save_entered.wait(), 1)
        task.cancel()
        await asyncio.sleep(0)
        backend.save_release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(await store.async_load(), {})

    async def test_parallel_device_reservations_do_not_lose_either_record(self):
        backend = MemoryStorage()
        hass = types.SimpleNamespace(data={})
        first, second = make_store(backend, hass=hass), make_store(backend, hass=hass)
        await asyncio.gather(
            first.async_reserve(DEVICE_ID, record()),
            second.async_reserve(OTHER_DEVICE, record(key=OTHER_KEY)),
        )
        self.assertEqual(set(await first.async_load()), {DEVICE_ID, OTHER_DEVICE})
        self.assertIs(first.operation_lock(DEVICE_ID), second.operation_lock(DEVICE_ID))

    async def test_unresolved_history_cannot_be_deleted(self):
        store = make_store(MemoryStorage())
        await store.async_reserve(DEVICE_ID, record())
        with self.assertRaises(store_module.MedusaCommandStoreError):
            await store.async_remove()
        self.assertIn(DEVICE_ID, await store.async_load())

    async def test_cancelled_removal_cannot_erase_a_later_reservation(self):
        backend = MemoryStorage()
        backend.block_remove = True
        store = make_store(backend)
        task = asyncio.create_task(store.async_remove())
        await asyncio.wait_for(backend.remove_entered.wait(), 1)
        task.cancel()
        later = asyncio.create_task(store.async_reserve(DEVICE_ID, record()))
        await asyncio.sleep(0)
        self.assertFalse(later.done())
        backend.remove_release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await later
        self.assertEqual((await store.async_load())[DEVICE_ID]["key"], KEY)


if __name__ == "__main__":
    unittest.main()
