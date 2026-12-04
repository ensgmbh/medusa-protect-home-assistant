"""Offline evidence checks for accepted versus physically confirmed commands."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

MODULE_PATH = (
    Path(__file__).parents[1]
    / "custom_components"
    / "medusa_protect"
    / "command_models.py"
)
SPEC = importlib.util.spec_from_file_location(
    "medusa_command_models_under_test", MODULE_PATH
)
assert SPEC is not None and SPEC.loader is not None
models = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = models
SPEC.loader.exec_module(models)

DEVICE_ID = "11111111-1111-4111-8111-111111111111"
COMMAND_ID = "22222222-2222-4222-8222-222222222222"


def command_payload(**updates):
    """The documented response shape, with synthetic identities and times."""

    payload = {
        "command_id": COMMAND_ID,
        "correlation_id": COMMAND_ID,
        "device_id": DEVICE_ID,
        "state": "queued",
        "created_at": "2026-10-22T10:00:00.000Z",
        "updated_at": "2026-10-22T10:00:10.000Z",
        "delivered_at": None,
        "confirmed_at": None,
        "terminal_at": None,
    }
    payload.update(updates)
    return payload


class CommandParserTests(unittest.TestCase):
    """Only the exact resource and its explicit confirmation can be trusted."""

    def test_accepted_response_does_not_establish_physical_closure(self):
        command = models.parse_command(command_payload(), device_id=DEVICE_ID)
        self.assertEqual(command.command_id, COMMAND_ID)
        self.assertEqual(command.device_id, DEVICE_ID)
        self.assertEqual(command.correlation_id, COMMAND_ID)
        self.assertEqual(command.state, "queued")
        self.assertEqual(
            command.created_at, datetime(2026, 10, 22, 10, tzinfo=timezone.utc)
        )
        self.assertIsNone(command.confirmed_at)
        self.assertFalse(command.is_terminal)
        self.assertFalse(command.is_confirmed)

    def test_every_documented_state_retains_its_meaning(self):
        for state in (
            "queued",
            "delivered",
            "confirmed",
            "rejected",
            "timed-out",
            "unknown",
        ):
            with self.subTest(state=state):
                timestamp = "2026-10-22T10:00:09.000Z" if state == "confirmed" else None
                command = models.parse_command(
                    command_payload(state=state, confirmed_at=timestamp),
                    device_id=DEVICE_ID,
                )
                self.assertEqual(command.state, state)
                self.assertEqual(command.is_confirmed, state == "confirmed")
                self.assertEqual(
                    command.is_terminal, state not in {"queued", "delivered"}
                )

    def test_identity_must_match_requested_device_and_command(self):
        for expected in (
            {"device_id": COMMAND_ID},
            {"device_id": DEVICE_ID, "command_id": DEVICE_ID},
        ):
            with self.subTest(expected=expected), self.assertRaises(ValueError):
                models.parse_command(command_payload(), **expected)

    def test_malformed_identifiers_are_not_normalized_from_partial_values(self):
        for field in ("command_id", "correlation_id", "device_id"):
            for value in (
                None,
                123,
                True,
                "",
                "device-1",
                "secret-echo",
                " " + COMMAND_ID,
                COMMAND_ID.replace("-", ""),
            ):
                with (
                    self.subTest(field=field, value=value),
                    self.assertRaises(ValueError) as raised,
                ):
                    models.parse_command(
                        command_payload(**{field: value}), device_id=DEVICE_ID
                    )
                self.assertNotIn("secret-echo", str(raised.exception))

    def test_case_only_uuid_variation_normalizes_consistently(self):
        command = models.parse_command(
            command_payload(command_id=COMMAND_ID.upper(), device_id=DEVICE_ID.upper()),
            device_id=DEVICE_ID,
            command_id=COMMAND_ID,
        )
        self.assertEqual(command.command_id, COMMAND_ID)
        self.assertEqual(command.device_id, DEVICE_ID)

    def test_unknown_envelopes_extra_fields_and_missing_fields_are_rejected(self):
        for payload in (
            None,
            [],
            "secret-echo",
            {},
            {"data": command_payload()},
            command_payload(result="success"),
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                models.parse_command(payload, device_id=DEVICE_ID)
        for missing in command_payload():
            payload = command_payload()
            del payload[missing]
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                models.parse_command(payload, device_id=DEVICE_ID)

    def test_unknown_states_never_become_a_success(self):
        for value in ("closed", "success", "Confirmed", "timed_out", None, True, 1, []):
            with self.subTest(value=value), self.assertRaises(ValueError):
                models.parse_command(command_payload(state=value), device_id=DEVICE_ID)

    def test_confirmation_requires_its_timestamp_and_cannot_contradict_state(self):
        for updates in (
            {"state": "confirmed"},
            {"state": "delivered", "confirmed_at": "2026-10-22T10:00:09Z"},
            {"state": "unknown", "confirmed_at": "2026-10-22T10:00:09Z"},
        ):
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                models.parse_command(command_payload(**updates), device_id=DEVICE_ID)

    def test_timestamps_require_explicit_utc_and_valid_types(self):
        for field in (
            "created_at",
            "updated_at",
            "delivered_at",
            "confirmed_at",
            "terminal_at",
        ):
            for value in (
                True,
                1792627200,
                "invalid",
                "2026-10-22",
                "2026-10-22T10:00:01",
                "2026-10-22T10:00:01+02:00",
            ):
                with (
                    self.subTest(field=field, value=value),
                    self.assertRaises(ValueError),
                ):
                    models.parse_command(
                        command_payload(**{field: value}), device_id=DEVICE_ID
                    )
        for field in ("created_at", "updated_at"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                models.parse_command(
                    command_payload(**{field: None}), device_id=DEVICE_ID
                )

    def test_command_timestamps_cannot_precede_creation_or_exceed_last_update(self):
        for updates in (
            {"updated_at": "2026-10-22T09:59:59Z"},
            {"delivered_at": "2026-10-22T09:59:59Z"},
            {"state": "confirmed", "confirmed_at": "2026-10-22T10:00:11Z"},
            {"terminal_at": "2026-10-22T10:00:11Z"},
        ):
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                models.parse_command(command_payload(**updates), device_id=DEVICE_ID)


if __name__ == "__main__":
    unittest.main()
