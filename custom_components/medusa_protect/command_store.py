"""Durable directional intentions, written before any physical command."""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from .api import MedusaApiError
from .command_models import COMMAND_STATES, command_uuid
from .const import DOMAIN

_RECORD_FIELDS = frozenset(
    {"key", "session_id", "command_id", "state", "requested_at", "confirmed_at"}
)


def _read_store_file(path: str, key: str) -> dict[str, Any] | None:
    """Read HA's documented storage envelope without its corrupt-file reset.

    HA Store.async_load may rename invalid JSON and return None. For a command
    journal, corruption must remain a hard error, never a fresh empty history.
    This synchronous helper is used only in the HA executor.
    """

    target = Path(path)
    try:
        with target.open(encoding="utf-8") as handle:
            text = handle.read(4 * 1024 * 1024 + 1)
    except FileNotFoundError:
        if next(target.parent.glob(f"{target.name}.corrupt.*"), None) is not None:
            raise ValueError("Shutoff history is unavailable") from None
        return None
    if len(text) > 4 * 1024 * 1024:
        raise ValueError("Shutoff history is unavailable")
    value = json.loads(text)
    if (
        not isinstance(value, dict)
        or set(value) != {"version", "minor_version", "key", "data"}
        or type(value["version"]) is not int
        or value["version"] != 1
        or type(value["minor_version"]) is not int
        or value["minor_version"] != 1
        or value["key"] != key
        or not isinstance(value["data"], dict)
    ):
        raise ValueError("Shutoff history is unavailable")
    return value["data"]


class MedusaCommandStoreError(MedusaApiError):
    """The previous command outcome cannot be established safely."""


class MedusaCommandStore:
    """Private, account-bound journal; never a queue for replaying commands."""

    def __init__(self, hass, entry_id: str, *, customer_id: str, environment: str):
        self._hass = hass
        self._key = f"{DOMAIN}.commands.{entry_id}"
        self._identity = {"customer_id": customer_id, "environment": environment}
        locks = hass.data.setdefault(f"{DOMAIN}.command_store_locks", {})
        self._lock = locks.setdefault(self._key, asyncio.Lock())
        self._operation_locks = hass.data.setdefault(
            f"{DOMAIN}.command_operation_locks", {}
        )
        self._seen_stores = hass.data.setdefault(f"{DOMAIN}.command_seen_stores", set())

    def operation_lock(self, device_id: str) -> asyncio.Lock:
        """Serialize read/submit/confirm across controllers for the same entry."""

        return self._operation_locks.setdefault((self._key, device_id), asyncio.Lock())

    @property
    def recovery_identity(self) -> tuple[str, str]:
        """Account and environment verified against the durable journal envelope."""
        return self._identity["customer_id"], self._identity["environment"]

    def _store(self):
        from homeassistant.helpers.storage import Store

        return Store(self._hass, 1, self._key, private=True, atomic_writes=True)

    async def async_load(self) -> dict[str, dict[str, Any]]:
        async with self._lock:
            return await self._load_locked()

    async def _read_storage(self) -> dict[str, Any] | None:
        # Read actual bytes, not a per-instance HA cache or its permissive
        # corruption recovery. The same reader verifies completed writes.
        return await self._hass.async_add_executor_job(
            _read_store_file, self._store().path, self._key
        )

    async def _load_locked(self) -> dict[str, dict[str, Any]]:
        try:
            data = await self._read_storage()
            if data is None:
                if self._key in self._seen_stores:
                    raise ValueError
                return {}
            if (
                not isinstance(data, dict)
                or set(data) != {"identity", "revision", "records"}
                or data["identity"] != self._identity
            ):
                raise ValueError
            command_uuid(data["revision"])
            records = data.get("records")
            if not isinstance(records, dict):
                raise ValueError
            for device_id, record in records.items():
                self._validate_record(device_id, record)
            self._seen_stores.add(self._key)
            return deepcopy(records)
        except Exception:
            raise MedusaCommandStoreError("Shutoff history is unavailable") from None

    @staticmethod
    def _validate_record(device_id: str, record: Any) -> None:
        # A second spelling of the same UUID must never become a separate
        # journal key or bypass the existing device's unresolved intention.
        if command_uuid(device_id) != device_id:
            raise ValueError
        if not isinstance(record, dict) or set(record) not in (
            _RECORD_FIELDS,
            _RECORD_FIELDS | {"action"},
        ):
            raise ValueError
        # Original journals were exclusively close requests. Preserve them;
        # never reinterpret missing direction as opening or discard uncertainty.
        if record.get("action", "close") not in {"close", "open"}:
            raise ValueError
        if command_uuid(record["key"]) != record["key"]:
            raise ValueError
        if record["command_id"] is not None:
            if command_uuid(record["command_id"]) != record["command_id"]:
                raise ValueError
        session = record["session_id"]
        if (
            not isinstance(session, str)
            or not session
            or any(c.isspace() for c in session)
        ):
            raise ValueError
        if (
            not isinstance(record["state"], str)
            or record["state"] not in COMMAND_STATES
        ):
            raise ValueError
        if record["command_id"] is None and record["state"] != "unknown":
            raise ValueError
        for field in ("requested_at", "confirmed_at"):
            value = record[field]
            if value is None and field == "confirmed_at":
                continue
            if not isinstance(value, str) or "T" not in value:
                raise ValueError
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is None or stamp.utcoffset() != timedelta(0):
                raise ValueError
        if (record["state"] == "confirmed") != (record["confirmed_at"] is not None):
            raise ValueError

    async def async_reserve(self, device_id: str, record: dict[str, Any]) -> None:
        """Persist a fresh deliberate intention only if no uncertain one exists."""

        async with self._lock:
            self._validate_safe(device_id, record)
            records = await self._load_locked()
            previous = records.get(device_id)
            if (
                record["state"] != "unknown"
                or record["command_id"] is not None
                or (
                    previous is not None
                    and (
                        previous["state"] not in {"confirmed", "rejected"}
                        or previous["key"] == record["key"]
                    )
                )
            ):
                raise MedusaCommandStoreError("Previous shutoff needs review")
            records[device_id] = deepcopy(record)
            await self._persist_locked(records)
            self._assert_not_stopping()

    async def async_put(self, device_id: str, record: dict[str, Any]) -> None:
        """Update only the same persisted intention; stale writers cannot replace it."""

        async with self._lock:
            self._validate_safe(device_id, record)
            records = await self._load_locked()
            previous = records.get(device_id)
            if previous is None or any(
                previous[field] != record[field]
                for field in ("key", "session_id", "requested_at")
            ):
                raise MedusaCommandStoreError("Shutoff history changed")
            if previous.get("action", "close") != record.get("action", "close"):
                raise MedusaCommandStoreError("Valve command direction changed")
            if (
                previous["command_id"] is not None
                and previous["command_id"] != record["command_id"]
            ):
                raise MedusaCommandStoreError("Shutoff command identity changed")
            if previous["state"] in {"confirmed", "rejected"} and previous != record:
                raise MedusaCommandStoreError("Shutoff history changed")
            records[device_id] = deepcopy(record)
            await self._persist_locked(records)

    @classmethod
    def _validate_safe(cls, device_id: str, record: Any) -> None:
        try:
            cls._validate_record(device_id, record)
        except Exception:
            raise MedusaCommandStoreError("Invalid shutoff history record") from None

    async def _persist_locked(self, records: dict[str, dict[str, Any]]) -> None:
        payload = {
            "identity": self._identity,
            "revision": str(uuid4()),
            "records": records,
        }
        # Storage may finish in an executor after cancellation. Do not release
        # the shared lock while its outcome is still being written or verified.
        await self._finish_storage_task(
            asyncio.create_task(self._write_and_verify(payload))
        )

    @staticmethod
    async def _finish_storage_task(task: asyncio.Task) -> None:
        """Retain the caller's storage lock until executor work has settled."""

        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
            except Exception:
                if not cancelled:
                    raise
                break
        if cancelled:
            try:
                task.result()
            except Exception:
                pass
            raise asyncio.CancelledError
        task.result()

    async def _write_and_verify(self, payload: dict[str, Any]) -> None:
        try:
            # HA async_save deliberately defers writes while stopping. Do not
            # schedule a late write which could outlive our lock or authorize a
            # command before the journal has reached disk.
            self._assert_not_stopping()
            await self._store().async_save(payload)
            if await self._read_storage() != payload:
                raise ValueError
            self._seen_stores.add(self._key)
            self._assert_not_stopping()
        except Exception:
            raise MedusaCommandStoreError(
                "Shutoff history could not be saved"
            ) from None

    def _assert_not_stopping(self) -> None:
        if getattr(self._hass, "is_stopping", False):
            raise MedusaCommandStoreError(
                "Shutoff history cannot be written during shutdown"
            )

    async def async_remove(self) -> None:
        async with self._lock:
            records = await self._load_locked()
            if any(
                record["state"] not in {"confirmed", "rejected"}
                for record in records.values()
            ):
                raise MedusaCommandStoreError(
                    "Unresolved shutoff history must be retained"
                )
            await self._finish_storage_task(
                asyncio.create_task(self._remove_and_verify())
            )

    async def _remove_and_verify(self) -> None:
        try:
            await self._store().async_remove()
            if await self._read_storage() is not None:
                raise ValueError
            self._seen_stores.discard(self._key)
        except Exception:
            raise MedusaCommandStoreError(
                "Shutoff history could not be removed"
            ) from None
