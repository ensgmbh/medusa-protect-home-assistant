"""Strict models for the restricted Home Assistant close-command contract."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, cast
from uuid import UUID

CommandState = Literal[
    "queued", "delivered", "confirmed", "rejected", "timed-out", "unknown"
]
COMMAND_STATES = frozenset(
    {"queued", "delivered", "confirmed", "rejected", "timed-out", "unknown"}
)
_COMMAND_FIELDS = frozenset(
    {
        "command_id",
        "correlation_id",
        "device_id",
        "state",
        "created_at",
        "updated_at",
        "delivered_at",
        "confirmed_at",
        "terminal_at",
    }
)


@dataclass(frozen=True, slots=True)
class MedusaCommand:
    """A server command record, not an optimistic physical valve state."""

    command_id: str
    correlation_id: str
    device_id: str
    state: CommandState
    created_at: datetime
    updated_at: datetime
    delivered_at: datetime | None
    confirmed_at: datetime | None
    terminal_at: datetime | None

    @property
    def is_terminal(self) -> bool:
        """API lifecycle only: timed-out/unknown never establish valve position."""

        return self.state in {"confirmed", "rejected", "timed-out", "unknown"}

    @property
    def is_confirmed(self) -> bool:
        """Only a dated confirmation proves the journal's requested direction."""

        return self.state == "confirmed" and self.confirmed_at is not None


def command_uuid(value: Any) -> str:
    """Validate a canonical UUID without including the supplied value in errors."""

    if not isinstance(value, str):
        raise ValueError("Invalid Medusa command identifier")
    try:
        normalized = str(UUID(value))
    except (ValueError, AttributeError):
        raise ValueError("Invalid Medusa command identifier") from None
    if normalized != value.lower():
        raise ValueError("Invalid Medusa command identifier")
    return normalized


def _timestamp(value: Any, *, nullable: bool = False) -> datetime | None:
    """Read the documented ISO timestamp; never guess a missing timezone."""

    if value is None and nullable:
        return None
    if not isinstance(value, str) or "T" not in value:
        raise ValueError("Invalid Medusa command timestamp")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("Invalid Medusa command timestamp") from None
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError("Invalid Medusa command timestamp")
    return parsed.astimezone(timezone.utc)


def parse_command(
    payload: Any, *, device_id: str, command_id: str | None = None
) -> MedusaCommand:
    """Validate the exact documented record and its requested resource identity.

    Nullable timestamps must still be present. A different envelope, missing
    field, unrecognized state or identity mismatch is not accepted as a command.
    Error text never carries provider content or user-controlled values.
    """

    if not isinstance(payload, dict) or set(payload) != _COMMAND_FIELDS:
        raise ValueError("Invalid Medusa command response")
    actual_command_id = command_uuid(payload["command_id"])
    actual_device_id = command_uuid(payload["device_id"])
    correlation_id = command_uuid(payload["correlation_id"])
    if actual_device_id != command_uuid(device_id) or (
        command_id is not None and actual_command_id != command_uuid(command_id)
    ):
        raise ValueError("Medusa command identity did not match")
    state = payload["state"]
    if not isinstance(state, str) or state not in COMMAND_STATES:
        raise ValueError("Invalid Medusa command state")
    created_at = _timestamp(payload["created_at"])
    updated_at = _timestamp(payload["updated_at"])
    delivered_at = _timestamp(payload["delivered_at"], nullable=True)
    confirmed_at = _timestamp(payload["confirmed_at"], nullable=True)
    terminal_at = _timestamp(payload["terminal_at"], nullable=True)
    # Non-nullable timestamp calls above always return a datetime.
    assert created_at is not None and updated_at is not None
    if updated_at < created_at or any(
        stamp is not None and not created_at <= stamp <= updated_at
        for stamp in (delivered_at, confirmed_at, terminal_at)
    ):
        raise ValueError("Inconsistent Medusa command timestamps")
    if (state == "confirmed") != (confirmed_at is not None):
        raise ValueError("Medusa command confirmation is inconsistent")
    return MedusaCommand(
        command_id=actual_command_id,
        correlation_id=correlation_id,
        device_id=actual_device_id,
        state=cast(CommandState, state),
        created_at=created_at,
        updated_at=updated_at,
        delivered_at=delivered_at,
        confirmed_at=confirmed_at,
        terminal_at=terminal_at,
    )
