"""Runtime constants shared by the HA adapter and device-client core."""

from __future__ import annotations

import logging

_LOGGER = logging.getLogger("custom_components.allpowers_ble.client")

_RECONNECT_JITTER_RATIO = 0.15
_RSSI_UPDATE_MIN_DELTA = 3
_RSSI_UPDATE_MAX_INTERVAL = 30.0
_SETTINGS_KEEPALIVE_RETRY_MAX_DELAY = 30.0
_UNEXPECTED_TASK_RECOVERY_LIMIT = 3
_UNEXPECTED_TASK_RECOVERY_MAX_DELAY = 8.0
