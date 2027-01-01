"""HA-independent constants shared by the device-client package."""

from __future__ import annotations

import logging
from typing import Final

SERVICE_UUID: Final = "0000fff0-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID: Final = "0000fff1-0000-1000-8000-00805f9b34fb"
WRITE_UUID: Final = "0000fff2-0000-1000-8000-00805f9b34fb"

CONF_STATUS_INTERVAL: Final = "status_interval"
CONF_STALE_TIMEOUT: Final = "stale_timeout"
CONF_WATCHDOG_TIMEOUT: Final = "watchdog_timeout"
CONF_RECONNECT_MAX_DELAY: Final = "reconnect_max_delay"
CONF_SETTINGS_STALE_TIMEOUT: Final = "settings_stale_timeout"
CONF_SETTINGS_KEEPALIVE: Final = "settings_keepalive"
CONF_SETTINGS_KEEPALIVE_INTERVAL: Final = "settings_keepalive_interval"
CONF_ENABLE_CAR_CHARGER: Final = "enable_car_charger"
CONF_EXPERIMENTAL_AC_OUTPUT_SCOPE: Final = "experimental_ac_output_scope"
CONF_EXPERIMENTAL_DC_OUTPUT_SCOPE: Final = "experimental_dc_output_scope"

DEFAULT_STATUS_INTERVAL: Final = 20.0
DEFAULT_STALE_TIMEOUT: Final = 30.0
DEFAULT_WATCHDOG_TIMEOUT: Final = 45.0
DEFAULT_RECONNECT_MAX_DELAY: Final = 60.0
DEFAULT_SETTINGS_STALE_TIMEOUT: Final = 600.0
DEFAULT_SETTINGS_KEEPALIVE: Final = False
DEFAULT_SETTINGS_KEEPALIVE_INTERVAL: Final = 540.0
# Provisional command confirmation windows; physical latency evidence is not yet
# available for this candidate build.
OUTPUT_CONFIRMATION_TIMEOUT: Final = 30.0
SETTINGS_CONFIRMATION_TIMEOUT: Final = 60.0
DEFAULT_ENABLE_CAR_CHARGER: Final = False

MIN_STATUS_INTERVAL: Final = 10.0
MAX_STATUS_INTERVAL: Final = 120.0
MIN_STALE_TIMEOUT: Final = 15.0
MAX_STALE_TIMEOUT: Final = 300.0
MIN_WATCHDOG_TIMEOUT: Final = 25.0
MAX_WATCHDOG_TIMEOUT: Final = 600.0
MIN_RECONNECT_MAX_DELAY: Final = 5.0
MAX_RECONNECT_MAX_DELAY: Final = 300.0
MIN_SETTINGS_STALE_TIMEOUT: Final = 60.0
MAX_SETTINGS_STALE_TIMEOUT: Final = 3600.0
MIN_SETTINGS_KEEPALIVE_INTERVAL: Final = 60.0
MAX_SETTINGS_KEEPALIVE_INTERVAL: Final = 540.0

INITIAL_CONNECT_TIMEOUT: Final = 20.0
INITIAL_DATA_TIMEOUT: Final = 25.0
CONNECTION_ATTEMPTS: Final = 1
WRITE_TIMEOUT: Final = 10.0
# Covers one bounded lock owner, the two 30-second ESPHome subscribe/CCCD
# operations, and the initial status write. Also bounds BlueZ StartNotify,
# whose D-Bus call has no timeout in the supported Bleak backend.
RUNTIME_GATT_SETUP_TIMEOUT: Final = 2 * WRITE_TIMEOUT + 2 * 30.0
COMMAND_REFRESH_DELAY: Final = 0.35
OUTPUT_SHADOW_TIMEOUT: Final = 5.0
SETTINGS_SHADOW_TIMEOUT: Final = 10.0

_LOGGER = logging.getLogger("custom_components.allpowers_ble.client")

_RECONNECT_JITTER_RATIO = 0.15
_RSSI_UPDATE_MIN_DELTA = 3
_RSSI_UPDATE_MAX_INTERVAL = 30.0
_SETTINGS_KEEPALIVE_RETRY_MAX_DELAY = 30.0
_STATUS_POLL_RETRY_MAX_DELAY = 30.0
_UNEXPECTED_TASK_RECOVERY_LIMIT = 3
_UNEXPECTED_TASK_RECOVERY_MAX_DELAY = 8.0
