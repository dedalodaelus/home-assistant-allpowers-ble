"""Operator attestation and offline resume contracts."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from scripts.hil._qualification import context as qualification_context
from scripts.hil.api import HAAPIError
from scripts.hil.evidence import verify_public_archive
from scripts.hil.importer import import_archive

from tests.hil.support.archives import _captured_archive, _matrix
from tests.hil.support.import_review_fixtures import (
    _commit_checkout,
    _operator_review_answers,
    _tty,
)


def test_onboard_import_review_default_root_and_matrix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hil import importer
    from scripts.hil._cli.import_review import _onboard_import_review

    observed: dict[str, Path] = {}
    expected_root = tmp_path / "checkout"
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", expected_root)

    def stop_after_proposal(
        _archive: Path, matrix_path: Path, *, repo_root: Path
    ) -> dict:
        observed["matrix"] = matrix_path
        observed["root"] = repo_root
        raise HAAPIError("stop after proposal")

    monkeypatch.setattr(importer, "_build_proposal", stop_after_proposal)
    assert not _onboard_import_review(tmp_path / "archive.zip", tmp_path, "bronze")
    assert observed == {
        "root": expected_root.resolve(),
        "matrix": expected_root.resolve() / "tests/hil/qualification_matrix.json",
    }


def test_onboard_operator_attestation_stages_the_complete_reviewed_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hil import cli
    from scripts.hil import qualification_validation as validate_hil_qualification

    repo_root = tmp_path / "checkout"
    repo_root.mkdir()
    matrix_path = _matrix(repo_root / "tests" / "hil")
    template_target = repo_root / ".github" / "PULL_REQUEST_TEMPLATE.md"
    template_target.parent.mkdir(parents=True)
    shutil.copyfile(
        Path(__file__).resolve().parents[3] / ".github" / "PULL_REQUEST_TEMPLATE.md",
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
    output_dir = tmp_path / "operator-run"
    output_dir.mkdir()
    archive = _captured_archive(
        tmp_path / "source",
        "local_adapter",
        "1.1",
        "0123456789abcdef",
        bronze_reviewable=True,
        bronze_decoded_packet_types=("StatusData",),
        bronze_protocol_outcome="pass",
        stale_rest_fallback=False,
        scenario_progress=False,
        guided_bronze_execution=True,
    )
    archive_before_review = archive.read_bytes()

    _manifest, archive_members, _digest = verify_public_archive(
        archive, include_contents=True
    )
    assert isinstance(archive_members, dict)
    assert "scenarios.json" not in archive_members
    public_bronze = json.loads(archive_members["tier-bronze-read-only.json"])
    assert public_bronze["fresh_verified_samples"] is True
    assert public_bronze["protocol_probe"] == "verified"
    assert public_bronze["status_freshness"] is not None
    assert all(
        sample["telemetry"]["battery"]["sample_age_seconds"] <= 60
        for sample in public_bronze["samples"]
    )
    archived_report = archive_members["report.md"].decode("utf-8")
    assert "`read_only_probe`: **pass**" in archived_report
    assert "`physical_plausibility_observation`: **pass**" in archived_report
    assert "fresh verified telemetry samples present" in archived_report
    assert "read-only protocol probe `verified`" in archived_report
    assert "No correlated scenario steps were recorded" in archived_report
    answers = iter(
        [
            "yes",
            "APPLY IMPORT",
            "1",
            *_operator_review_answers(reviewer="HIL operator", apply=True),
        ]
    )
    prompts: list[str] = []

    def answer(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", answer)

    assert (
        cli._onboard_import_review(
            archive,
            output_dir,
            "bronze",
            repo_root=repo_root,
            matrix_path=matrix_path,
        )
        is True
    )
    verify_public_archive(archive)
    assert archive.read_bytes() == archive_before_review
    assert "Import this verified acquisition evidence? [y/N]: " in prompts
    output = capsys.readouterr().out
    generated_body = (output_dir / "pr.md").read_text(encoding="utf-8")
    assert "hardware-evidence checklist item is not applicable" not in generated_body
    assert (
        "- [x] Hardware model/revision evidence is attached or linked when required."
        in generated_body
    )
    assert (
        "- [ ] The related issue, if applicable, is linked, and existing issues and PRs were checked to avoid duplicate work."
        in generated_body
    )
    assert "R600, hardware 0.3, firmware 1.1" in generated_body
    assert "observed local_adapter route" in generated_body
    assert "validated status-request TX, a write acknowledgement" in generated_body
    assert (
        "decoded StatusData in the same complete capture and session generation"
        in generated_body
    )
    assert (
        "Two fresh telemetry samples and a plausible operator observation"
        in generated_body
    )
    assert (
        "identity, protocol, and freshness claims were operator-attested and applied"
        in generated_body
    )
    assert "operator_attested" in generated_body
    assert "REVIEWED TIER: Bronze; ASSURANCE: operator_attested" in output
    assert (
        "POST-REVIEW QUALIFICATION: attained bronze; assurance operator_attested"
        in output
    )
    assert (
        "Review basis: schema-v3 matrix evaluation isolated to imported run" in output
    )
    assert "independently reviewed" not in generated_body
    assert "Telemetry sample interval:" in generated_body
    assert "Telemetry sample interval: 2 seconds" in generated_body
    assert "Observation duration:" not in generated_body
    assert (
        "does not establish that the decoded notification was causally caused by that request"
        in generated_body
    )
    assert (
        "does not qualify output writes or other routes, firmware, or hardware revisions"
        in generated_body
    )
    imported_matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    imported_run_id = imported_matrix["revisions"][0]["runs"][0]["run_id"]
    resumed_handoff_dir = repo_root / "hil-results" / "pr-handoff" / imported_run_id
    assert cli._onboard_import_review(
        archive,
        resumed_handoff_dir,
        "bronze",
        repo_root=repo_root,
        matrix_path=matrix_path,
        review_completed=True,
    )
    resumed_output = capsys.readouterr().out
    assert "REVIEWED TIER: Bronze; ASSURANCE: operator_attested" in resumed_output
    assert "READY FOR QUALIFICATION PR" in resumed_output
    assert (resumed_handoff_dir / "pr.md").is_file()

    add_line = next(line.strip() for line in output.splitlines() if "git add " in line)
    stage_paths = shlex.split(add_line)[2:]
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    run = matrix["revisions"][0]["runs"][0]
    expected = {
        matrix_path.relative_to(repo_root).as_posix(),
        *run["evidence"],
    }
    assert set(stage_paths) == expected

    subprocess.run(["git", "-C", str(repo_root), "add", *stage_paths], check=True)
    staged = subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--cached", "--name-only"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    assert set(staged) == expected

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
    assert all((clean_checkout / reference).is_file() for reference in run["evidence"])

    direct_env = os.environ.copy()
    direct_env.pop("PYTHONPATH", None)
    direct_validation = subprocess.run(
        [
            sys.executable,
            "scripts/validate_hil_qualification.py",
            "--matrix",
            matrix_path.relative_to(repo_root).as_posix(),
        ],
        cwd=repo_root,
        env=direct_env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "HIL qualification validation passed" in direct_validation.stdout


def test_real_worktree_resume_imports_and_reviews_in_the_new_checkout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hil import cli
    from scripts.hil.cli import _verified_review_stage_paths
    from scripts.hil.importer import _build_proposal

    repo_root = tmp_path / "original checkout"
    repo_root.mkdir()
    source_root = Path(__file__).resolve().parents[3]
    shutil.copytree(
        source_root / "scripts",
        repo_root / "scripts",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copyfile(source_root / ".gitignore", repo_root / ".gitignore")
    template_dir = repo_root / ".github"
    template_dir.mkdir()
    shutil.copyfile(
        source_root / ".github/PULL_REQUEST_TEMPLATE.md",
        template_dir / "PULL_REQUEST_TEMPLATE.md",
    )

    matrix_path = _matrix(repo_root / "tests" / "hil")
    matrix_path = matrix_path.with_name("custom qualification matrix.json")
    (repo_root / "tests" / "hil" / "qualification_matrix.json").rename(matrix_path)

    subprocess.run(["git", "init", "-b", "feat/bootstrap", str(repo_root)], check=True)
    _commit_checkout(repo_root)
    previous_archive = _captured_archive(
        tmp_path / "previous source",
        "local_adapter",
        "1.1",
        "1111111111111111",
        bronze_reviewable=True,
        bronze_decoded_packet_types=("StatusData",),
        bronze_protocol_outcome="pass",
    )
    import_archive(
        previous_archive, matrix_path=matrix_path, apply=True, repo_root=repo_root
    )
    _commit_checkout(repo_root)
    previous_matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    previous_run_id = previous_matrix["revisions"][0]["runs"][0]["run_id"]
    subprocess.run(["git", "-C", str(repo_root), "switch", "-c", "devel"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo_root),
            "update-ref",
            "refs/remotes/origin/devel",
            "HEAD",
        ],
        check=True,
    )

    unrelated_dirty = repo_root / "operator-notes.txt"
    unrelated_dirty.write_text("preserve this local note\n", encoding="utf-8")
    archive = _captured_archive(
        tmp_path / "private results",
        "local_adapter",
        "1.1",
        "2222222222222222",
        bronze_reviewable=True,
        bronze_decoded_packet_types=("StatusData",),
        bronze_protocol_outcome="pass",
    )
    archive_before = archive.read_bytes()
    original_matrix_before = matrix_path.read_bytes()
    proposal = _build_proposal(archive, matrix_path, repo_root=repo_root)

    assert (
        cli.main(
            ["import", str(archive), "--matrix", str(matrix_path), "--apply"],
            repo_root=repo_root,
        )
        == 2
    )
    handoff_output = capsys.readouterr().out
    assert "The evidence ZIP is preserved" in handoff_output
    assert unrelated_dirty.read_text(encoding="utf-8") == "preserve this local note\n"
    assert matrix_path.read_bytes() == original_matrix_before
    assert archive.read_bytes() == archive_before

    worktree_command = next(
        shlex.split(line.strip())
        for line in handoff_output.splitlines()
        if line.strip().startswith("git -C ") and "worktree" in line
    )
    subprocess.run(worktree_command, check=True, capture_output=True, text=True)
    worktree_line = next(
        line.strip()[3:]
        for line in handoff_output.splitlines()
        if line.strip().startswith("cd ")
    )
    worktree = Path(shlex.split(worktree_line)[0])
    relative_matrix = matrix_path.relative_to(repo_root).as_posix()
    import_lines = [
        line.strip()
        for line in handoff_output.splitlines()
        if line.strip().startswith("python -m scripts.hil import ")
    ]
    assert len(import_lines) == 2
    for import_line in import_lines:
        command = shlex.split(import_line)
        assert command[command.index("--matrix") + 1] == relative_matrix
        result = subprocess.run(
            [sys.executable, *command[1:]],
            cwd=worktree,
            check=True,
            capture_output=True,
            text=True,
        )
        assert "HIL evidence import preview" in result.stdout

    imported_matrix = worktree / relative_matrix
    imported = json.loads(imported_matrix.read_text(encoding="utf-8"))
    runs = imported["revisions"][0]["runs"]
    current_run = next(run for run in runs if run["run_id"] == proposal["run_id"])
    older_run = next(run for run in runs if run["run_id"] == previous_run_id)
    assert archive.read_bytes() == archive_before

    before_mismatched_review = imported_matrix.read_bytes()
    assert (
        cli.main(
            [
                "review",
                "--matrix",
                str(imported_matrix),
                "--run-id",
                current_run["run_id"],
                "--interactive",
                "--archive",
                str(previous_archive),
            ],
            repo_root=worktree,
        )
        == 2
    )
    assert "does not match the reviewed run" in capsys.readouterr().out
    assert imported_matrix.read_bytes() == before_mismatched_review

    review_line = next(
        line.strip()
        for line in handoff_output.splitlines()
        if line.strip().startswith("python -m scripts.hil review --matrix ")
    )
    review_command = shlex.split(review_line)
    assert review_command[review_command.index("--matrix") + 1] == relative_matrix

    class TTY:
        @staticmethod
        def isatty() -> bool:
            return True

    monkeypatch.chdir(worktree)
    monkeypatch.setattr(sys, "stdin", TTY())
    answers = iter(
        ["1", *_operator_review_answers(reviewer="HIL operator", apply=True)]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    assert cli.main(review_command[3:], repo_root=worktree) == 0
    review_handoff_output = capsys.readouterr().out
    assert "READY FOR QUALIFICATION PR" in review_handoff_output
    assert "Exact allowlisted Git/gh commands:" in review_handoff_output
    validation_commands = [
        shlex.split(line.strip())
        for line in review_handoff_output.splitlines()
        if "validate_hil_qualification.py" in line or "scripts.hil tiers" in line
    ]
    assert len(validation_commands) == 2
    for command in validation_commands:
        assert command[command.index("--matrix") + 1] == str(imported_matrix)
    assert (
        worktree / "hil-results" / "pr-handoff" / current_run["run_id"] / "pr.md"
    ).is_file()

    reviewed_matrix = json.loads(imported_matrix.read_text(encoding="utf-8"))
    from scripts.hil.cli import _isolated_run_summary

    isolated = _isolated_run_summary(
        reviewed_matrix,
        revision_id="r600-hw03",
        run_id=current_run["run_id"],
        firmware="1.1",
        route="local_adapter",
        repo_root=worktree,
    )
    assert isolated is not None
    assert isolated["tier"] == "bronze"
    assert isolated["assurance"]["bronze"] == "operator_attested"
    stage_paths = _verified_review_stage_paths(
        reviewed_matrix,
        imported_matrix,
        worktree,
        revision_id="r600-hw03",
        run_id=current_run["run_id"],
    )
    assert stage_paths is not None
    assert relative_matrix in stage_paths
    assert all(reference in stage_paths for reference in current_run["evidence"])
    assert all(reference not in stage_paths for reference in older_run["evidence"])
    subprocess.run(["git", "-C", str(worktree), "add", *stage_paths], check=True)
    staged = subprocess.run(
        ["git", "-C", str(worktree), "diff", "--cached", "--name-only"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    assert set(staged) == set(stage_paths)
    assert unrelated_dirty.read_text(encoding="utf-8") == "preserve this local note\n"
    assert matrix_path.read_bytes() == original_matrix_before
    assert archive.read_bytes() == archive_before


def test_onboard_without_independent_reviewer_leaves_offline_resume_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hil import cli

    repo_root = tmp_path / "checkout"
    repo_root.mkdir()
    matrix_path = _matrix(repo_root / "tests" / "hil")
    subprocess.run(["git", "init", "-b", "feat/test", str(repo_root)], check=True)
    _commit_checkout(repo_root)
    _tty(monkeypatch)
    source_matrix = (
        Path(__file__).resolve().parents[3] / "tests/hil/qualification_matrix.json"
    )
    source_matrix_before = source_matrix.read_bytes()
    _captured_archive(
        tmp_path / "source",
        "local_adapter",
        "1.1",
        "0123456789abcdef",
        bronze_reviewable=True,
        bronze_decoded_packet_types=("StatusData",),
        bronze_protocol_outcome="pass",
    )
    output_dir = tmp_path / "source/run-0123456789abcdef/private"
    monkeypatch.setattr(cli, "assess_run_gate", lambda *_args, **_kwargs: [])
    answers = iter(["yes", "EXPORT", "yes", "APPLY IMPORT", "2", ""])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    assert cli._onboard_export(output_dir, 0, repo_root=repo_root) == 2

    output = capsys.readouterr().out
    imported = json.loads(matrix_path.read_text(encoding="utf-8"))["revisions"][0][
        "runs"
    ]
    assert len(imported) == 1
    assert imported[0]["qualification_status"] == "inconclusive"
    assert source_matrix.read_bytes() == source_matrix_before
    assert "An independent reviewer must be available" not in output
    assert "To continue the offline review, run these commands in order:" in output
    assert "python -m scripts.hil review --matrix " in output
    assert "--run-id archive-" in output
    assert "--interactive" in output
    assert "git add " not in output
    assert not (output_dir / "pr.md").exists()
