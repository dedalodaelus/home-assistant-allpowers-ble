"""Behavioral tests for change-aware validation planning and execution."""

from __future__ import annotations

import os
import hashlib
import io
import json
import subprocess
import sys
import tarfile
from types import SimpleNamespace
from pathlib import Path
from typing import Self

import pytest

from scripts.repository.quality import change_runtime
from scripts.repository.quality import actionlint_tool
from scripts.repository.quality import validate_changes as changes
from scripts.repository.quality import validate_markdown_contracts as markdown
from scripts.repository.quality import validate_repository
from scripts.repository.quality import validate_workflow_contracts


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ("git", *args),
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
        env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _repository(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "--quiet")
    _git(root, "config", "user.name", "Validation Test")
    _git(root, "config", "user.email", "validation@example.invalid")
    (root / "seed.txt").write_text("base\n", encoding="utf-8")
    protocol = root / "custom_components/allpowers_ble/protocol/frame.py"
    protocol.parent.mkdir(parents=True)
    protocol.write_text("FRAME = 1\n", encoding="utf-8")
    _git(root, "add", "seed.txt")
    _git(root, "add", "custom_components/allpowers_ble/protocol/frame.py")
    _git(root, "commit", "--quiet", "-m", "base")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")
    _git(root, "switch", "--quiet", "-c", "feature")
    return root


def _commit(root: Path, message: str) -> None:
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", message)


def _plan(root: Path, base: str = "origin/devel") -> changes.Plan:
    return changes.make_plan(base, cwd=root)


def _check_names(plan: changes.Plan) -> set[str]:
    return {check.name for check in plan.checks}


def test_collects_all_commits_not_only_latest(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    (root / ".github/workflows/hacs.yml").parent.mkdir(parents=True)
    (root / ".github/workflows/hacs.yml").write_text("name: HACS\n", encoding="utf-8")
    _commit(root, "workflow update")
    (root / "README.md").write_text("# Documentation\n", encoding="utf-8")
    _commit(root, "docs update")

    plan = _plan(root)

    assert plan.paths == (".github/workflows/hacs.yml", "README.md")
    assert set(plan.profiles) == {"DOCS", "WORKFLOW"}
    assert {"actionlint", "markdown", "workflow-contracts"} <= _check_names(plan)
    assert "pytest" not in " ".join(
        " ".join(check.command) for check in plan.checks if check.name == "test-related"
    )


def test_collects_staged_unstaged_untracked_and_deleted_paths(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    (root / "README.md").write_text("# staged\n", encoding="utf-8")
    _git(root, "add", "README.md")
    (root / "README.md").write_text("# unstaged\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs/user-guide.md").write_text("# untracked\n", encoding="utf-8")
    (root / "obsolete.py").write_text("pass\n", encoding="utf-8")
    _git(root, "add", "obsolete.py")
    _git(root, "commit", "--quiet", "-m", "add obsolete")
    (root / "obsolete.py").unlink()

    _, _, _, paths = changes.collect_changes("origin/devel", cwd=root)

    assert set(paths) == {"README.md", "docs/user-guide.md", "obsolete.py"}


@pytest.mark.parametrize("operation", ("add", "modify", "delete", "rename"))
def test_scripts_changes_always_select_full(tmp_path: Path, operation: str) -> None:
    root = _repository(tmp_path)
    script = root / "scripts/check_version.py"
    script.parent.mkdir(parents=True)
    script.write_text("VALUE = 1\n", encoding="utf-8")
    _commit(root, "seed script")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")

    if operation == "add":
        (root / "scripts/new_helper.py").write_text("VALUE = 2\n", encoding="utf-8")
    elif operation == "modify":
        script.write_text("VALUE = 2\n", encoding="utf-8")
    elif operation == "delete":
        script.unlink()
    else:
        destination = root / "scripts/hil/console_interaction.py"
        destination.parent.mkdir(parents=True)
        script.rename(destination)
    _commit(root, f"{operation} script")

    plan = _plan(root)

    assert plan.profiles == ("FULL",)
    assert "unit-remaining" in _check_names(plan)
    assert all(path.startswith("scripts/") for path in plan.paths)


def test_deleted_document_keeps_required_file_and_link_checks(
    tmp_path: Path,
) -> None:
    root = _repository(tmp_path)
    readme = root / "README.md"
    readme.write_text("# readme\n", encoding="utf-8")
    _git(root, "add", "README.md")
    _git(root, "commit", "--quiet", "-m", "add readme")
    readme.unlink()

    plan = _plan(root)

    assert plan.paths == ("README.md",)
    assert plan.profiles == ("DOCS", "FULL")
    assert "repo" in _check_names(plan)
    assert "markdown" in _check_names(plan)
    assert "support-baseline" in _check_names(plan)
    markdown_check = next(check for check in plan.checks if check.name == "markdown")
    assert "--removed-files" in markdown_check.command
    assert "README.md" in markdown_check.command


def test_rename_from_critical_protocol_path_stays_full(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    critical = root / "custom_components/allpowers_ble/protocol/frame.py"
    destination = root / "README.md"
    destination.write_text(critical.read_text(encoding="utf-8"), encoding="utf-8")
    critical.unlink()
    _commit(root, "rename protocol to docs")

    plan = _plan(root)

    assert "custom_components/allpowers_ble/protocol/frame.py" in plan.paths
    assert "README.md" in plan.paths
    assert "FULL" in plan.profiles
    assert "unit-remaining" in _check_names(plan)


def test_documentation_profile_has_no_unrelated_lanes(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    (root / "README.md").write_text("# Text\n", encoding="utf-8")
    _commit(root, "docs")

    plan = _plan(root)
    names = _check_names(plan)

    assert names == {"pre-commit-changed", "markdown", "support-baseline"}
    assert not any(
        "pytest" in check.command or "homeassistant" in check.command
        for check in plan.checks
    )
    markdown_check = next(check for check in plan.checks if check.name == "markdown")
    assert "README.md" in markdown_check.command
    assert "--root" in markdown_check.command


def test_mixed_profiles_union_checks_without_duplicates(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    mapped_test = root / "tests/repository/automation/test_promote_devel.py"
    mapped_test.parent.mkdir(parents=True, exist_ok=True)
    mapped_test.write_text("def test_fixture(): pass\n", encoding="utf-8")
    _commit(root, "seed mapped test")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")
    workflow = root / ".github/workflows/promote-devel.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("name: promotion\n", encoding="utf-8")
    readme = root / "README.md"
    readme.write_text("# help\n", encoding="utf-8")
    translation = root / "custom_components/allpowers_ble/translations/es.json"
    translation.parent.mkdir(parents=True)
    translation.write_text("{}\n", encoding="utf-8")
    _commit(root, "mixed docs workflow translation")

    plan = _plan(root)
    names = [check.name for check in plan.checks]

    assert set(plan.profiles) == {"DOCS", "TRANSLATION", "WORKFLOW"}
    assert len(names) == len(set(names))
    assert names.count("pre-commit-changed") == 1
    assert {"markdown", "translation", "actionlint", "workflow-contracts"} <= set(names)
    assert "unit-remaining" not in names and "real-ha" not in names
    assert names == sorted(names, key=changes.CHECK_ORDER.index)


def test_mixed_check_order_is_stable_across_python_hash_seeds() -> None:
    script = (
        "from scripts.repository.quality.validate_changes import _checks_for; "
        "profiles={'DOCS','TRANSLATION','WORKFLOW'}; "
        "paths=('README.md', 'custom_components/allpowers_ble/translations/es.json', "
        "'.github/workflows/promote-devel.yml'); "
        "print(','.join(c.name for c in _checks_for(profiles, paths, "
        "force_full=False)))"
    )
    outputs = []
    for seed in ("1", "12", "314159"):
        result = subprocess.run(
            (sys.executable, "-c", script),
            cwd=changes.ROOT,
            env={**os.environ, "PYTHONHASHSEED": seed},
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        outputs.append(result.stdout)
    assert outputs[0] == outputs[1] == outputs[2]


def test_shared_test_infrastructure_selects_full_in_real_git_repo(
    tmp_path: Path,
) -> None:
    root = _repository(tmp_path)
    helper = root / "tests/_support/client_state.py"
    helper.parent.mkdir(parents=True)
    helper.write_text("STATE = 1\n", encoding="utf-8")
    _commit(root, "change shared fixture")

    plan = changes.make_plan(cwd=root)

    assert plan.paths == ("tests/_support/client_state.py",)
    assert plan.profiles == ("FULL",)
    assert "pre-commit-all" in _check_names(plan)
    assert "unit-remaining" in _check_names(plan)


@pytest.mark.parametrize(
    "relative",
    (
        "custom_components/allpowers_ble/entity.py",
        "custom_components/allpowers_ble/config_flow.py",
        "custom_components/allpowers_ble/_config_flow/options.py",
        "custom_components/allpowers_ble/_config_flow/reconfigure.py",
    ),
)
def test_write_authorization_paths_select_full_catalog_in_real_git_repo(
    tmp_path: Path, relative: str
) -> None:
    root = _repository(tmp_path)
    source = root / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("# safety-sensitive change\n", encoding="utf-8")
    _commit(root, "change HA authorization path")

    plan = changes.make_plan(cwd=root)

    assert plan.paths == (relative,)
    assert plan.profiles == ("FULL",)
    assert _check_names(plan) == set(changes.FULL_CHECKS)
    assert "transaction-safety" in _check_names(plan)


def test_read_only_sensor_selects_ha_profile_in_real_git_repo(
    tmp_path: Path,
) -> None:
    root = _repository(tmp_path)
    sensor = root / "custom_components/allpowers_ble/sensor.py"
    sensor.write_text("# read-only sensor change\n", encoding="utf-8")
    for relative in (
        "tests/_coordinator_entities",
        "tests/_config_flow",
        "tests/homeassistant",
    ):
        (root / relative).mkdir(parents=True)
    _commit(root, "change read-only sensor")

    plan = changes.make_plan(cwd=root)

    assert plan.profiles == ("HA",)
    assert {"ha-fake", "ha-real"} <= _check_names(plan)
    assert "FULL" not in plan.profiles
    assert "transaction-safety" not in _check_names(plan)


def test_config_flow_test_change_runs_its_suite_and_coverage_gate(
    tmp_path: Path,
) -> None:
    root = _repository(tmp_path)
    suite = root / "tests/_config_flow"
    suite.mkdir(parents=True)
    changed = suite / "test_reconfigure.py"
    changed.write_text("def test_changed(): pass\n", encoding="utf-8")
    (suite / "test_discovery_options.py").write_text(
        "def test_sibling(): pass\n", encoding="utf-8"
    )
    _commit(root, "seed config-flow test suite")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")
    changed.write_text("def test_changed(): assert True\n", encoding="utf-8")
    _commit(root, "change one config-flow test")

    plan = changes.make_plan(cwd=root)
    checks = {check.name: check.command for check in plan.checks}

    assert plan.paths == ("tests/_config_flow/test_reconfigure.py",)
    assert plan.profiles == ("TEST",)
    assert "test-related" not in checks
    assert checks["config-flow"][1] == "tests/_config_flow"
    assert "--cov-fail-under=100" in checks["config-flow"]


def test_test_only_change_runs_the_containing_suite_in_real_git_repo(
    tmp_path: Path,
) -> None:
    root = _repository(tmp_path)
    suite = root / "tests/_client_logic"
    suite.mkdir(parents=True)
    changed = suite / "test_transactions.py"
    changed.write_text("def test_changed(): pass\n", encoding="utf-8")
    (suite / "test_identity.py").write_text(
        "def test_sibling(): pass\n", encoding="utf-8"
    )
    _commit(root, "seed related test suite")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")
    changed.write_text("def test_changed(): assert True\n", encoding="utf-8")
    _commit(root, "change one related test")

    plan = changes.make_plan(cwd=root)
    related = next(check for check in plan.checks if check.name == "test-related")

    assert plan.paths == ("tests/_client_logic/test_transactions.py",)
    assert related.command[1] == "tests/_client_logic"


def test_mixed_workflow_and_ha_plan_reports_real_ha_as_selected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _repository(tmp_path)
    workflow = root / ".github/workflows/promote-devel.yml"
    workflow.parent.mkdir(parents=True)
    mapped_test = root / "tests/repository/automation/test_promote_devel.py"
    mapped_test.parent.mkdir(parents=True)
    mapped_test.write_text("def test_placeholder(): pass\n", encoding="utf-8")
    _commit(root, "seed mapped promotion test")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")
    workflow.write_text("name: promotion\n", encoding="utf-8")
    sensor = root / "custom_components/allpowers_ble/sensor.py"
    sensor.write_text("# sensor\n", encoding="utf-8")
    for relative in (
        "tests/_coordinator_entities",
        "tests/_config_flow",
        "tests/homeassistant",
    ):
        path = root / relative
        path.mkdir(parents=True)
    _commit(root, "mixed workflow and read-only HA change")

    plan = changes.make_plan(cwd=root)
    changes._print_plan(plan)
    output = capsys.readouterr().out

    assert {"HA", "WORKFLOW"} == set(plan.profiles)
    assert "ha-real" in _check_names(plan)
    omissions = output.split("omitted (no affected paths in selected profiles):", 1)[1]
    assert "real Home Assistant suite" not in omissions


def test_pull_request_template_runs_consuming_test_and_rejects_broken_marker(
    tmp_path: Path,
) -> None:
    from scripts.repository.automation.pr_body import render_pr_body

    root = _repository(tmp_path)
    template = root / ".github/PULL_REQUEST_TEMPLATE.md"
    template.parent.mkdir(parents=True)
    source = (changes.ROOT / ".github/PULL_REQUEST_TEMPLATE.md").read_text(
        encoding="utf-8"
    )
    broken = source.replace("<!-- pr-body:validation -->", "<!-- validation -->")
    template.write_text(broken, encoding="utf-8")
    mapped_test = root / "tests/repository/automation/test_pr_body.py"
    mapped_test.parent.mkdir(parents=True)
    mapped_test.write_text("def test_template_contract(): pass\n", encoding="utf-8")
    _commit(root, "break PR template marker")

    plan = changes.make_plan(cwd=root)
    automation = next(
        check for check in plan.checks if check.name == "automation-tests"
    )
    body = {
        "title": "ci: sample",
        "summary": "Sample.",
        "issue": "#490",
        "safety_impact": "None.",
        "validation": "Passed.",
        "hardware_results": "Not run.",
        "checked": {},
    }
    with pytest.raises(ValueError, match="missing body markers: validation"):
        render_pr_body(broken, body)

    assert changes.classify_path(".github/PULL_REQUEST_TEMPLATE.md") == "AUTOMATION"
    assert "tests/repository/automation/test_pr_body.py" in automation.command


def test_missing_expected_workflow_test_mapping_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repository(tmp_path)
    workflow = root / ".github/workflows/promote-devel.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("name: promotion\n", encoding="utf-8")
    _commit(root, "workflow update")
    monkeypatch.delitem(changes.WORKFLOW_TESTS, "promote-devel.yml")

    with pytest.raises(changes.ValidationError, match="required test mapping"):
        changes.make_plan(cwd=root)


def test_missing_mapped_test_file_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repository(tmp_path)
    workflow = root / ".github/workflows/promote-devel.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("name: promotion\n", encoding="utf-8")
    _commit(root, "workflow update")
    monkeypatch.setitem(
        changes.WORKFLOW_TESTS,
        "promote-devel.yml",
        ("tests/repository/automation/test_missing.py",),
    )

    with pytest.raises(changes.ValidationError, match="required mapped test path"):
        changes.make_plan(cwd=root)


def test_public_cli_runs_production_planner_and_base_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _repository(tmp_path)
    (root / "README.md").write_text("# sample\n", encoding="utf-8")
    _commit(root, "docs")
    _git(root, "update-ref", "refs/remotes/origin/main", "origin/devel")
    monkeypatch.setattr(changes, "ROOT", root)

    assert changes.main(["--base", "origin/devel", "--plan"]) == 0
    narrow = capsys.readouterr().out
    assert "base: origin/devel" in narrow
    assert "profiles: DOCS" in narrow
    checks = narrow.split("checks:\n", 1)[1].split("\nomitted", 1)[0]
    assert not any(
        line.strip().startswith(
            (
                "workflow-tests:",
                "automation-tests:",
                "documentation-tests:",
                "test-related:",
                "test-real-ha:",
                "ha-fake:",
                "ha-real:",
                "hil-related:",
            )
        )
        for line in checks.splitlines()
    )

    assert changes.main(["--base", "origin/main", "--plan"]) == 0
    full = capsys.readouterr().out
    assert "base: origin/main" in full
    assert "FULL" in full
    assert "unit-remaining" in full


def test_make_targets_pass_base_for_plan_and_execution() -> None:
    for target in ("check-plan", "check", "check-full"):
        result = subprocess.run(
            ("make", "--dry-run", target, "BASE=origin/main"),
            cwd=changes.ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert '--base "origin/main"' in result.stdout


def test_planned_narrow_checks_run_child_processes_and_propagate_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _repository(tmp_path)
    (root / "README.md").write_text("# docs\n", encoding="utf-8")
    _commit(root, "docs")
    monkeypatch.setattr(changes, "ROOT", root)
    marker = tmp_path / "hook-ran"
    monkeypatch.setitem(
        changes.CHECKS,
        "pre-commit-changed",
        changes.Check(
            "pre-commit-changed",
            (
                sys.executable,
                "-c",
                f"from pathlib import Path; Path({str(marker)!r}).touch()",
            ),
            "controlled hook process",
        ),
    )
    monkeypatch.setitem(
        changes.CHECKS,
        "markdown",
        changes.Check(
            "markdown",
            (sys.executable, "-c", "raise SystemExit(7)"),
            "controlled markdown failure",
        ),
    )
    plan = changes.make_plan(cwd=root)

    assert changes.run_plan(plan) == 7
    assert marker.is_file()
    assert "pre-commit-changed: PASS" in capsys.readouterr().out


def test_mixed_plan_runs_real_checks_in_stable_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repository(tmp_path)
    readme = root / "README.md"
    readme.write_text("# docs\n", encoding="utf-8")
    translation = root / "custom_components/allpowers_ble/translations/es.json"
    translation.parent.mkdir(parents=True)
    translation.write_text("{}\n", encoding="utf-8")
    _commit(root, "mixed docs and translation")
    monkeypatch.setattr(changes, "ROOT", root)
    marker = tmp_path / "mixed-checks-ran"
    child = (
        sys.executable,
        "-c",
        f"from pathlib import Path; Path({str(marker)!r}).touch()",
    )
    for name in (
        "pre-commit-changed",
        "markdown",
        "support-baseline",
        "translation",
    ):
        monkeypatch.setitem(
            changes.CHECKS,
            name,
            changes.Check(name, child, "controlled validation child"),
        )

    plan = changes.make_plan(cwd=root)

    assert tuple(check.name for check in plan.checks) == (
        "pre-commit-changed",
        "markdown",
        "support-baseline",
        "translation",
    )
    assert changes.run_plan(plan) == 0
    assert marker.is_file()


def test_full_fallback_plan_propagates_real_child_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repository(tmp_path)
    (root / "new-policy.toml").write_text("x = 1\n", encoding="utf-8")
    _commit(root, "unknown policy")
    monkeypatch.setitem(
        changes.CHECKS,
        "dependency",
        changes.Check(
            "dependency",
            (sys.executable, "-c", "raise SystemExit(9)"),
            "controlled full-profile failure",
        ),
    )

    plan = changes.make_plan(cwd=root)

    assert "FULL" in plan.profiles
    assert changes.run_plan(plan) == 9


def test_deleted_required_markdown_plus_modified_document_selects_full_profile(
    tmp_path: Path,
) -> None:
    root = _repository(tmp_path)
    deleted = root / "README.md"
    deleted.write_text("# docs\n", encoding="utf-8")
    modified = root / "docs/troubleshooting.md"
    modified.parent.mkdir(parents=True)
    modified.write_text("# Troubleshooting\n", encoding="utf-8")
    _commit(root, "add docs baseline")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")
    deleted.unlink()
    modified.write_text("# Troubleshooting\n\nChanged.\n", encoding="utf-8")
    _commit(root, "modify and delete docs")

    plan = changes.make_plan(cwd=root)

    assert set(plan.paths) == {"README.md", "docs/troubleshooting.md"}
    assert plan.profiles == ("DOCS", "FULL")
    assert "markdown" in _check_names(plan)
    assert {"repo", "unit-remaining"} <= _check_names(plan)


def test_documentation_profile_runs_real_hooks_and_link_check() -> None:
    hook = changes.Check(
        "pre-commit-changed",
        changes.CHECKS["pre-commit-changed"].command,
        "docs fixture",
    )
    markdown_check = changes._specialize_check(
        "markdown", ("README.md",), root=changes.ROOT
    )
    assert markdown_check is not None

    assert changes._run_check(hook, changed_paths=("README.md",)) == 0
    assert changes._run_check(markdown_check) == 0


def test_markdown_contract_detects_broken_local_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(markdown, "ROOT", tmp_path)
    (tmp_path / "README.md").write_text(
        "[missing](missing.md#target)\n", encoding="utf-8"
    )

    errors = markdown.validate_changed_markdown(["README.md"])

    assert "broken local markdown link in README.md: missing.md#target" in errors


def test_changed_guide_checks_incoming_readme_fragment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(markdown, "ROOT", tmp_path)
    for relative, headings in markdown.REQUIRED_MARKDOWN_HEADINGS.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        content = "\n".join(sorted(headings))
        if relative == "README.md":
            content += "\n[Installation](docs/user-guide.md#installation)"
        if relative == "docs/user-guide.md":
            content += "\n## Setup"
        path.write_text(content + "\n", encoding="utf-8")

    errors = markdown.validate_changed_markdown(["docs/user-guide.md"])

    assert (
        "broken markdown fragment in README.md: docs/user-guide.md#installation"
        in errors
    )


def test_ignored_markdown_does_not_enter_incoming_link_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repository(tmp_path)
    (root / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    for relative, headings in markdown.REQUIRED_MARKDOWN_HEADINGS.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(sorted(headings)) + "\n", encoding="utf-8")
    _commit(root, "seed required Markdown contracts")
    monkeypatch.setattr(markdown, "ROOT", root)
    ignored = root / ".venv/package/README.md"
    ignored.parent.mkdir(parents=True)
    ignored.write_bytes(b"\xff invalid ignored Markdown")

    errors = markdown.validate_changed_markdown(["README.md"])

    assert errors == []


def test_translation_contract_detects_missing_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "integration"
    translations = root / "translations"
    translations.mkdir(parents=True)
    exception_keys = (
        "command_disconnected",
        "command_timeout",
        "command_stale_state",
        "command_unsupported",
        "command_transport",
        "command_unconfirmed",
    )
    exceptions = {key: {"message": "Text"} for key in exception_keys}
    strings = {"title": {"name": "x"}, "exceptions": exceptions}
    english = {"title": {"name": "x"}, "exceptions": exceptions}
    spanish = {"title": {}, "exceptions": exceptions}
    (root / "strings.json").write_text(json.dumps(strings), encoding="utf-8")
    (translations / "en.json").write_text(json.dumps(english), encoding="utf-8")
    (translations / "es.json").write_text(json.dumps(spanish), encoding="utf-8")
    monkeypatch.setattr(validate_repository, "INTEGRATION_DIR", root)
    errors: list[str] = []

    validate_repository.validate_translations(errors)

    assert errors == ["es translation missing keys: [('title', 'name')]"]


def test_workflow_contract_detects_broken_benchmark_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workflow = tmp_path / ".github/workflows/pytest-benchmark.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("name: broken workflow\n", encoding="utf-8")
    monkeypatch.setattr(validate_workflow_contracts, "ROOT", tmp_path)
    errors: list[str] = []

    validate_workflow_contracts._validate_pytest_benchmark_contract(errors)

    assert any("pytest benchmark" in error for error in errors)


def test_unknown_paths_select_full(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    (root / "new-policy.toml").write_text("x = 1\n", encoding="utf-8")
    _commit(root, "unknown policy")

    plan = _plan(root)

    assert "FULL" in plan.profiles
    assert "real-ha" in _check_names(plan)
    assert "build-release" in _check_names(plan)


def test_main_base_forces_full_even_for_docs(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    _git(root, "update-ref", "refs/remotes/origin/main", "origin/devel")
    (root / "README.md").write_text("# text\n", encoding="utf-8")
    _commit(root, "docs")

    plan = changes.make_plan("origin/main", cwd=root)

    assert "FULL" in plan.profiles
    assert "unit-remaining" in _check_names(plan)


def test_missing_base_fails_clearly(tmp_path: Path) -> None:
    root = _repository(tmp_path)

    with pytest.raises(changes.ValidationError, match="rev-parse"):
        changes.collect_changes("origin/missing", cwd=root)


def test_missing_merge_base_selects_full(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    unrelated = root / "unrelated"
    unrelated.mkdir()
    _git(unrelated, "init", "--quiet")
    _git(unrelated, "config", "user.name", "Validation Test")
    _git(unrelated, "config", "user.email", "validation@example.invalid")
    (unrelated / "seed.txt").write_text("other\n", encoding="utf-8")
    _git(unrelated, "add", "seed.txt")
    _git(unrelated, "commit", "--quiet", "-m", "unrelated")
    _git(root, "fetch", str(unrelated), "+HEAD:refs/remotes/origin/devel")

    plan = changes.make_plan("origin/devel", cwd=root)

    assert plan.merge_base is None
    assert "FULL" in plan.profiles


def test_runner_propagates_real_subprocess_failure() -> None:
    check = changes.Check(
        "failing-child",
        (sys.executable, "-c", "raise SystemExit(7)"),
        "runner regression",
    )

    assert changes._run_check(check) == 7


def test_runner_reports_missing_tool_as_failure() -> None:
    check = changes.Check(
        "missing-tool", ("no-such-validation-tool-490",), "tool required"
    )

    assert changes._run_check(check) == 127


def test_inapplicable_changed_file_check_is_reported_as_skipped(
    capsys: pytest.CaptureFixture[str],
) -> None:
    check = changes.Check(
        "ruff-changed", ("ruff", "check"), "not applicable to Markdown"
    )

    assert changes._run_check(check, changed_paths=("README.md",)) is None
    assert "SKIPPED" in capsys.readouterr().out


def test_transaction_safety_report_is_preserved_before_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    report = root / ".pytest-tmp-transaction-safety/private/report.json"
    report.parent.mkdir(parents=True)
    report.write_text("{}\n", encoding="utf-8")
    evidence = tmp_path / "evidence"
    monkeypatch.setattr(changes, "ROOT", root)
    monkeypatch.setattr(change_runtime.tempfile, "mkdtemp", lambda **_: str(evidence))
    monkeypatch.setattr(
        changes.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0),
    )
    check = changes.Check(
        "transaction-safety",
        ("simulate",),
        "preservation regression",
        cleanup_paths=(".pytest-tmp-transaction-safety",),
    )

    assert changes._run_check(check) == 0

    assert (evidence / "transaction-safety/private/report.json").read_text(
        encoding="utf-8"
    ) == "{}\n"
    assert not (root / ".pytest-tmp-transaction-safety").exists()
    assert str(evidence / "transaction-safety") in capsys.readouterr().out


def test_precommit_autofix_invalidates_the_validation_run() -> None:
    artifact = f".issue490-autofix-{os.getpid()}.txt"
    check = changes.Check(
        "pre-commit-fixture",
        (
            sys.executable,
            "-c",
            f"from pathlib import Path; Path({artifact!r}).write_text('changed')",
        ),
        "detect changed checkout",
    )
    try:
        assert changes._run_check(check) == 1
    finally:
        (changes.ROOT / artifact).unlink(missing_ok=True)


def test_actionlint_accepts_repository_workflows_and_rejects_bad_fixture(
    tmp_path: Path,
) -> None:
    executable = subprocess.run(
        ("actionlint", "--version"), text=True, capture_output=True, check=False
    )
    assert executable.returncode == 0, executable.stderr
    assert executable.stdout.startswith(
        change_runtime.pinned_actionlint_version(changes.ROOT) + "\n"
    )
    workflows = tuple(
        str(path.relative_to(changes.ROOT))
        for path in sorted((changes.ROOT / ".github/workflows").glob("*.y*ml"))
    )
    valid = subprocess.run(("actionlint", *workflows), cwd=changes.ROOT, check=False)
    assert valid.returncode == 0

    broken = tmp_path / "broken.yml"
    broken.write_text(
        "name: fixture\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        "    steps:\n      - run: echo '${{ steps.missing.outputs.value }}'\n",
        encoding="utf-8",
    )
    invalid = subprocess.run(
        ("actionlint", str(broken)), text=True, capture_output=True, check=False
    )
    assert invalid.returncode != 0


def test_actionlint_installer_uses_dockerfile_pin_and_verifies_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"#!/bin/sh\necho '1.7.12'\n"
    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:gz") as archive:
        member = tarfile.TarInfo("actionlint")
        member.size = len(payload)
        archive.addfile(member, io.BytesIO(payload))
    archive_bytes = archive_buffer.getvalue()
    checksum = hashlib.sha256(archive_bytes).hexdigest()
    root = tmp_path / "repo"
    dockerfile = root / ".devcontainer/Dockerfile"
    dockerfile.parent.mkdir(parents=True)
    dockerfile.write_text(
        "ARG ACTIONLINT_VERSION=1.7.12\n"
        f"ARG ACTIONLINT_AMD64_SHA256={checksum}\n"
        f"ARG ACTIONLINT_ARM64_SHA256={checksum}\n",
        encoding="utf-8",
    )

    class Response(io.BytesIO):
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            self.close()

    monkeypatch.setattr(actionlint_tool.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(
        actionlint_tool.urllib.request,
        "urlopen",
        lambda url, timeout: Response(archive_bytes),
    )
    executable = actionlint_tool.install_actionlint(tmp_path / "bin", root=root)
    assert executable.read_bytes() == payload
    assert executable.stat().st_mode & 0o111
    assert actionlint_tool.pinned_actionlint_sha256(root, "amd64") == checksum

    dockerfile.write_text(
        dockerfile.read_text(encoding="utf-8").replace(checksum, "0" * 64),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="SHA-256"):
        actionlint_tool.install_actionlint(tmp_path / "bad-bin", root=root)


def test_workflow_profile_maps_automation_tests_without_integration_lanes() -> None:
    paths = (".github/workflows/promote-devel.yml",)
    checks = changes._checks_for({"WORKFLOW"}, paths, force_full=False)
    commands = {check.name: check.command for check in checks}

    assert "actionlint" in commands
    assert (
        "tests/repository/automation/test_promote_devel.py"
        in commands["workflow-tests"]
    )
    assert not {
        "unit-remaining",
        "real-ha",
        "transaction-safety",
        "build-release",
    } & set(commands)


@pytest.mark.parametrize(
    "path",
    (
        "tests/conftest.py",
        "requirements_test.txt",
        "custom_components/allpowers_ble/manifest.json",
        "scripts/repository/quality/validate_changes.py",
        ".github/workflows/ci.yml",
    ),
)
def test_shared_inputs_and_validation_policy_select_full(path: str) -> None:
    assert changes.classify_path(path) == "FULL"


@pytest.mark.parametrize(
    "path",
    (
        "tests/helpers.py",
        "tests/ha_stubs.py",
        "tests/_support/client_state.py",
        "tests/repository/quality/__init__.py",
    ),
)
def test_shared_and_non_test_modules_select_full(path: str) -> None:
    assert changes.classify_path(path) == "FULL"


def test_no_matching_changes_has_no_checks(tmp_path: Path) -> None:
    root = _repository(tmp_path)

    plan = _plan(root)

    assert plan.paths == ()
    assert plan.profiles == ("NONE",)
    assert plan.checks == ()
