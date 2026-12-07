"""Privacy-preserving diagnostics for Medusa Protect."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.diagnostics import async_redact_data

from .const import (
    CONF_ACCESS_TOKEN,
    CONF_ACCESS_TOKEN_EXPIRES_AT,
    CONF_ALLOWED_CLOSE_DEVICE_IDS,
    CONF_ALLOWED_OPEN_DEVICE_IDS,
    CONF_CUSTOMER_ID,
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_REFRESH_TOKEN,
    CONF_REFRESH_TOKEN_EXPIRES_AT,
    CONF_SESSION_ID,
)
from .models import MedusaData

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


TO_REDACT = {
    CONF_ALLOWED_CLOSE_DEVICE_IDS,
    CONF_ALLOWED_OPEN_DEVICE_IDS,
    CONF_ACCESS_TOKEN,
    CONF_ACCESS_TOKEN_EXPIRES_AT,
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_REFRESH_TOKEN,
    CONF_REFRESH_TOKEN_EXPIRES_AT,
    CONF_SESSION_ID,
    CONF_CUSTOMER_ID,
}

_REFRESH_REASONS = frozenset(
    {
        "capability_unavailable",
        "capability_invalid",
        "connection_not_sent",
        "tls_error",
        "transport_error",
        "server_error",
        "rate_limited",
        "unexpected_http_status",
        "authentication_required",
        "invalid_token_response",
        "invalid_rotation",
        "recovery_expired",
        "storage_unavailable",
        "access_expired",
    }
)


def _refresh_diagnostics(coordinator: Any) -> dict[str, Any]:
    """Export only bounded state metadata, never a pending rotation or tokens."""

    client = getattr(coordinator, "client", None)
    raw = getattr(client, "refresh_diagnostics", None)
    raw = raw if isinstance(raw, dict) else {}
    state, reason = raw.get("state"), raw.get("reason")
    status, retry = raw.get("http_status"), raw.get("retry_after")
    return {
        "state": (
            state
            if type(state) is str
            and state in {"idle", "retry_pending", "reauth_required"}
            else "unknown"
        ),
        "reason": (
            reason if type(reason) is str and reason in _REFRESH_REASONS else None
        ),
        "http_status": status if type(status) is int and 100 <= status <= 599 else None,
        "retry_after": retry if type(retry) is int and 0 <= retry <= 86400 else None,
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: Any
) -> dict[str, Any]:
    """Return support data without account, device, location, or usage details."""

    del hass
    coordinator = entry.runtime_data.coordinator
    data: MedusaData | None = coordinator.data
    return {
        "entry_data": async_redact_data(dict(entry.data), TO_REDACT),
        "options": async_redact_data(dict(entry.options), TO_REDACT),
        "coordinator": {
            "last_update_success": coordinator.last_update_success,
            "last_exception_type": (
                type(coordinator.last_exception).__name__
                if coordinator.last_exception is not None
                else None
            ),
        },
        "authentication": _refresh_diagnostics(coordinator),
        "devices": _anonymized_devices(data),
    }


def _anonymized_devices(data: MedusaData | None) -> list[dict[str, Any]]:
    """Expose only operational field availability and explicitly safe states."""

    if data is None:
        return []
    diagnostics: list[dict[str, Any]] = []
    for index, device_id in enumerate(sorted(data.devices), start=1):
        device = data.devices[device_id]
        pressure_test = device.last_pressure_test
        diagnostics.append(
            {
                "reference": f"device_{index}",
                "connectivity": device.connectivity,
                "connectivity_state": device.connectivity_state,
                "connectivity_updated_at_available": (
                    device.connectivity_updated_at is not None
                ),
                "telemetry_state": device.telemetry_state,
                "valve_state": device.valve_state,
                "valve_state_updated_at_available": (
                    device.valve_state_updated_at is not None
                ),
                "leak_detected": device.leak_detected,
                "leak_state_updated_at_available": (
                    device.leak_state_updated_at is not None
                ),
                "active_alarm_count": device.active_alarm_count,
                "firmware_version_available": device.firmware_version is not None,
                "hardware_version_available": device.hardware_version is not None,
                "last_seen_available": device.last_seen is not None,
                "last_synced_available": device.last_synced_at is not None,
                "pressure_available": device.pressure_bar is not None,
                "raw_pressure_mbar_available": device.last_pressure_mbar is not None,
                "last_pressure_at_available": device.last_pressure_at is not None,
                "last_pressure_test_available": pressure_test is not None,
                "last_pressure_test_result": (
                    pressure_test.result
                    if pressure_test is not None
                    and pressure_test.result in ("passed", "failed", "inconclusive")
                    else None
                ),
                "last_pressure_test_completed_at_available": pressure_test is not None,
                "water_temperature_available": (device.water_temperature_c is not None),
                "last_temperature_at_available": device.last_temperature_at is not None,
                "ambient_temperature_available": (
                    device.ambient_temperature_c is not None
                ),
                "wifi_signal_available": device.rssi_dbm is not None,
                "total_consumption_available": (device.total_volume_liters is not None),
                "today_consumption_available": device_id in data.today_consumption,
            }
        )
    return diagnostics
