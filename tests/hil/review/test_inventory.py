"""Inventory evidence and reviewed absence contracts."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from scripts.hil._qualification import context as qualification_context
from scripts.hil.evidence import export_archive, verify_public_archive
from scripts.hil.importer import import_archive

from tests.hil.support.archives import _captured_archive, _matrix
from tests.hil.support.import_review_fixtures import _tty
from tests.hil.support.tier_plans import complete_plan_steps


def test_inventory_preflight_survives_public_archive_and_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hil.cli import _collect_physical_inventory_preflight
    from scripts.hil.evidence import _public_tier_plan
    from scripts.hil.guided import build_tier_plan
    from scripts.hil.review_wizard import interactive_review

    from custom_components.allpowers_ble.device_client.model_support import (
        MODEL_FEATURE_PROFILES,
        ModelFeature,
        identify_model,
        model_feature_capability,
    )

    support = identify_model("R600", hardware_version="0.3", raw_hardware_version=3)
    capabilities = {
        "model": support.model,
        "profile": support.profile,
        "hardware_revision": "0.3",
        "firmware_revision": "1.1",
        "verified": support.verified,
        "identity_conflicted": False,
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
    controls = {
        name: {"available": True, "eligible": True, "state": "off"}
        for name in (
            "ac_output",
            "dc_output",
            "light",
            "eco_mode",
            "work_mode",
            "eco_timeout",
            "car_charger",
        )
    }
    inventory = _collect_physical_inventory_preflight(
        capabilities, controls, prompt=lambda _message, **_kwargs: "PRESENT"
    )
    plan = build_tier_plan(
        "gold",
        capabilities,
        controls,
        observed_route="local_adapter",
        inventory_preflight=inventory,
    )
    projected_plan = _public_tier_plan(plan)
    assert projected_plan is not None
    assert _public_tier_plan(projected_plan) == projected_plan
    tampered_plan = json.loads(json.dumps(projected_plan))
    tampered_plan["physical_inventory_preflight"]["features"]["ac_output"]["basis"] = (
        "ha_entity_visible"
    )
    assert _public_tier_plan(tampered_plan) is None
    tampered_plan = json.loads(json.dumps(projected_plan))
    next(step for step in tampered_plan["steps"] if step["feature"] == "ac_output")[
        "physical_presence"
    ] = "present"
    assert _public_tier_plan(tampered_plan) is None
    expected_inspected = {
        step["feature"]
        for step in plan["steps"]
        if step.get("inventory_preflight") == "operator_inspected_present"
    }
    assert expected_inspected
    assert set(projected_plan["physical_inventory_preflight"]["features"]) == (
        expected_inspected
    )
    for step in projected_plan["steps"]:
        if step["feature"] in expected_inspected:
            assert step["physical_presence"] == "unknown"
            assert step["inventory_preflight"] == "operator_inspected_present"

    uninspected_plan = build_tier_plan(
        "gold", capabilities, controls, observed_route="local_adapter"
    )
    uninspected_public = _public_tier_plan(uninspected_plan)
    assert uninspected_public is not None
    assert uninspected_public["physical_inventory_preflight"]["features"] == {}
    for step in uninspected_public["steps"]:
        if step["feature"] in expected_inspected:
            assert step["physical_presence"] == "unknown"
            assert step["inventory_preflight"] == "unknown"
    unauthorized_capabilities = json.loads(json.dumps(capabilities))
    unauthorized_capabilities["features"]["eco_mode"]["production_authorized"] = False
    unauthorized_plan = build_tier_plan(
        "gold",
        unauthorized_capabilities,
        controls,
        observed_route="local_adapter",
        inventory_preflight=inventory,
    )
    unauthorized_public = _public_tier_plan(unauthorized_plan)
    assert unauthorized_public is not None
    assert (
        "eco_mode"
        not in unauthorized_public["physical_inventory_preflight"]["features"]
    )
    unauthorized_eco = next(
        step for step in unauthorized_public["steps"] if step["feature"] == "eco_mode"
    )
    assert unauthorized_eco["physical_presence"] == "unknown"
    assert unauthorized_eco["inventory_preflight"] == "unknown"
    lite_profile = MODEL_FEATURE_PROFILES["ap-r1500-lite-hw-0.1-evidence"]
    lite_capabilities = {
        "model": lite_profile.model,
        "profile": lite_profile.profile,
        "hardware_revision": lite_profile.hardware_revision,
        "firmware_revision": "1.1",
        "verified": False,
        "identity_conflicted": False,
        "features": {
            feature.value: {
                "physical_presence": declaration.physical_presence.value,
                "production_authorized": declaration.production_authorized,
                "candidate_hil_eligible": declaration.hil_candidate_eligible,
                "runtime_ready": True,
            }
            for feature, declaration in lite_profile.features.items()
        },
    }
    lite_controls = {
        name: {
            "available": name != "light",
            "eligible": False,
            "state": "off",
        }
        for name in controls
    }
    absent_plan = build_tier_plan(
        "gold",
        lite_capabilities,
        lite_controls,
        observed_route="local_adapter",
        inventory_preflight={
            "light_output": {
                "outcome": "present",
                "basis": "operator_physical_inspection",
            }
        },
    )
    absent_public = _public_tier_plan(absent_plan)
    assert absent_public is not None
    assert absent_public["physical_inventory_preflight"]["features"] == {}
    light_step = next(
        step for step in absent_public["steps"] if step["feature"] == "light_output"
    )
    assert light_step["physical_presence"] == "absent"
    assert light_step["inventory_preflight"] == "not_required"

    source = tmp_path / "source"
    archive = _captured_archive(
        source,
        "local_adapter",
        "1.1",
        "abcdef0123456789",
        bronze_reviewable=True,
    )
    run_root = source / "run-abcdef0123456789"
    private_session = run_root / "private" / "session.json"
    session = json.loads(private_session.read_text(encoding="utf-8"))
    session["test_plan"] = plan
    private_session.write_text(json.dumps(session), encoding="utf-8")
    archive = export_archive(run_root, confirmed=True)
    _verified, public_members, _digest = verify_public_archive(
        archive, include_contents=True
    )
    public_session = json.loads(cast(Any, public_members)["session.json"])
    exported_plan = public_session["data"]["test_plan"]
    assert (
        exported_plan["physical_inventory_preflight"]["features"]
        == (projected_plan["physical_inventory_preflight"]["features"])
    )
    assert _public_tier_plan(exported_plan) == exported_plan

    matrix_path = _matrix(tmp_path / "imported")
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    run_id = matrix["revisions"][0]["runs"][0]["run_id"]
    _tty(monkeypatch)
    assert (
        interactive_review(
            matrix_path, run_id=run_id, tier="silver", repo_root=tmp_path
        )
        == 2
    )
    wizard_output = capsys.readouterr().out
    assert "Operator physical-inventory preflight (acquisition eligibility only;" in (
        wizard_output
    )
    assert "not qualification evidence by itself" in wizard_output
    assert "confirm the actual transitions and restorations below" in (wizard_output)


def test_reviewed_physical_absence_applies_across_equivalent_model_aliases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:

    from scripts.hil import qualification_validation as validate_hil_qualification
    from scripts.hil.evidence import export_archive
    from scripts.hil.importer import import_archive
    from scripts.hil.review import review_imported_tier_run
    from scripts.hil.review_wizard import interactive_review

    def make_archive(path: Path, *, plan_model: str) -> Path:
        run_id = "abcdef0123456789"
        source = path / "source"
        _captured_archive(
            source,
            "local_adapter",
            "1.1",
            run_id,
            bronze_reviewable=True,
        )
        run_root = source / f"run-{run_id}"
        private = run_root / "private"
        session_path = private / "session.json"
        session = json.loads(session_path.read_text(encoding="utf-8"))
        session["test_plan"] = complete_plan_steps(
            {
                "schema_version": 1,
                "requested_tier": "silver",
                "attained_tier": None,
                "review_state": "pending",
                "device": {
                    "model": plan_model,
                    "hardware_revision": "0.3",
                    "firmware_revision": "1.1",
                    "verified_route": "local_adapter",
                },
                "operator_actions_estimate": 1,
                "steps": [
                    {
                        "id": "light_output_cycle",
                        "feature": "light_output",
                        "eligibility": "not_applicable",
                        "physical_presence": "absent",
                        "outcome": "pending",
                        "reasons": ["runtime profile substantiates physical absence"],
                        "human_review": "pending",
                    }
                ],
            }
        )
        session_path.write_text(json.dumps(session), encoding="utf-8")
        (private / "tier-execution.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "run_id": run_id,
                    "requested_tier": "silver",
                    "execution_tier": "silver",
                    "requested_route": "local_adapter",
                    "device": {
                        "model": "R600",
                        "hardware_revision": "0.3",
                        "firmware_revision": "1.1",
                    },
                    "review_state": "pending",
                    "steps": [],
                }
            ),
            encoding="utf-8",
        )
        return export_archive(run_root, confirmed=True)

    archive = make_archive(tmp_path / "positive-source", plan_model="R600")
    positive_root = tmp_path / "positive"
    matrix_path = _matrix(positive_root)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", positive_root)
    assert (
        import_archive(
            archive, matrix_path=matrix_path, apply=True, repo_root=positive_root
        )
        == 0
    )
    imported = json.loads(matrix_path.read_text(encoding="utf-8"))
    run_id = imported["revisions"][0]["runs"][0]["run_id"]
    _tty(monkeypatch)
    positive_answers = iter(
        ["2", "independent reviewer", "yes", "yes", "yes", "APPLY REVIEW"]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(positive_answers))
    assert (
        interactive_review(
            matrix_path, run_id=run_id, tier="silver", repo_root=positive_root
        )
        == 0
    )
    capsys.readouterr()
    reviewed = json.loads(matrix_path.read_text(encoding="utf-8"))
    revision = reviewed["revisions"][0]
    run = revision["runs"][0]
    assert revision["model"] == "ALLPOWERS R600"
    assert run["feature_presence"]["light_output"]["status"] == "absent"
    assert run["write_capabilities"]["light_output"]["status"] == "not_applicable"
    errors, _ = validate_hil_qualification.validate_matrix(
        reviewed,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
    )
    assert errors == []

    independent_root = tmp_path / "not-independent"
    independent_matrix = _matrix(independent_root)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", independent_root)
    assert (
        import_archive(
            archive,
            matrix_path=independent_matrix,
            apply=True,
            repo_root=independent_root,
        )
        == 0
    )
    before = independent_matrix.read_bytes()
    independent_run_id = json.loads(before)["revisions"][0]["runs"][0]["run_id"]
    _tty(monkeypatch)
    non_independent_answers = iter(["1", "operator", "no", "yes", "yes"])
    monkeypatch.setattr(
        "builtins.input", lambda _prompt="": next(non_independent_answers)
    )
    assert (
        interactive_review(
            independent_matrix,
            run_id=independent_run_id,
            tier="silver",
            repo_root=independent_root,
        )
        == 2
    )
    capsys.readouterr()
    assert independent_matrix.read_bytes() == before
    unreviewed = json.loads(before)["revisions"][0]["runs"][0]
    assert unreviewed["feature_presence"]["light_output"]["status"] == "unknown"

    mismatched_archive = make_archive(
        tmp_path / "mismatched-source", plan_model="VOLIX P1800"
    )
    mismatched_root = tmp_path / "mismatched"
    mismatched_matrix = _matrix(mismatched_root)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", mismatched_root)
    assert (
        import_archive(
            mismatched_archive,
            matrix_path=mismatched_matrix,
            apply=True,
            repo_root=mismatched_root,
        )
        == 0
    )
    mismatched_before = mismatched_matrix.read_bytes()
    mismatched_data = json.loads(mismatched_before)
    mismatched_run = mismatched_data["revisions"][0]["runs"][0]
    audit_path = mismatched_root / "hil-results" / "mismatched-absence.json"
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    audit_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "tier": "silver",
                "archive_sha256": mismatched_run["archive_sha256"],
                "run_id": mismatched_run["run_id"],
                "reviewed_by": "independent reviewer",
                "reviewed_at": datetime.now(UTC).isoformat(),
                "reviewer_independent_from_operator": True,
                "transitions": [],
                "scenarios": [],
                "absences": [
                    {
                        "feature": "light_output",
                        "source_step_id": "light_output_cycle",
                        "physical_absence_confirmed": True,
                        "safe_disable_confirmed": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert (
        review_imported_tier_run(
            mismatched_matrix,
            run_id=mismatched_run["run_id"],
            review_file=audit_path,
            tier="silver",
            apply=True,
            repo_root=mismatched_root,
        )
        == 2
    )
    assert mismatched_matrix.read_bytes() == mismatched_before
