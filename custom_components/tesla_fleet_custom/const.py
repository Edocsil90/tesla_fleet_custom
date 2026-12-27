"""Constants for the Tesla Fleet Custom integration."""

from __future__ import annotations

from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "tesla_fleet_custom"
MANUFACTURER: Final = "Tesla"

PLATFORMS: Final[list[Platform]] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.DEVICE_TRACKER,
    Platform.LOCK,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]

# --- Config entry data -------------------------------------------------------
CONF_REFRESH_TOKEN: Final = "refresh_token"  # noqa: S105 - key name, not a secret
CONF_EXPIRES_AT: Final = "expires_at"
CONF_TLS_PROFILE: Final = "tls_profile"
CONF_PROXY_URL: Final = "proxy_url"
CONF_PROXY_CA_CERT: Final = "proxy_ca_cert"
CONF_PROXY_READS: Final = "proxy_reads"
CONF_VINS: Final = "vins"
CONF_POLLING_DISABLED: Final = "polling_disabled"

# --- Config entry options ----------------------------------------------------
CONF_ACTIVE_INTERVAL: Final = "active_interval"
CONF_SLEEP_WINDOW: Final = "sleep_window"
CONF_WAKE_ON_START: Final = "wake_on_start"
CONF_PIN_HASH: Final = "pin_hash"
CONF_PIN_SALT: Final = "pin_salt"
CONF_BLUETOOTH_URL: Final = "bluetooth_url"
CONF_MQTT_ENABLED: Final = "mqtt_enabled"
CONF_MQTT_PREFIX: Final = "mqtt_prefix"
CONF_MQTT_CAR_ID: Final = "mqtt_car_id"

# Options form only: never stored.
CONF_REMOVE_PIN: Final = "remove_pin"

# --- Defaults and limits (seconds) -------------------------------------------
DEFAULT_SCAN_INTERVAL: Final = 600
MIN_SCAN_INTERVAL: Final = 60
DEFAULT_ACTIVE_INTERVAL: Final = 300
MIN_ACTIVE_INTERVAL: Final = 30
MAX_INTERVAL: Final = 86400

# A Tesla needs roughly 10 to 20 minutes without vehicle_data requests before
# it can fall asleep.
DEFAULT_SLEEP_WINDOW: Final = 1260
MAX_SLEEP_WINDOW: Final = 7200

# Consecutive "nothing is happening" polls before the car is left alone.
IDLE_POLLS_BEFORE_SLEEP: Final = 2

# While TeslaMate pushes data over MQTT, REST is only a safety net.
MQTT_REST_INTERVAL: Final = 1800

WAKE_TIMEOUT: Final = 90
WAKE_POLL_INTERVAL: Final = 5
COMMAND_REFRESH_DELAY: Final = 5

DEFAULT_WAKE_ON_START: Final = False
DEFAULT_MQTT_ENABLED: Final = False
DEFAULT_MQTT_PREFIX: Final = "teslamate"
DEFAULT_MQTT_CAR_ID: Final = 0  # 0 = find the car by its VIN topic

# --- Services ----------------------------------------------------------------
SERVICE_OPEN_WITH_PIN: Final = "open_with_pin"
SERVICE_REMOTE_START: Final = "remote_start"
SERVICE_TRIGGER_HOMELINK: Final = "trigger_homelink"
ATTR_PIN: Final = "pin"
PIN_PATTERN: Final = r"^\d{4,8}$"
