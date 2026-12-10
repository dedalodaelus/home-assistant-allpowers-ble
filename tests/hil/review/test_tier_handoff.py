"""Ordered multi-tier review handoff contracts."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from scripts.hil._qualification import context as qualification_context
from scripts.hil.importer import import_archive

from tests.hil.support.archives import _captured_archive, _matrix
from tests.hil.support.import_review_fixtures import (
    _commit_checkout,
    _onboard_review_answers,
    _operator_review_answers,
    _review_answers,
    _selected_independent_review_answers,
    _tty,
)
from tests.hil.support.standard_tier_archive import _standard_tier_suite_archive


@pytest.mark.parametrize("tier", ["silver", "gold"])
@pytest.mark.parametrize("review_choice", ["declined", "reviewer_unavailable"])
def test_onboard_silver_gold_before_review_prints_ordered_resume_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tier: str,
    review_choice: str,
) -> None:
    from scripts.hil import cli
    from scripts.hil.importer import _build_proposal

    repo_root = tmp_path / "checkout"
    repo_root.mkdir()
    matrix_path = _matrix(repo_root / "tests" / "hil")
    subprocess.run(["git", "init", "-b", "feat/test", str(repo_root)], check=True)
    _commit_checkout(repo_root)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", repo_root)
    monkeypatch.setattr(cli, "_current_feature_branch", lambda _root: "feat/test")
    _tty(monkeypatch)
    archive = _captured_archive(
        tmp_path / "source",
        "local_adapter",
        "1.1",
        "0123456789abcdef",
        bronze_reviewable=True,
        bronze_decoded_packet_types=("StatusData",),
        bronze_protocol_outcome="pass",
    )
    proposal = _build_proposal(archive, matrix_path, repo_root=repo_root)
    output_dir = tmp_path / "operator-run"
    output_dir.mkdir()
    answers = (
        ["yes", "APPLY IMPORT", ""]
        if review_choice == "declined"
        else ["yes", "APPLY IMPORT", "2", ""]
    )
    responses = iter(answers)
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(responses))

    assert not cli._onboard_import_review(
        archive,
        output_dir,
        tier,
        repo_root=repo_root,
        matrix_path=matrix_path,
    )

    output = capsys.readouterr().out
    bronze_command = cli._review_resume_command(matrix_path, proposal["run_id"])
    tier_command = cli._review_resume_command(
        matrix_path, proposal["run_id"], tier, archive_path=archive
    )
    assert "To continue the offline review, run these commands in order:" in output
    assert bronze_command in output
    assert tier_command in output
    assert "--archive" not in bronze_command
    assert "--archive" in tier_command
    assert output.index(bronze_command) < output.index(tier_command)
    assert "READY FOR QUALIFICATION PR" not in output
    assert "git add " not in output
    assert not (output_dir / "pr.md").exists()


@pytest.mark.parametrize("tier", ["silver", "gold"])
def test_onboard_silver_gold_bronze_review_exception_resumes_in_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tier: str,
) -> None:
    from scripts.hil import cli, review_wizard
    from scripts.hil.importer import _build_proposal

    repo_root = tmp_path / "checkout"
    repo_root.mkdir()
    matrix_path = _matrix(repo_root / "tests" / "hil")
    subprocess.run(["git", "init", "-b", "feat/test", str(repo_root)], check=True)
    _commit_checkout(repo_root)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", repo_root)
    monkeypatch.setattr(cli, "_current_feature_branch", lambda _root: "feat/test")
    _tty(monkeypatch)
    archive = _captured_archive(
        tmp_path / "source",
        "local_adapter",
        "1.1",
        "0123456789abcdef",
        bronze_reviewable=True,
        bronze_decoded_packet_types=("StatusData",),
        bronze_protocol_outcome="pass",
    )
    proposal = _build_proposal(archive, matrix_path, repo_root=repo_root)
    output_dir = tmp_path / "operator-run"
    output_dir.mkdir()
    answers = iter(["yes", "APPLY IMPORT", "1"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    def interrupt_review(*_args: Any, **_kwargs: Any) -> int:
        raise EOFError("review interrupted")

    monkeypatch.setattr(review_wizard, "interactive_review", interrupt_review)

    assert not cli._onboard_import_review(
        archive,
        output_dir,
        tier,
        repo_root=repo_root,
        matrix_path=matrix_path,
    )

    output = capsys.readouterr().out
    bronze_command = cli._review_resume_command(matrix_path, proposal["run_id"])
    tier_command = cli._review_resume_command(
        matrix_path, proposal["run_id"], tier, archive_path=archive
    )
    assert "Explicit review did not complete: review interrupted" in output
    assert "To continue the offline review, run these commands in order:" in output
    assert bronze_command in output
    assert tier_command in output
    assert "--archive" not in bronze_command
    assert "--archive" in tier_command
    assert output.index(bronze_command) < output.index(tier_command)
    assert "READY FOR QUALIFICATION PR" not in output
    assert "git add " not in output
    assert not (output_dir / "pr.md").exists()


def test_onboard_higher_tier_exception_resumes_only_pending_tier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hil import cli, review_wizard
    from scripts.hil.importer import _build_proposal

    repo_root = tmp_path / "checkout"
    repo_root.mkdir()
    matrix_path = _matrix(repo_root / "tests" / "hil")
    subprocess.run(["git", "init", "-b", "feat/test", str(repo_root)], check=True)
    _commit_checkout(repo_root)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", repo_root)
    monkeypatch.setattr(cli, "_current_feature_branch", lambda _root: "feat/test")
    _tty(monkeypatch)
    archive = _captured_archive(
        tmp_path / "source",
        "local_adapter",
        "1.1",
        "0123456789abcdef",
        bronze_reviewable=True,
        bronze_decoded_packet_types=("StatusData",),
        bronze_protocol_outcome="pass",
    )
    proposal = _build_proposal(archive, matrix_path, repo_root=repo_root)
    output_dir = tmp_path / "operator-run"
    output_dir.mkdir()
    answers = iter(
        [
            "yes",
            "APPLY IMPORT",
            "1",
            *_operator_review_answers(reviewer="HIL operator", apply=True),
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    review_bronze = review_wizard.interactive_review

    def interrupt_silver(*args: Any, **kwargs: Any) -> int:
        if kwargs.get("tier") == "silver":
            raise EOFError("Silver review interrupted")
        return review_bronze(*args, **kwargs)

    monkeypatch.setattr(review_wizard, "interactive_review", interrupt_silver)

    assert not cli._onboard_import_review(
        archive,
        output_dir,
        "silver",
        repo_root=repo_root,
        matrix_path=matrix_path,
    )

    output = capsys.readouterr().out
    bronze_command = cli._review_resume_command(
        matrix_path, proposal["run_id"], archive_path=archive
    )
    silver_command = cli._review_resume_command(
        matrix_path, proposal["run_id"], "silver", archive_path=archive
    )
    assert "Explicit review did not complete: Silver review interrupted" in output
    assert "To continue the offline review, run these commands in order:" in output
    commands = [
        line.strip()
        for line in output.splitlines()
        if line.strip().startswith("python -m scripts.hil review ")
    ]
    assert commands == [silver_command]
    assert bronze_command != commands[0]
    assert "READY FOR QUALIFICATION PR" not in output
    assert "git add " not in output
    assert not (output_dir / "pr.md").exists()


@pytest.mark.parametrize(("tier", "prior_gold"), [("silver", True), ("gold", False)])
def test_onboard_silver_and_gold_review_reach_self_contained_handoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tier: str,
    prior_gold: bool,
) -> None:
    from scripts.hil import cli
    from scripts.hil import qualification_validation as validate_hil_qualification
    from scripts.hil.importer import _build_proposal

    repo_root = tmp_path / "checkout"
    repo_root.mkdir()
    matrix_path = _matrix(repo_root / "tests" / "hil")
    template_target = repo_root / ".github" / "PULL_REQUEST_TEMPLATE.md"
    template_target.parent.mkdir()
    shutil.copyfile(
        Path(__file__).resolve().parents[3] / ".github/PULL_REQUEST_TEMPLATE.md",
        template_target,
    )
    shutil.copyfile(
        Path(__file__).resolve().parents[3] / ".gitignore", repo_root / ".gitignore"
    )
    subprocess.run(["git", "init", "-b", "feat/test", str(repo_root)], check=True)
    shutil.copytree(
        Path(__file__).resolve().parents[3] / "scripts",
        repo_root / "scripts",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    _commit_checkout(repo_root)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", repo_root)
    monkeypatch.setattr(cli, "_current_feature_branch", lambda _root: "feat/test")
    _tty(monkeypatch)

    def complete_handoff(archive: Path, requested_tier: str, output: Path) -> str:
        output.mkdir(parents=True, exist_ok=True)
        responses = iter(
            _onboard_review_answers(requested_tier, reviewer="independent reviewer")
        )
        monkeypatch.setattr("builtins.input", lambda _prompt="": next(responses))
        proposal = _build_proposal(archive, matrix_path, repo_root=repo_root)
        assert cli._onboard_import_review(
            archive,
            output,
            requested_tier,
            repo_root=repo_root,
            matrix_path=matrix_path,
        )
        return proposal["run_id"]

    if prior_gold:
        old_archive = _standard_tier_suite_archive(
            tmp_path / "older-gold", run_id="1111111111111111"
        )
        complete_handoff(old_archive, "gold", tmp_path / "old-output")
        capsys.readouterr()
        _commit_checkout(repo_root)

    archive = _standard_tier_suite_archive(
        tmp_path / "new-acquisition",
        run_id="2222222222222222",
        started_at=(
            "2026-11-08T12:00:00+00:00" if prior_gold else "2026-11-09T12:00:00+00:00"
        ),
    )
    expected_run_id = complete_handoff(archive, tier, tmp_path / "operator-run")
    output = capsys.readouterr().out
    generated_body = (tmp_path / "operator-run" / "pr.md").read_text(encoding="utf-8")
    expected_tier = tier.title()
    assert f"REVIEWED TIER: {expected_tier}" in output
    assert f"add independently reviewed R600 {expected_tier} evidence" in output
    assert expected_run_id in generated_body
    if prior_gold:
        assert "add reviewed R600 Gold evidence" not in output
    assert (
        "No new production write authorization is requested or granted"
        in generated_body
    )
    assert "tested controls:" in generated_body
    assert (
        "safely disabled optional controls excluded/unverified: none" in generated_body
    )
    assert "physical absences:" in generated_body

    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    runs = [run for revision in matrix["revisions"] for run in revision["runs"]]
    from scripts.hil.tiers import evaluate_tiers

    scope_tier = evaluate_tiers(matrix)["tiers"][0]["tier"]
    if prior_gold:
        assert scope_tier == "gold"
        assert expected_tier == "Silver"
    isolated = json.loads(json.dumps(matrix))
    for revision in isolated["revisions"]:
        revision["runs"] = [
            run for run in revision["runs"] if run["run_id"] == expected_run_id
        ]
    assert evaluate_tiers(isolated)["tiers"][0]["tier"] == tier
    expected_paths = {matrix_path.relative_to(repo_root).as_posix()}
    reviewed_run = next(run for run in runs if run["run_id"] == expected_run_id)
    expected_paths.update(reviewed_run["evidence"])
    for section in (
        "bronze_evidence",
        "write_capabilities",
        "scenarios",
        "feature_presence",
    ):
        for record in reviewed_run.get(section, {}).values():
            expected_paths.update(record.get("evidence", []))
    add_line = next(line.strip() for line in output.splitlines() if "git add " in line)
    stage_paths = shlex.split(add_line)[2:]
    assert set(stage_paths) == expected_paths
    current_prefix = f"tests/hil/fixtures/r600-hw03/runs/{expected_run_id}/"
    current_evidence = {
        path for path in expected_paths if path.startswith(current_prefix)
    }
    assert current_evidence
    assert all(path in generated_body for path in current_evidence)
    assert (
        f"includes only this run's {len(stage_paths) - 1} verified public and review"
        in generated_body
    )
    if prior_gold:
        old_run = next(item for item in runs if item["run_id"] != expected_run_id)
        old_prefix = f"tests/hil/fixtures/r600-hw03/runs/{old_run['run_id']}/"
        old_evidence = {
            path for path in old_run["evidence"] if path.startswith(old_prefix)
        }
        assert old_evidence
        assert not old_evidence.intersection(stage_paths)
        assert not any(path in generated_body for path in old_evidence)
    subprocess.run(["git", "-C", str(repo_root), "add", *stage_paths], check=True)
    staged = subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--cached", "--name-only"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    assert set(staged) == expected_paths

    clean_checkout = tmp_path / "clean-checkout"
    clean_checkout.mkdir()
    subprocess.run(
        [
            "git",
            "-C",
            str(repo_root),
            "checkout-index",
            "--prefix",
            str(clean_checkout) + "/",
            "-a",
        ],
        check=True,
    )
    clean_matrix = clean_checkout / matrix_path.relative_to(repo_root)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", clean_checkout)
    errors, _ = validate_hil_qualification.validate_matrix(
        json.loads(clean_matrix.read_text(encoding="utf-8")),
        matrix_path=clean_matrix,
        require_pass=False,
        max_age_days=None,
    )
    assert errors == []
    run = next(item for item in runs if item["run_id"] == expected_run_id)
    assert (clean_checkout / run["evidence"][0]).is_file()


def test_inconclusive_silver_review_does_not_generate_handoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hil import cli

    repo_root = tmp_path / "checkout"
    repo_root.mkdir()
    matrix_path = _matrix(repo_root / "tests" / "hil")
    template_target = repo_root / ".github" / "PULL_REQUEST_TEMPLATE.md"
    template_target.parent.mkdir()
    shutil.copyfile(
        Path(__file__).resolve().parents[3] / ".github/PULL_REQUEST_TEMPLATE.md",
        template_target,
    )
    subprocess.run(["git", "init", "-b", "feat/test", str(repo_root)], check=True)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", repo_root)
    monkeypatch.setattr(cli, "_current_feature_branch", lambda _root: "feat/test")
    _tty(monkeypatch)
    archive = _standard_tier_suite_archive(
        tmp_path / "inconclusive", run_id="3333333333333333"
    )
    (tmp_path / "operator-run").mkdir()
    responses = iter(
        [
            "yes",
            "APPLY IMPORT",
            "2",
            "REVIEWER READY",
            *_selected_independent_review_answers(
                reviewer="Bronze reviewer", apply=True
            ),
            "Silver reviewer",
            "yes",
            *("no" for _ in range(23)),
            "APPLY REVIEW",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(responses))

    assert not cli._onboard_import_review(
        archive,
        tmp_path / "operator-run",
        "silver",
        repo_root=repo_root,
        matrix_path=matrix_path,
    )
    output = capsys.readouterr().out
    assert "READY FOR QUALIFICATION PR" not in output
    assert "git add " not in output
    assert not (tmp_path / "operator-run" / "pr.md").exists()


@pytest.mark.parametrize("review_end", ["cancel", "inconclusive"])
def test_prior_scope_bronze_does_not_unlock_unreviewed_imported_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    review_end: str,
) -> None:
    from scripts.hil import cli, importer
    from scripts.hil.review_wizard import interactive_review
    from scripts.hil.tiers import evaluate_tiers

    repo_root = tmp_path / "checkout"
    repo_root.mkdir()
    matrix_path = _matrix(repo_root / "tests" / "hil")
    subprocess.run(["git", "init", "-b", "feat/test", str(repo_root)], check=True)
    _commit_checkout(repo_root)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", repo_root)
    monkeypatch.setattr(cli, "_current_feature_branch", lambda _root: "feat/test")
    _tty(monkeypatch)
    first_archive = _captured_archive(
        tmp_path / "first-source",
        "local_adapter",
        "1.1",
        "0123456789abcdef",
        bronze_reviewable=True,
        bronze_decoded_packet_types=("StatusData",),
        bronze_protocol_outcome="pass",
    )
    import_archive(
        first_archive, matrix_path=matrix_path, apply=True, repo_root=repo_root
    )
    first_run_id = json.loads(matrix_path.read_text(encoding="utf-8"))["revisions"][0][
        "runs"
    ][0]["run_id"]
    first_answers = iter(
        _review_answers(reviewer="first reviewer", inspected=True, apply=True)
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(first_answers))
    assert (
        interactive_review(matrix_path, run_id=first_run_id, repo_root=repo_root) == 0
    )
    _commit_checkout(repo_root)

    second_archive = _captured_archive(
        tmp_path / "second-source",
        "local_adapter",
        "1.1",
        "fedcba9876543210",
        bronze_reviewable=True,
        bronze_decoded_packet_types=("StatusData",),
        bronze_protocol_outcome="pass",
    )
    second_proposal = importer._build_proposal(
        second_archive, matrix_path, repo_root=repo_root
    )
    second_answers = iter(
        [
            "yes",
            "APPLY IMPORT",
            "2",
            "REVIEWER READY",
            "second reviewer",
            "no",
            "yes",
            "APPLY REVIEW" if review_end == "inconclusive" else "cancel",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(second_answers))

    assert (
        cli._onboard_import_review(
            second_archive,
            tmp_path / "operator-run",
            "bronze",
            repo_root=repo_root,
            matrix_path=matrix_path,
        )
        is False
    )
    output = capsys.readouterr().out
    assert "READY FOR QUALIFICATION PR" not in output
    assert "gh pr create" not in output
    assert "git add " not in output

    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    second_run = next(
        run
        for revision in matrix["revisions"]
        for run in revision["runs"]
        if run["run_id"] == second_proposal["run_id"]
    )
    assert evaluate_tiers(matrix)["tiers"][0]["tier"] == "bronze"
    assert second_run.get("qualification_status") != "pass"
    if review_end == "inconclusive":
        assert {
            claim["status"] for claim in second_run["bronze_evidence"].values()
        } == {"inconclusive"}
