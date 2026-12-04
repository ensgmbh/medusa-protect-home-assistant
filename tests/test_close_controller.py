"""One-intent close lifecycle using real journaling and mocked API methods."""

from __future__ import annotations

import asyncio
import importlib
import json
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock

from test_command_store import (
    COMMAND_ID,
    CUSTOMER_ID,
    DEVICE_ID,
    KEY,
    OTHER_DEVICE,
    OTHER_KEY,
    SESSION_ID,
    TEST_PACKAGE,
    MemoryStorage,
    api,
    command,
    make_file_store,
    make_store,
    record,
    store_module,
)

controller_module = importlib.import_module(f"{TEST_PACKAGE}.close_controller")


def client():
    return types.SimpleNamespace(
        tokens=types.SimpleNamespace(session_id=SESSION_ID, customer_id=CUSTOMER_ID),
        environment="development",
        async_close_valve=AsyncMock(return_value=command()),
        async_open_valve=AsyncMock(return_value=command()),
        async_get_command=AsyncMock(return_value=command("confirmed")),
        async_get_command_by_key=AsyncMock(return_value=command("confirmed")),
    )


def controller(backend, api_client=None, *, hass=None):
    return controller_module.MedusaCloseController(
        api_client or client(), make_store(backend, hass=hass)
    )


class CloseControllerTests(unittest.IsolatedAsyncioTestCase):
    async def test_reauth_recovers_exact_command_id_and_preserves_open_direction(self):
        backend = MemoryStorage()
        original = record(action="open")
        store = make_store(backend)
        await store.async_reserve(DEVICE_ID, original)
        await store.async_put(
            DEVICE_ID, {**original, "command_id": COMMAND_ID, "state": "queued"}
        )
        recovered = controller(backend)
        recovered.client.tokens.session_id = OTHER_KEY
        self.assertTrue((await recovered.async_reconcile(DEVICE_ID)).is_confirmed)
        recovered.client.async_get_command.assert_awaited_once_with(
            COMMAND_ID,
            device_id=DEVICE_ID,
            expected_customer_id=CUSTOMER_ID,
            expected_environment="development",
        )
        recovered.client.async_get_command_by_key.assert_not_awaited()
        recovered.client.async_open_valve.assert_not_awaited()
        recovered.client.async_close_valve.assert_not_awaited()
        self.assertEqual(recovered.action(DEVICE_ID), "open")
        self.assertEqual(backend.data["records"][DEVICE_ID]["session_id"], SESSION_ID)

    async def test_recovery_requires_verified_same_customer_and_environment(self):
        for mismatch in (
            "other_customer",
            "missing_customer",
            "other_environment",
            "missing_environment",
            "invalid_envelope",
        ):
            with self.subTest(mismatch=mismatch):
                backend = MemoryStorage()
                await make_store(backend).async_reserve(DEVICE_ID, record())
                recovered = controller(backend)
                recovered.client.tokens.session_id = OTHER_KEY
                if mismatch == "other_customer":
                    recovered.client.tokens.customer_id = OTHER_DEVICE
                elif mismatch == "missing_customer":
                    del recovered.client.tokens.customer_id
                elif mismatch == "other_environment":
                    recovered.client.environment = "production"
                elif mismatch == "missing_environment":
                    del recovered.client.environment
                else:
                    del backend.data["identity"]["customer_id"]
                with self.assertRaises(api.MedusaApiError):
                    await recovered.async_reconcile(DEVICE_ID)
                recovered.client.async_get_command_by_key.assert_not_awaited()
                recovered.client.async_get_command.assert_not_awaited()
                recovered.client.async_open_valve.assert_not_awaited()
                recovered.client.async_close_valve.assert_not_awaited()
                self.assertEqual(backend.data["records"][DEVICE_ID], record())

    async def test_identity_change_while_recovery_get_runs_cannot_confirm_journal(self):
        for mismatch in ("customer", "environment"):
            with self.subTest(mismatch=mismatch):
                backend = MemoryStorage()
                await make_store(backend).async_reserve(DEVICE_ID, record())
                recovered = controller(backend)
                recovered.client.tokens.session_id = OTHER_KEY

                async def lookup(
                    *_args, _mismatch=mismatch, _recovered=recovered, **_kwargs
                ):
                    if _mismatch == "customer":
                        _recovered.client.tokens.customer_id = OTHER_DEVICE
                    else:
                        _recovered.client.environment = "production"
                    return command("confirmed")

                recovered.client.async_get_command_by_key.side_effect = lookup
                with self.assertRaises(api.MedusaCommandOutcomeUnknownError) as raised:
                    await recovered.async_reconcile(DEVICE_ID)
                self.assertEqual(
                    raised.exception.diagnostic_code, "recovery_identity_mismatch"
                )
                self.assertEqual(backend.data["records"][DEVICE_ID], record())
                self.assertEqual(recovered.state(DEVICE_ID), "unknown")
                recovered.client.async_open_valve.assert_not_awaited()
                recovered.client.async_close_valve.assert_not_awaited()

    async def test_uncertain_or_missing_recovery_after_reauth_never_unlocks_reverse(
        self,
    ):
        for outcome in ("unknown", "timed-out", "not_found"):
            with self.subTest(outcome=outcome):
                backend = MemoryStorage()
                original = record(action="open")
                await make_store(backend).async_reserve(DEVICE_ID, original)
                recovered = controller(backend)
                recovered.client.tokens.session_id = OTHER_KEY
                if outcome == "not_found":
                    recovered.client.async_get_command_by_key.side_effect = (
                        api.MedusaCommandNotFoundError("not found", http_status=404)
                    )
                    with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
                        await recovered.async_reconcile(DEVICE_ID)
                else:
                    recovered.client.async_get_command_by_key.return_value = command(
                        outcome
                    )
                    self.assertEqual(
                        (await recovered.async_reconcile(DEVICE_ID)).state, outcome
                    )
                with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
                    await recovered.async_close(DEVICE_ID, poll_attempts=0)
                recovered.client.async_open_valve.assert_not_awaited()
                recovered.client.async_close_valve.assert_not_awaited()
                self.assertEqual(backend.data["records"][DEVICE_ID]["key"], KEY)
                self.assertEqual(recovered.action(DEVICE_ID), "open")

    async def test_cancelled_open_reservation_never_posts_and_retains_direction(self):
        backend = MemoryStorage()
        backend.block_saves.add(1)
        valve = controller(backend)
        task = asyncio.create_task(valve.async_open(DEVICE_ID, poll_attempts=0))
        await asyncio.wait_for(backend.save_entered.wait(), 1)
        task.cancel()
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        backend.save_release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(backend.data["records"][DEVICE_ID]["action"], "open")
        self.assertEqual(backend.data["records"][DEVICE_ID]["state"], "unknown")
        valve.client.async_open_valve.assert_not_awaited()
        valve.client.async_close_valve.assert_not_awaited()
        restarted = controller(backend)
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await restarted.async_close(DEVICE_ID, poll_attempts=0)
        restarted.client.async_close_valve.assert_not_awaited()

    async def test_different_devices_have_independent_directional_operation_locks(self):
        backend = MemoryStorage()
        hass = types.SimpleNamespace(data={})
        first, second = controller(backend, hass=hass), controller(backend, hass=hass)
        entered, release = asyncio.Event(), asyncio.Event()

        async def opening(*args, **kwargs):
            entered.set()
            await release.wait()
            return command()

        first.client.async_open_valve.side_effect = opening
        second.client.async_close_valve.return_value = command(device_id=OTHER_DEVICE)
        task = asyncio.create_task(first.async_open(DEVICE_ID, poll_attempts=0))
        await asyncio.wait_for(entered.wait(), 1)
        await second.async_close(OTHER_DEVICE, poll_attempts=0)
        second.client.async_close_valve.assert_awaited_once()
        release.set()
        await task
        first.client.async_open_valve.assert_awaited_once()

    async def test_legacy_unknown_close_blocks_open_after_reload_without_any_post(self):
        backend = MemoryStorage()
        await make_store(backend).async_reserve(DEVICE_ID, record())
        close = controller(backend)
        await close.async_load()
        self.assertEqual(close.action(DEVICE_ID), "close")
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await close.async_open(DEVICE_ID, poll_attempts=0)
        close.client.async_close_valve.assert_not_awaited()
        close.client.async_open_valve.assert_not_awaited()
        close.client.async_get_command_by_key.assert_not_awaited()

    async def test_explicit_open_persists_direction_and_blocks_reverse_until_resolved(
        self,
    ):
        backend = MemoryStorage()
        close = controller(backend)
        await close.async_open(DEVICE_ID, poll_attempts=0)
        self.assertEqual(backend.data["records"][DEVICE_ID]["action"], "open")
        key = backend.data["records"][DEVICE_ID]["key"]
        restarted = controller(backend, close.client)
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await restarted.async_close(DEVICE_ID, poll_attempts=0)
        self.assertTrue((await restarted.async_reconcile(DEVICE_ID)).is_confirmed)
        self.assertEqual(restarted.action(DEVICE_ID), "open")
        close.client.async_open_valve.assert_awaited_once()
        close.client.async_close_valve.assert_not_awaited()
        await restarted.async_close(DEVICE_ID, poll_attempts=0)
        self.assertEqual(restarted.action(DEVICE_ID), "close")
        self.assertNotEqual(backend.data["records"][DEVICE_ID]["key"], key)
        close.client.async_close_valve.assert_awaited_once()

    async def test_parallel_open_and_close_share_one_device_lock(self):
        backend = MemoryStorage()
        hass = types.SimpleNamespace(data={})
        first, second = controller(backend, hass=hass), controller(backend, hass=hass)
        entered, release = asyncio.Event(), asyncio.Event()

        async def submit(*args, **kwargs):
            entered.set()
            await release.wait()
            return command()

        first.client.async_open_valve.side_effect = submit
        action = asyncio.create_task(first.async_open(DEVICE_ID, poll_attempts=0))
        await asyncio.wait_for(entered.wait(), 1)
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await second.async_close(DEVICE_ID, poll_attempts=0)
        release.set()
        await action
        first.client.async_open_valve.assert_awaited_once()
        second.client.async_close_valve.assert_not_awaited()

    async def test_background_polling_handoff_keeps_one_post_and_durable_journal(self):
        backend = MemoryStorage()
        close = controller(backend)
        result = await close.async_close(DEVICE_ID, poll_attempts=0)
        self.assertEqual(result.state, "queued")
        self.assertEqual(close.state(DEVICE_ID), "queued")
        self.assertEqual(backend.data["records"][DEVICE_ID]["command_id"], COMMAND_ID)
        close.client.async_close_valve.assert_awaited_once()
        close.client.async_get_command.assert_not_awaited()
        close.client.async_get_command_by_key.assert_not_awaited()
        # A second caller reconciles the journal; it cannot repeat that POST.
        self.assertTrue(
            (await close.async_close(DEVICE_ID, poll_attempts=0)).is_confirmed
        )
        close.client.async_close_valve.assert_awaited_once()
        close.client.async_get_command.assert_awaited_once()

    async def test_reloading_history_discovers_another_controllers_pending_action(self):
        backend = MemoryStorage()
        first = controller(backend)
        await first.async_load()
        self.assertEqual(first.state(DEVICE_ID), "idle")
        other_store = make_store(backend)
        await other_store.async_reserve(DEVICE_ID, record())
        await other_store.async_put(
            DEVICE_ID, record(command_id=COMMAND_ID, state="queued")
        )
        await first.async_load()
        self.assertEqual(first.state(DEVICE_ID), "queued")
        await first.async_reconcile(DEVICE_ID)
        self.assertEqual(first.state(DEVICE_ID), "confirmed")
        first.client.async_close_valve.assert_not_awaited()

    async def test_real_missing_or_malformed_file_keeps_loaded_pending_state(self):
        for failure in ("missing", "corrupt", "missing_record"):
            with self.subTest(failure=failure), TemporaryDirectory() as directory:
                store, storage, _hass = make_file_store(directory)
                await store.async_reserve(DEVICE_ID, record())
                close = controller_module.MedusaCloseController(client(), store)
                await close.async_load()
                target = Path(storage.path)
                if failure == "missing":
                    await asyncio.to_thread(target.unlink)
                elif failure == "corrupt":
                    await asyncio.to_thread(
                        target.write_text, '{"secret-file-content":', encoding="utf-8"
                    )
                else:
                    wrapper = json.loads(
                        await asyncio.to_thread(target.read_text, encoding="utf-8")
                    )
                    wrapper["data"]["records"] = {}
                    await asyncio.to_thread(
                        target.write_text, json.dumps(wrapper), encoding="utf-8"
                    )
                with self.assertRaises(store_module.MedusaCommandStoreError):
                    await close.async_load()
                self.assertEqual(close.state(DEVICE_ID), "unknown")
                with self.assertRaises(store_module.MedusaCommandStoreError):
                    await close.async_close(DEVICE_ID, poll_interval=0)
                close.client.async_close_valve.assert_not_awaited()

    async def test_reload_cannot_promote_unpersisted_confirmation_in_memory(self):
        backend = MemoryStorage()
        close = controller(backend)
        close.client.async_close_valve.return_value = command("confirmed")
        backend.fail_saves.add(2)
        with self.assertRaises(store_module.MedusaCommandStoreError):
            await close.async_close(DEVICE_ID, poll_interval=0)
        backend.data["records"][DEVICE_ID].update(
            command_id=COMMAND_ID,
            state="confirmed",
            confirmed_at=command("confirmed").confirmed_at.isoformat(),
        )
        await close.async_load()
        self.assertEqual(close.state(DEVICE_ID), "unknown")
        self.assertTrue(
            (await close.async_close(DEVICE_ID, poll_interval=0)).is_confirmed
        )
        close.client.async_close_valve.assert_awaited_once()

    async def test_verified_journal_precedes_the_only_close_post(self):
        backend = MemoryStorage()
        api_client = client()

        async def submit(device_id, *, idempotency_key):
            saved = backend.data["records"][device_id]
            self.assertEqual(saved["key"], idempotency_key)
            self.assertEqual(saved["state"], "unknown")
            self.assertIsNone(saved["command_id"])
            self.assertEqual(saved["session_id"], SESSION_ID)
            return command()

        api_client.async_close_valve.side_effect = submit
        close = controller(backend, api_client)
        result = await close.async_close(DEVICE_ID, poll_interval=0)
        self.assertTrue(result.is_confirmed)
        self.assertEqual(close.state(DEVICE_ID), "confirmed")
        self.assertIsNotNone(backend.data["records"][DEVICE_ID]["confirmed_at"])
        api_client.async_close_valve.assert_awaited_once()
        api_client.async_get_command.assert_awaited_once_with(
            COMMAND_ID,
            device_id=DEVICE_ID,
            expected_customer_id=CUSTOMER_ID,
            expected_environment="development",
        )

    async def test_failed_initial_persist_never_sends_and_stays_uncertain_in_memory(
        self,
    ):
        backend = MemoryStorage()
        backend.fail_saves.add(1)
        close = controller(backend)
        with self.assertRaises(store_module.MedusaCommandStoreError):
            await close.async_close(DEVICE_ID, poll_interval=0)
        self.assertEqual(close.state(DEVICE_ID), "unknown")
        close.client.async_close_valve.assert_not_awaited()
        close.client.async_get_command_by_key.side_effect = (
            api.MedusaCommandNotFoundError("not found")
        )
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await close.async_close(DEVICE_ID, poll_interval=0)
        close.client.async_close_valve.assert_not_awaited()

    async def test_failed_confirmed_persist_cannot_unlock_a_new_post(self):
        backend = MemoryStorage()
        backend.fail_saves.add(2)
        close = controller(backend)
        close.client.async_close_valve.return_value = command("confirmed")
        with self.assertRaises(store_module.MedusaCommandStoreError):
            await close.async_close(DEVICE_ID, poll_interval=0)
        self.assertEqual(close.state(DEVICE_ID), "unknown")
        recovered = await close.async_close(DEVICE_ID, poll_interval=0)
        self.assertTrue(recovered.is_confirmed)
        close.client.async_close_valve.assert_awaited_once()
        close.client.async_get_command.assert_awaited_once()

    async def test_timeout_then_restart_recovers_same_key_without_a_post(self):
        backend = MemoryStorage()
        original = controller(backend)
        original.client.async_close_valve.side_effect = (
            api.MedusaCommandOutcomeUnknownError("timeout")
        )
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await original.async_close(DEVICE_ID, poll_interval=0)
        original_key = backend.data["records"][DEVICE_ID]["key"]
        restarted = controller(backend)
        self.assertTrue(
            (await restarted.async_close(DEVICE_ID, poll_interval=0)).is_confirmed
        )
        restarted.client.async_close_valve.assert_not_awaited()
        restarted.client.async_get_command_by_key.assert_awaited_once_with(
            DEVICE_ID,
            idempotency_key=original_key,
            expected_customer_id=CUSTOMER_ID,
            expected_environment="development",
        )

    async def test_missing_lookup_never_resubmits_even_after_restart(self):
        backend = MemoryStorage()
        await make_store(backend).async_reserve(DEVICE_ID, record())
        for _attempt in range(2):
            close = controller(backend)
            close.client.async_get_command_by_key.side_effect = (
                api.MedusaCommandNotFoundError("PRIVATE response", http_status=404)
            )
            with self.assertRaises(api.MedusaCommandOutcomeUnknownError) as raised:
                await close.async_close(DEVICE_ID, poll_interval=0)
            self.assertEqual(
                api.command_diagnostic(raised.exception), ("command_not_found", 404)
            )
            self.assertNotIn("PRIVATE", str(raised.exception))
            close.client.async_close_valve.assert_not_awaited()
            self.assertEqual(backend.data["records"][DEVICE_ID]["key"], KEY)

    async def test_unknown_and_timed_out_remain_locked_across_repeated_intents(self):
        for state in ("unknown", "timed-out"):
            with self.subTest(state=state):
                backend = MemoryStorage()
                close = controller(backend)
                close.client.async_close_valve.return_value = command(state)
                close.client.async_get_command.return_value = command(state)
                first = await close.async_close(DEVICE_ID, poll_interval=0)
                self.assertEqual(first.state, state)
                key = backend.data["records"][DEVICE_ID]["key"]
                self.assertEqual(
                    (await close.async_close(DEVICE_ID, poll_interval=0)).state, state
                )
                close.client.async_close_valve.assert_awaited_once()
                self.assertEqual(backend.data["records"][DEVICE_ID]["key"], key)

    async def test_rejected_requires_a_separate_explicit_new_intention(self):
        backend = MemoryStorage()
        await make_store(backend).async_reserve(DEVICE_ID, record())
        close = controller(backend)
        close.client.async_get_command_by_key.return_value = command("rejected")
        self.assertEqual(
            (await close.async_close(DEVICE_ID, poll_interval=0)).state, "rejected"
        )
        close.client.async_close_valve.assert_not_awaited()
        self.assertTrue(
            (await close.async_close(DEVICE_ID, poll_interval=0)).is_confirmed
        )
        close.client.async_close_valve.assert_awaited_once()
        self.assertNotEqual(backend.data["records"][DEVICE_ID]["key"], KEY)

    async def test_same_customer_reauth_reads_exact_old_key_without_resubmission(self):
        backend = MemoryStorage()
        await make_store(backend).async_reserve(DEVICE_ID, record())
        close = controller(backend)
        close.client.tokens.session_id = OTHER_KEY
        self.assertTrue(
            (await close.async_close(DEVICE_ID, poll_interval=0)).is_confirmed
        )
        close.client.async_close_valve.assert_not_awaited()
        close.client.async_open_valve.assert_not_awaited()
        close.client.async_get_command_by_key.assert_awaited_once_with(
            DEVICE_ID,
            idempotency_key=KEY,
            expected_customer_id=CUSTOMER_ID,
            expected_environment="development",
        )
        close.client.async_get_command.assert_not_awaited()
        self.assertEqual(backend.data["records"][DEVICE_ID]["session_id"], SESSION_ID)
        self.assertEqual(backend.data["records"][DEVICE_ID]["key"], KEY)
        self.assertEqual(close.action(DEVICE_ID), "close")

    async def test_session_change_during_persist_prevents_submission(self):
        backend = MemoryStorage()
        backend.block_saves.add(1)
        close = controller(backend)
        action = asyncio.create_task(close.async_close(DEVICE_ID, poll_interval=0))
        await asyncio.wait_for(backend.save_entered.wait(), 1)
        close.client.tokens.session_id = OTHER_KEY
        backend.save_release.set()
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await action
        close.client.async_close_valve.assert_not_awaited()

    async def test_cancellation_during_reservation_holds_lock_and_never_posts(self):
        backend = MemoryStorage()
        backend.block_saves.add(1)
        hass = types.SimpleNamespace(data={})
        first, second = controller(backend, hass=hass), controller(backend, hass=hass)
        action = asyncio.create_task(first.async_close(DEVICE_ID, poll_interval=0))
        await asyncio.wait_for(backend.save_entered.wait(), 1)
        action.cancel()
        await asyncio.sleep(0)
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await second.async_close(DEVICE_ID, poll_interval=0)
        backend.save_release.set()
        with self.assertRaises(asyncio.CancelledError):
            await action
        first.client.async_close_valve.assert_not_awaited()
        second.client.async_close_valve.assert_not_awaited()
        self.assertEqual(backend.data["records"][DEVICE_ID]["state"], "unknown")

    async def test_cancelled_post_retains_intention_for_read_only_recovery(self):
        backend = MemoryStorage()
        close = controller(backend)
        entered = asyncio.Event()

        async def submit(*_args, **_kwargs):
            entered.set()
            await asyncio.Event().wait()

        close.client.async_close_valve.side_effect = submit
        action = asyncio.create_task(close.async_close(DEVICE_ID, poll_interval=0))
        await asyncio.wait_for(entered.wait(), 1)
        action.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await action
        self.assertEqual(close.state(DEVICE_ID), "unknown")
        result = await close.async_close(DEVICE_ID, poll_interval=0)
        self.assertTrue(result.is_confirmed)
        close.client.async_close_valve.assert_awaited_once()

    async def test_two_controllers_cannot_submit_concurrent_intents(self):
        backend = MemoryStorage()
        hass = types.SimpleNamespace(data={})
        first, second = controller(backend, hass=hass), controller(backend, hass=hass)
        entered, release = asyncio.Event(), asyncio.Event()

        async def submit(*_args, **_kwargs):
            entered.set()
            await release.wait()
            return command("confirmed")

        first.client.async_close_valve.side_effect = submit
        await second.async_load()  # A stale empty cache must not grant permission.
        action = asyncio.create_task(first.async_close(DEVICE_ID, poll_interval=0))
        await asyncio.wait_for(entered.wait(), 1)
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await second.async_close(DEVICE_ID, poll_interval=0)
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError):
            await second.async_reconcile(DEVICE_ID)
        release.set()
        await action
        first.client.async_close_valve.assert_awaited_once()
        second.client.async_close_valve.assert_not_awaited()

    async def test_stale_empty_cache_reloads_new_unresolved_history(self):
        backend = MemoryStorage()
        close = controller(backend)
        await close.async_load()
        await make_store(backend).async_reserve(DEVICE_ID, record())
        await close.async_close(DEVICE_ID, poll_interval=0)
        close.client.async_close_valve.assert_not_awaited()
        close.client.async_get_command_by_key.assert_awaited_once_with(
            DEVICE_ID,
            idempotency_key=KEY,
            expected_customer_id=CUSTOMER_ID,
            expected_environment="development",
        )

    async def test_command_identity_mismatch_preserves_original_intention(self):
        backend = MemoryStorage()
        close = controller(backend)
        close.client.async_close_valve.return_value = command(device_id=OTHER_DEVICE)
        with self.assertRaises(api.MedusaCommandOutcomeUnknownError) as raised:
            await close.async_close(DEVICE_ID, poll_interval=0)
        self.assertEqual(raised.exception.diagnostic_code, "command_response_invalid")
        self.assertEqual(close.state(DEVICE_ID), "unknown")
        self.assertIsNone(backend.data["records"][DEVICE_ID]["command_id"])

    async def test_queued_polling_is_bounded_and_never_posts_again(self):
        backend = MemoryStorage()
        close = controller(backend)
        close.client.async_get_command.return_value = command("delivered")
        result = await close.async_close(DEVICE_ID, poll_interval=0)
        self.assertEqual(result.state, "delivered")
        self.assertFalse(result.is_confirmed)
        self.assertEqual(close.client.async_get_command.await_count, 3)
        close.client.async_close_valve.assert_awaited_once()

    async def test_journal_load_failure_prevents_any_network_call(self):
        backend = MemoryStorage()
        backend.fail_load = True
        close = controller(backend)
        with self.assertRaises(store_module.MedusaCommandStoreError):
            await close.async_close(DEVICE_ID, poll_interval=0)
        close.client.async_close_valve.assert_not_awaited()
        close.client.async_get_command.assert_not_awaited()
        self.assertFalse(close.loaded)


if __name__ == "__main__":
    unittest.main()
