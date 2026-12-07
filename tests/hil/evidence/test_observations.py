"""Exported recovery, stability, and soak observations."""

import json
from pathlib import Path
import zipfile
from scripts.hil.evidence import export_archive, verify_public_archive
from scripts.hil.storage import write_run, write_scenario_progress
from scripts.hil.trace import _save_private_trace


def test_public_nonwrite_observation_summaries_are_typed_and_redacted() -> None:
    from scripts.hil.evidence import _public_observation, _valid_public_observation

    recovery = _public_observation(
        "recovery_reconnect",
        {
            "step_id": "recovered_session",
            "outcome": "pass",
            "connected": True,
            "status_fresh": True,
            "session_generation_before": 4,
            "session_generation_after": 5,
            "disconnect_observed": True,
            "ha_observation": "ha_recovered",
            "route": "local_adapter",
            "reason": "private address aa:bb:cc:dd:ee:ff recovered",
        },
    )
    assert recovery["expected"] == "verified session observation and fresh status"
    assert recovery["actual"] == "ha_recovered"
    assert recovery["observation"]["session_generation_after"] == 5
    assert recovery["observation"]["route"] == "local_adapter"
    assert recovery["limitation_reason"] == "precondition_or_observation_incomplete"
    assert "aa:bb:cc:dd:ee:ff" not in json.dumps(recovery)

    vendor_stable = _public_observation(
        "recovery_reconnect",
        {
            "step_id": "recovered_session",
            "outcome": "pass",
            "connected": True,
            "status_fresh": True,
            "session_generation_before": 4,
            "session_generation_after": 4,
            "disconnect_observed": False,
            "ha_observation": "ha_stable",
            "operator_app_result": "could_not_connect",
            "fresh_status_telemetry": True,
            "trace_complete": True,
            "route_verified": True,
            "route": "active_proxy",
        },
    )
    assert vendor_stable["actual"] == "ha_stable"
    assert vendor_stable["observation"]["operator_app_result"] == "could_not_connect"
    assert vendor_stable["observation"]["ha_observation"] == "ha_stable"
    assert _valid_public_observation(vendor_stable["observation"])

    soak = _public_observation(
        "soak_24h_observation",
        {
            "step_id": "soak_segment",
            "outcome": "inconclusive",
            "segment": 2,
            "sample_count": 14,
            "measured_seconds": 3900.0,
            "maximum_gap_seconds": 300.0,
            "trace_count": 1,
            "dropped_traces": 0,
            "clock_discontinuities": 0,
            "restart_discontinuity": True,
            "reason": "process restart makes an unobserved interval unknowable",
        },
    )
    assert soak["expected"] == "24 hours of uninterrupted measured observations"
    assert soak["actual"] == "inconclusive"
    assert soak["observation"]["sample_count"] == 14
    assert soak["observation"]["maximum_gap_seconds"] == 300.0
    assert soak["limitation_reason"] == "restart_discontinuity"
    completed_soak = _public_observation(
        "soak_24h_observation", {"step_id": "soak_segment", "outcome": "pass"}
    )
    assert completed_soak["actual"] == "completed"

    short_stability = _public_observation(
        "short_stability_observation",
        {
            "step_id": "soak_segment",
            "outcome": "inconclusive",
            "segment": 1,
            "sample_count": 8,
            "measured_seconds": 420.0,
            "maximum_gap_seconds": 60.0,
            "trace_count": 1,
            "dropped_traces": 0,
            "clock_discontinuities": 0,
            "fresh_status_sample_count": 8,
            "status_notification_marker_available": True,
            "status_notifications_observed": 0,
            "route_verified": True,
            "trace_complete": False,
            "disconnect_observed": True,
            "route": "local_adapter",
            "station_model": "R600",
            "station_hardware_revision": "0.3",
            "station_firmware_revision": "0.2",
            "operator_mode": "interactive",
            "reason": "BLE/runtime disconnect observed; physical cause unknown",
        },
    )
    assert (
        short_stability["expected"]
        == "30 minutes of uninterrupted measured observations"
    )
    assert short_stability["actual"] == "inconclusive"
    assert short_stability["observation"]["measured_seconds"] == 420.0
    assert short_stability["observation"]["fresh_status_sample_count"] == 8
    assert (
        short_stability["observation"]["status_notification_marker_available"] is True
    )
    assert short_stability["observation"]["status_notifications_observed"] == 0
    assert short_stability["observation"]["route_verified"] is True
    assert short_stability["observation"]["trace_complete"] is False
    assert short_stability["observation"]["disconnect_observed"] is True
    assert short_stability["observation"]["station_model"] == "R600"
    assert short_stability["observation"]["operator_mode"] == "interactive"

    valid_observation = short_stability["observation"]
    invalid_observations = (
        {**valid_observation, "status_notification_marker_available": "yes"},
        {**valid_observation, "status_notification_marker_available": 1},
        {**valid_observation, "status_notifications_observed": "arbitrary text"},
        {**valid_observation, "status_notifications_observed": True},
        {**valid_observation, "status_notifications_observed": -1},
        {**valid_observation, "status_notifications_observed": 1_000_001},
    )
    assert all(not _valid_public_observation(item) for item in invalid_observations)


def test_recovery_route_observation_exports_with_controlled_scenario_summary(
    tmp_path: Path,
) -> None:
    run_id = "0123456789abcdef"
    private = write_run(
        tmp_path,
        "recovery",
        {"schema_version": 1},
        {"schema_version": 1, "run_id": run_id},
    )
    event = {
        "schema_version": 1,
        "seq": 1,
        "utc": "2026-11-05T00:00:00+00:00",
        "elapsed_ms": 1.0,
        "run_id": run_id,
        "scenario_id": "recovery_reconnect",
        "layer": "gatt_api",
        "session_generation": 2,
        "observed_route": "unverified",
        "event": "route_observed",
    }
    trace_dir = private / "traces" / "recovery"
    trace_dir.mkdir(parents=True)
    _save_private_trace(
        trace_dir,
        {
            "schema_version": 1,
            "capture_id": "private-recovery-capture",
            "run_id": run_id,
            "scenario_id": "recovery_reconnect",
            "requested_route": "auto",
            "capture_layer": "gatt_api_not_rf",
            "private_raw_bytes": True,
            "has_gatt_frames": False,
            "closed": True,
            "expired": False,
            "termination_reason": "requested_stop",
            "qualification_allowed": False,
            "observed_route": "unverified",
            "complete": True,
            "dropped_events": 0,
            "dropped_frames": 0,
            "event_count": 1,
            "frame_count": 0,
            "events": [event],
            "frames": [],
        },
    )
    write_scenario_progress(
        private,
        run_id,
        "recovery_reconnect",
        "c" * 64,
        [
            {
                "step_id": "baseline",
                "outcome": "pass",
                "connected": True,
                "status_fresh": True,
                "session_generation": 1,
            },
            {
                "step_id": "operator_action",
                "outcome": "pass",
                "action": "vendor-app contention",
                "operator_confirmed": True,
                "operator_app_result": "could_not_connect",
            },
            {
                "step_id": "recovered_session",
                "outcome": "inconclusive",
                "trace": "traces/recovery",
                "connected": True,
                "status_fresh": True,
                "session_generation_before": 1,
                "session_generation_after": 2,
                "disconnect_observed": True,
                "trace_complete": True,
                "route": "unverified",
                "operator_app_result": "could_not_connect",
                "ha_observation": "inconclusive",
                "fresh_status_telemetry": False,
                "route_verified": False,
            },
        ],
    )
    archive = export_archive(tmp_path / "recovery", confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        scenarios = json.loads(exported.read("public/scenarios.json"))
        assert scenarios["scenario_id"] == "recovery_reconnect"
        recovered = scenarios["steps"][2]
        assert recovered["expected"] == "verified session observation and fresh status"
        assert recovered["actual"] == "inconclusive"
        assert recovered["observation"]["operator_app_result"] == "could_not_connect"
        assert recovered["observation"]["ha_observation"] == "inconclusive"
        assert recovered["observation"]["fresh_status_telemetry"] is False
        assert recovered["observation_evidence"] == ["capture-0001:1"]
        assert recovered["missing_observation_evidence"] is False
        report = exported.read("public/report.md")
        assert b"Scenario: `recovery_reconnect`" in report
        assert b"verified session observation and fresh status" in report
        assert b"operator_app_result `could_not_connect`" in report
        assert b"observed `inconclusive`" in report
        assert b"ha_observation `inconclusive`" in report
        assert b"fresh_status_telemetry `False`" in report
        verified = verify_public_archive(archive)
        assert isinstance(verified, dict)
        assert verified["qualification_status"] == "inconclusive"


def test_ordinary_recovery_export_preserves_reconnected_semantics_when_inconclusive(
    tmp_path: Path,
) -> None:
    run_id = "0123456789abcdef"
    private = write_run(
        tmp_path,
        "ordinary-recovery",
        {"schema_version": 1},
        {"schema_version": 1, "run_id": run_id},
    )
    write_scenario_progress(
        private,
        run_id,
        "recovery_reconnect",
        "d" * 64,
        [
            {"step_id": "baseline", "outcome": "pass", "session_generation": 1},
            {
                "step_id": "operator_action",
                "outcome": "pass",
                "action": "route interruption and restoration",
                "operator_confirmed": True,
            },
            {
                "step_id": "recovered_session",
                "outcome": "inconclusive",
                "connected": True,
                "status_fresh": True,
                "session_generation_before": 1,
                "session_generation_after": 2,
                "disconnect_observed": True,
                "trace_complete": False,
                "route": "unverified",
                "route_verified": False,
                "physical_outcome": "unable_to_observe",
            },
        ],
    )

    archive = export_archive(tmp_path / "ordinary-recovery", confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        scenarios = json.loads(exported.read("public/scenarios.json"))
        recovered = scenarios["steps"][2]
        assert recovered["outcome"] == "inconclusive"
        assert recovered["actual"] == "reconnected"
        assert "ha_observation" not in recovered["observation"]
        assert recovered["observation"]["route_verified"] is False


def test_soak_summary_exports_metrics_without_private_samples(tmp_path: Path) -> None:
    run_id = "0123456789abcdef"
    private = write_run(
        tmp_path,
        "soak",
        {"schema_version": 1},
        {"schema_version": 1, "run_id": run_id},
    )
    write_scenario_progress(
        private,
        run_id,
        "soak_24h_observation",
        "d" * 64,
        [
            {
                "step_id": "soak_segment",
                "segment": 1,
                "outcome": "inconclusive",
                "measured_seconds": 1800.0,
                "sample_count": 7,
                "trace_count": 0,
                "maximum_gap_seconds": 300.0,
                "dropped_traces": 1,
                "clock_discontinuities": 0,
                "restart_discontinuity": True,
                "reason": "process restart makes the unobserved interval unknowable",
            }
        ],
    )
    (private / "soak_samples_001.jsonl").write_text(
        '{"event":"sample","private_state":"192.168.1.25"}\n', encoding="utf-8"
    )
    archive = export_archive(tmp_path / "soak", confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        scenarios = json.loads(exported.read("public/scenarios.json"))
        step = scenarios["steps"][0]
        assert scenarios["scenario_id"] == "soak_24h_observation"
        assert step["expected"] == "24 hours of uninterrupted measured observations"
        assert step["actual"] == "inconclusive"
        assert step["observation"]["sample_count"] == 7
        assert step["observation"]["maximum_gap_seconds"] == 300.0
        assert "soak_samples_001.jsonl" not in exported.namelist()
        assert b"192.168.1.25" not in b"".join(
            exported.read(name) for name in exported.namelist()
        )
        verified = verify_public_archive(archive)
        assert isinstance(verified, dict)
        assert verified["qualification_status"] == "inconclusive"


def test_short_stability_export_keeps_its_own_scenario_identity(tmp_path: Path) -> None:
    run_id = "0123456789abcdef"
    private = write_run(
        tmp_path,
        "short-stability",
        {"schema_version": 1},
        {"schema_version": 1, "run_id": run_id},
    )
    write_scenario_progress(
        private,
        run_id,
        "short_stability_observation",
        "e" * 64,
        [
            {
                "step_id": "soak_segment",
                "segment": 1,
                "outcome": "pass",
                "measured_seconds": 1800.0,
                "sample_count": 31,
                "fresh_status_sample_count": 31,
                "trace_count": 6,
                "maximum_gap_seconds": 60.0,
                "dropped_traces": 0,
                "clock_discontinuities": 0,
                "route_verified": True,
                "trace_complete": True,
                "route": "local_adapter",
                "reason": "completed uninterrupted short observation",
            }
        ],
    )
    (private / "stability_samples_001.jsonl").write_text(
        '{"event":"sample","private_state":"192.168.1.25"}\n',
        encoding="utf-8",
    )
    archive = export_archive(tmp_path / "short-stability", confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        scenarios = json.loads(exported.read("public/scenarios.json"))
        assert scenarios["scenario_id"] == "short_stability_observation"
        assert scenarios["scenario_id"] != "soak_24h_observation"
        assert scenarios["steps"][0]["actual"] == "pass"
        assert "stability_samples_001.jsonl" not in exported.namelist()
        assert b"192.168.1.25" not in b"".join(
            exported.read(name) for name in exported.namelist()
        )
