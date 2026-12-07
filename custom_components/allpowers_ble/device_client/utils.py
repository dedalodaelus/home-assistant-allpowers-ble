"""Small standard-library helpers shared by the device-client runtime."""

from __future__ import annotations

from datetime import datetime, timezone


def _utcnow() -> datetime:
    """Return a timezone-aware timestamp for human-readable diagnostics."""
    return datetime.now(timezone.utc)
