"""Mock-only migration tests retaining legacy valve identity and history."""

from __future__ import annotations

import unittest
from dataclasses import replace
from unittest.mock import patch

import test_init as lifecycle


class ValveRegistryMigrationTests(unittest.IsolatedAsyncioTestCase):
    """Only enabled Medusa valves belonging to the current entry are changed."""

    def setUp(self) -> None:
        self.hass = lifecycle.FakeHass()
        self.entry = lifecycle.FakeEntry()
        lifecycle.FakeApiClient.instances.clear()
        lifecycle.FakeCoordinator.instances.clear()
        lifecycle.FakeCoordinator.first_refresh_error = None

    async def test_only_matching_enabled_valve_is_disabled_and_identity_retained(self):
        original = lifecycle.FakeRegistryEntry()
        others = [
            replace(
                original, entity_id="valve.other_account", config_entry_id="entry-2"
            ),
            replace(original, entity_id="valve.other_integration", platform="other"),
            replace(original, entity_id="sensor.valve_state"),
            replace(original, entity_id="button.close_water"),
        ]
        registry = lifecycle.FakeEntityRegistry([original, *others])
        self.hass.entity_registry = registry
        await lifecycle.integration.async_setup_entry(self.hass, self.entry)
        self.assertEqual(
            registry.updates,
            [
                (
                    original.entity_id,
                    {"disabled_by": lifecycle.RegistryEntryDisabler.INTEGRATION},
                )
            ],
        )
        self.assertEqual(
            registry.entities[original.entity_id],
            replace(original, disabled_by=lifecycle.RegistryEntryDisabler.INTEGRATION),
        )
        for other in others:
            self.assertEqual(registry.entities[other.entity_id], other)
        self.assertEqual(len(registry.entities), 5)

    async def test_existing_disable_reasons_are_retained_and_repeat_setup_is_idle(self):
        entries = [
            lifecycle.FakeRegistryEntry(
                entity_id=f"valve.synthetic_{reason.value}", disabled_by=reason
            )
            for reason in lifecycle.RegistryEntryDisabler
        ]
        self.hass.entity_registry = registry = lifecycle.FakeEntityRegistry(entries)
        lifecycle.integration._disable_legacy_valves(self.hass, self.entry)
        lifecycle.integration._disable_legacy_valves(self.hass, self.entry)
        self.assertEqual(registry.updates, [])
        self.assertEqual(list(registry.entities.values()), entries)

    async def test_migration_is_idempotent_and_handles_explicit_reenable(self):
        original = lifecycle.FakeRegistryEntry()
        self.hass.entity_registry = registry = lifecycle.FakeEntityRegistry([original])
        lifecycle.integration._disable_legacy_valves(self.hass, self.entry)
        lifecycle.integration._disable_legacy_valves(self.hass, self.entry)
        self.assertEqual(len(registry.updates), 1)
        registry.entities[original.entity_id] = original
        lifecycle.integration._disable_legacy_valves(self.hass, self.entry)
        self.assertEqual(len(registry.updates), 2)
        self.assertEqual(
            registry.entities[original.entity_id].disabled_by,
            lifecycle.RegistryEntryDisabler.INTEGRATION,
        )

    async def test_legacy_entity_disabled_even_if_authentication_prevents_setup(self):
        original = lifecycle.FakeRegistryEntry()
        self.hass.entity_registry = registry = lifecycle.FakeEntityRegistry([original])
        self.entry.data["auth_version"] = 1
        with self.assertRaises(lifecycle.ConfigEntryAuthFailed):
            await lifecycle.integration.async_setup_entry(self.hass, self.entry)
        self.assertEqual(len(registry.updates), 1)
        self.assertEqual(lifecycle.FakeApiClient.instances, [])
        self.assertEqual(self.hass.config_entries.forwarded, [])

    async def test_entry_boundary_is_checked_even_with_overbroad_registry_result(self):
        other = lifecycle.FakeRegistryEntry(config_entry_id="entry-2")
        self.hass.entity_registry = registry = lifecycle.FakeEntityRegistry([other])
        with patch.object(
            lifecycle.integration.er,
            "async_entries_for_config_entry",
            return_value=[other],
        ):
            lifecycle.integration._disable_legacy_valves(self.hass, self.entry)
        self.assertEqual(registry.updates, [])


if __name__ == "__main__":
    unittest.main()
