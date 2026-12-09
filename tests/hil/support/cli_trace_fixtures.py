"""Authenticated trace fake shared by CLI trace and recovery tests."""

from __future__ import annotations

from scripts.hil import api
from tests.hil.support.cli_fixtures import APIObject, FakeHA, RegistryData


class TraceHA(FakeHA):
    """Simulated authenticated WS response, including lost-stop retry."""

    def __init__(self, registry: RegistryData) -> None:
        super().__init__(registry)
        self.run_id: str | None = None
        self.scenario_id: str | None = None
        self.closed = False
        self.lose_stop_reply = False
        self.tamper = False
        self.no_frames = False
        self.runtime_stopped = False
        self.bad_result: str | None = None
        self.requested_route: str | None = None

    def websocket(self, commands: list[APIObject]) -> list[APIObject]:
        command = commands[0]
        typ = command["type"]
        self.calls.append(("ws", typ))
        if typ == "allpowers_ble/hil/start":
            self.run_id = command["run_id"]
            self.scenario_id = command["scenario_id"]
            self.requested_route = command["requested_route"]
            return [
                {
                    "schema_version": 1,
                    "capture_id": "private-capture",
                    "ttl_seconds": 120,
                }
            ]
        if typ == "allpowers_ble/hil/stop":
            self.closed = True
            if self.lose_stop_reply:
                self.lose_stop_reply = False
                raise api.HAAPIError("Lost stop acknowledgement")
        if typ not in ("allpowers_ble/hil/stop", "allpowers_ble/hil/fetch"):
            raise AssertionError("Unexpected command")
        assert self.run_id is not None
        assert self.scenario_id is not None
        assert self.requested_route is not None
        common = {
            "schema_version": 1,
            "seq": 1,
            "utc": "2026-11-05T00:00:00+00:00",
            "elapsed_ms": 1.0,
            "run_id": self.run_id,
            "scenario_id": self.scenario_id,
            "layer": "gatt_api",
            "session_generation": 1,
            "observed_route": "unverified",
            "event": "write_attempt",
            "transaction_id": None,
        }
        events = [common.copy()]
        frames = (
            []
            if self.no_frames
            else [
                {
                    **common,
                    "direction": "tx",
                    "command_type": "status_request",
                    "frame_validation": "validated_tx",
                    "hex": "a565b1000106010000000000",
                }
            ]
        )
        result = {
            "schema_version": 1,
            "capture_id": "private-capture",
            "run_id": "incorrect" if self.tamper else self.run_id,
            "scenario_id": self.scenario_id,
            "requested_route": self.requested_route,
            "capture_layer": "gatt_api_not_rf",
            "private_raw_bytes": True,
            "has_gatt_frames": bool(frames),
            "closed": self.closed,
            "expired": False,
            "termination_reason": (
                "runtime_stopped" if self.runtime_stopped else "requested_stop"
            ),
            "qualification_allowed": False,
            "observed_route": "unverified",
            "complete": self.closed and not self.runtime_stopped,
            "dropped_events": 0,
            "dropped_frames": 0,
            "event_count": len(events),
            "frame_count": len(frames),
            "events": events,
            "frames": frames,
        }
        if self.bad_result == "missing_schema":
            result.pop("schema_version")
        elif self.bad_result == "negative_drop":
            result["dropped_events"] = -1
        elif self.bad_result == "bad_hex":
            frames[0]["hex"] = "oops"
        elif self.bad_result == "odd_hex":
            frames[0]["hex"] = "abc"
        elif self.bad_result == "orphan_frame":
            frames[0]["seq"] = 2
        elif self.bad_result == "duplicate_seq":
            events.append(events[0].copy())
            result["event_count"] = len(events)
        elif self.bad_result == "out_of_order":
            events[0]["seq"] = 2
            events.append({**common, "seq": 1})
            result["event_count"] = len(events)
        elif self.bad_result == "row_scenario":
            frames[0]["scenario_id"] = "wrong"
        elif self.bad_result == "bad_timestamp":
            events[0]["utc"] = "invalid"
        elif self.bad_result == "nonutc_timestamp":
            events[0]["utc"] = "2026-11-05T01:00:00+01:00"
        elif self.bad_result == "missing_timing":
            events[0].pop("elapsed_ms")
        elif self.bad_result == "bad_generation":
            events[0]["session_generation"] = "ble-secret"
        elif self.bad_result == "bad_direction":
            frames[0]["direction"] = "rx"
        elif self.bad_result == "bad_opcode":
            frames[0]["command_type"] = "invalid_command"
        elif self.bad_result == "bad_validation":
            frames[0]["frame_validation"] = "unvalidated_chunk"
        elif self.bad_result == "bad_event":
            events[0]["event"] = "invalid event"
        elif self.bad_result == "bad_count":
            result["frame_count"] = 7
        elif self.bad_result == "contradictory_complete":
            result["complete"] = False
        elif self.bad_result == "not_private":
            result["private_raw_bytes"] = False
        elif self.bad_result == "wrong_route":
            result["requested_route"] = "other"
        elif self.bad_result == "invalid_frames":
            result["frames"] = [{"seq": 1}, None]
        elif self.bad_result == "frame_generation_mismatch":
            frames[0]["session_generation"] = 2
        elif self.bad_result == "frame_time_mismatch":
            frames[0]["elapsed_ms"] = 2.0
        elif self.bad_result == "frame_utc_mismatch":
            frames[0]["utc"] = "2026-11-05T00:00:01+00:00"
        elif self.bad_result == "frame_transaction_mismatch":
            frames[0]["transaction_id"] = "tx-different-1"
        elif self.bad_result == "frame_transaction_missing":
            frames[0].pop("transaction_id")
        elif self.bad_result == "elapsed_backwards":
            events.append({**common, "seq": 2, "elapsed_ms": 0.5})
            result["event_count"] = len(events)
        elif self.bad_result == "equal_elapsed":
            events.append({**common, "seq": 2})
            result["event_count"] = len(events)
        elif self.bad_result == "observer_loss":
            result["dropped_events"] = 1
            result["complete"] = False
        elif self.bad_result == "orphan_with_drops":
            frames[0]["seq"] = 2
            result["dropped_events"] = 1
            result["complete"] = False
        elif self.bad_result == "matching_with_drops_but_mismatched":
            frames[0]["transaction_id"] = "tx-different-1"
            result["dropped_events"] = 1
            result["complete"] = False
        return [result]
