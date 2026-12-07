"""Durable renewal recovery never reactivates an old token generation."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import time
import types
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from session_store_stub import MemoryStore

TEST_PACKAGE = "medusa_refresh_store_under_test"
ATTEMPT_ID = "11111111-1111-4111-8111-111111111111"
OTHER_ATTEMPT_ID = "22222222-2222-4222-8222-222222222222"
package = sys.modules.setdefault(TEST_PACKAGE, types.ModuleType(TEST_PACKAGE))
package.__path__ = [
    str(Path(__file__).parents[1] / "custom_components" / "medusa_protect")
]


class ApiError(Exception):
    """Isolate storage from the API transport and Home Assistant runtime."""


class AuthenticationError(ApiError):
    """Recovery state cannot establish a trusted session."""


api_stub = types.ModuleType(f"{TEST_PACKAGE}.api")
api_stub.MedusaApiError = ApiError
api_stub.MedusaAuthenticationError = AuthenticationError
storage_stub = types.ModuleType("homeassistant.helpers.storage")
storage_stub.Store = MemoryStore
with patch.dict(
    sys.modules,
    {api_stub.__name__: api_stub, storage_stub.__name__: storage_stub},
):
    module = importlib.import_module(f"{TEST_PACKAGE}.session_store")
    models = importlib.import_module(f"{TEST_PACKAGE}.models")
    renewal = importlib.import_module(f"{TEST_PACKAGE}.refresh_models")


def make_tokens(**changes):
    return models.MedusaTokens(
        **{
            "access_token": "test-access-1",
            "access_token_expires_at": time.time() + 900,
            "refresh_token": "test-refresh-1",
            "session_id": "synthetic-session",
            "customer_id": "synthetic-customer",
            "refresh_token_expires_at": time.time() + 172800,
            "scopes": (
                "customer:profile:read",
                "customer:devices:read",
                "customer:consumption:read",
                "customer:valve:close",
            ),
            **changes,
        }
    )


def make_attempt(tokens, **changes):
    now = time.time()
    return renewal.MedusaRefreshAttempt(
        **{
            "tokens": tokens,
            "idempotency_key": ATTEMPT_ID,
            "started_at": now,
            "recovery_expires_at": min(now + 86400, tokens.refresh_token_expires_at),
            **changes,
        }
    )


def make_store(hass, **changes):
    return module.MedusaSessionStore(
        hass,
        "synthetic-entry",
        **{
            "environment": "production",
            "customer_id": "synthetic-customer",
            "device_id": "synthetic-installation",
            **changes,
        },
    )


class RefreshStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hass = types.SimpleNamespace(data={})
        self.store = make_store(self.hass)
        self.tokens = make_tokens()
        await self.store.async_load(self.tokens)
        self.attempt = make_attempt(self.tokens)
        self.key = "medusa_protect.session.synthetic-entry"

    def saved(self):
        return deepcopy(self.hass.session_storage[self.key])

    def rotated(self, **changes):
        return replace(
            self.tokens,
            **{
                "access_token": "test-access-2",
                "refresh_token": "test-refresh-2",
                "access_token_expires_at": time.time() + 900,
                **changes,
            },
        )

    async def test_pending_survives_restart_without_using_config_entry_fallback(self):
        await self.store.async_save_refresh_attempt(self.attempt)
        disk = self.saved()
        self.assertEqual(disk["state"], "refresh_pending")
        self.assertIsNone(disk["tokens"])
        # A JSON roundtrip catches tuple/list mismatches in HA Store read-back.
        self.hass.session_storage[self.key] = json.loads(json.dumps(disk))
        restarted = make_store(self.hass)
        loaded = await restarted.async_load(self.tokens)
        self.assertIsInstance(loaded, renewal.MedusaRefreshAttempt)
        self.assertEqual(loaded, self.attempt)
        self.assertNotIsInstance(loaded, models.MedusaTokens)
        self.assertNotIn(self.attempt.idempotency_key, repr(loaded))
        self.assertNotIn(self.tokens.refresh_token, repr(loaded))

    async def test_completion_atomically_removes_pending_and_stale_mirror(self):
        await self.store.async_save_refresh_attempt(self.attempt)
        new_tokens = self.rotated()
        await self.store.async_save(new_tokens)
        self.assertEqual(self.saved()["state"], "active")
        self.assertNotIn("refresh_attempt", self.saved())
        self.assertEqual(
            await make_store(self.hass).async_load(self.tokens), new_tokens
        )

    async def test_pending_old_pair_cannot_be_activated(self):
        await self.store.async_save_refresh_attempt(self.attempt)
        disk = self.saved()
        for tokens in (
            self.tokens,
            self.rotated(access_token=self.tokens.access_token),
            self.rotated(refresh_token=self.tokens.refresh_token),
        ):
            with self.subTest(tokens=tokens.access_token):
                with self.assertRaises(AuthenticationError):
                    await self.store.async_save(tokens)
                self.assertEqual(self.saved(), disk)

    async def test_same_attempt_is_idempotent_but_cannot_extend_or_replace_it(self):
        await self.store.async_save_refresh_attempt(self.attempt)
        disk = self.saved()
        await self.store.async_save_refresh_attempt(self.attempt)
        self.assertEqual(self.saved(), disk)
        for changed in (
            replace(self.attempt, idempotency_key=OTHER_ATTEMPT_ID),
            replace(self.attempt, started_at=self.attempt.started_at - 10),
            replace(
                self.attempt,
                recovery_expires_at=self.attempt.recovery_expires_at - 10,
            ),
        ):
            with self.assertRaises(AuthenticationError):
                await self.store.async_save_refresh_attempt(changed)
            self.assertEqual(self.saved(), disk)

    async def test_pending_requires_current_active_generation(self):
        before = self.saved()
        for tokens in (
            self.rotated(),
            replace(self.tokens, session_id="foreign-session"),
            replace(self.tokens, customer_id="foreign-customer"),
            replace(self.tokens, refresh_token_expires_at=time.time() + 50000),
            replace(self.tokens, scopes=()),
            replace(
                self.tokens,
                access_token_expires_at=self.tokens.access_token_expires_at + 100,
            ),
        ):
            with self.assertRaises(AuthenticationError):
                await self.store.async_save_refresh_attempt(make_attempt(tokens))
            self.assertEqual(self.saved(), before)
        await self.store.async_save(None)
        with self.assertRaises(AuthenticationError):
            await self.store.async_save_refresh_attempt(self.attempt)

    async def test_locally_expired_access_marker_does_not_change_generation(self):
        expired = replace(self.tokens, access_token_expires_at=0)
        pending = make_attempt(expired)
        await self.store.async_save_refresh_attempt(pending)
        self.assertEqual(await make_store(self.hass).async_load(), pending)

    async def test_proven_unsent_legacy_refresh_can_restore_expired_pair(self):
        await self.store.async_save(None)
        expired = replace(self.tokens, access_token_expires_at=0)
        await self.store.async_save(expired)
        self.assertEqual(await make_store(self.hass).async_load(), expired)

    async def test_invalid_key_window_or_time_is_never_saved(self):
        before = self.saved()
        for changes in (
            {"idempotency_key": "not-a-uuid"},
            {"idempotency_key": ATTEMPT_ID.replace("-", "")},
            {"idempotency_key": ATTEMPT_ID.replace("-4111-", "-1111-")},
            {"idempotency_key": None},
            {"started_at": True},
            {"started_at": float("nan")},
            {"started_at": time.time() + 60},
            {"recovery_expires_at": time.time() - 1},
            {"recovery_expires_at": float("inf")},
            {"recovery_expires_at": self.attempt.started_at + 86401},
            {"recovery_expires_at": "later"},
            {"retry_not_before": True},
            {"retry_not_before": float("inf")},
            {"retry_not_before": float("nan")},
            {"retry_not_before": -1},
            {"retry_not_before": "later"},
            {"retry_not_before": self.attempt.recovery_expires_at + 1},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(AuthenticationError):
                    await self.store.async_save_refresh_attempt(
                        replace(self.attempt, **changes)
                    )
                self.assertEqual(self.saved(), before)
        short_tokens = replace(self.tokens, refresh_token_expires_at=time.time() + 5)
        with self.assertRaises(AuthenticationError):
            await self.store.async_save_refresh_attempt(
                replace(self.attempt, tokens=short_tokens)
            )

    async def test_expired_pending_and_corrupt_state_never_fall_back_to_old_entry(self):
        await self.store.async_save_refresh_attempt(self.attempt)
        valid = self.saved()
        corruptions = (
            lambda record: record.update(tokens=record["refresh_attempt"]["tokens"]),
            lambda record: record.update(session_id="foreign-session"),
            lambda record: record["refresh_attempt"].update(extra=True),
            lambda record: record["refresh_attempt"].update(
                recovery_expires_at=time.time() - 1
            ),
            lambda record: record["refresh_attempt"]["tokens"].update(
                customer_id="foreign-customer"
            ),
            lambda record: record["refresh_attempt"]["tokens"].update(
                scopes=["admin:anything"]
            ),
        )
        for corrupt in corruptions:
            self.hass.session_storage[self.key] = deepcopy(valid)
            corrupt(self.hass.session_storage[self.key])
            with self.assertRaises(AuthenticationError):
                await make_store(self.hass).async_load(self.tokens)

    async def test_pending_bound_to_environment_customer_and_installation(self):
        await self.store.async_save_refresh_attempt(self.attempt)
        for changes in (
            {"environment": "development"},
            {"customer_id": "another-customer"},
            {"device_id": "another-installation"},
        ):
            with self.assertRaises(AuthenticationError):
                await make_store(self.hass, **changes).async_load(self.tokens)

    async def test_unconfirmed_pending_write_does_not_grant_recovery(self):
        before = self.saved()
        for fault in ("fail_session_save", "skip_session_save"):
            setattr(self.hass, fault, True)
            with self.assertRaises(module.MedusaSessionStoreError):
                await self.store.async_save_refresh_attempt(self.attempt)
            self.assertEqual(self.saved(), before)
            setattr(self.hass, fault, False)

    async def test_failed_completion_preserves_exact_pending_for_retry(self):
        await self.store.async_save_refresh_attempt(self.attempt)
        pending = self.saved()
        self.hass.fail_session_save = True
        with self.assertRaises(module.MedusaSessionStoreError):
            await self.store.async_save(self.rotated())
        self.assertEqual(self.saved(), pending)
        self.hass.fail_session_save = False
        self.assertEqual(await make_store(self.hass).async_load(), self.attempt)

    async def test_committed_pending_with_failed_readback_requires_same_attempt(self):
        original_load = MemoryStore.async_load
        loads = 0

        async def fail_readback(store):
            nonlocal loads
            loads += 1
            if loads == 2:
                raise OSError("private storage details")
            return await original_load(store)

        with patch.object(MemoryStore, "async_load", new=fail_readback):
            with self.assertRaises(module.MedusaSessionStoreError):
                await self.store.async_save_refresh_attempt(self.attempt)
        committed = self.saved()
        with self.assertRaises(AuthenticationError):
            await self.store.async_save_refresh_attempt(
                make_attempt(self.tokens, idempotency_key=OTHER_ATTEMPT_ID)
            )
        self.assertEqual(self.saved(), committed)
        await self.store.async_save_refresh_attempt(self.attempt)
        self.assertEqual(self.saved(), committed)
        await self.store.async_save(self.rotated())
        self.assertEqual(self.saved()["state"], "active")

    async def test_committed_result_with_failed_readback_can_be_confirmed_once(self):
        await self.store.async_save_refresh_attempt(self.attempt)
        new_tokens = self.rotated()
        original_load = MemoryStore.async_load
        loads = 0

        async def fail_readback(store):
            nonlocal loads
            loads += 1
            if loads == 2:
                raise OSError("private storage details")
            return await original_load(store)

        with patch.object(MemoryStore, "async_load", new=fail_readback):
            with self.assertRaises(module.MedusaSessionStoreError):
                await self.store.async_save(new_tokens)
        committed = self.saved()
        self.assertEqual(committed["state"], "active")
        await self.store.async_save(new_tokens)
        self.assertEqual(self.saved(), committed)
        self.assertEqual(await make_store(self.hass).async_load(), new_tokens)

    async def test_old_instance_cannot_overwrite_recovered_or_new_pending_generation(
        self,
    ):
        await self.store.async_save_refresh_attempt(self.attempt)
        restarting = make_store(self.hass)
        self.assertEqual(await restarting.async_load(), self.attempt)
        new_tokens = self.rotated()
        await restarting.async_save(new_tokens)
        newer = make_attempt(new_tokens, idempotency_key=OTHER_ATTEMPT_ID)
        await restarting.async_save_refresh_attempt(newer)
        disk = self.saved()
        for update in (None, new_tokens, self.tokens):
            with self.assertRaises(AuthenticationError):
                await self.store.async_save(update)
            self.assertEqual(self.saved(), disk)
        with self.assertRaises(AuthenticationError):
            await self.store.async_save_refresh_attempt(self.attempt)
        self.assertEqual(self.saved(), disk)

    async def test_server_cooldown_survives_restart_without_extending_recovery(self):
        await self.store.async_save_refresh_attempt(self.attempt)
        delayed = replace(self.attempt, retry_not_before=time.time() + 600)
        await self.store.async_save_refresh_attempt(delayed)
        restored = await make_store(self.hass).async_load()
        self.assertEqual(restored, delayed)
        self.assertEqual(restored.recovery_expires_at, self.attempt.recovery_expires_at)
        self.assertEqual(restored.idempotency_key, self.attempt.idempotency_key)
        self.assertEqual(restored.tokens, self.tokens)

    async def test_cooldown_only_increases_and_identical_update_is_idempotent(self):
        delayed = replace(self.attempt, retry_not_before=time.time() + 600)
        await self.store.async_save_refresh_attempt(delayed)
        before = self.saved()
        await self.store.async_save_refresh_attempt(delayed)
        self.assertEqual(self.saved(), before)
        for shorter in (
            self.attempt,
            replace(delayed, retry_not_before=time.time() + 5),
        ):
            with self.assertRaises(AuthenticationError):
                await self.store.async_save_refresh_attempt(shorter)
            self.assertEqual(self.saved(), before)
        longer = replace(delayed, retry_not_before=delayed.retry_not_before + 600)
        await self.store.async_save_refresh_attempt(longer)
        self.assertEqual(await make_store(self.hass).async_load(), longer)

    async def test_cooldown_readback_failure_reconfirms_exact_pending_identity(self):
        await self.store.async_save_refresh_attempt(self.attempt)
        delayed = replace(self.attempt, retry_not_before=time.time() + 600)
        original_load = MemoryStore.async_load
        loads = 0

        async def fail_readback(store):
            nonlocal loads
            loads += 1
            if loads == 2:
                raise OSError("private storage details")
            return await original_load(store)

        with patch.object(MemoryStore, "async_load", new=fail_readback):
            with self.assertRaises(module.MedusaSessionStoreError):
                await self.store.async_save_refresh_attempt(delayed)
        committed = self.saved()
        with self.assertRaises(AuthenticationError):
            await self.store.async_save_refresh_attempt(self.attempt)
        await self.store.async_save_refresh_attempt(delayed)
        self.assertEqual(self.saved(), committed)

    async def test_cooldown_cannot_restore_pending_over_uncertain_active_commit(self):
        await self.store.async_save_refresh_attempt(self.attempt)
        new_tokens = self.rotated()
        original_load = MemoryStore.async_load
        loads = 0

        async def fail_readback(store):
            nonlocal loads
            loads += 1
            if loads == 2:
                raise OSError("private storage details")
            return await original_load(store)

        with patch.object(MemoryStore, "async_load", new=fail_readback):
            with self.assertRaises(module.MedusaSessionStoreError):
                await self.store.async_save(new_tokens)
        committed = self.saved()
        with self.assertRaises(AuthenticationError):
            await self.store.async_save_refresh_attempt(
                replace(self.attempt, retry_not_before=time.time() + 600)
            )
        self.assertEqual(self.saved(), committed)
        await self.store.async_save(new_tokens)
        self.assertEqual(self.saved(), committed)
        self.assertEqual(await make_store(self.hass).async_load(), new_tokens)

    async def test_pending_without_cooldown_field_remains_compatible(self):
        await self.store.async_save_refresh_attempt(self.attempt)
        self.hass.session_storage[self.key]["refresh_attempt"].pop("retry_not_before")
        restored_store = make_store(self.hass)
        restored = await restored_store.async_load()
        self.assertEqual(restored, self.attempt)
        await restored_store.async_save_refresh_attempt(
            replace(restored, retry_not_before=time.time() + 600)
        )
        self.assertGreater(
            self.saved()["refresh_attempt"]["retry_not_before"], time.time()
        )

    async def test_new_login_blocks_pending_and_completed_old_callbacks(self):
        await self.store.async_save_refresh_attempt(self.attempt)
        new_login = make_tokens(
            session_id="new-login-session",
            access_token="new-login-access",
            refresh_token="new-login-refresh",
        )
        await make_store(self.hass).async_replace(new_login)
        disk = self.saved()
        for update in (None, self.rotated()):
            with self.assertRaises(AuthenticationError):
                await self.store.async_save(update)
        with self.assertRaises(AuthenticationError):
            await self.store.async_save_refresh_attempt(self.attempt)
        self.assertEqual(self.saved(), disk)

    async def test_cancelled_pending_write_finishes_before_following_tombstone(self):
        started, release = asyncio.Event(), asyncio.Event()
        original_save = MemoryStore.async_save

        async def delayed_save(store, data):
            if data["state"] == "refresh_pending":
                started.set()
                await release.wait()
            await original_save(store, data)

        with patch.object(MemoryStore, "async_save", new=delayed_save):
            writing = asyncio.create_task(
                self.store.async_save_refresh_attempt(self.attempt)
            )
            await started.wait()
            writing.cancel()
            await asyncio.sleep(0)
            clearing = asyncio.create_task(self.store.async_save(None))
            await asyncio.sleep(0)
            self.assertFalse(writing.done())
            self.assertFalse(clearing.done())
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await writing
            await clearing
        self.assertEqual(self.saved()["state"], "reauth_required")
        with self.assertRaises(AuthenticationError):
            await make_store(self.hass).async_load(self.tokens)

    async def test_cancelled_pending_write_alone_remains_recoverable_after_restart(
        self,
    ):
        original_save = MemoryStore.async_save
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed_save(store, data):
            entered.set()
            await release.wait()
            await original_save(store, data)

        with patch.object(MemoryStore, "async_save", new=delayed_save):
            task = asyncio.create_task(
                self.store.async_save_refresh_attempt(self.attempt)
            )
            await entered.wait()
            task.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(await make_store(self.hass).async_load(), self.attempt)

    async def test_concurrent_instances_cannot_replace_each_others_pending_attempt(
        self,
    ):
        other = make_store(self.hass)
        await other.async_load()
        result = await asyncio.gather(
            self.store.async_save_refresh_attempt(self.attempt),
            other.async_save_refresh_attempt(
                make_attempt(self.tokens, idempotency_key=OTHER_ATTEMPT_ID)
            ),
            return_exceptions=True,
        )
        self.assertEqual(sum(value is None for value in result), 1)
        self.assertEqual(
            sum(isinstance(value, AuthenticationError) for value in result), 1
        )
        self.assertEqual(await make_store(self.hass).async_load(), self.attempt)

    async def test_stale_callback_cannot_recreate_explicitly_removed_session(self):
        await self.store.async_save_refresh_attempt(self.attempt)
        await self.store.async_remove()
        with self.assertRaises(AuthenticationError):
            await self.store.async_save(self.rotated())
        self.assertNotIn(self.key, self.hass.session_storage)


if __name__ == "__main__":
    unittest.main()
