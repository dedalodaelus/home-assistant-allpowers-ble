"""Shared, one-attempt cleanup for HIL output trace captures."""

from __future__ import annotations

from typing import Any

from .api import HAAPIError, HAClient


def stop_output_capture(
    api: HAClient,
    entry_id: str,
    capture_id: str,
    row: dict[str, Any],
    failure_field: str,
) -> dict[str, Any] | None:
    """Attempt one stop and record only sanitized cleanup status."""
    try:
        return api.websocket(
            [
                {
                    "type": "allpowers_ble/hil/stop",
                    "entry_id": entry_id,
                    "capture_id": capture_id,
                }
            ]
        )[0]
    except KeyboardInterrupt:
        row[failure_field] = True
        raise
    except HAAPIError, OSError:
        row[failure_field] = True
        return None
