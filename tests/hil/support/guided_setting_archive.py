"""Build shared guided settings archives for review tests."""

from __future__ import annotations
import hashlib
import json
from pathlib import Path
from typing import Any, cast
from scripts.hil.evidence import verify_public_archive
from tests.hil.support.archives import _captured_archive
from tests.hil.support.import_archive_fixtures import _rewrite_capture_archive
from tests.hil.support.tier_plans import complete_plan_steps


def _guided_setting_action_artifacts(
    observed_route: str, source_run_id: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    from scripts.hil.evidence import _public_tier_artifact

    artifacts: list[dict[str, Any]] = []
    refs = []
    all_hashes = []
    action_refs = []
    for index, state in enumerate((True, False), start=1):
        transaction_id = f"settings-transaction-{index}"
        frame = bytearray.fromhex(
            "a56500b1010202010100" if state else "a56500b1010202000100"
        )
        checksum = 0
        for value in frame[:-1]:
            checksum ^= value
        frame[-1] = checksum
        scenario_id = "settings_eco_mode"
        stamp = f"2026-11-09T12:00:0{index}+00:00"
        events = [
            {
                "schema_version": 2,
                "seq": seq,
                "utc": stamp,
                "elapsed_ms": float(seq * 100),
                "run_id": source_run_id,
                "scenario_id": scenario_id,
                "layer": "gatt_api",
                "session_generation": 3,
                "observed_route": observed_route,
                "event": event,
                "transaction_kind": "settings",
                "transaction_id": transaction_id,
                **(
                    {"reason": "matching_validated_telemetry"}
                    if event == "transaction_confirmed"
                    else {}
                ),
            }
            for seq, event in enumerate(
                ("write_attempt", "transaction_submitted", "transaction_confirmed"),
                start=2,
            )
        ]
        events.insert(
            0,
            {
                "schema_version": 2,
                "seq": 1,
                "utc": stamp,
                "elapsed_ms": 100.0,
                "run_id": source_run_id,
                "scenario_id": scenario_id,
                "layer": "gatt_api",
                "session_generation": 3,
                "observed_route": observed_route,
                "event": "route_observed",
            },
        )
        frames = [
            {
                **events[1],
                "direction": "tx",
                "command_type": "settings_control",
                "frame_validation": "validated_tx",
                "hex": frame.hex(),
            }
        ]
        events_bytes = b"".join(
            (json.dumps(row, sort_keys=True) + "\n").encode() for row in events
        )
        frames_bytes = b"".join(
            (json.dumps(row, sort_keys=True) + "\n").encode() for row in frames
        )
        trace_value = {
            "schema_version": 2,
            "scenario_id": scenario_id,
            "capture_id": f"synthetic-setting-capture-{index}",
            "requested_route": observed_route,
            "observed_route": observed_route,
            "complete": True,
            "event_count": len(events),
            "frame_count": len(frames),
            "dropped_events": 0,
            "dropped_frames": 0,
        }
        trace_bytes = (json.dumps(trace_value, sort_keys=True) + "\n").encode()
        source_rows = [
            (
                "trace.json",
                trace_bytes,
                _public_tier_artifact(
                    "trace.json",
                    trace_bytes,
                    trace_files={
                        "events.jsonl": events_bytes,
                        "frames.jsonl": frames_bytes,
                    },
                ),
            ),
            (
                "events.jsonl",
                events_bytes,
                _public_tier_artifact("events.jsonl", events_bytes),
            ),
            (
                "frames.jsonl",
                frames_bytes,
                _public_tier_artifact("frames.jsonl", frames_bytes),
            ),
        ]
        trace_hashes = []
        for _name, contents, projected in source_rows:
            digest = hashlib.sha256(contents).hexdigest()
            trace_hashes.append(digest)
            all_hashes.append(digest)
            artifact_id = f"step-01-evidence-{len(artifacts) + 1:02d}"
            artifacts.append(
                {
                    "artifact_id": artifact_id,
                    "source_sha256": digest,
                    "content": projected,
                }
            )
            refs.append({"artifact_id": artifact_id, "source_sha256": digest})
        action_refs.append(
            {
                "outcome": "confirmed",
                "confirmed": True,
                "trace_valid": True,
                "trace_complete": True,
                "route": observed_route,
                "trace_route": observed_route,
                "session_generation": 3,
                "transaction": {
                    "transaction_id": transaction_id,
                    "write_seq": 2,
                    "submitted_seq": 3,
                    "confirmed_seq": 4,
                    "session_generation": 3,
                    "kind": "settings",
                    "command_type": "settings_control",
                },
                "trace_evidence": [
                    {"path": f"action-{index}/{name}", "sha256": digest}
                    for (name, _contents, _projected), digest in zip(
                        source_rows, trace_hashes, strict=True
                    )
                ],
            }
        )
    return artifacts, refs, all_hashes, action_refs


def _guided_setting_review_archive(
    path: Path,
    *,
    observed_route: str = "local_adapter",
    safe_disabled_car_charger: bool = False,
) -> Path:
    """Build a synthetic public archive with one complete settings cycle."""
    from scripts.hil.evidence import _public_tier_artifact, _public_tier_plan

    source_run_id = "abcdef0123456789"
    archive = _captured_archive(
        path / "source",
        "local_adapter",
        "1.1",
        source_run_id,
        bronze_reviewable=True,
    )
    artifacts, refs, all_hashes, action_refs = _guided_setting_action_artifacts(
        observed_route, source_run_id
    )

    guide = {
        "schema_version": 1,
        "step_id": "eco_mode_reversal",
        "outcome": "pass",
        "initial_state": False,
        "target_state": True,
        "restored_state": False,
        "physical_change_outcome": "correct",
        "physical_restore_outcome": "correct",
        "actions": action_refs,
    }
    guide_bytes = (json.dumps(guide, sort_keys=True) + "\n").encode()
    guide_hash = hashlib.sha256(guide_bytes).hexdigest()
    all_hashes.append(guide_hash)
    guide_id = f"step-01-evidence-{len(artifacts) + 1:02d}"
    artifacts.append(
        {
            "artifact_id": guide_id,
            "source_sha256": guide_hash,
            "content": _public_tier_artifact(
                "tier-eco_mode_reversal.json", guide_bytes
            ),
        }
    )
    refs.append({"artifact_id": guide_id, "source_sha256": guide_hash})
    execution = {
        "schema_version": 1,
        "run_id": source_run_id,
        "requested_tier": "gold",
        "execution_tier": "gold",
        "attained_tier": None,
        "review_state": "pending",
        "qualification_status": "inconclusive",
        "steps": [
            {
                "step_id": "eco_mode_reversal",
                "outcome": "pass",
                "human_review": "pending",
                "authorization_context": "production",
                "authorization_context_source": "runtime_production_authorized",
                "machine_evidence_sha256": sorted(set(all_hashes)),
                "machine_evidence": refs,
            }
        ],
    }
    public_execution = {
        key: value for key, value in execution.items() if key != "run_id"
    }
    public_execution["schema_version"] = 2
    member_updates = {
        "tier-execution.json": (
            json.dumps(public_execution, sort_keys=True) + "\n"
        ).encode(),
        "tier-artifacts.json": (
            json.dumps({"schema_version": 2, "artifacts": artifacts}, sort_keys=True)
            + "\n"
        ).encode(),
    }
    if safe_disabled_car_charger:
        cast(Any, execution["steps"]).append(
            {
                "step_id": "car_charger_reversal",
                "outcome": "pending_review",
                "reason": "optional control is safely disabled; pending explicit reviewed exclusion",
                "safe_disable_proof": {
                    "runtime_option_enabled": False,
                    "normal_control_available": False,
                },
                "machine_evidence_sha256": [],
                "machine_evidence": [],
            }
        )
        public_execution["steps"] = execution["steps"]
        member_updates["tier-execution.json"] = (
            json.dumps(public_execution, sort_keys=True) + "\n"
        ).encode()
        _manifest, public_members, _archive_digest = verify_public_archive(
            archive, include_contents=True
        )
        session = json.loads(cast(Any, public_members)["session.json"])
        session_data = session["data"]
        session_data["runtime_capabilities"]["capabilities"]["car_charger_enabled"] = (
            False
        )
        session_data["runtime_capabilities"].update(
            available=True,
            schema_version=2,
            verified=True,
            identity_conflicted=False,
            model="R600",
            hardware_revision="0.3",
            firmware_revision="1.1",
            connected=True,
            settings_fresh=True,
            pending_transaction=False,
            session_generation=1,
            features={
                "car_charger": {
                    "physical_presence": "unknown",
                    "runtime_ready": True,
                }
            },
        )
        session_data["controls"] = {
            "car_charger": {
                "available": False,
                "availability_verified": True,
            }
        }
        session_data["test_plan"] = {
            "schema_version": 1,
            "requested_tier": "gold",
            "execution_tier": "gold",
            "attained_tier": None,
            "review_state": "pending",
            "device": {
                "model": "R600",
                "hardware_revision": "0.3",
                "firmware_revision": "1.1",
                "verified_route": "local_adapter",
            },
            "operator_actions_estimate": 1,
            "restoration_plan": "Restore each changed control to its original state.",
            "steps": [
                {
                    "id": "car_charger_reversal",
                    "feature": "car_charger",
                    "action": "exclude",
                    "eligibility": "review_required",
                    "physical_presence": "unknown",
                    "outcome": "pending",
                    "human_review": "pending",
                    "reasons": [
                        "optional control is disabled by policy and its normal HA control is unavailable; explicit review is required"
                    ],
                    "required_evidence": [],
                    "safe_disable_proof": {
                        "runtime_option_enabled": False,
                        "normal_control_available": False,
                    },
                }
            ],
        }
        session_data["test_plan"] = _public_tier_plan(
            complete_plan_steps(session_data["test_plan"])
        )
        public_execution = json.loads(member_updates["tier-execution.json"])
        public_artifacts = json.loads(member_updates["tier-artifacts.json"])
        captures = cast(Any, _manifest)["captures"]
        route = (
            captures["by_capture"][0]["route"]
            if len({item["route"] for item in captures["by_capture"]}) == 1
            else "mixed"
            if captures["by_capture"]
            else "unverified"
        )
        from scripts.hil.evidence import _render_report

        member_updates["session.json"] = (
            json.dumps(session, sort_keys=True) + "\n"
        ).encode()
        member_updates["report.md"] = _render_report(
            session_data["run_id"],
            json.loads(cast(Any, public_members)["environment.json"]),
            session,
            json.loads(cast(Any, public_members)["scenarios.json"]),
            captures["events"],
            captures["count"],
            route,
            public_execution,
            public_artifacts,
            json.loads(cast(Any, public_members)["tier-bronze-read-only.json"]),
            captures["by_capture"],
        )
    return _rewrite_capture_archive(
        archive,
        path / "guided-settings.zip",
        capture_updates={},
        member_updates=member_updates,
    )
