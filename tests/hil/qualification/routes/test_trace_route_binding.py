"""Route binding checks at the higher-tier review consumer boundary."""

from __future__ import annotations

import pytest

from scripts.hil.review_wizard import _trace_operation_reference


@pytest.mark.parametrize(
    ("metadata_route", "event_route", "expected"),
    [
        pytest.param("local_adapter", "local_adapter", True, id="positive"),
        pytest.param("active_proxy", "local_adapter", False, id="metadata-only"),
        pytest.param("local_adapter", "active_proxy", False, id="events-only"),
    ],
)
def test_review_trace_operation_requires_matching_metadata_and_event_routes(
    metadata_route: str, event_route: str, expected: bool
) -> None:
    trace_digest = "c" * 64
    transaction_digest = "a" * 64
    frame_digest = "b" * 64
    action = {
        "session_generation": 7,
        "transaction": {
            "kind": "settings",
            "session_generation": 7,
            "transaction_sha256": transaction_digest,
            "write_seq": 1,
            "submitted_seq": 2,
            "confirmed_seq": 3,
        },
        "trace_evidence_sha256": [trace_digest],
    }
    events = [
        {
            "seq": seq,
            "event": name,
            "observed_route": event_route,
            "session_generation": 7,
            "transaction_sha256": transaction_digest,
            "transaction_kind": "settings",
            "transaction_reason": "matching_validated_telemetry",
        }
        for seq, name in (
            (1, "write_attempt"),
            (2, "transaction_submitted"),
            (3, "transaction_confirmed"),
        )
    ]
    trace = {
        "kind": "gatt_trace_metadata",
        "observed_route": metadata_route,
        "complete": True,
        "dropped_events": 0,
        "dropped_frames": 0,
        "events": events,
        "frames": [
            {
                "event": "write_attempt",
                "direction": "tx",
                "frame_validation": "validated_tx",
                "session_generation": 7,
                "seq": 1,
                "transaction_sha256": transaction_digest,
                "command_type": "settings_control",
                "setting_states": {"eco_mode": True},
                "frame_sha256": frame_digest,
            }
        ],
    }

    result = _trace_operation_reference(
        action,
        {trace_digest: trace},
        feature="eco_mode",
        state=True,
        route="local_adapter",
        action_index=0,
        action_stage="transition",
        step_id="eco_mode_reversal",
    )

    assert (result is not None) is expected
    if expected:
        assert result == {
            "trace_sha256": trace_digest,
            "frame_sha256": frame_digest,
            "frame_seq": 1,
            "transaction_sha256": transaction_digest,
            "session_generation": 7,
            "source_action_index": 0,
            "action_stage": "transition",
            "source_step_id": "eco_mode_reversal",
            "requested_state": True,
        }
