"""Durable read-only consumption quota, independent of the command journal."""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path

from .const import DOMAIN

_WINDOW = 3600
_LIMIT = 4


class ConsumptionStoreError(Exception):
    """Consumption must wait; device monitoring remains usable."""


def _read(path: str, key: str) -> dict | None:
    target = Path(path)
    try:
        with target.open(encoding="utf-8") as handle:
            text = handle.read(1024 * 1024 + 1)
    except FileNotFoundError:
        if next(target.parent.glob(f"{target.name}.corrupt.*"), None) is not None:
            raise ValueError from None
        return None
    if len(text) > 1024 * 1024:
        raise ValueError
    value = json.loads(text)
    if (
        not isinstance(value, dict)
        or value.get("key") != key
        or type(value.get("version")) is not int
        or value["version"] != 1
        or type(value.get("minor_version")) is not int
        or value["minor_version"] != 1
        or not isinstance(value.get("data"), dict)
    ):
        raise ValueError
    return value["data"]


def _timestamp(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


class MedusaConsumptionStore:
    """Reserve before HTTP and preserve each device's budget over restarts.

    Account-level identity is deliberately stricter than the server's session
    quota: rotating tokens or signing in again cannot create a burst of reads.
    No credentials, sensor readings or physical command records are stored.
    """

    def __init__(self, hass, entry_id: str, *, customer_id: str, environment: str):
        self._hass = hass
        self._key = f"{DOMAIN}.consumption.{entry_id}"
        self._identity = {"customer_id": customer_id, "environment": environment}
        locks = hass.data.setdefault(f"{DOMAIN}.consumption_store_locks", {})
        self._lock = locks.setdefault(self._key, asyncio.Lock())
        self._seen = hass.data.setdefault(f"{DOMAIN}.consumption_seen_stores", set())

    def _store(self):
        from homeassistant.helpers.storage import Store

        return Store(self._hass, 1, self._key, private=True, atomic_writes=True)

    async def _read(self):
        return await self._hass.async_add_executor_job(
            _read, self._store().path, self._key
        )

    async def _load(self) -> dict:
        value = await self._read()
        if value is None:
            if self._key in self._seen:
                raise ValueError
            return {}
        if (
            set(value) != {"identity", "devices"}
            or value["identity"] != self._identity
            or not isinstance(value["devices"], dict)
        ):
            raise ValueError
        for device_id, record in value["devices"].items():
            if (
                not isinstance(device_id, str)
                or not device_id
                or not isinstance(record, dict)
                or set(record) != {"attempts", "retry_after"}
                or not isinstance(record["attempts"], list)
                or len(record["attempts"]) > _LIMIT
                or not all(_timestamp(item) for item in record["attempts"])
                or not _timestamp(record["retry_after"])
            ):
                raise ValueError
        self._seen.add(self._key)
        return value["devices"]

    async def _save(self, devices: dict) -> None:
        value = {"identity": self._identity, "devices": devices}
        await self._store().async_save(value)
        if await self._read() != value:
            raise ValueError
        self._seen.add(self._key)

    async def async_reserve(self, device_id: str, now: float) -> bool:
        """Persist one attempt before sending, including later failed reads."""
        async with self._lock:
            try:
                devices = await self._load()
                record = devices.setdefault(
                    device_id, {"attempts": [], "retry_after": 0.0}
                )
                # Future records survive a backwards wall-clock adjustment.
                recent = [item for item in record["attempts"] if now - item < _WINDOW]
                if now < record["retry_after"] or len(recent) >= _LIMIT:
                    return False
                record["attempts"] = [*recent, now]
                await self._save(devices)
                return True
            except Exception:
                raise ConsumptionStoreError(
                    "Consumption quota storage unavailable"
                ) from None

    async def async_block(self, device_id: str, retry_after: float) -> None:
        """Keep the complete server cooldown; never shorten it on a reload."""
        async with self._lock:
            try:
                devices = await self._load()
                record = devices.setdefault(
                    device_id, {"attempts": [], "retry_after": 0.0}
                )
                record["retry_after"] = max(record["retry_after"], retry_after)
                await self._save(devices)
            except Exception:
                raise ConsumptionStoreError(
                    "Consumption quota storage unavailable"
                ) from None
