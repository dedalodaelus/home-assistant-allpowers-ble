"""Standard tier export, review, and evaluation contracts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from scripts.hil._qualification import context as qualification_context
from scripts.hil.importer import import_archive

from tests.hil.support.archives import _matrix
from tests.hil.support.import_review_fixtures import _review_answers, _tty
from tests.hil.support.standard_tier_archive import _standard_tier_suite_archive


def _assert_legacy_review_migration(
    matrix: dict[str, Any],
    matrix_path: Path,
    tmp_path: Path,
    run_id: str,
    archive: Path,
    archive_sha256: str,
    answer_review: Any,
    interactive_review: Any,
    evaluate_tiers: Any,
    validate_hil_qualification: Any,
) -> tuple[Any, ...]:
    # Recreate the complete pre-#359 state: applied Bronze and Silver reviews
    # both lack assurance, with their schema-v1 independence declarations kept
    # only as untrusted historical fields.
    legacy = json.loads(json.dumps(matrix))
    legacy_run = legacy["revisions"][0]["runs"][0]
    historical_evidence = set(legacy_run["evidence"])
    silver_history = next(
        item for item in legacy_run["review_history"] if item.get("tier") == "silver"
    )
    legacy_independent_review = {
        key: silver_history[key]
        for key in ("reviewed_by", "reviewed_at", "archive_sha256")
    }
    silver_history.pop("assurance")
    silver_history["reviewer_independent_from_operator"] = True
    silver_audits = list(
        (tmp_path / "hil-results" / "tier-reviews").glob(f"{run_id}-silver-*.json")
    )
    assert len(silver_audits) == 1
    legacy_audit = json.loads(silver_audits[0].read_text(encoding="utf-8"))
    assert legacy_audit["schema_version"] == 2
    assert legacy_audit["reviewer_independent_from_operator"] is True
    legacy_audit["schema_version"] = 1
    legacy_audit.pop("assurance")
    legacy_audit.pop("exclusions", None)
    silver_audits[0].write_text(json.dumps(legacy_audit, indent=2) + "\n")
    for result in [
        legacy_run["scenarios"]["reconnect_failover"],
        *(
            legacy_run["write_capabilities"][feature]
            for feature in ("ac_output", "dc_output", "light_output")
        ),
    ]:
        physical_review = result["physical_review"]
        physical_review.pop("assurance")
        physical_review["reviewer_independent_from_operator"] = True
        final = physical_review.get("final_restoration")
        if final is not None:
            final.pop("assurance")
            final["reviewer_independent_from_operator"] = True
    old_silver_evidence = {
        category: values
        for category, values in {
            "scenarios": {
                "reconnect_failover": json.loads(
                    json.dumps(legacy_run["scenarios"]["reconnect_failover"])
                )
            },
            "write_capabilities": {
                feature: json.loads(
                    json.dumps(legacy_run["write_capabilities"][feature])
                )
                for feature in ("ac_output", "dc_output", "light_output")
            },
            "feature_presence": {
                feature: json.loads(json.dumps(item))
                for feature, item in legacy_run["feature_presence"].items()
                if item.get("status") in {"present", "absent"}
                and "assurance" not in item
            },
        }.items()
        if values
    }
    old_bronze_evidence = {}
    for claim, result in legacy_run["bronze_evidence"].items():
        physical_review = result["physical_review"]
        old_bronze_evidence[claim] = json.loads(json.dumps(physical_review))
        physical_review.pop("assurance")
        physical_review.pop("evidence_sha256")
        physical_review["reviewer_independent_from_operator"] = True
        old_bronze_evidence[claim]["reviewer_independent_from_operator"] = True
    bronze_history = next(
        item for item in legacy_run["review_history"] if item.get("tier") == "bronze"
    )
    bronze_history.pop("assurance")
    bronze_history["reviewer_independent_from_operator"] = True
    bronze_audits = list(
        (tmp_path / "hil-results" / "bronze-reviews").glob(f"{run_id}-*.json")
    )
    assert len(bronze_audits) == 1
    old_bronze_audit_bytes = bronze_audits[0].read_bytes()
    old_bronze_audit = json.loads(old_bronze_audit_bytes)
    old_bronze_audit["schema_version"] = 1
    old_bronze_audit.pop("assurance")
    old_bronze_audit["reviewer_independent_from_operator"] = True
    bronze_audits[0].write_text(json.dumps(old_bronze_audit, indent=2) + "\n")
    old_bronze_audit_bytes = bronze_audits[0].read_bytes()
    legacy_bytes = (json.dumps(legacy, indent=2, ensure_ascii=False) + "\n").encode()
    matrix_path.write_bytes(legacy_bytes)
    legacy_errors, _ = validate_hil_qualification.validate_matrix(
        legacy, matrix_path=matrix_path, require_pass=False, max_age_days=None
    )
    assert any(
        "physical_review must record valid assurance" in e for e in legacy_errors
    )
    assert evaluate_tiers(legacy)["tiers"][0]["tier"] == "unqualified"

    answer_review(
        [
            "1",
            "Silver operator",
            "yes",
            *(item for _ in range(3) for item in ("pass", "yes")),
            "APPLY REVIEW",
        ]
    )
    assert (
        interactive_review(
            matrix_path, run_id=run_id, tier="bronze", repo_root=tmp_path
        )
        == 0
    )
    after_bronze = json.loads(matrix_path.read_text(encoding="utf-8"))
    strict_errors, _ = validate_hil_qualification.validate_matrix(
        after_bronze, matrix_path=matrix_path, require_pass=False, max_age_days=None
    )
    assert strict_errors == []
    bronze_run = after_bronze["revisions"][0]["runs"][0]
    assert evaluate_tiers(after_bronze)["tiers"][0]["tier"] == "bronze"
    assert (
        evaluate_tiers(after_bronze)["tiers"][0]["assurance"]["bronze"]
        == "operator_attested"
    )
    migration_record = next(
        item
        for item in bronze_run["review_history"]
        if item.get("legacy_tier_evidence")
    )
    assert migration_record["assurance"] == "unknown"
    assert migration_record["legacy_tier_evidence"] == old_silver_evidence
    assert all(
        item["status"] == "inconclusive"
        for item in bronze_run["write_capabilities"].values()
    )
    assert {item["status"] for item in bronze_run["scenarios"].values()} == {
        "inconclusive"
    }
    assert historical_evidence.issubset(bronze_run["evidence"])
    assert bronze_audits[0].read_bytes() == old_bronze_audit_bytes

    answer_review(["1", "Silver operator", *("yes" for _ in range(23)), "APPLY REVIEW"])
    assert (
        interactive_review(
            matrix_path, run_id=run_id, tier="silver", repo_root=tmp_path
        )
        == 0
    )
    legacy = json.loads(matrix_path.read_text(encoding="utf-8"))
    strict_errors, _ = validate_hil_qualification.validate_matrix(
        legacy, matrix_path=matrix_path, require_pass=False, max_age_days=None
    )
    assert strict_errors == []
    reattested_run = legacy["revisions"][0]["runs"][0]
    migrated_history = reattested_run["review_history"]
    assert any(
        item.get("reviewer_independent_from_operator") is True
        and all(
            item.get(key) == value for key, value in legacy_independent_review.items()
        )
        for item in migrated_history
    )
    bronze_legacy_history = next(
        item
        for item in migrated_history
        if item.get("tier") == "bronze" and item.get("assurance") == "unknown"
    )
    assert bronze_legacy_history["legacy_physical_reviews"] == {
        claim: {
            key: value
            for key, value in physical_review.items()
            if key not in {"assurance", "evidence_sha256"}
        }
        for claim, physical_review in old_bronze_evidence.items()
    }
    assert historical_evidence.issubset(reattested_run["evidence"])
    assert json.loads(silver_audits[0].read_text(encoding="utf-8")) == legacy_audit
    assert bronze_audits[0].read_bytes() == old_bronze_audit_bytes
    assert reattested_run["archive_sha256"] == archive_sha256
    legacy_silver = evaluate_tiers(legacy)["tiers"][0]
    assert legacy_silver["tier"] == "silver"
    assert legacy_silver["assurance"]["silver"] == "operator_attested"
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == archive_sha256

    return (
        legacy,
        old_silver_evidence,
        historical_evidence,
        bronze_audits,
        silver_audits,
        old_bronze_audit_bytes,
        legacy_independent_review,
        legacy_audit,
    )


def _assert_tier_evidence_tampering_is_rejected(
    matrix: dict[str, Any],
    matrix_path: Path,
    tmp_path: Path,
    validate_hil_qualification: Any,
    evaluate_tiers: Any,
) -> None:
    # Removing the optional digest and final proof cannot turn off the archive
    # gate: imported origin comes from the archive identity and retained member
    # provenance, and the ordinary digest manifest is recomputed here.
    missing_proof = json.loads(json.dumps(matrix))
    missing_run = missing_proof["revisions"][0]["runs"][0]
    missing_result = missing_run["write_capabilities"]["ac_output"]
    missing_review = missing_result["physical_review"]
    missing_capture = missing_review["final_restoration"]["capture_evidence"]
    missing_review.pop("final_restoration")
    missing_run.pop("archive_sha256")
    missing_result["evidence"].remove(missing_capture)
    missing_review["evidence_sha256"] = validate_hil_qualification._evidence_digests(
        missing_result["evidence"]
    )
    errors, _ = validate_hil_qualification.validate_matrix(
        missing_proof, matrix_path=matrix_path, require_pass=False, max_age_days=None
    )
    assert any("archive provenance" in error for error in errors)
    assert any("final restoration" in error for error in errors)
    regressed = evaluate_tiers(missing_proof)["tiers"][0]
    assert regressed["tier"] == "bronze"
    assert "ac_output" not in regressed["qualified_features"]

    # A syntactically valid raw frame is not a substitute for the normalized
    # action-3 TX in the imported graph, even when its fake source references
    # agree with both the row and the edited review metadata.
    raw_bypass = json.loads(json.dumps(matrix))
    raw_run = raw_bypass["revisions"][0]["runs"][0]
    raw_result = raw_run["write_capabilities"]["ac_output"]
    raw_review = raw_result["physical_review"]
    raw_restoration = raw_review["final_restoration"]
    original_capture = tmp_path / raw_restoration["capture_evidence"]
    raw_path = original_capture.with_name("ac-output-final-restoration-raw.jsonl")
    raw_row = json.loads(original_capture.read_text(encoding="utf-8"))
    assert raw_row["source_action_index"] == 3
    fake_references = {
        "trace_sha256": "1" * 64,
        "frame_sha256": "2" * 64,
        "transaction_sha256": "3" * 64,
        "frame_seq": 999,
    }
    raw_row.update(
        source_trace_sha256=fake_references["trace_sha256"],
        source_frame_sha256=fake_references["frame_sha256"],
        source_transaction_sha256=fake_references["transaction_sha256"],
        source_frame_seq=fake_references["frame_seq"],
        frame_hex="a56500b10101000071",
    )
    raw_path.write_text(json.dumps(raw_row, sort_keys=True) + "\n")
    raw_result["evidence"].append(raw_path.relative_to(tmp_path).as_posix())
    raw_restoration["capture_evidence"] = raw_path.relative_to(tmp_path).as_posix()
    raw_restoration["frame_evidence"].update(fake_references)
    raw_review["evidence_sha256"] = validate_hil_qualification._evidence_digests(
        raw_result["evidence"]
    )
    raw_scope = {
        "route": raw_run["route"],
        "revision_id": raw_bypass["revisions"][0]["id"],
        "firmware_version": raw_run["firmware_version"],
        "run_id": raw_run["run_id"],
        "captured_at": raw_run["captured_at"],
        "session_id": raw_run["session_id"],
        "build_fingerprint": raw_run["build_fingerprint"],
    }
    assert validate_hil_qualification._valid_tier_capture_row(
        raw_row,
        raw_scope,
        "ac_output",
        False,
        "restoration",
        raw_result["evidence"],
        final_restoration=True,
    )
    errors, _ = validate_hil_qualification.validate_matrix(
        raw_bypass, matrix_path=matrix_path, require_pass=False, max_age_days=None
    )
    assert any("final restoration" in error for error in errors)
    regressed = evaluate_tiers(raw_bypass)["tiers"][0]
    assert regressed["tier"] == "bronze"
    assert "ac_output" not in regressed["qualified_features"]

    # A Gold setting PASS needs durable evidence for both the changed target
    # and its restoration. Keeping only the valid restoration row must not
    # preserve the setting qualification after the review digest is resealed.
    missing_setting_change = json.loads(json.dumps(matrix))
    setting_run = missing_setting_change["revisions"][0]["runs"][0]
    setting_result = setting_run["write_capabilities"]["eco_mode"]
    setting_review = setting_result["physical_review"]
    setting_capture = tmp_path / setting_review["restoration_capture"]
    setting_rows = [
        json.loads(line) for line in setting_capture.read_text().splitlines()
    ]
    assert {row["action_stage"] for row in setting_rows} == {
        "transition",
        "restoration",
    }
    setting_rows = [row for row in setting_rows if row["action_stage"] != "transition"]
    setting_capture.write_text(
        "".join(json.dumps(row, sort_keys=True) + "\n" for row in setting_rows)
    )
    setting_review["evidence_sha256"] = validate_hil_qualification._evidence_digests(
        setting_result["evidence"]
    )
    errors, _ = validate_hil_qualification.validate_matrix(
        missing_setting_change,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
    )
    assert any("safe-restoration evidence" in error for error in errors)
    regressed = evaluate_tiers(missing_setting_change)["tiers"][0]
    assert "eco_mode" not in regressed["qualified_features"]

    # Archive-backed output transitions must also remain bound to the imported
    # trace graph. A valid command frame cannot replace the source references
    # on action 0 while the genuine final action-3 proof remains intact.
    raw_transition = json.loads(json.dumps(matrix))
    transition_run = raw_transition["revisions"][0]["runs"][0]
    transition_result = transition_run["write_capabilities"]["ac_output"]
    transition_review = transition_result["physical_review"]
    on_transition = next(
        entry
        for entry in transition_review["output_transitions"]
        if entry["state"] == "on"
    )
    transition_path = tmp_path / on_transition["capture_evidence"]
    transition_rows = [
        json.loads(line) for line in transition_path.read_text().splitlines()
    ]
    transition_rows_to_mutate = [
        row for row in transition_rows if row["action_stage"] == "transition"
    ]
    assert len(transition_rows_to_mutate) == 1
    transition_row = transition_rows_to_mutate[0]
    assert transition_row["source_action_index"] == 0
    transition_row.update(
        source_trace_sha256="4" * 64,
        source_frame_sha256="5" * 64,
        source_transaction_sha256="6" * 64,
        source_frame_seq=999,
        frame_hex="a56500b10101000273",
    )
    transition_path.write_text(
        "".join(json.dumps(row, sort_keys=True) + "\n" for row in transition_rows)
    )
    transition_review["evidence_sha256"] = validate_hil_qualification._evidence_digests(
        transition_result["evidence"]
    )
    errors, _ = validate_hil_qualification.validate_matrix(
        raw_transition,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
    )
    assert any("on transition lacks bound observation" in error for error in errors)
    regressed = evaluate_tiers(raw_transition)["tiers"][0]
    assert "ac_output" not in regressed["qualified_features"]


def test_standard_tier_export_review_apply_reaches_silver_and_gold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hil import qualification_validation as validate_hil_qualification
    from scripts.hil.review_wizard import interactive_review
    from scripts.hil.tiers import evaluate_tiers

    archive = _standard_tier_suite_archive(tmp_path / "standard")
    archive_sha256 = hashlib.sha256(archive.read_bytes()).hexdigest()
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    imported = json.loads(matrix_path.read_text(encoding="utf-8"))
    run_id = imported["revisions"][0]["runs"][0]["run_id"]

    _tty(monkeypatch)

    def answer_review(responses: list[str]) -> None:
        iterator = iter(responses)
        monkeypatch.setattr("builtins.input", lambda _prompt="": next(iterator))

    answer_review(
        _review_answers(reviewer="Bronze reviewer", inspected=True, apply=True)
    )
    assert (
        interactive_review(
            matrix_path, run_id=run_id, tier="bronze", repo_root=tmp_path
        )
        == 0
    )
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    assert evaluate_tiers(matrix)["tiers"][0]["tier"] == "bronze"

    # Six output cycles each require authorization, change, and restore
    # confirmations; each output's final restoration is also confirmed.
    answer_review(["2", "Silver reviewer", *(["yes"] * 24), "APPLY REVIEW"])
    assert (
        interactive_review(
            matrix_path, run_id=run_id, tier="silver", repo_root=tmp_path
        )
        == 0
    )
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    silver = evaluate_tiers(matrix)["tiers"][0]
    assert silver["tier"] == "silver"
    assert set(silver["qualified_features"]) >= {
        "ac_output",
        "dc_output",
        "light_output",
    }
    run = matrix["revisions"][0]["runs"][0]
    from scripts.hil.cli import _verified_review_stage_paths

    silver_stage = _verified_review_stage_paths(
        matrix,
        matrix_path,
        tmp_path,
        revision_id="r600-hw03",
        run_id=run_id,
        tier="silver",
    )
    assert silver_stage == [
        "qualification_matrix.json",
        *sorted(run["evidence"]),
    ]
    assert all((tmp_path / path).is_file() for path in silver_stage)
    assert run["scenarios"]["reconnect_failover"]["status"] == "pass"
    for feature in ("ac_output", "dc_output", "light_output"):
        physical_review = run["write_capabilities"][feature]["physical_review"]
        final_restoration = physical_review["final_restoration"]
        assert final_restoration["state"] == "off"
        assert final_restoration["confirmed"] is True
        assert final_restoration["reviewer_independent_from_operator"] is True
        assert final_restoration["frame_evidence"]["source_action_index"] == 3
        final_rows = [
            json.loads(line)
            for line in (tmp_path / final_restoration["capture_evidence"])
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        assert len(final_rows) == 1
        assert final_rows[0]["source_action_index"] == 3
        transitions = physical_review["output_transitions"]
        for transition in transitions:
            capture = tmp_path / transition["restoration_capture"]
            rows = [json.loads(line) for line in capture.read_text().splitlines()]
            assert all(row["source_action_index"] != 3 for row in rows)

    (
        matrix,
        old_silver_evidence,
        historical_evidence,
        bronze_audits,
        silver_audits,
        old_bronze_audit_bytes,
        legacy_independent_review,
        legacy_audit,
    ) = _assert_legacy_review_migration(
        matrix,
        matrix_path,
        tmp_path,
        run_id,
        archive,
        archive_sha256,
        answer_review,
        interactive_review,
        evaluate_tiers,
        validate_hil_qualification,
    )

    # Gold repeats the independent output review and additionally reviews all
    # four settings cycles before dry-run and apply.
    answer_review(["2", "Gold reviewer", *(["yes"] * 36), "APPLY REVIEW"])
    assert (
        interactive_review(matrix_path, run_id=run_id, tier="gold", repo_root=tmp_path)
        == 0
    )
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    errors, _ = validate_hil_qualification.validate_matrix(
        matrix, matrix_path=matrix_path, require_pass=False, max_age_days=None
    )
    assert errors == []
    gold = evaluate_tiers(matrix)["tiers"][0]
    assert gold["tier"] == "gold"
    assert set(gold["qualified_features"]) == {
        "ac_output",
        "dc_output",
        "light_output",
        "eco_mode",
        "work_mode",
        "eco_timeout",
        "car_charger",
    }
    run = matrix["revisions"][0]["runs"][0]
    gold_stage = _verified_review_stage_paths(
        matrix,
        matrix_path,
        tmp_path,
        revision_id="r600-hw03",
        run_id=run_id,
        tier="gold",
    )
    assert gold_stage == [
        "qualification_matrix.json",
        *sorted(run["evidence"]),
    ]
    assert all((tmp_path / path).is_file() for path in gold_stage)
    assert run["scenarios"]["reconnect_failover"]["status"] == "pass"

    archive_sha256 = hashlib.sha256(archive.read_bytes()).hexdigest()
    reviewed_state = {
        key: json.loads(json.dumps(run[key]))
        for key in (
            "archive_sha256",
            "feature_presence",
            "review_history",
            "scenarios",
            "write_capabilities",
        )
    }
    assert run["archive_sha256"] == archive_sha256
    assert evaluate_tiers(matrix)["tiers"][0]["assurance"]["gold"] == ("mixed")
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    assert "This archive is already imported; no changes needed." in (
        capsys.readouterr().out
    )
    reimported = json.loads(matrix_path.read_text(encoding="utf-8"))
    assert len(reimported["revisions"][0]["runs"]) == 1
    reimported_run = reimported["revisions"][0]["runs"][0]
    assert {key: reimported_run[key] for key in reviewed_state} == reviewed_state
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == archive_sha256
    reimported_tier = evaluate_tiers(reimported)["tiers"][0]
    assert reimported_tier["tier"] == "gold"
    assert reimported_tier["assurance"]["gold"] == "mixed"

    # An older qualified run may keep the scope's tier, but cannot qualify a
    # newly imported run with no reviewed Bronze, control, or scenario results.
    from scripts.hil.cli import _isolated_run_tier

    mixed = json.loads(json.dumps(matrix))
    incomplete = json.loads(json.dumps(run))
    incomplete["run_id"] = "archive-" + "a" * 64
    incomplete["session_id"] = "archive-session-incomplete"
    incomplete["bronze_evidence"] = {}
    incomplete["write_capabilities"] = {}
    incomplete["scenarios"] = {}
    mixed["revisions"][0]["runs"].append(incomplete)
    assert evaluate_tiers(mixed)["tiers"][0]["tier"] == "gold"
    assert (
        _isolated_run_tier(
            mixed,
            revision_id="r600-hw03",
            run_id=incomplete["run_id"],
            firmware="1.1",
            route="local_adapter",
        )
        == "unqualified"
    )

    _assert_tier_evidence_tampering_is_rejected(
        matrix, matrix_path, tmp_path, validate_hil_qualification, evaluate_tiers
    )
