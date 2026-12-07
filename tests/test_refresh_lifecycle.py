"""Restart and config-entry boundaries for a recoverable session rotation."""

from __future__ import annotations

import time
import unittest
from copy import deepcopy
from dataclasses import replace
from unittest.mock import AsyncMock, patch

from test_init import (
    ConfigEntryAuthFailed,
    FakeApiClient,
    FakeCoordinator,
    FakeEntry,
    FakeHass,
    integration,
)


class RefreshLifecycleTests(unittest.IsolatedAsyncioTestCase):
    """The setup path must not reactivate an outstanding old token generation."""

    def setUp(self):
        FakeApiClient.instances.clear()
        FakeCoordinator.instances.clear()
        FakeCoordinator.first_refresh_error = None

    async def setup_account(self):
        hass, entry = FakeHass(), FakeEntry()
        entry.data["access_token_expires_at"] = time.time() + 60
        entry.data["refresh_token_expires_at"] = time.time() + 172800
        await integration.async_setup_entry(hass, entry)
        client = entry.runtime_data.client
        now = time.time()
        attempt = integration.MedusaRefreshAttempt(
            tokens=client.kwargs["tokens"],
            idempotency_key="11111111-1111-4111-8111-111111111111",
            started_at=now,
            recovery_expires_at=now + 86400,
        )
        return hass, entry, client, attempt

    async def test_pending_restart_keeps_attempt_and_clears_delayed_entry_tokens(self):
        hass, entry, client, attempt = await self.setup_account()
        old_mirror = deepcopy(entry.data)
        await client.kwargs["refresh_attempt_callback"](attempt)
        self.assertNotIn("access_token", entry.data)
        self.assertNotIn("refresh_token", entry.data)
        self.assertEqual(entry.data["session_storage_version"], 1)

        # Simulate a process restart before the delayed config-entry mirror saved.
        entry.data = old_mirror
        await integration.async_setup_entry(hass, entry)
        restored = entry.runtime_data.client
        self.assertIsNone(restored.kwargs["tokens"])
        self.assertEqual(restored.kwargs["pending_refresh"], attempt)
        self.assertNotIn("refresh_token", entry.data)
        loaded = await integration._session_store(hass, entry).async_load()
        self.assertEqual(loaded, attempt)

    async def test_successful_pending_commit_restores_only_rotated_pair(self):
        hass, entry, client, attempt = await self.setup_account()
        await client.kwargs["refresh_attempt_callback"](attempt)
        await integration.async_setup_entry(hass, entry)
        restored = entry.runtime_data.client
        rotated = replace(
            attempt.tokens,
            access_token="access-rotated",
            refresh_token="refresh-rotated",
            access_token_expires_at=time.time() + 900,
        )
        await restored.token_callback(rotated)
        loaded = await integration._session_store(hass, entry).async_load()
        self.assertEqual(loaded, rotated)
        self.assertEqual(entry.data["access_token"], "access-rotated")
        self.assertEqual(entry.data["refresh_token"], "refresh-rotated")
        self.assertNotIn("password", entry.data)

    async def test_failed_pending_write_does_not_clear_entry_mirror(self):
        _hass, entry, client, attempt = await self.setup_account()
        previous = deepcopy(entry.data)
        with patch.object(
            integration.MedusaSessionStore,
            "async_save_refresh_attempt",
            new=AsyncMock(side_effect=integration.MedusaSessionStoreError("failed")),
        ):
            with self.assertRaises(integration.MedusaSessionStoreError):
                await client.kwargs["refresh_attempt_callback"](attempt)
        self.assertEqual(entry.data, previous)

    async def test_startup_generation_race_retries_without_discarding_session(self):
        hass, entry, _client, _attempt = await self.setup_account()
        previous = deepcopy(entry.data)
        with patch.object(
            integration.MedusaSessionStore,
            "async_save",
            new=AsyncMock(side_effect=integration.MedusaAuthenticationError("changed")),
        ):
            with self.assertRaises(integration.ConfigEntryNotReady):
                await integration.async_setup_entry(hass, entry)
        self.assertEqual(entry.data, previous)

    async def test_foreign_pending_identity_is_rejected_before_store_write(self):
        _hass, entry, client, attempt = await self.setup_account()
        previous = deepcopy(entry.data)
        foreign = replace(attempt, tokens=replace(attempt.tokens, customer_id="other"))
        with patch.object(
            integration.MedusaSessionStore,
            "async_save_refresh_attempt",
            new=AsyncMock(),
        ) as write:
            with self.assertRaises(ConfigEntryAuthFailed):
                await client.kwargs["refresh_attempt_callback"](foreign)
        write.assert_not_awaited()
        self.assertEqual(entry.data, previous)

    async def test_explicit_removal_passes_pending_to_recovery_not_active_tokens(self):
        hass, entry, client, attempt = await self.setup_account()
        await client.kwargs["refresh_attempt_callback"](attempt)
        entry.runtime_data = None
        await integration.async_remove_entry(hass, entry)
        removal_client = FakeApiClient.instances[-1]
        self.assertIsNone(removal_client.kwargs["tokens"])
        self.assertEqual(removal_client.kwargs["pending_refresh"], attempt)
        removal_client.async_revoke_session.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
