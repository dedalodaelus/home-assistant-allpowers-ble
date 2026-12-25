"""Tier review planning and fail-closed eligibility contracts."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from scripts.hil._qualification import context as qualification_context
from scripts.hil.api import HAAPIError
from scripts.hil.evidence import export_archive, verify_public_archive
from scripts.hil.importer import import_archive

from tests.hil.support.archives import _captured_archive, _matrix
from tests.hil.support.guided_setting_archive import _guided_setting_review_archive
from tests.hil.support.import_archive_fixtures import _public_archive
from tests.hil.support.import_review_fixtures import _tty
from tests.hil.support.qualification_fixtures import _matrix_fixture


def test_tier_review_audit_is_bound_to_feature_phase_and_archive(
    tmp_path: Path,
) -> None:
    from scripts.hil.review import _tier_review_file

    now = datetime.now(UTC)
    run = {
        "run_id": "archive-sample",
        "archive_sha256": "a" * 64,
        "captured_at": (now - timedelta(seconds=1)).isoformat(),
    }

    def reference(index: int, state: bool) -> dict[str, Any]:
        return {
            "trace_sha256": ("b" if index == 0 else "c") * 64,
            "frame_sha256": ("d" if index == 0 else "e") * 64,
            "transaction_sha256": ("f" if index == 0 else "a") * 64,
            "frame_seq": index + 1,
            "session_generation": 4,
            "source_action_index": index,
            "action_stage": "transition" if index == 0 else "restoration",
            "source_step_id": "eco_mode_reversal",
            "requested_state": state,
        }

    payload: dict[str, Any] = {
        "schema_version": 1,
        "tier": "gold",
        "archive_sha256": run["archive_sha256"],
        "run_id": run["run_id"],
        "reviewed_by": "reviewer one",
        "reviewed_at": now.isoformat(),
        "reviewer_independent_from_operator": True,
        "transitions": [
            {
                "step_id": "eco_mode_reversal",
                "initial_state": False,
                "target_state": True,
                "change_frame_evidence": reference(0, True),
                "restore_frame_evidence": reference(1, False),
                "final_restore_frame_evidence": reference(1, False),
                "change_trace_sha256": ["b" * 64],
                "restore_trace_sha256": ["c" * 64],
                "final_restore_trace_sha256": ["c" * 64],
                "final_restore_state": False,
                "physical_change_confirmed": True,
                "physical_restoration_confirmed": True,
                "final_restoration_confirmed": True,
                "production_authorization_confirmed": True,
            }
        ],
        "scenarios": [],
    }
    path = tmp_path / "tier-review.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert _tier_review_file(path, run, "gold")[0] == "reviewer one"
    payload["transitions"][0]["restore_frame_evidence"]["source_action_index"] = 0
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(HAAPIError, match="frame reference"):
        _tier_review_file(path, run, "gold")


def _work_mode_review(now: datetime, run: dict[str, Any]) -> dict[str, Any]:
    def reference(index: int, state: int) -> dict[str, Any]:
        return {
            "trace_sha256": ("b" if index == 0 else "c") * 64,
            "frame_sha256": ("d" if index == 0 else "e") * 64,
            "transaction_sha256": ("f" if index == 0 else "a") * 64,
            "frame_seq": index + 1,
            "session_generation": 4,
            "source_action_index": index,
            "action_stage": "transition" if index == 0 else "restoration",
            "source_step_id": "work_mode_reversal",
            "requested_state": state,
        }

    return {
        "schema_version": 1,
        "tier": "gold",
        "archive_sha256": run["archive_sha256"],
        "run_id": run["run_id"],
        "reviewed_by": "reviewer one",
        "reviewed_at": now.isoformat(),
        "reviewer_independent_from_operator": True,
        "transitions": [
            {
                "step_id": "work_mode_reversal",
                "initial_state": 0,
                "target_state": 2,
                "change_frame_evidence": reference(0, 2),
                "restore_frame_evidence": reference(1, 0),
                "final_restore_frame_evidence": reference(1, 0),
                "change_trace_sha256": ["b" * 64],
                "restore_trace_sha256": ["c" * 64],
                "final_restore_trace_sha256": ["c" * 64],
                "final_restore_state": 0,
                "physical_change_confirmed": True,
                "physical_restoration_confirmed": True,
                "final_restoration_confirmed": True,
                "production_authorization_confirmed": True,
            }
        ],
        "scenarios": [],
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("initial_state", 0.0),
        ("initial_state", False),
        ("target_state", 2.0),
        ("target_state", 3),
        ("final_restore_state", False),
        ("final_restore_state", 0.0),
    ],
)
def test_tier_review_rejects_integer_setting_state_lookalikes(
    tmp_path: Path, field: str, value: Any
) -> None:
    from scripts.hil.review import _tier_review_file

    now = datetime.now(UTC)
    run = {
        "run_id": "archive-sample",
        "archive_sha256": "a" * 64,
        "captured_at": (now - timedelta(seconds=1)).isoformat(),
    }
    payload = _work_mode_review(now, run)
    path = tmp_path / "tier-review.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert _tier_review_file(path, run, "gold")[0] == "reviewer one"
    payload["transitions"][0][field] = value
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(HAAPIError, match="Tier review transition is malformed"):
        _tier_review_file(path, run, "gold")


@pytest.mark.parametrize(
    ("tier", "blocker"),
    [
        (
            "silver",
            "imported machine proof did not produce a supported schema-v3 result",
        ),
        (
            "gold",
            "imported machine proof did not produce a supported schema-v3 result",
        ),
        ("platinum", "continuous 24-hour soak evidence"),
    ],
)
def test_higher_tier_review_fails_closed_when_public_proof_is_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tier: str,
    blocker: str,
) -> None:
    from scripts.hil.review_wizard import interactive_review

    archive = _public_archive(tmp_path / "source", guided_tier=True)
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    run_id = json.loads(matrix_path.read_text(encoding="utf-8"))["revisions"][0][
        "runs"
    ][0]["run_id"]

    class TTY:
        @staticmethod
        def isatty() -> bool:
            return True

    before = matrix_path.read_bytes()
    monkeypatch.setattr("sys.stdin", TTY())
    assert (
        interactive_review(matrix_path, run_id=run_id, tier=tier, repo_root=tmp_path)
        == 2
    )
    output = capsys.readouterr().out
    assert blocker in output
    assert "Model / hardware revision: ALLPOWERS R600 / 0.3" in output
    assert f"Run ID: {run_id}" in output
    assert "Session ID:" in output
    assert "Build fingerprint:" in output
    assert matrix_path.read_bytes() == before


def test_interactive_higher_tier_review_does_not_infer_off_from_on_restoration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hil.review_wizard import (
        _has_trace_operation,
        _interactive_higher_tier_review,
    )

    def trace(target: bool) -> dict[str, Any]:
        transaction_id = "output-on" if target else "output-off"
        transaction_sha256 = hashlib.sha256(transaction_id.encode()).hexdigest()
        return {
            "kind": "gatt_trace_metadata",
            "observed_route": "local_adapter",
            "complete": True,
            "dropped_events": 0,
            "dropped_frames": 0,
            "frames": [
                {
                    "seq": 1,
                    "event": "write_attempt",
                    "direction": "tx",
                    "command_type": "output_control",
                    "frame_validation": "validated_tx",
                    "session_generation": 3,
                    "frame_sha256": ("a" if target else "b") * 64,
                    "transaction_sha256": transaction_sha256,
                    "output_states": {
                        "ac_output": target,
                        "dc_output": False,
                        "light_output": False,
                    },
                }
            ],
            "events": [
                {
                    "seq": seq,
                    "event": event,
                    "session_generation": 3,
                    "observed_route": "local_adapter",
                    "transaction_kind": "output",
                    "transaction_sha256": transaction_sha256,
                    **(
                        {"transaction_reason": "matching_validated_telemetry"}
                        if event == "transaction_confirmed"
                        else {}
                    ),
                }
                for seq, event in (
                    (1, "write_attempt"),
                    (2, "transaction_submitted"),
                    (3, "transaction_confirmed"),
                )
            ],
        }

    change_sha, restore_sha = "a" * 64, "b" * 64
    guide = {
        "kind": "guided_step_evidence",
        "step_id": "ac_output_cycle",
        "outcome": "pass",
        "initial_state": "off",
        "target_state": "on",
        "restored_state": "off",
        "physical_change_outcome": "correct",
        "physical_restore_outcome": "correct",
        "actions": [
            {
                "outcome": "confirmed",
                "confirmed": True,
                "trace_valid": True,
                "trace_complete": True,
                "route": "local_adapter",
                "session_generation": 3,
                "transaction": {
                    "kind": "output",
                    "session_generation": 3,
                    "transaction_sha256": hashlib.sha256(b"output-on").hexdigest(),
                    "write_seq": 1,
                    "submitted_seq": 2,
                    "confirmed_seq": 3,
                },
                "trace_evidence_sha256": [change_sha],
            },
            {
                "outcome": "confirmed",
                "confirmed": True,
                "trace_valid": True,
                "trace_complete": True,
                "route": "local_adapter",
                "session_generation": 3,
                "transaction": {
                    "kind": "output",
                    "session_generation": 3,
                    "transaction_sha256": hashlib.sha256(b"output-off").hexdigest(),
                    "write_seq": 1,
                    "submitted_seq": 2,
                    "confirmed_seq": 3,
                },
                "trace_evidence_sha256": [restore_sha],
            },
        ],
    }
    artifacts = {
        "artifacts": [
            {"artifact_id": "step-01-evidence-01", "content": guide},
            {"source_sha256": change_sha, "content": trace(True)},
            {"source_sha256": restore_sha, "content": trace(False)},
        ]
    }
    traces_by_digest = {change_sha: trace(True), restore_sha: trace(False)}
    assert _has_trace_operation(
        cast(dict[str, Any], guide["actions"][0]),
        traces_by_digest,
        feature="ac_output",
        state="on",
        route="local_adapter",
    )
    assert _has_trace_operation(
        cast(dict[str, Any], guide["actions"][1]),
        traces_by_digest,
        feature="ac_output",
        state="off",
        route="local_adapter",
    )
    execution = {
        "steps": [
            {
                "step_id": "ac_output_cycle",
                "machine_evidence": [{"artifact_id": "step-01-evidence-01"}],
                "authorization_context": "production",
                "authorization_context_source": "runtime_production_authorized",
            }
        ]
    }
    members = {
        "tier-artifacts.json": json.dumps(artifacts).encode(),
        "tier-execution.json": json.dumps(execution).encode(),
    }

    class TTY:
        @staticmethod
        def isatty() -> bool:
            return True

    answers = iter(["reviewer one", "yes", "yes", "yes", "no"])
    prompts: list[str] = []
    monkeypatch.setattr("sys.stdin", TTY())

    def answer(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", answer)
    result = _interactive_higher_tier_review(
        tier="silver",
        run={
            "run_id": "archive-example",
            "archive_sha256": "d" * 64,
            "route": "local_adapter",
        },
        members=members,
        repo_root=tmp_path,
    )

    assert result == 2
    assert len(prompts) == 0
    output = capsys.readouterr().out
    assert "both on and off transitions" in output
    assert "No PASS can be recorded" in output
    audit_files = list((tmp_path / "hil-results" / "tier-reviews").glob("*.json"))
    assert audit_files == []


def test_import_review_and_apply_generates_scoped_gold_setting_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hil import qualification_validation as validate_hil_qualification
    from scripts.hil.review_wizard import interactive_review
    from scripts.hil.tiers import evaluate_tiers

    archive = _guided_setting_review_archive(tmp_path / "archive")
    verify_public_archive(archive)
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    run_id = matrix["revisions"][0]["runs"][0]["run_id"]
    imported_run = matrix["revisions"][0]["runs"][0]

    _tty(monkeypatch)
    answers = iter(["1", "HIL operator", "yes", "yes", "yes", "APPLY REVIEW"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    assert (
        interactive_review(matrix_path, run_id=run_id, tier="gold", repo_root=tmp_path)
        == 0
    )
    output = capsys.readouterr().out
    assert "reviewed_capabilities" in output
    assert "Model / hardware revision: ALLPOWERS R600 / 0.3" in output
    assert f"Run ID: {run_id}" in output
    assert f"Session ID: {imported_run['session_id']}" in output
    assert f"Observed route: {imported_run['route']}" in output
    assert f"Firmware: {imported_run['firmware_version']}" in output
    assert f"Build fingerprint: {imported_run['build_fingerprint']}" in output

    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    run = matrix["revisions"][0]["runs"][0]
    capability = run["write_capabilities"]["eco_mode"]
    assert capability["status"] == "pass"
    assert capability["physical_review"]["outcome"] == "confirmed_pass"
    assert capability["physical_review"]["reviewed_by"] == "HIL operator"
    assert capability["physical_review"]["assurance"] == "operator_attested"
    assert run["authorization_context"] == "production"
    assert run["authorization_context_source"] == "reviewed_production_session"
    assert any("eco_mode-restoration.json" in item for item in capability["evidence"])
    errors, _ = validate_hil_qualification.validate_matrix(
        matrix, matrix_path=matrix_path, require_pass=False, max_age_days=None
    )
    assert errors == []
    assert evaluate_tiers(matrix)["tiers"][0]["tier"] == "unqualified"


def test_reviewed_safe_disabled_car_charger_is_excluded_unverified(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.hil import qualification_validation as validate_hil_qualification
    from scripts.hil.review_wizard import interactive_review
    from scripts.hil.tiers import evaluate_tiers

    archive = _guided_setting_review_archive(
        tmp_path / "archive", safe_disabled_car_charger=True
    )
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    run_id = matrix["revisions"][0]["runs"][0]["run_id"]

    _tty(monkeypatch)
    answers = iter(["1", "HIL operator", "yes", "yes", "yes", "yes", "APPLY REVIEW"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    assert (
        interactive_review(matrix_path, run_id=run_id, tier="gold", repo_root=tmp_path)
        == 0
    )

    reviewed = json.loads(matrix_path.read_text(encoding="utf-8"))
    contract = reviewed["revisions"][0]["feature_contract"]["car_charger"]
    assert contract["status"] == "excluded"
    assert contract["safely_disabled"] is True
    assert "excluded/unverified" in contract["rationale"]
    errors, _ = validate_hil_qualification.validate_matrix(
        reviewed,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
    )
    assert errors == []
    tier = evaluate_tiers(reviewed)["tiers"][0]
    assert tier["tier"] != "gold"
    assert any(
        "car_charger (excluded/unverified" in item for item in tier["exclusions"]
    )


def test_safe_disabled_car_charger_public_export_review_and_gold_are_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from argparse import Namespace

    from scripts.hil import cli
    from scripts.hil import qualification_validation as validate_hil_qualification
    from scripts.hil.discovery import Device
    from scripts.hil.guided import build_tier_plan
    from scripts.hil.onboard import assess_run_gate
    from scripts.hil.review_wizard import interactive_review

    from custom_components.allpowers_ble.device_client.model_support import (
        ModelFeature,
        identify_model,
        model_feature_capability,
    )

    source_run_id = "abcdef0123456789"
    _captured_archive(
        tmp_path / "source",
        "local_adapter",
        "1.1",
        source_run_id,
        bronze_reviewable=True,
    )
    run_root = tmp_path / "source" / f"run-{source_run_id}"
    private = run_root / "private"
    session_path = private / "session.json"
    session = json.loads(session_path.read_text(encoding="utf-8"))

    support = identify_model("R600", hardware_version="0.3", raw_hardware_version=0x03)
    capabilities = {
        "schema_version": 2,
        "model": support.model,
        "profile": support.profile,
        "hardware_revision": "0.3",
        "firmware_revision": "1.1",
        "verified": True,
        "identity_conflicted": False,
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "pending_transaction": False,
        "session_generation": 4,
        "capabilities": {
            "read_telemetry": True,
            "write_output_controls": True,
            "write_settings_controls": True,
            "car_charger_enabled": False,
        },
        "features": {
            feature.value: {
                "physical_presence": model_feature_capability(
                    support, feature
                ).physical_presence.value,
                "production_authorized": model_feature_capability(
                    support, feature
                ).production_authorized,
                "candidate_hil_eligible": model_feature_capability(
                    support, feature
                ).hil_candidate_eligible,
                "runtime_ready": True,
            }
            for feature in ModelFeature
        },
    }
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="1.1",
        state_entities={},
        entry_state="loaded",
        config_entry_id="private-entry",
        control_entities={},
    )
    controls = cli._scenario_controls(cast(Any, object()), device, capabilities)
    assert controls["car_charger"] == {
        "available": False,
        "state": None,
        "options": [],
        "availability_verified": True,
        "eligible": False,
        "candidate_eligible": False,
    }
    plan = build_tier_plan(
        "gold",
        capabilities,
        controls,
        observed_route="local_adapter",
    )
    exclusion = next(
        step for step in plan["steps"] if step["id"] == "car_charger_reversal"
    )
    assert exclusion["action"] == "exclude"
    assert exclusion["eligibility"] == "review_required"
    session["route"] = {"requested": "local_adapter"}
    session["runtime_capabilities"] = capabilities
    session["controls"] = controls
    session["test_plan"] = plan
    session_path.write_text(json.dumps(session, sort_keys=True), encoding="utf-8")

    class NoWriteAPI:
        def __init__(self) -> None:
            self.write_calls: list[Any] = []

        @staticmethod
        def discovery() -> tuple[list[Any], list[Any], None, list[Any]]:
            return (
                [],
                [
                    {
                        "id": "private-device",
                        "config_entry_id": "private-entry",
                        "identifiers": [["allpowers_ble", "private-id"]],
                        "model": "R600",
                    }
                ],
                None,
                [
                    {
                        "entry_id": "private-entry",
                        "domain": "allpowers_ble",
                        "state": "loaded",
                    }
                ],
            )

        @staticmethod
        def hil_capabilities(_entry_id: str) -> dict[str, Any]:
            return capabilities

        def call_control(self, *args: Any, **kwargs: Any) -> None:
            self.write_calls.append((args, kwargs))
            raise AssertionError("an exclusion must not issue a control write")

        def websocket(self, *_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("an exclusion must not start a GATT trace")

    api_fake = NoWriteAPI()
    focused_plan = {**plan, "steps": [exclusion]}
    assert (
        cli._execute_tier_suite(
            cast(Any, api_fake),
            Namespace(route="local_adapter", output_root=private, non_interactive=True),
            device,
            {},
            private,
            source_run_id,
            focused_plan,
            capabilities,
        )
        == 0
    )
    assert api_fake.write_calls == []
    blockers = assess_run_gate(
        private,
        run_result=0,
        requested_tier="gold",
    )
    assert not any(item["outcome"] == "invalid_exclusion" for item in blockers)

    archive = export_archive(run_root, confirmed=True)
    _manifest, public, _archive_sha = verify_public_archive(
        archive, include_contents=True
    )
    assert isinstance(public, dict)
    public_execution = json.loads(public["tier-execution.json"])
    public_exclusion = next(
        row
        for row in public_execution["steps"]
        if row["step_id"] == "car_charger_reversal"
    )
    assert public_exclusion["reason"] == (
        "optional control is safely disabled; pending explicit reviewed exclusion"
    )
    assert public_exclusion["safe_disable_proof"] == {
        "runtime_option_enabled": False,
        "normal_control_available": False,
    }
    public_session = json.loads(public["session.json"])["data"]
    assert public_session["controls"]["car_charger"] == {
        "available": False,
        "availability_verified": True,
    }
    assert public_session["runtime_capabilities"]["settings_fresh"] is True
    assert {
        key: public_session["runtime_capabilities"][key]
        for key in ("model", "hardware_revision", "firmware_revision")
    } == {
        "model": "R600",
        "hardware_revision": "0.3",
        "firmware_revision": "1.1",
    }
    assert public_session["runtime_capabilities"]["features"]["car_charger"] == {
        "physical_presence": "unknown",
        "runtime_ready": True,
    }

    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    imported = json.loads(matrix_path.read_text(encoding="utf-8"))
    imported_run = imported["revisions"][0]["runs"][0]
    _tty(monkeypatch)
    answers = iter(["1", "HIL reviewer", "yes", "APPLY REVIEW"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    assert (
        interactive_review(
            matrix_path,
            run_id=imported_run["run_id"],
            tier="gold",
            repo_root=tmp_path,
        )
        == 0
    )
    capsys.readouterr()
    reviewed_import = json.loads(matrix_path.read_text(encoding="utf-8"))
    exclusion_contract = reviewed_import["revisions"][0]["feature_contract"]

    # Supply independently validated Gold evidence for the mandatory features;
    # this imported run contributes only the reviewed optional-control exclusion.
    gold = _matrix_fixture(tmp_path, "gold", run_id="other-gold-run")
    gold_revision = gold["revisions"][0]
    gold_revision["runs"][0]["feature_presence"]["car_charger"] = {"status": "unknown"}
    gold_revision["runs"][0]["write_capabilities"]["car_charger"] = {
        "status": "pending",
        "evidence": [],
    }
    gold_revision["feature_contract"] = exclusion_contract
    gold_revision["runs"].extend(reviewed_import["revisions"][0]["runs"])
    combined = {**gold, "revisions": [gold_revision]}
    matrix_path.write_text(json.dumps(combined, indent=2) + "\n", encoding="utf-8")
    errors, _ = validate_hil_qualification.validate_matrix(
        combined,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
    )
    assert errors == []
    tier = __import__("scripts.hil.tiers", fromlist=["evaluate_tiers"]).evaluate_tiers(
        combined
    )["tiers"][0]
    assert tier["tier"] == "gold"
    assert "car_charger (excluded/unverified; safely disabled)" in tier["exclusions"]

    # Any regression in the independent Gold requirements still downgrades the
    # same reviewed matrix, despite the valid car_charger exclusion contract.
    for failure in ("output", "setting", "reconnect", "restoration"):
        changed = json.loads(json.dumps(combined))
        mandatory_run = next(
            run
            for run in changed["revisions"][0]["runs"]
            if run["run_id"] == "other-gold-run"
        )
        if failure == "output":
            mandatory_run["write_capabilities"]["ac_output"]["status"] = "pending"
        elif failure == "setting":
            mandatory_run["write_capabilities"]["eco_mode"]["status"] = "pending"
        elif failure == "reconnect":
            mandatory_run["scenarios"]["reconnect_failover"]["status"] = "pending"
        else:
            mandatory_run["write_capabilities"]["ac_output"]["physical_review"][
                "output_transitions"
            ] = []
        assert (
            __import__("scripts.hil.tiers", fromlist=["evaluate_tiers"]).evaluate_tiers(
                changed
            )["tiers"][0]["tier"]
            != "gold"
        )

    source_session_path = tmp_path / exclusion_contract["car_charger"]["evidence"][0]
    feature_contract_artifact = json.loads(source_session_path.read_text())
    source_path = tmp_path / feature_contract_artifact["source_session"]
    original_source = source_path.read_bytes()
    altered_session = json.loads(original_source)
    altered_session["data"]["controls"]["car_charger"]["availability_verified"] = False
    source_path.write_text(json.dumps(altered_session), encoding="utf-8")
    tampered_errors, _ = validate_hil_qualification.validate_matrix(
        combined,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
    )
    assert any("feature_contract" in error for error in tampered_errors)
    assert (
        __import__("scripts.hil.tiers", fromlist=["evaluate_tiers"]).evaluate_tiers(
            combined
        )["tiers"][0]["tier"]
        != "gold"
    )
    source_path.write_bytes(original_source)
