"""Submit one explicit directional action, then reconcile only through reads."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from .api import MedusaCommandNotFoundError, MedusaCommandOutcomeUnknownError
from .command_models import MedusaCommand
from .command_store import MedusaCommandStore, MedusaCommandStoreError


class MedusaCloseController:
    """Persist uncertain outcomes across reloads without replaying a POST."""

    def __init__(self, client, store: MedusaCommandStore):
        self.client = client
        self.store = store
        self.records: dict[str, dict[str, Any]] = {}
        self.loaded = False
        self._load_lock = asyncio.Lock()
        self._unpersisted: set[str] = set()

    async def async_load(self) -> None:
        async with self._load_lock:
            records = await self.store.async_load()
            if any(
                previous["state"] not in {"confirmed", "rejected"}
                and device_id not in records
                and device_id not in self._unpersisted
                for device_id, previous in self.records.items()
            ):
                raise MedusaCommandStoreError("Shutoff history is unavailable")
            # Another controller may have persisted a later intention. Refresh
            # visible status for background reconciliation, but preserve every
            # local uncertainty from a failed or cancelled persistence attempt.
            for device_id in self._unpersisted:
                if device_id in self.records:
                    records[device_id] = deepcopy(self.records[device_id])
            self.records = records
            self.loaded = True

    def state(self, device_id: str) -> str:
        return self.records.get(device_id, {}).get("state", "idle")

    def action(self, device_id: str) -> str:
        """Legacy records without a direction always remain close actions."""
        return self.records.get(device_id, {}).get("action", "close")

    async def _reserve(self, device_id: str, record: dict[str, Any]) -> None:
        self.records[device_id] = deepcopy(record)
        self._unpersisted.add(device_id)
        await self.store.async_reserve(device_id, record)
        self._unpersisted.discard(device_id)

    async def _remember_command(self, device_id: str, command: MedusaCommand) -> None:
        previous = self.records[device_id]
        if command.device_id != device_id or (
            previous["command_id"] is not None
            and previous["command_id"] != command.command_id
        ):
            raise MedusaCommandOutcomeUnknownError(
                "Shutoff identity did not match",
                diagnostic_code="command_response_invalid",
            )
        record = {
            **previous,
            "command_id": command.command_id,
            "state": command.state,
            "confirmed_at": command.confirmed_at.isoformat()
            if command.confirmed_at
            else None,
        }
        # Retain the known command ID for reads, but never mark memory as
        # confirmed/rejected until the corresponding write was verified.
        self.records[device_id] = {**previous, "command_id": command.command_id}
        self._unpersisted.add(device_id)
        await self.store.async_put(device_id, record)
        self.records[device_id] = record
        self._unpersisted.discard(device_id)

    def _assert_session(self, record: dict[str, Any]) -> None:
        tokens = self.client.tokens
        if tokens is None or tokens.session_id != record["session_id"]:
            raise MedusaCommandOutcomeUnknownError(
                "Previous shutoff needs review", diagnostic_code="session_mismatch"
            )

    def _assert_recovery_identity(self) -> tuple[str, str]:
        """Reading a stored key may cross sessions, never accounts or environments."""
        customer_id, environment = self.store.recovery_identity
        tokens = self.client.tokens
        if (
            not isinstance(customer_id, str)
            or not customer_id
            or not isinstance(environment, str)
            or environment not in {"production", "development"}
            or getattr(self.client, "environment", None) != environment
            or tokens is None
            or getattr(tokens, "customer_id", None) != customer_id
        ):
            raise MedusaCommandOutcomeUnknownError(
                "Command recovery identity is not confirmed",
                diagnostic_code="recovery_identity_mismatch",
            )
        return customer_id, environment

    async def async_reconcile(self, device_id: str) -> MedusaCommand | None:
        """A missing lookup is uncertainty, never permission to submit again."""
        lock = self.store.operation_lock(device_id)
        if lock.locked():
            raise MedusaCommandOutcomeUnknownError("A shutoff is already in progress")
        async with lock:
            await self.async_load()
            return await self._reconcile_locked(device_id)

    async def _reconcile_locked(self, device_id: str) -> MedusaCommand | None:
        record = self.records.get(device_id)
        if record is None or record["state"] in {"confirmed", "rejected"}:
            return None
        # The verified envelope already binds legacy records to their account.
        # Recovery reads use the exact stored ID/key under that same identity;
        # the original session and action remain unchanged in the journal.
        identity = self._assert_recovery_identity()
        customer_id, environment = identity
        try:
            if record["command_id"]:
                command = await self.client.async_get_command(
                    record["command_id"],
                    device_id=device_id,
                    expected_customer_id=customer_id,
                    expected_environment=environment,
                )
            else:
                command = await self.client.async_get_command_by_key(
                    device_id,
                    idempotency_key=record["key"],
                    expected_customer_id=customer_id,
                    expected_environment=environment,
                )
        except MedusaCommandNotFoundError as err:
            raise MedusaCommandOutcomeUnknownError(
                "Previous shutoff needs review",
                diagnostic_code="command_not_found",
                http_status=err.http_status,
            ) from None
        if self._assert_recovery_identity() != identity:
            raise MedusaCommandOutcomeUnknownError(
                "Command recovery identity changed",
                diagnostic_code="recovery_identity_mismatch",
            )
        await self._remember_command(device_id, command)
        return command

    async def async_close(
        self, device_id: str, *, poll_interval: float = 3, poll_attempts: int = 3
    ) -> MedusaCommand:
        return await self._async_request(
            device_id, "close", poll_interval=poll_interval, poll_attempts=poll_attempts
        )

    async def async_open(
        self, device_id: str, *, poll_interval: float = 3, poll_attempts: int = 3
    ) -> MedusaCommand:
        return await self._async_request(
            device_id, "open", poll_interval=poll_interval, poll_attempts=poll_attempts
        )

    async def _async_request(
        self, device_id: str, action: str, *, poll_interval: float, poll_attempts: int
    ) -> MedusaCommand:
        if action not in {"close", "open"}:
            raise MedusaCommandOutcomeUnknownError("Invalid valve direction")
        lock = self.store.operation_lock(device_id)
        if lock.locked():
            raise MedusaCommandOutcomeUnknownError("A shutoff is already in progress")
        async with lock:
            await self.async_load()
            previous = self.records.get(device_id)
            if previous and previous["state"] not in {"confirmed", "rejected"}:
                if previous.get("action", "close") != action:
                    # A reverse click cannot resolve an earlier intention and
                    # then silently turn into an opposite physical command.
                    raise MedusaCommandOutcomeUnknownError(
                        "Previous valve action needs review"
                    )
                # This invocation resolves the previous logical action. Even a
                # newly proven rejection needs a subsequent deliberate intent;
                # a recovered confirmation must never fall through to a POST.
                reconciled = await self._reconcile_locked(device_id)
                if reconciled is None:
                    raise MedusaCommandOutcomeUnknownError(
                        "Previous shutoff needs review"
                    )
                return reconciled
            tokens = self.client.tokens
            if tokens is None or not tokens.session_id:
                raise MedusaCommandOutcomeUnknownError(
                    "Sign in before requesting shutoff"
                )
            record = {
                "action": action,
                "key": str(uuid4()),
                "session_id": tokens.session_id,
                "command_id": None,
                "state": "unknown",
                "requested_at": datetime.now(timezone.utc).isoformat(),
                "confirmed_at": None,
            }
            await self._reserve(device_id, record)
            self._assert_session(record)
            # Exactly one submission. This intention remains on disk if the
            # coroutine is cancelled, transport fails, or response is lost.
            submit = (
                self.client.async_open_valve
                if action == "open"
                else self.client.async_close_valve
            )
            command = await submit(device_id, idempotency_key=record["key"])
            self._assert_session(record)
            await self._remember_command(device_id, command)
            for _attempt in range(poll_attempts):
                if command.state in {"confirmed", "rejected", "timed-out", "unknown"}:
                    break
                await asyncio.sleep(poll_interval)
                updated = await self._reconcile_locked(device_id)
                if updated is not None:
                    command = updated
            return command
