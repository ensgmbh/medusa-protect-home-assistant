"""Typed Medusa Protect API models and defensive response normalization."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from typing import Any, Mapping
from uuid import UUID
from zoneinfo import ZoneInfo

Json = dict[str, Any]


def allowed_close_device_ids(value: Any) -> frozenset[str]:
    """Accept only an explicit, well-formed list; never coerce legacy opt-in."""

    if not isinstance(value, list) or any(
        not isinstance(item, str)
        or not item
        or len(item) > 128
        or item != item.strip()
        or not item.isprintable()
        for item in value
    ):
        return frozenset()
    return frozenset(value)


def allowed_open_device_ids(value: Any) -> frozenset[str]:
    """Parse the separate explicit opening allowlist without inheriting shutoff."""

    return allowed_close_device_ids(value)


@dataclass(frozen=True, slots=True)
class MedusaTokens:
    """Access and refresh tokens returned by Medusa Core."""

    access_token: str
    access_token_expires_at: float
    refresh_token: str | None = None
    session_id: str | None = None
    customer_id: str | None = None
    refresh_token_expires_at: float | None = None
    scopes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MedusaCustomer:
    """Customer account associated with the authenticated token."""

    customer_id: str
    name: str
    email: str | None = None


@dataclass(frozen=True, slots=True)
class DailyConsumption:
    """Water consumed during one local calendar day."""

    day: date
    cold_liters: float = 0.0
    hot_liters: float = 0.0

    @property
    def total_liters(self) -> float:
        """Return cold and hot water combined."""

        return self.cold_liters + self.hot_liters


@dataclass(frozen=True, slots=True)
class HourlyConsumption:
    """Fully covered historical hour, allocated between meter observations."""

    start: datetime
    end: datetime
    cold_liters: float
    hot_liters: float
    data_updated_at: datetime
    allocation_method: str = "linear_between_meter_observations"

    @property
    def total_liters(self) -> float:
        """Return reported volume, never an extrapolation of partial data."""

        return self.cold_liters + self.hot_liters

    @property
    def average_liters_per_minute(self) -> float:
        """Return the historical hour's average, not a current flow reading."""

        return self.total_liters / 60


@dataclass(frozen=True, slots=True)
class MedusaPressureTest:
    """One confirmed historical test, never a current leak-state assertion."""

    result: str
    provider_outcome: str
    completed_at: datetime


@dataclass(frozen=True, slots=True)
class MedusaDevice:
    """Normalized customer device snapshot."""

    device_id: str
    name: str
    serial_number: str | None = None
    water_type: str | None = None
    connectivity: bool | None = None
    status: str | None = None
    valve_state: str | None = None
    leak_detected: bool | None = None
    active_alarm_count: int | None = None
    last_seen: datetime | None = None
    last_synced_at: datetime | None = None
    pressure_bar: float | None = None
    water_temperature_c: float | None = None
    ambient_temperature_c: float | None = None
    rssi_dbm: float | None = None
    total_volume_liters: float | None = None
    total_volume_at: datetime | None = None
    total_volume_epoch: str | None = None
    total_volume_reset_observed_at: datetime | None = None
    total_volume_state: str = "unknown"
    firmware_version: str | None = None
    hardware_version: str | None = None
    connectivity_state: str = "unknown"
    connectivity_updated_at: datetime | None = None
    telemetry_state: str = "unknown"
    last_temperature_at: datetime | None = None
    last_pressure_mbar: float | None = None
    last_pressure_at: datetime | None = None
    valve_state_updated_at: datetime | None = None
    leak_state_updated_at: datetime | None = None
    last_pressure_test: MedusaPressureTest | None = None


@dataclass(frozen=True, slots=True)
class MedusaData:
    """Coordinator snapshot shared by all Home Assistant entities."""

    devices: Mapping[str, MedusaDevice] = field(default_factory=dict)
    today_consumption: Mapping[str, float] = field(default_factory=dict)
    hourly_consumption: Mapping[str, HourlyConsumption] = field(default_factory=dict)
    fresh_device_ids: frozenset[str] = field(default_factory=frozenset)


def as_record(value: Any) -> Json:
    """Return a dictionary for an object-like API value."""

    return value if isinstance(value, dict) else {}


def unwrap_record(value: Any) -> Json:
    """Unwrap a conventional ``data`` response envelope."""

    source = as_record(value)
    nested = source.get("data")
    return as_record(nested) or source


def unwrap_list(value: Any) -> list[Json]:
    """Unwrap arrays returned directly or in common response envelopes."""

    if isinstance(value, list):
        return [as_record(item) for item in value]
    source = as_record(value)
    for key in ("data", "devices", "items", "results"):
        nested = source.get(key)
        if isinstance(nested, list):
            return [as_record(item) for item in nested]
    return []


def parse_customer(value: Any) -> MedusaCustomer:
    """Read the documented Home Assistant profile object only."""

    source = as_record(value)
    customer_id = _string(source.get("id"))
    if not customer_id:
        raise ValueError("Medusa customer response did not contain an id")
    return MedusaCustomer(
        customer_id=customer_id,
        name=_string(source.get("name")) or "Medusa Protect",
        email=_optional_string(source.get("email")),
    )


def parse_device(value: Any) -> MedusaDevice:
    """Read the dedicated HA schema without legacy or unit inference."""

    source = as_record(value)
    device_id = _string(source.get("id"))
    if not device_id:
        raise ValueError("Medusa device response did not contain an id")

    is_offline = source.get("is_offline")
    connectivity = not is_offline if isinstance(is_offline, bool) else None
    connectivity_state = _explicit_state(
        source.get("connectivity_state"), {"online", "offline", "stale"}
    )
    connectivity_updated_at = _utc_datetime(source.get("connectivity_updated_at"))
    if "connectivity_state" in source and (
        connectivity_state not in {"online", "offline"}
        or (connectivity_state == "online" and connectivity is not True)
        or (connectivity_state == "offline" and connectivity is not False)
    ):
        connectivity = None
    if "connectivity_updated_at" in source and connectivity_updated_at is None:
        connectivity = None

    telemetry_state = _explicit_state(
        source.get("telemetry_state"), {"fresh", "current", "stale"}
    )
    # The deployed HA API calls confirmed current observations "current".
    # Preserve the existing entity state/translation without treating any other
    # unknown provider value or an API poll itself as freshness evidence.
    if telemetry_state == "current":
        telemetry_state = "fresh"
    # Missing extensions retain the original HA contract, but never imply fresh
    # telemetry. Explicit stale/null/unknown metadata cannot produce a safe state.
    telemetry_usable = "telemetry_state" not in source or telemetry_state == "fresh"
    last_temperature_at = _utc_datetime(source.get("last_temperature_at"))
    last_pressure_at = _utc_datetime(source.get("last_pressure_at"))
    valve_state_updated_at = _utc_datetime(source.get("valve_state_updated_at"))
    leak_state_updated_at = _utc_datetime(source.get("leak_state_updated_at"))
    valve_state = source.get("valve_state")
    if not isinstance(valve_state, str) or valve_state not in {"open", "closed"}:
        valve_state = None
    if not telemetry_usable or (
        "valve_state_updated_at" in source and valve_state_updated_at is None
    ):
        valve_state = None
    leak_state = source.get("leak_state")
    leak_detected = None
    if leak_state == "no_leak":
        leak_detected = False
    elif isinstance(leak_state, str) and leak_state in {
        "minor_leak",
        "medium_leak",
        "major_leak",
    }:
        leak_detected = True
    if not telemetry_usable or (
        "leak_state_updated_at" in source and leak_state_updated_at is None
    ):
        leak_detected = None

    water_temperature = _json_number(source.get("last_temperature"))
    if not telemetry_usable or (
        "last_temperature_at" in source and last_temperature_at is None
    ):
        water_temperature = None
    pressure_mbar = _json_number(source.get("last_pressure_mbar"))
    if telemetry_state != "fresh" or last_pressure_at is None:
        pressure_mbar = None

    # The dedicated last_pressure_mbar unit is confirmed. Do not guess the unit
    # of the legacy last_pressure field or replace a missing measurement with zero.
    pressure_bar = pressure_mbar / 1000 if pressure_mbar is not None else None
    # A resettable raw meter is not a lifetime sum. Require the explicit new
    # contract; legacy fields and a successful API read cannot establish it.
    now = datetime.now(timezone.utc)
    total_volume = _json_number(source.get("total_volume_liters"))
    total_volume_at = _utc_datetime(source.get("total_volume_at"))
    total_volume_epoch = _uuid(source.get("total_volume_epoch"))
    total_volume_reset = _utc_datetime(source.get("total_volume_reset_observed_at"))
    total_volume_state = _explicit_state(
        source.get("total_volume_state"), {"current", "stale"}
    )
    if (
        total_volume is None
        or total_volume < 0
        or total_volume_at is None
        or total_volume_at > now + timedelta(seconds=60)
        or total_volume_at < now - timedelta(minutes=70)
        or total_volume_state != "current"
        or source.get("total_volume_semantics") != "resettable_meter"
        or total_volume_epoch is None
        or (
            source.get("total_volume_reset_observed_at") is not None
            and (total_volume_reset is None or total_volume_reset > total_volume_at)
        )
        or source.get("total_volume_reset_at") is not None
    ):
        total_volume = None
        total_volume_at = None
        total_volume_epoch = None
        total_volume_reset = None
        if total_volume_state == "current":
            total_volume_state = "unknown"
    # last_seen is a device timestamp, never proof that each measurement is fresh.
    return MedusaDevice(
        device_id=device_id,
        name=_string(source.get("name")) or "Medusa Protect",
        serial_number=_optional_string(source.get("serial_number")),
        connectivity=connectivity,
        status=_optional_string(source.get("live_status")),
        valve_state=valve_state,
        leak_detected=leak_detected,
        last_seen=_utc_datetime(source.get("last_seen")),
        pressure_bar=pressure_bar,
        water_temperature_c=water_temperature,
        total_volume_liters=total_volume,
        total_volume_at=total_volume_at,
        total_volume_epoch=total_volume_epoch,
        total_volume_reset_observed_at=total_volume_reset,
        total_volume_state=total_volume_state,
        connectivity_state=connectivity_state,
        connectivity_updated_at=connectivity_updated_at,
        telemetry_state=telemetry_state,
        last_temperature_at=last_temperature_at,
        last_pressure_mbar=pressure_mbar,
        last_pressure_at=last_pressure_at,
        valve_state_updated_at=valve_state_updated_at,
        leak_state_updated_at=leak_state_updated_at,
        last_pressure_test=_pressure_test(source.get("last_pressure_test")),
    )


def _pressure_test(value: Any) -> MedusaPressureTest | None:
    """Keep result, provider outcome and completion time together or reject all.

    Historical tests are independent of current telemetry freshness. A missing
    object is not a passed test, and raw provider outcomes never infer results.
    """

    if not isinstance(value, dict):
        return None
    result = _explicit_state(value.get("result"), {"passed", "failed", "inconclusive"})
    completed_at = _utc_datetime(value.get("completed_at"))
    provider_outcome = value.get("provider_outcome")
    if (
        result == "unknown"
        or completed_at is None
        or not isinstance(provider_outcome, str)
        or not provider_outcome.strip()
        or len(provider_outcome) > 128
        or not provider_outcome.isprintable()
    ):
        return None
    return MedusaPressureTest(
        result=result,
        provider_outcome=provider_outcome,
        completed_at=completed_at,
    )


def parse_daily_consumption(
    value: Any, *, timezone_name: str = "UTC"
) -> list[DailyConsumption]:
    """Sum documented Unix-second buckets in the requested local timezone."""

    if not isinstance(value, list):
        raise ValueError("Medusa consumption response must be an array")
    local_timezone = ZoneInfo(timezone_name)
    grouped: dict[date, list[float]] = {}
    seen_timestamps: set[int] = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Medusa consumption item must be an object")
        epoch = _json_number(item.get("timestamp"))
        if epoch is None or not epoch.is_integer() or epoch < 0:
            raise ValueError("Medusa consumption item did not contain a valid date")
        try:
            timestamp = datetime.fromtimestamp(epoch, timezone.utc)
        except (OverflowError, OSError, ValueError) as err:
            raise ValueError(
                "Medusa consumption item did not contain a valid date"
            ) from err
        if int(epoch) in seen_timestamps:
            raise ValueError("Medusa consumption contained duplicate buckets")
        seen_timestamps.add(int(epoch))
        amounts = [_json_number(item.get(key)) for key in ("cold", "hot")]
        if any(amount is None or amount < 0 for amount in amounts):
            # The backend contract returns an explicit zero for an absent side.
            # Missing/null/malformed fields are not evidence of zero consumption.
            raise ValueError("Medusa consumption item did not contain valid litres")
        bucket_day = timestamp.astimezone(local_timezone).date()
        bucket = grouped.setdefault(bucket_day, [0.0, 0.0])
        for index, amount in enumerate(amounts):
            assert amount is not None
            bucket[index] += amount
            if not isfinite(bucket[index]):
                raise ValueError("Medusa consumption total is not finite")
    return [
        DailyConsumption(day=day, cold_liters=values[0], hot_liters=values[1])
        for day, values in sorted(grouped.items())
    ]


def parse_hourly_consumption(
    value: Any, *, start: datetime, end: datetime
) -> list[HourlyConsumption]:
    """Require complete coverage and declared allocation; legacy stays unknown."""

    now = datetime.now(timezone.utc)
    if (
        not isinstance(start, datetime)
        or not isinstance(end, datetime)
        or start.utcoffset() != timedelta(0)
        or end.utcoffset() != timedelta(0)
        or start.minute != 0
        or start.second != 0
        or start.microsecond != 0
        or end - start != timedelta(hours=1)
        or end > now
        or start.timestamp() < 0
    ):
        raise ValueError("Medusa hourly interval must be one completed UTC hour")
    if not isinstance(value, list):
        raise ValueError("Medusa hourly consumption response must be an array")
    seen: set[float] = set()
    result: list[HourlyConsumption] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Medusa hourly consumption item must be an object")
        epoch = _json_number(item.get("timestamp"))
        if epoch is None or epoch != start.timestamp():
            raise ValueError("Medusa hourly bucket did not match the requested start")
        if epoch in seen:
            raise ValueError("Medusa hourly consumption contained duplicate buckets")
        seen.add(epoch)

        amounts = [_json_number(item.get(key)) for key in ("cold", "hot")]
        for key, amount in zip(("cold", "hot"), amounts, strict=True):
            if item.get(key) is not None and (amount is None or amount < 0):
                raise ValueError("Medusa hourly consumption contained invalid litres")
        interval_end = _json_number(item.get("interval_end"))
        if item.get("interval_end") is not None and interval_end != end.timestamp():
            raise ValueError("Medusa hourly bucket did not match the requested end")
        observed_at = _utc_datetime(item.get("data_updated_at"))
        if item.get("data_updated_at") is not None and (
            observed_at is None or observed_at > now + timedelta(seconds=60)
        ):
            raise ValueError("Medusa hourly consumption observation is invalid")

        if (
            interval_end is None
            or observed_at is None
            or observed_at < end
            or any(amount is None for amount in amounts)
            or item.get("cold_complete") is not True
            or item.get("hot_complete") is not True
            or item.get("cold_state") != "known"
            or item.get("hot_state") != "known"
            or item.get("telemetry_state") != "current"
            or item.get("allocation_method") != "linear_between_meter_observations"
        ):
            continue
        cold, hot = amounts
        assert cold is not None and hot is not None
        if not isfinite(cold + hot):
            raise ValueError("Medusa hourly consumption total is not finite")
        result.append(
            HourlyConsumption(
                start=start,
                end=end,
                cold_liters=cold,
                hot_liters=hot,
                data_updated_at=observed_at,
            )
        )
    return result


def _uuid(value: Any) -> str | None:
    """Accept only a canonical explicit epoch, never coerce arbitrary identity."""

    if not isinstance(value, str):
        return None
    try:
        return value if str(UUID(value)) == value else None
    except ValueError:
        return None


def _string(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _optional_string(value: Any) -> str | None:
    return _string(value) or None


def _explicit_state(value: Any, allowed: set[str]) -> str:
    """Keep only exact provider states, without freshness heuristics."""

    return value if isinstance(value, str) and value in allowed else "unknown"


def _json_number(value: Any) -> float | None:
    """Accept finite JSON numbers, not booleans or guessed string conversions."""

    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if isfinite(number) else None


def _utc_datetime(value: Any) -> datetime | None:
    """Accept an explicit UTC ISO timestamp, preserving missing data as unknown."""

    if not isinstance(value, str) or not value.strip():
        return None
    try:
        timestamp = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if timestamp.tzinfo is None or timestamp.utcoffset().total_seconds() != 0:
        return None
    return timestamp.astimezone(timezone.utc)
