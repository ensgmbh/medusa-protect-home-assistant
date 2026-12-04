"""Constants for the Medusa Protect integration."""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "medusa_protect"
NAME = "Medusa Protect"

API_BASE_URL = "https://api.medusa-protect.com/v1"
API_ENVIRONMENTS = {
    "production": API_BASE_URL,
    "development": "https://dev-go-api.medusa-protect.com/v1",
}
DEFAULT_ENVIRONMENT = "development"
API_CLIENT_HEADER = "home-assistant"
HA_AUTH_VERSION = 2
DEFAULT_REQUEST_TIMEOUT = 12
DEFAULT_RATE_LIMIT_BACKOFF = 300

CONF_ACCESS_TOKEN = "access_token"
CONF_ACCESS_TOKEN_EXPIRES_AT = "access_token_expires_at"
CONF_AUTH_VERSION = "auth_version"
CONF_ENVIRONMENT = "environment"
CONF_SESSION_ID = "session_id"
CONF_SCOPES = "scopes"
CONF_CUSTOMER_ID = "customer_id"
CONF_REFRESH_TOKEN_EXPIRES_AT = "refresh_token_expires_at"
CONF_CONSUMPTION_INTERVAL = "consumption_interval"
CONF_DEVICE_ID = "device_id"
CONF_EMAIL = "email"
CONF_ALLOW_VALVE_CLOSE = "allow_valve_close"
CONF_ALLOWED_CLOSE_DEVICE_IDS = "allowed_close_device_ids"
CONF_ALLOWED_OPEN_DEVICE_IDS = "allowed_open_device_ids"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_SCAN_INTERVAL = "scan_interval"

DEFAULT_CONSUMPTION_INTERVAL = 1800
DEFAULT_SCAN_INTERVAL = 120
MIN_CONSUMPTION_INTERVAL = 900
MAX_CONSUMPTION_INTERVAL = 3600
MIN_SCAN_INTERVAL = 60
MAX_SCAN_INTERVAL = 900

DEFAULT_UPDATE_INTERVAL = timedelta(seconds=DEFAULT_SCAN_INTERVAL)

PLATFORMS = ("binary_sensor", "button", "sensor")
