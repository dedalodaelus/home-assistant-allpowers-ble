"""Standalone projection of the integration's one-byte revision format."""

from __future__ import annotations

from ._api.types import HAAPIError


def _format_version(raw: int) -> str:
    high, low = divmod(raw, 16)
    return f"{high}.{low}" if high <= 9 and low <= 9 else f"0x{raw:02X}"


def parse_capability_version(
    value: object, raw: object
) -> tuple[str | None, int | None]:
    """Check a live pair and handle absent versions from older integrations."""
    if value is None and raw is None:
        return None, None
    if type(raw) is int and 0 <= raw <= 255:
        canonical = _format_version(raw)
        if raw == 0 and (value is None or value == canonical):
            return None, None
        if value is None and canonical.startswith("0x"):
            # Older hosts emitted the byte but suppressed its hex representation.
            return None, None
        if raw and isinstance(value, str) and value == canonical:
            return value, raw
    raise HAAPIError("Malformed HIL version metadata")
