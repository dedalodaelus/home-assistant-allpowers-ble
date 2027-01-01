"""Tests for the report-oriented release quality audit."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from scripts.quality_audit.analyzers import (
    ANALYSIS_POLICY,
    VULTURE_CONFIG,
    _json_output,
    _radon_mapping,
    parse_pylint_output,
    parse_vulture_output,
    run_analyzers,
)
from scripts.quality_audit.cli import main
from scripts.quality_audit.report import write_reports
from scripts.quality_audit.source import source_files
from scripts.repository.quality.validate_workflow_contracts import (
    _validate_quality_audit_contract,
)


def _source_tree(root: Path) -> None:
    for relative in ("custom_components/allpowers_ble", "scripts", "tests"):
        (root / relative).mkdir(parents=True, exist_ok=True)
    (root / "custom_components/allpowers_ble" / "support.py").write_text(
        "VALUE = 1\n", encoding="utf-8"
    )
    (root / "scripts" / "support.py").write_text("VALUE = 2\n", encoding="utf-8")
    (root / "tests" / "support.py").write_text("VALUE = 3\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        '[tool.ruff.lint.per-file-ignores]\n"tests/*" = '
        '["C901", "PLR0912", "PLR0915"]\n',
        encoding="utf-8",
    )


def _policy_root(root: Path) -> Path:
    policy_root = root / "trusted-policy"
    policy_root.mkdir()
    return policy_root


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull},
    )
    return result.stdout.strip()


def _git_commit(root: Path, message: str) -> str:
    _git(root, "add", ".")
    _git(root, "-c", "commit.gpgsign=false", "commit", "-m", message)
    return _git(root, "rev-parse", "HEAD")


def _new_audit_repo(root: Path) -> str:
    subprocess.run(
        ["git", "init", "--initial-branch=devel", str(root)],
        check=True,
        capture_output=True,
    )
    _git(root, "config", "user.name", "Quality audit test")
    _git(root, "config", "user.email", "quality-audit@example.invalid")
    _source_tree(root)
    return _git_commit(root, "clean audit fixture")


def _analyzer_fixtures(root: Path) -> None:
    integration = root / "custom_components/allpowers_ble/findings.py"
    complexity = "\n".join(
        f"    if value == {index}:\n        return {index}" for index in range(12)
    )
    integration.write_text(
        "def complex_function(value):\n"
        + complexity
        + "\n    return -1\n\n"
        + "def unreachable_function():\n"
        + "    return 1\n"
        + "    unreachable_value = 2\n"
        + "    return unreachable_value\n\n"
        + "def unused_function():\n    return 99\n",
        encoding="utf-8",
    )
    duplicated_body = (
        "def duplicate(value):\n"
        "    first = value + 1\n"
        "    second = first + 2\n"
        "    third = second + 3\n"
        "    fourth = third + 4\n"
        "    return fourth\n"
    )
    (root / "scripts/duplicate_one.py").write_text(duplicated_body, encoding="utf-8")
    (root / "scripts/duplicate_two.py").write_text(duplicated_body, encoding="utf-8")
    branches = "\n".join(
        f"    if value == {index}:\n        value += 1" for index in range(16)
    )
    statements = "\n".join(f"    item_{index} = {index}" for index in range(82))
    (root / "scripts" / "structural.py").write_text(
        "def branch_heavy(value):\n" + branches + "\n    return value\n\n"
        "def statement_heavy():\n" + statements + "\n    return item_81\n",
        encoding="utf-8",
    )


def test_report_classifies_duplicate_code_as_cross_scope_for_candidate_and_baseline(
    tmp_path: Path,
) -> None:
    _source_tree(tmp_path)
    test_duplicate = {
        "message-id": "R0801",
        "type": "refactor",
        "path": "tests/test_scope.py",
        "line": 12,
        "message": "Similar lines in 2 files: custom_components/allpowers_ble/one.py, custom_components/allpowers_ble/two.py",
    }
    production_duplicate = {
        "message-id": "R0801",
        "type": "refactor",
        "path": "custom_components/allpowers_ble/one.py",
        "line": 20,
        "message": "Similar lines in 2 files: custom_components/allpowers_ble/one.py, scripts/two.py",
    }
    production_structure = {
        "message-id": "R0912",
        "type": "refactor",
        "path": "custom_components/allpowers_ble/one.py",
        "line": 30,
        "message": "Too many branches",
    }
    test_structure = {
        "message-id": "R0915",
        "type": "refactor",
        "path": "tests/test_scope.py",
        "line": 40,
        "message": "Too many statements",
    }

    def analyzer_report(findings: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "radon": {
                "integration_scripts": {},
                "tests": {},
                "maintainability": {},
                "durations": {"complexity": 0.1, "maintainability": 0.1},
            },
            "vulture": {"raw": "", "findings": [], "duration": 0.1},
            "pylint": {
                "raw": json.dumps(findings),
                "findings": findings,
                "duration": 0.1,
            },
            "source_count": 3,
            "source_files": [
                "custom_components/allpowers_ble/support.py",
                "scripts/support.py",
                "tests/support.py",
            ],
            "commands": {"radon": [], "vulture": [], "pylint": []},
            "exit_codes": {"radon": 0, "vulture": 0, "pylint": 8},
        }

    additional_duplicates = [
        {
            **test_duplicate,
            "path": f"tests/zz_duplicate_{index:02}.py",
            "line": index + 1,
            "message": f"Similar lines in production modules, group {index}",
        }
        for index in range(32)
    ]
    candidate_findings = [
        test_duplicate,
        production_duplicate,
        *additional_duplicates,
        production_structure,
        test_structure,
    ]
    baseline_findings = [test_duplicate, test_structure]
    candidate = analyzer_report(candidate_findings)
    baseline = analyzer_report(baseline_findings)
    output = tmp_path / "scope-report"
    write_reports(
        output,
        tmp_path,
        "a" * 40,
        "b" * 40,
        "c" * 64,
        False,
        "manual",
        candidate,
        "d" * 40,
        "e" * 40,
        "f" * 64,
        True,
        baseline,
        0.5,
        ANALYSIS_POLICY,
    )

    summary = (output / "summary.md").read_text(encoding="utf-8")
    metadata = json.loads((output / "audit.json").read_text(encoding="utf-8"))
    raw_candidate = (output / "candidate-pylint.json").read_text(encoding="utf-8")
    raw_baseline = (output / "baseline-pylint.json").read_text(encoding="utf-8")
    assert "Duplicate code (cross-scope): {'R0801': 34}" in summary
    assert "`Duplicate code (cross-scope)` `tests/test_scope.py:12` R0801" in summary
    assert (
        "`Duplicate code (cross-scope)` `custom_components/allpowers_ble/one.py:20` R0801"
        in summary
    )
    assert (
        "`integration/scripts` `custom_components/allpowers_ble/one.py:30` R0912"
        in summary
    )
    assert "`tests` `tests/test_scope.py:40` R0915" in summary
    assert (
        "Pylint findings by scope: integration/scripts 0 → 1; tests 1 → 1; "
        "Duplicate code (cross-scope) 1 → 34."
    ) in summary
    assert sum(metadata["finding_counts"]["candidate"]["pylint"].values()) == 36
    assert sum(metadata["finding_counts"]["baseline"]["pylint"].values()) == 2
    assert raw_candidate == candidate["pylint"]["raw"]
    assert raw_baseline == baseline["pylint"]["raw"]
    assert len(json.loads(raw_candidate)) == len(candidate_findings) == 36
    assert len(json.loads(raw_baseline)) == len(baseline_findings) == 2

    pylint_section = summary.split("## Pylint structural findings\n\n", 1)[1].split(
        "\n## Ruff structural exceptions", 1
    )[0]
    finding_rows = [
        line for line in pylint_section.splitlines() if line.startswith("- `")
    ]
    assert len(finding_rows) == 30
    assert any(" R0801:" in line for line in finding_rows)
    assert any(
        "custom_components/allpowers_ble/one.py:30` R0912" in line
        for line in finding_rows
    )
    assert any("tests/test_scope.py:40` R0915" in line for line in finding_rows)
    assert (
        "6 additional findings are listed in `candidate-pylint.json`." in pylint_section
    )


def test_real_analyzers_report_complexity_dead_code_duplication_and_unreachable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source_tree(tmp_path)
    _analyzer_fixtures(tmp_path)

    report = run_analyzers(tmp_path, _policy_root(tmp_path))

    cc_blocks = [
        block
        for blocks in report["radon"]["integration_scripts"].values()
        for block in blocks
    ]
    assert any(
        block["name"] == "complex_function" and block["rank"] == "C"
        for block in cc_blocks
    )
    assert any(
        "unused_function" in item["message"] for item in report["vulture"]["findings"]
    )
    pylint_ids = {item["message-id"] for item in report["pylint"]["findings"]}
    assert {"R0801", "W0101", "R0912", "R0915"} <= pylint_ids
    output = tmp_path / "audit-output"
    write_reports(
        output,
        tmp_path,
        "a" * 40,
        "b" * 40,
        "c" * 64,
        False,
        "manual",
        report,
        "a" * 40,
        "b" * 40,
        "c" * 64,
        True,
        report,
        1.25,
        ANALYSIS_POLICY,
    )
    metadata = json.loads((output / "audit.json").read_text(encoding="utf-8"))
    summary = (output / "summary.md").read_text(encoding="utf-8")
    assert metadata["status"] == "completed"
    assert metadata["candidate_tree"] == "b" * 40
    assert metadata["evidence_kind"] == "manual"
    assert metadata["analyzer_commands"]["candidate"]["vulture"][0] == "vulture"
    assert metadata["analyzer_exit_codes"]["candidate"]["vulture"] == 3
    assert metadata["analyzer_exit_codes"]["candidate"]["pylint"] == 12
    assert metadata["analysis_policy"] == ANALYSIS_POLICY
    assert metadata["vulture_config_sha256"]
    assert "tests/*` ignores `C901`, `PLR0912`, `PLR0915`" in summary
    assert "top-level classes, functions, and methods" in summary
    assert "nested closures remain in raw JSON" in summary
    assert "tests/repository/quality/test_ruff_policy.py" not in summary
    assert (output / "candidate-pylint.json").is_file()
    assert (output / "baseline-radon-maintainability.json").is_file()

    def fail_summary(*_args: object) -> None:
        raise RuntimeError("summary write failed")

    monkeypatch.setattr("scripts.quality_audit.report._write_summary", fail_summary)
    incomplete = tmp_path / "incomplete-audit"
    with pytest.raises(RuntimeError, match="summary write failed"):
        write_reports(
            incomplete,
            tmp_path,
            "a" * 40,
            "b" * 40,
            "c" * 64,
            False,
            "manual",
            report,
            None,
            None,
            None,
            None,
            None,
            1.25,
            ANALYSIS_POLICY,
        )
    assert not (incomplete / "audit.json").exists()
    assert (incomplete / "candidate-vulture.txt").is_file()


def test_candidate_analyzer_configs_cannot_change_report_policy(tmp_path: Path) -> None:
    roots = (tmp_path / "candidate", tmp_path / "baseline")
    code = (
        "def assertion_heavy(value):\n"
        + "\n".join(f"    assert value != {index}" for index in range(12))
        + "\n    return value\n\n"
        + "def baseline_unused():\n    return 17\n"
    )
    reports = []
    for root, cc_max, no_assert, ignored_names in (
        (roots[0], "A", "true", '["baseline_unused", "new_unused"]'),
        (roots[1], "F", "false", "[]"),
    ):
        _source_tree(root)
        (root / "custom_components/allpowers_ble/policy_fixture.py").write_text(
            code, encoding="utf-8"
        )
        (root / "pyproject.toml").write_text(
            "[tool.radon]\n"
            f'cc_max = "{cc_max}"\n'
            f"no_assert = {no_assert}\n\n"
            "[tool.vulture]\n"
            f"ignore_names = {ignored_names}\n",
            encoding="utf-8",
        )
        reports.append(run_analyzers(root, _policy_root(root)))

    candidate, baseline = reports
    assert (
        candidate["radon"]["integration_scripts"]
        == baseline["radon"]["integration_scripts"]
    )
    assert candidate["vulture"]["findings"] == baseline["vulture"]["findings"]
    assert any(
        item["message"] == "unused function 'baseline_unused'"
        for item in candidate["vulture"]["findings"]
    )
    assert any(
        block["name"] == "assertion_heavy" and block["rank"] == "C"
        for blocks in candidate["radon"]["integration_scripts"].values()
        for block in blocks
    )
    assert VULTURE_CONFIG.is_file()


def test_radon_error_record_is_rejected_with_its_source_path(tmp_path: Path) -> None:
    source = tmp_path / "custom_components/allpowers_ble/broken.py"
    source.parent.mkdir(parents=True)
    source.write_text("def broken(:\n", encoding="utf-8")
    result = {str(source): {"error": "invalid syntax"}}

    try:
        with pytest.raises(
            RuntimeError,
            match="custom_components/allpowers_ble/broken.py.*invalid syntax",
        ):
            _radon_mapping(
                "Radon maintainability",
                json.dumps(result),
                {"custom_components/allpowers_ble/broken.py"},
                tmp_path,
                complete=True,
                result_kind="maintainability",
            )
    finally:
        source.unlink()


def test_cli_comparison_uses_two_revisions_and_keeps_findings_advisory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    subprocess.run(
        ["git", "init", "--initial-branch=devel", str(repo)],
        check=True,
        capture_output=True,
    )
    _git(repo, "config", "user.name", "Quality audit test")
    _git(repo, "config", "user.email", "quality-audit@example.invalid")
    _source_tree(repo)
    fixture = repo / "custom_components/allpowers_ble/revisions.py"
    fixture.write_text(
        "def assertion_heavy(value):\n"
        + "\n".join(f"    assert value != {index}" for index in range(12))
        + "\n    return value\n\n"
        + "def baseline_unused():\n    return 17\n",
        encoding="utf-8",
    )
    (repo / "pyproject.toml").write_text(
        '[tool.radon]\ncc_max = "A"\nno_assert = true\n\n'
        '[tool.vulture]\nignore_names = ["*unused*"]\n',
        encoding="utf-8",
    )
    baseline_sha = _git_commit(repo, "baseline")
    (repo / "pyproject.toml").write_text(
        '[tool.radon]\ncc_max = "F"\nno_assert = false\n\n'
        "[tool.vulture]\nignore_names = []\n",
        encoding="utf-8",
    )
    with fixture.open("a", encoding="utf-8") as source:
        source.write("\ndef new_unused():\n    return 23\n")
    candidate_sha = _git_commit(repo, "candidate with one finding")
    output = tmp_path / "comparison-report"

    result = main(
        [
            "run",
            "--source-root",
            str(repo),
            "--audit-sha",
            candidate_sha,
            "--baseline-ref",
            baseline_sha,
            "--evidence-kind",
            "manual",
            "--output-dir",
            str(output),
        ]
    )

    assert result == 0
    capsys.readouterr()
    metadata = json.loads((output / "audit.json").read_text(encoding="utf-8"))
    assert metadata["status"] == "completed"
    assert metadata["candidate_sha"] == candidate_sha
    assert metadata["baseline_sha"] == baseline_sha
    assert metadata["candidate_tree"] == _git(repo, "rev-parse", "HEAD^{tree}")
    assert metadata["baseline_tree"] == _git(
        repo, "rev-parse", f"{baseline_sha}^{{tree}}"
    )
    expected_reports = {
        "audit.json",
        "summary.md",
        *{
            f"{revision}-{report}"
            for revision in ("candidate", "baseline")
            for report in (
                "radon-complexity-integration-scripts.json",
                "radon-complexity-tests.json",
                "radon-maintainability.json",
                "vulture.txt",
                "pylint.json",
            )
        },
    }
    assert {path.name for path in output.iterdir()} == expected_reports
    assert metadata["analyzer_exit_codes"]["candidate"]["vulture"] == 3
    candidate_vulture = (output / "candidate-vulture.txt").read_text(encoding="utf-8")
    baseline_vulture = (output / "baseline-vulture.txt").read_text(encoding="utf-8")
    assert "new_unused" in candidate_vulture
    assert "new_unused" not in baseline_vulture
    summary = (output / "summary.md").read_text(encoding="utf-8")
    assert "1 added, 0 removed by path/message" in summary


@pytest.mark.parametrize("dirty_kind", ["tracked", "untracked", "ignored"])
def test_cli_rejects_dirty_candidate_without_completion_marker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], dirty_kind: str
) -> None:
    repo = tmp_path / "candidate"
    commit = _new_audit_repo(repo)
    if dirty_kind == "tracked":
        (repo / "custom_components/allpowers_ble/support.py").write_text(
            "VALUE = 99\n", encoding="utf-8"
        )
    elif dirty_kind == "untracked":
        (repo / "custom_components/allpowers_ble/untracked.py").write_text(
            "VALUE = 99\n", encoding="utf-8"
        )
    else:
        (repo / ".git/info/exclude").write_text(
            "custom_components/allpowers_ble/ignored.py\n", encoding="utf-8"
        )
        (repo / "custom_components/allpowers_ble/ignored.py").write_text(
            "VALUE = 99\n", encoding="utf-8"
        )
    output = tmp_path / "candidate-report"

    result = main(
        [
            "run",
            "--source-root",
            str(repo),
            "--audit-sha",
            commit,
            "--output-dir",
            str(output),
        ]
    )

    assert result == 1
    error = capsys.readouterr().err
    if dirty_kind == "ignored":
        assert "source tree contains Python files not tracked" in error
    else:
        assert "candidate worktree is dirty" in error
    assert not (output / "audit.json").exists()


def test_cli_rejects_dirty_supplied_baseline_without_completion_marker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    candidate = tmp_path / "candidate"
    candidate_sha = _new_audit_repo(candidate)
    baseline = tmp_path / "baseline"
    baseline_sha = _new_audit_repo(baseline)
    (baseline / "custom_components/allpowers_ble/support.py").write_text(
        "VALUE = 99\n", encoding="utf-8"
    )
    output = tmp_path / "baseline-report"

    result = main(
        [
            "run",
            "--source-root",
            str(candidate),
            "--audit-sha",
            candidate_sha,
            "--baseline-root",
            str(baseline),
            "--baseline-sha",
            baseline_sha,
            "--output-dir",
            str(output),
        ]
    )

    assert result == 1
    assert "baseline worktree is dirty" in capsys.readouterr().err
    assert not (output / "audit.json").exists()


def test_cli_radon_error_has_nonzero_status_and_no_completion_marker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "broken-repo"
    subprocess.run(
        ["git", "init", "--initial-branch=devel", str(repo)],
        check=True,
        capture_output=True,
    )
    _git(repo, "config", "user.name", "Quality audit test")
    _git(repo, "config", "user.email", "quality-audit@example.invalid")
    _source_tree(repo)
    broken = repo / "custom_components/allpowers_ble/broken.py"
    broken.write_text("def broken(:\n", encoding="utf-8")
    commit = _git_commit(repo, "malformed source")
    output = tmp_path / "failed-report"

    try:
        result = main(
            [
                "run",
                "--source-root",
                str(repo),
                "--audit-sha",
                commit,
                "--output-dir",
                str(output),
            ]
        )
    finally:
        shutil.rmtree(repo)

    assert result == 1
    assert "Radon" in capsys.readouterr().err
    assert not (output / "audit.json").exists()


def test_vulture_findings_exit_status_is_completed_report_data(tmp_path: Path) -> None:
    output = "sample.py:4: unused function 'candidate' (80% confidence, 2 lines)"
    (tmp_path / "sample.py").write_text("pass\n", encoding="utf-8")
    assert parse_vulture_output(output, 3, tmp_path) == [
        {
            "path": "sample.py",
            "line": 4,
            "message": "unused function 'candidate'",
            "confidence": 80,
        }
    ]
    assert parse_vulture_output("", 0, tmp_path) == []


@pytest.mark.parametrize("exit_code", [1, 2])
def test_vulture_invalid_input_or_arguments_fail_closed(
    tmp_path: Path, exit_code: int
) -> None:
    with pytest.raises(RuntimeError, match="execution failed"):
        parse_vulture_output("", exit_code, tmp_path)


def test_pylint_findings_exit_status_is_reported_but_execution_errors_fail() -> None:
    finding = {
        "message-id": "R0912",
        "type": "refactor",
        "path": "scripts/sample.py",
        "line": 1,
        "message": "Too many branches",
    }
    assert parse_pylint_output(json.dumps([finding]), 8) == [finding]
    with pytest.raises(RuntimeError, match="execution failed"):
        parse_pylint_output("[]", 2)
    with pytest.raises(RuntimeError, match="invalid or missing JSON"):
        parse_pylint_output("", 0)
    with pytest.raises(RuntimeError, match="unexpected diagnostic"):
        parse_pylint_output(json.dumps([{"message-id": "E0001"}]), 2)


def test_missing_radon_output_is_not_a_clean_report() -> None:
    with pytest.raises(RuntimeError, match="invalid or missing JSON"):
        _json_output("Radon", "")


def test_source_inventory_excludes_generated_and_environment_directories(
    tmp_path: Path,
) -> None:
    _source_tree(tmp_path)
    generated = tmp_path / "scripts/.pytest-tmp-run/generated.py"
    environment = tmp_path / "tests/.venv/installed.py"
    generated.parent.mkdir()
    environment.parent.mkdir()
    generated.write_text("pass\n", encoding="utf-8")
    environment.write_text("pass\n", encoding="utf-8")
    files = source_files(tmp_path)
    assert Path("scripts/support.py") in files
    assert all(".pytest-tmp-run" not in path.as_posix() for path in files)
    assert all(".venv" not in path.parts for path in files)


def test_invalid_manual_ref_returns_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = main(
        [
            "resolve-ref",
            "--ref=--upload-pack=malicious",
            "--repository-root",
            str(tmp_path),
        ]
    )
    assert result == 1
    assert "non-empty branch, tag, or commit SHA" in capsys.readouterr().err


def test_manual_ref_resolves_same_repository_branch_tag_and_commit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = tmp_path / "remote.git"
    source = tmp_path / "source"
    trusted = tmp_path / "trusted"
    subprocess.run(
        ["git", "init", "--bare", str(remote)], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "init", "--initial-branch=main", str(source)],
        check=True,
        capture_output=True,
    )
    for key, value in (
        ("user.name", "Quality audit test"),
        ("user.email", "audit@example.invalid"),
    ):
        subprocess.run(
            ["git", "-C", str(source), "config", key, value],
            check=True,
            capture_output=True,
        )
    (source / "tracked.txt").write_text("revision\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(source), "add", "tracked.txt"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(source),
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            "seed",
        ],
        check=True,
        capture_output=True,
    )
    commit = subprocess.run(
        ["git", "-C", str(source), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    subprocess.run(["git", "-C", str(source), "tag", "v1"], check=True)
    subprocess.run(
        ["git", "-C", str(source), "remote", "add", "origin", str(remote)],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(source), "push", "origin", "main", "--tags"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(remote), "symbolic-ref", "HEAD", "refs/heads/main"],
        check=True,
    )
    subprocess.run(
        ["git", "clone", str(remote), str(trusted)],
        check=True,
        capture_output=True,
    )

    for reference in ("branch:main", "tag:v1", commit):
        assert (
            main(["resolve-ref", "--ref", reference, "--repository-root", str(trusted)])
            == 0
        )
        assert capsys.readouterr().out.strip() == commit


def test_workflow_contract_keeps_audit_triggers_and_permissions() -> None:
    errors: list[str] = []
    _validate_quality_audit_contract(errors)
    assert errors == []
