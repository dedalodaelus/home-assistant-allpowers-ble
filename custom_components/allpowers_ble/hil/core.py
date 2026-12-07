"""Home Assistant independent HIL capture and trace primitives."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from datetime import UTC, datetime
import secrets
from time import monotonic
from typing import Any

from ..device_client.models import ConnectedRoute
from ..device_client.observer import ClientObserver
from ..protocol.codec import (
    HEADER,
    SETTINGS_WRITE_COMMAND,
    STATUS_COMMAND,
    STATUS_REQUEST,
    xor_checksum,
)

SCHEMA_VERSION = 2
TTL = 120
MAX_EVENTS = 256
MAX_FRAMES = 128
SEALED_RETRIEVAL_SECONDS = 30
MAX_SEALED_CAPTURES = 4


def classify_tx(frame: bytes | bytearray) -> str:
    """Only classify complete known TX wire formats, never arbitrary bytes."""
    if bytes(frame) == STATUS_REQUEST:
        return "status_request"
    if len(frame) not in (9, 10) or frame[:2] != HEADER:
        return "unknown"
    if frame[2] != 0 or xor_checksum(frame) or frame[3:5] != bytes((0xB1, 0x01)):
        return "unknown"
    if len(frame) == 9 and frame[5:7] == bytes((STATUS_COMMAND, 0)):
        return "output_control"
    if len(frame) == 10 and frame[5:7] == bytes((SETTINGS_WRITE_COMMAND, 2)):
        return "settings_control"
    return "unknown"


class Capture:
    """Ephemeral private trace; no disk or HA event-bus output."""

    def __init__(
        self,
        entry_id: str | None,
        user_id: str,
        run_id: str,
        scenario_id: str,
        requested_route: str,
    ) -> None:
        self.entry_id = entry_id
        self.user_id = user_id
        self.run_id = run_id
        self.scenario_id = scenario_id
        self.requested_route = requested_route
        self.capture_id = secrets.token_urlsafe(18)
        self.started = monotonic()
        self.events: list[dict[str, Any]] = []
        self.frames: list[dict[str, Any]] = []
        self.route_observations: dict[int, dict[str, Any]] = {}
        self.dropped_events = 0
        self.dropped_frames = 0
        self.closed = False
        self.termination_reason: str | None = None
        self.seq = 0
        self.transaction_seq = 0
        self._transaction_namespace = secrets.token_urlsafe(18)
        self.sealed_at: float | None = None
        self._on_expire: Any = None
        self._on_seal: Any = None
        self._expiry_handle: asyncio.TimerHandle | None = None

    def active(self) -> bool:
        if not self.closed and monotonic() - self.started >= TTL:
            self.closed = True
            self.termination_reason = "expired"
        return not self.closed

    def new_transaction_id(self) -> str:
        """Non-identifying, cross-capture-unique transaction correlation."""
        self.transaction_seq += 1
        return f"tx-{self._transaction_namespace}-{self.transaction_seq}"

    def retrievable(self) -> bool:
        """Keep a bounded sealed retry window even when stop nears the active TTL."""
        now = monotonic()
        if self.termination_reason in ("expired", "erased"):
            return False
        if self.sealed_at is not None:
            return now - self.sealed_at < SEALED_RETRIEVAL_SECONDS
        return now - self.started < TTL

    def observe_route(self, generation: int, route: ConnectedRoute) -> None:
        """Retain one immutable connected-route proof per successful generation."""
        if not self.active():
            return
        previous = self.route_observations.get(generation)
        if previous is not None:
            # A generation cannot change its scanner, backend or private source.
            old_identity = (
                previous["observed_route"],
                previous["backend_kind"],
                previous["evidence"],
                previous.get("adapter_id"),
                previous.get("proxy_id"),
            )
            new_identity = (
                route.observed_route,
                route.backend_kind,
                route.evidence,
                route.adapter_id,
                route.proxy_id,
            )
            if old_identity != new_identity:
                self.dropped_events += 1
            return
        if len(self.route_observations) >= MAX_EVENTS:
            self.dropped_events += 1
            return
        item: dict[str, Any] = {
            "session_generation": generation,
            "observed_route": route.observed_route,
            "backend_kind": route.backend_kind,
            "evidence": route.evidence,
        }
        if route.adapter_id is not None:
            item["adapter_id"] = route.adapter_id
        if route.proxy_id is not None:
            item["proxy_id"] = route.proxy_id
        self.route_observations[generation] = item
        self.record(
            "route_observed",
            session_generation=generation,
            backend_kind=route.backend_kind,
            evidence=route.evidence,
        )
        if self.events and self.events[-1]["seq"] == self.seq:
            last_row = self.events[-1]
            item.update({key: last_row[key] for key in ("seq", "utc", "elapsed_ms")})
        else:
            item["seq"] = self.seq
            item["utc"] = datetime.now(UTC).isoformat()
            item["elapsed_ms"] = round((monotonic() - self.started) * 1000, 3)

    @staticmethod
    def summary_route(routes: list[str]) -> str:
        """Unknown connected generations veto an otherwise verified summary."""
        if not routes or "unverified" in routes:
            return "unverified"
        unique = set(routes)
        return unique.pop() if len(unique) == 1 else "mixed"

    def record(
        self,
        event: str,
        *,
        frame: bytes | bytearray | None = None,
        direction: str | None = None,
        **fields: Any,
    ) -> None:
        """Capture failures never block or alter BLE traffic."""
        try:
            if not self.active():
                return
            self.seq += 1
            generation = fields.pop("session_generation", None)
            known = self.route_observations.get(generation)
            row: dict[str, Any] = {
                "schema_version": SCHEMA_VERSION,
                "seq": self.seq,
                "utc": datetime.now(UTC).isoformat(),
                "elapsed_ms": round((monotonic() - self.started) * 1000, 3),
                "run_id": self.run_id,
                "scenario_id": self.scenario_id,
                "event": event,
                "session_generation": generation,
                "layer": "gatt_api",
                "observed_route": (
                    known["observed_route"] if known is not None else "unverified"
                ),
                **fields,
            }
            if frame is not None:
                if len(self.frames) >= MAX_FRAMES or len(frame) > 256:
                    self.dropped_frames += 1
                    row["frame_omitted"] = True
                else:
                    self.frames.append(
                        {
                            **row,
                            "direction": direction,
                            "hex": bytes(frame).hex(),
                            "command_type": (
                                classify_tx(frame) if direction == "tx" else "unknown"
                            ),
                            "frame_validation": (
                                "validated_tx"
                                if direction == "tx" and classify_tx(frame) != "unknown"
                                else "unvalidated_chunk"
                            ),
                        }
                    )
            if len(self.events) >= MAX_EVENTS:
                self.dropped_events += 1
            else:
                self.events.append(row)
        except Exception:
            self.dropped_events += 1

    def stop(self, reason: str = "requested_stop") -> None:
        """Seal once and rearm the same private erase timer for every caller."""
        if not self.active():
            return
        self.sealed_at = monotonic()
        self.termination_reason = reason
        self.closed = True
        if self._on_expire is not None:
            if self._expiry_handle is not None:
                self._expiry_handle.cancel()
            self._expiry_handle = asyncio.get_running_loop().call_later(
                SEALED_RETRIEVAL_SECONDS, self._on_expire
            )
        if self._on_seal is not None:
            self._on_seal(self)

    def erase(self) -> None:
        """Destroy transient private bytes on TTL or config-entry teardown."""
        self.closed = True
        self.termination_reason = "erased"
        self.sealed_at = monotonic()
        self.events.clear()
        self.frames.clear()
        self.route_observations.clear()
        if self._expiry_handle is not None:
            self._expiry_handle.cancel()
            self._expiry_handle = None

    def snapshot(self) -> dict[str, Any]:
        self.active()
        expired = not self.retrievable()
        return {
            "schema_version": SCHEMA_VERSION,
            "capture_id": self.capture_id,
            "run_id": self.run_id,
            "scenario_id": self.scenario_id,
            "event_count": len(self.events),
            "frame_count": len(self.frames),
            "requested_route": self.requested_route,
            "observed_route": self.summary_route(
                [item["observed_route"] for item in self.route_observations.values()]
            ),
            "route_observations": [
                item.copy() for item in self.route_observations.values()
            ],
            "capture_layer": "gatt_api_not_rf",
            "private_raw_bytes": True,
            "qualification_allowed": False,
            "has_gatt_frames": bool(self.frames),
            "closed": self.closed,
            "termination_reason": self.termination_reason,
            "expired": expired,
            "complete": (
                self.termination_reason == "requested_stop"
                and not expired
                and not self.dropped_events
                and not self.dropped_frames
            ),
            "dropped_events": self.dropped_events,
            "dropped_frames": self.dropped_frames,
            "events": [row.copy() for row in self.events],
            "frames": [row.copy() for row in self.frames],
        }


class CaptureStore:
    """One active trace plus at most four privately retrievable sealed traces."""

    def __init__(self) -> None:
        self.active: Capture | None = None
        self.active_observer: ClientObserver | None = None
        self.sealed: OrderedDict[str, Capture] = OrderedDict()

    def observer_for(self, capture: Capture) -> ClientObserver | None:
        """Only the active capture can own an attached observer."""
        return self.active_observer if self.active is capture else None

    def find(self, capture_id: str) -> Capture | None:
        """Look up an active or sealed capture without changing its retention."""
        if self.active is not None and self.active.capture_id == capture_id:
            return self.active
        return self.sealed.get(capture_id)

    def remove(self, capture: Capture) -> None:
        """Remove one exact capture, never another with a newer ID."""
        if self.active is capture:
            self.active = None
            self.active_observer = None
        if self.sealed.get(capture.capture_id) is capture:
            del self.sealed[capture.capture_id]

    def seal(self, capture: Capture) -> None:
        """Retain independent retries; FIFO evicts only the oldest sealed run."""
        self.remove(capture)
        self.sealed[capture.capture_id] = capture
        if len(self.sealed) > MAX_SEALED_CAPTURES:
            _, oldest = self.sealed.popitem(last=False)
            oldest.erase()

    def empty(self) -> bool:
        return self.active is None and not self.sealed
