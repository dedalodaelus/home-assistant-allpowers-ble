"""Validate public trace event and frame JSONL rows."""

from __future__ import annotations

from datetime import datetime
import math
import re
from typing import TypeGuard

from ...api import HAAPIError
from ..schema.common import (
    PUBLIC_EVENT_NAMES,
    PUBLIC_SCHEMA,
    _load_public_json,
    _valid_status_measurement,
)


def _finite_elapsed(value: object) -> TypeGuard[float]:
    return (type(value) is int or type(value) is float) and math.isfinite(value)


def _validate_public_jsonl(name: str, raw: bytes) -> None:
    try:
        for line in raw.splitlines():
            event = _load_public_json(line)
            if name == "frames.jsonl":
                if (
                    not isinstance(event, dict)
                    or set(event)
                    != {
                        "schema_version",
                        "capture_id",
                        "seq",
                        "direction",
                        "command_type",
                        "frame_validation",
                        "session_generation",
                        "payload_omitted",
                    }
                    or event.get("schema_version") != PUBLIC_SCHEMA
                    or event.get("direction") not in {"tx", "rx"}
                    or event.get("command_type")
                    not in {
                        "status_request",
                        "output_control",
                        "settings_control",
                        "unknown",
                    }
                    or event.get("frame_validation")
                    not in {"validated_tx", "unvalidated_chunk"}
                    or (
                        event.get("direction") == "tx"
                        and event.get("frame_validation") != "validated_tx"
                    )
                    or (
                        event.get("direction") == "rx"
                        and (
                            event.get("command_type") != "unknown"
                            or event.get("frame_validation") != "unvalidated_chunk"
                        )
                    )
                    or (
                        event.get("session_generation") is not None
                        and (
                            type(event["session_generation"]) is not int
                            or not 1 <= event["session_generation"] <= 1_000_000
                        )
                    )
                    or event.get("payload_omitted") is not True
                    or not isinstance(event.get("capture_id"), str)
                    or re.fullmatch(r"capture-[0-9]{4}", event["capture_id"]) is None
                    or type(event.get("seq")) is not int
                    or event["seq"] < 1
                ):
                    raise ValueError
                continue
            if (
                not isinstance(event, dict)
                or set(event)
                not in (
                    {
                        "schema_version",
                        "capture_id",
                        "seq",
                        "event",
                        "layer",
                        "utc",
                        "elapsed_ms",
                        "session_generation",
                        "observed_route",
                        "transaction_kind",
                    },
                    {
                        "schema_version",
                        "capture_id",
                        "seq",
                        "event",
                        "layer",
                        "utc",
                        "elapsed_ms",
                        "session_generation",
                        "observed_route",
                        "transaction_kind",
                        "status_measurement",
                    },
                )
                or event.get("schema_version") != PUBLIC_SCHEMA
                or not isinstance(event.get("capture_id"), str)
                or re.fullmatch(r"capture-[0-9]{4}", event["capture_id"]) is None
                or type(event.get("seq")) is not int
                or event["seq"] < 1
                or not isinstance(event.get("event"), str)
                or event.get("event") not in PUBLIC_EVENT_NAMES
                or "status_measurement" in event
                and (
                    event.get("event") != "status_data_decoded"
                    or not _valid_status_measurement(event["status_measurement"])
                )
                or event.get("layer") != "gatt_api"
                or not isinstance(event.get("utc"), str)
                or (
                    event.get("session_generation") is not None
                    and (
                        type(event["session_generation"]) is not int
                        or not 1 <= event["session_generation"] <= 1_000_000
                    )
                )
                or not isinstance(event.get("observed_route"), str)
                or event.get("observed_route")
                not in {"local_adapter", "active_proxy", "unverified", "mixed"}
                or event.get("transaction_kind") not in {None, "output", "settings"}
            ):
                raise ValueError
            elapsed_ms = event.get("elapsed_ms")
            if not _finite_elapsed(elapsed_ms) or elapsed_ms < 0:
                raise ValueError
            utc_value = event["utc"]
            if not isinstance(utc_value, str):
                raise ValueError
            try:
                offset = datetime.fromisoformat(utc_value).utcoffset()
            except ValueError as ex:
                raise ValueError from ex
            if offset is None or offset.total_seconds() != 0:
                raise ValueError
    except (UnicodeError, ValueError, TypeError) as exc:
        raise HAAPIError("Malformed JSONL in HIL archive") from exc
