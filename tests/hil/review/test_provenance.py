"""Review provenance, authorization, and route contracts."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from scripts.hil._qualification import context as qualification_context
from scripts.hil.api import HAAPIError
from scripts.hil.evidence import verify_public_archive
from scripts.hil.importer import import_archive

from tests.hil.support.archives import _captured_archive, _matrix
from tests.hil.support.guided_setting_archive import _guided_setting_review_archive
from tests.hil.support.import_archive_fixtures import (
    _public_archive,
    _rewrite_capture_archive,
)
from tests.hil.support.import_review_fixtures import (
    _commit_checkout,
    _review_answers,
    _tty,
)
from tests.hil.support.standard_tier_archive import _standard_tier_suite_archive


def test_route_failover_runner_export_import_cannot_offer_silver_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hil.review import _reconnect_review_candidate, _verified_members

    archive = _standard_tier_suite_archive(
        tmp_path / "proxy-failover",
        route="active_proxy",
        reconnect_route="local_adapter",
    )
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)

    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    run = matrix["revisions"][0]["runs"][0]
    assert run["route"] == "active_proxy"

    members = _verified_members(run, tmp_path)
    execution = json.loads(members["tier-execution.json"])
    artifacts = json.loads(members["tier-artifacts.json"])
    reconnect_step = next(
        step for step in execution["steps"] if step["step_id"] == "basic_reconnect"
    )

    assert reconnect_step["outcome"] == "inconclusive"
    assert (
        _reconnect_review_candidate(run, reconnect_step, artifacts["artifacts"]) is None
    )


def test_bronze_re_review_preserves_verified_silver_authorization_and_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hil import cli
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
    run_id = json.loads(matrix_path.read_text(encoding="utf-8"))["revisions"][0][
        "runs"
    ][0]["run_id"]
    _tty(monkeypatch)

    def answer_review(responses: list[str]) -> None:
        iterator = iter(responses)
        monkeypatch.setattr("builtins.input", lambda _prompt="": next(iterator))

    answer_review(
        [
            "1",
            "Bronze operator",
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

    answer_review(["1", "Silver operator", *("yes" for _ in range(23)), "APPLY REVIEW"])
    assert (
        interactive_review(
            matrix_path, run_id=run_id, tier="silver", repo_root=tmp_path
        )
        == 0
    )
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    run = matrix["revisions"][0]["runs"][0]
    assert run["authorization_context"] == "production"
    assert run["authorization_context_source"] == "reviewed_production_session"
    silver_state = {
        key: json.loads(json.dumps(run[key]))
        for key in ("feature_presence", "scenarios", "write_capabilities")
    }
    silver_audits = list(
        (tmp_path / "hil-results" / "tier-reviews").glob(f"{run_id}-silver-*.json")
    )
    assert len(silver_audits) == 1
    silver_audit_bytes = silver_audits[0].read_bytes()

    answer_review(
        _review_answers(
            reviewer="Independent Bronze reviewer", inspected=True, apply=True
        )
    )
    assert (
        interactive_review(
            matrix_path, run_id=run_id, tier="bronze", repo_root=tmp_path
        )
        == 0
    )
    capsys.readouterr()
    reviewed = json.loads(matrix_path.read_text(encoding="utf-8"))
    errors, _ = validate_hil_qualification.validate_matrix(
        reviewed, matrix_path=matrix_path, require_pass=False, max_age_days=None
    )
    assert errors == []
    run = reviewed["revisions"][0]["runs"][0]
    assert run["authorization_context"] == "production"
    assert run["authorization_context_source"] == "reviewed_production_session"
    assert {key: run[key] for key in silver_state} == silver_state
    assert silver_audits[0].read_bytes() == silver_audit_bytes
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == archive_sha256
    tier = evaluate_tiers(reviewed)["tiers"][0]
    assert tier["tier"] == "silver"
    assert tier["assurance"]["bronze"] == "independently_reviewed"
    assert tier["assurance"]["silver"] == "mixed"

    template_dir = tmp_path / ".github"
    template_dir.mkdir()
    shutil.copyfile(
        Path(__file__).resolve().parents[3] / ".github/PULL_REQUEST_TEMPLATE.md",
        template_dir / "PULL_REQUEST_TEMPLATE.md",
    )
    subprocess.run(
        ["git", "init", "-b", "feat/mixed-assurance", str(tmp_path)], check=True
    )
    _commit_checkout(tmp_path)
    output_dir = tmp_path / "hil-results" / "pr-handoff" / run_id
    assert cli._onboard_import_review(
        archive,
        output_dir,
        "silver",
        repo_root=tmp_path,
        matrix_path=matrix_path,
        review_completed=True,
        reviewed_run_id=run_id,
    )
    handoff = capsys.readouterr().out
    assert "REVIEWED TIER: Silver; ASSURANCE: mixed" in handoff
    assert "--matrix" in handoff
    body = (output_dir / "pr.md").read_text(encoding="utf-8")
    assert "mixed-assurance Silver" in body
    assert (
        "Bronze identity, protocol, and freshness claims were independently reviewed"
        in body
    )
    assert "requested Silver review evidence has mixed-assurance status" in body


def test_partial_bronze_reviews_with_mixed_assurance_generate_handoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hil import cli
    from scripts.hil import qualification_validation as validate_hil_qualification
    from scripts.hil.review_wizard import interactive_review
    from scripts.hil.tiers import evaluate_tiers

    archive = _captured_archive(
        tmp_path / "source",
        "local_adapter",
        "1.1",
        "abcdef0123456789",
        bronze_reviewable=True,
        bronze_decoded_packet_types=("StatusData",),
        bronze_protocol_outcome="pass",
        stale_rest_fallback=False,
        scenario_progress=False,
        guided_bronze_execution=True,
    )
    matrix_path = _matrix(tmp_path / "tests" / "hil")
    template_dir = tmp_path / ".github"
    template_dir.mkdir()
    shutil.copyfile(
        Path(__file__).resolve().parents[3] / ".github/PULL_REQUEST_TEMPLATE.md",
        template_dir / "PULL_REQUEST_TEMPLATE.md",
    )
    shutil.copyfile(
        Path(__file__).resolve().parents[3] / ".gitignore", tmp_path / ".gitignore"
    )
    subprocess.run(
        ["git", "init", "-b", "feat/mixed-bronze", str(tmp_path)], check=True
    )
    _commit_checkout(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    _tty(monkeypatch)

    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    run_id = matrix["revisions"][0]["runs"][0]["run_id"]

    partial_reviews = [
        ["1", "Bronze operator", "yes", "pass", "yes", "", "", "APPLY REVIEW"],
        [
            "2",
            "Independent reviewer",
            "yes",
            "yes",
            "",
            "pass",
            "yes",
            "pass",
            "yes",
            "APPLY REVIEW",
        ],
    ]
    for answers in partial_reviews:
        responses = iter(answers)
        monkeypatch.setattr(
            "builtins.input", lambda _prompt="", responses=responses: next(responses)
        )
        assert interactive_review(matrix_path, run_id=run_id, repo_root=tmp_path) == 0

    reviewed = json.loads(matrix_path.read_text(encoding="utf-8"))
    errors, _ = validate_hil_qualification.validate_matrix(
        reviewed, matrix_path=matrix_path, require_pass=False, max_age_days=None
    )
    assert errors == []
    run = reviewed["revisions"][0]["runs"][0]
    assert run["bronze_evidence"]["identity"]["physical_review"]["assurance"] == (
        "operator_attested"
    )
    assert run["bronze_evidence"]["protocol_probe"]["physical_review"]["assurance"] == (
        "independently_reviewed"
    )
    assert run["bronze_evidence"]["fresh_telemetry"]["physical_review"][
        "assurance"
    ] == ("independently_reviewed")
    tier = evaluate_tiers(reviewed)["tiers"][0]
    assert tier["tier"] == "bronze"
    assert tier["assurance"]["bronze"] == "mixed"

    output_dir = tmp_path / "hil-results" / "pr-handoff" / run_id
    assert cli._onboard_import_review(
        archive,
        output_dir,
        "bronze",
        repo_root=tmp_path,
        matrix_path=matrix_path,
        review_completed=True,
        reviewed_run_id=run_id,
    )
    output = capsys.readouterr().out
    body = (output_dir / "pr.md").read_text(encoding="utf-8")
    assert "REVIEWED TIER: Bronze; ASSURANCE: mixed" in output
    assert (
        "identity, protocol, and freshness claims were mixed-assurance and applied"
        in body
    )
    assert "independently reviewed and applied" not in body


def test_output_review_without_final_restoration_confirmation_stays_unqualified(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.hil.review_wizard import interactive_review
    from scripts.hil.tiers import evaluate_tiers

    archive = _standard_tier_suite_archive(tmp_path / "standard")
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    run_id = matrix["revisions"][0]["runs"][0]["run_id"]

    _tty(monkeypatch)
    answers = iter(
        _review_answers(reviewer="Bronze reviewer", inspected=True, apply=True)
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    assert (
        interactive_review(
            matrix_path, run_id=run_id, tier="bronze", repo_root=tmp_path
        )
        == 0
    )

    # Confirm both cycles for all outputs, then decline the separately prompted
    # final action 4 restoration for every feature. Reconnect can still pass, but
    # no output may receive a Silver PASS without that independent observation.
    answers = iter(
        [
            "2",
            "Silver reviewer",
            "yes",
            *("yes" for _ in range(18)),
            "no",
            "no",
            "no",
            "yes",
            "yes",
            "APPLY REVIEW",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    assert (
        interactive_review(
            matrix_path, run_id=run_id, tier="silver", repo_root=tmp_path
        )
        == 0
    )
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    run = matrix["revisions"][0]["runs"][0]
    assert evaluate_tiers(matrix)["tiers"][0]["tier"] == "bronze"
    assert all(
        run["write_capabilities"][feature]["status"] != "pass"
        for feature in ("ac_output", "dc_output", "light_output")
    )


def test_higher_tier_review_requires_reviewer_independence_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hil.review import review_imported_tier_run

    archive = _guided_setting_review_archive(tmp_path / "archive")
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    run = matrix["revisions"][0]["runs"][0]
    review_file = tmp_path / "hil-results" / "not-independent.json"
    review_file.parent.mkdir(parents=True)
    review_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "tier": "gold",
                "archive_sha256": run["archive_sha256"],
                "run_id": run["run_id"],
                "reviewed_by": "original HIL operator",
                "reviewed_at": datetime.now(UTC).isoformat(),
                "reviewer_independent_from_operator": False,
                "transitions": [],
                "scenarios": [],
            }
        ),
        encoding="utf-8",
    )

    before = matrix_path.read_bytes()
    assert (
        review_imported_tier_run(
            matrix_path,
            run_id=run["run_id"],
            review_file=review_file,
            tier="gold",
            apply=True,
            repo_root=tmp_path,
        )
        == 2
    )
    assert "no recorded assurance" in capsys.readouterr().out
    assert matrix_path.read_bytes() == before

    forged = tmp_path / "hil-results" / "conflicting-assurance.json"
    forged.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "tier": "gold",
                "archive_sha256": run["archive_sha256"],
                "run_id": run["run_id"],
                "reviewed_by": "operator",
                "reviewed_at": datetime.now(UTC).isoformat(),
                "reviewer_independent_from_operator": True,
                "assurance": "operator_attested",
                "transitions": [],
                "scenarios": [],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(HAAPIError, match="does not match this imported run"):
        review_imported_tier_run(
            matrix_path,
            run_id=run["run_id"],
            review_file=forged,
            tier="gold",
            apply=False,
            repo_root=tmp_path,
        )
    assert matrix_path.read_bytes() == before


def test_higher_tier_review_rejects_trace_from_another_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hil.review_wizard import interactive_review

    archive = _guided_setting_review_archive(
        tmp_path / "archive", observed_route="active_proxy"
    )
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    matrix_before = matrix_path.read_bytes()
    run_id = json.loads(matrix_before)["revisions"][0]["runs"][0]["run_id"]
    _tty(monkeypatch)

    assert (
        interactive_review(matrix_path, run_id=run_id, tier="gold", repo_root=tmp_path)
        == 2
    )
    assert matrix_path.read_bytes() == matrix_before
    assert "No PASS can be recorded" in capsys.readouterr().out


def test_public_archive_metadata_only_route_mismatch_is_not_reviewable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Review also rejects contradictory evidence imported by an older verifier."""
    from scripts.hil import importer
    from scripts.hil.review_wizard import interactive_review

    source_archive = _guided_setting_review_archive(tmp_path / "metadata-source")
    with zipfile.ZipFile(source_archive) as source:
        artifacts = json.loads(source.read("public/tier-artifacts.json"))
    trace_artifacts = [
        item
        for item in artifacts["artifacts"]
        if item.get("content", {}).get("kind") == "gatt_trace_metadata"
    ]
    assert len(trace_artifacts) == 2
    for artifact, state in zip(trace_artifacts, (True, False), strict=True):
        trace = artifact["content"]
        assert trace["observed_route"] == "local_adapter"
        trace["observed_route"] = "active_proxy"
        assert {event["observed_route"] for event in trace["events"]} == {
            "local_adapter"
        }
        assert len(trace["frames"]) == 1
        assert trace["frames"][0]["setting_states"]["eco_mode"] is state
    guided_artifact = next(
        item["content"]
        for item in artifacts["artifacts"]
        if item.get("content", {}).get("kind") == "guided_step_evidence"
    )
    assert {action["route"] for action in guided_artifact["actions"]} == {
        "local_adapter"
    }
    metadata_only_archive = _rewrite_capture_archive(
        source_archive,
        tmp_path / "metadata-only.zip",
        capture_updates={},
        member_updates={
            "tier-artifacts.json": (
                json.dumps(artifacts, sort_keys=True) + "\n"
            ).encode()
        },
    )
    with pytest.raises(HAAPIError, match="route contradicts its route observations"):
        verify_public_archive(metadata_only_archive)

    # Recreate an earlier import while exercising the real review checks below.
    with zipfile.ZipFile(metadata_only_archive) as archive:
        members = {
            name.removeprefix("public/"): archive.read(name)
            for name in archive.namelist()
        }
    legacy_archive = (
        json.loads(members["manifest.json"]),
        members,
        hashlib.sha256(metadata_only_archive.read_bytes()).hexdigest(),
    )
    repo_root = tmp_path / "metadata-only-repo"
    matrix_path = _matrix(repo_root)
    with monkeypatch.context() as legacy_verifier:
        legacy_verifier.setattr(importer, "_load_archive", lambda _path: legacy_archive)
        assert (
            import_archive(
                metadata_only_archive,
                matrix_path=matrix_path,
                apply=True,
                repo_root=repo_root,
            )
            == 0
        )
    imported_matrix = matrix_path.read_bytes()
    imported_run = json.loads(imported_matrix)["revisions"][0]["runs"][0]
    assert imported_run["route"] == "local_adapter"
    assert imported_run["write_capabilities"]["eco_mode"]["status"] != "pass"

    review_answers = iter(["1", "HIL operator", "yes", "yes", "yes", "APPLY REVIEW"])
    prompts: list[str] = []

    def answer_review_prompt(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(review_answers)

    _tty(monkeypatch)
    monkeypatch.setattr("builtins.input", answer_review_prompt)
    assert (
        interactive_review(
            matrix_path,
            run_id=imported_run["run_id"],
            tier="gold",
            repo_root=repo_root,
        )
        == 2
    )
    assert matrix_path.read_bytes() == imported_matrix
    assert prompts == []
    assert not (repo_root / "hil-results" / "tier-reviews").exists()
    output = capsys.readouterr().out
    assert "eco_mode: 0 verified cycle(s)" in output
    assert "No PASS can be recorded" in output


def test_verified_build_provenance_is_retained_in_imported_matrix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:

    archive = _public_archive(tmp_path, verified_build=True)
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)

    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    imported = json.loads(matrix_path.read_text())["revisions"][0]["runs"][0]
    assert imported["build_verification"] == "verified"
    assert imported["installed_commit"] == "a" * 40
    assert imported["installed_fingerprint"] == "b" * 64
    assert imported["checkout_fingerprint"] == "b" * 64
    assert imported["qualification_status"] == "inconclusive"
    assert "Imported" in capsys.readouterr().out
