"""Regression tests for bounded related-suite selection."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.repository.ha_upgrade import support_baseline as baseline
from scripts.repository.quality import validate_changes as changes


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
    _git(root, "config", "user.name", "Suite Mapping Test")
    _git(root, "config", "user.email", "suite-test@example.invalid")
    (root / "seed.txt").write_text("base\n", encoding="utf-8")
    _commit(root, "base")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")
    return root


def _commit(root: Path, message: str) -> None:
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", message)


def test_mixed_config_flow_and_transaction_suites_union_and_propagate_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _repository(tmp_path)
    config_flow = root / "tests/_config_flow/test_reconfigure.py"
    transaction = root / "tests/_client_logic/test_transactions.py"
    failing_sibling = root / "tests/_client_logic/test_sibling.py"
    sibling_marker = tmp_path / "sibling-ran"
    for path in (config_flow, transaction, failing_sibling):
        path.parent.mkdir(parents=True, exist_ok=True)
    config_flow.write_text("def test_config_flow(): assert True\n", encoding="utf-8")
    transaction.write_text("def test_transaction(): assert True\n", encoding="utf-8")
    failing_sibling.write_text(
        "from pathlib import Path\n"
        f"def test_sibling_fails(): Path({str(sibling_marker)!r}).touch(); assert False\n",
        encoding="utf-8",
    )
    _commit(root, "seed related test suites")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")
    config_flow.write_text("def test_config_flow(): assert 1 == 1\n", encoding="utf-8")
    transaction.write_text("def test_transaction(): assert 2 == 2\n", encoding="utf-8")
    _commit(root, "change config-flow and transaction tests")
    monkeypatch.setattr(changes, "ROOT", root)
    for name in ("pre-commit-changed", "ruff-changed", "format-changed"):
        monkeypatch.setitem(
            changes.CHECKS,
            name,
            changes.Check(
                name,
                (sys.executable, "-c", "pass"),
                "no-op changed-file check",
            ),
        )

    plan = changes.make_plan(cwd=root)
    checks = {check.name: check.command for check in plan.checks}

    assert {"config-flow", "test-related"} <= set(checks)
    assert "tests/_client_logic" in checks["test-related"]
    assert "tests/_config_flow" not in checks["test-related"]

    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    assert changes.run_plan(plan) != 0
    assert sibling_marker.is_file()


def test_real_ha_test_change_runs_its_containing_suite(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    suite = root / "tests/homeassistant/_lifecycle"
    suite.mkdir(parents=True)
    changed = suite / "test_lifecycle_setup.py"
    changed.write_text("def test_changed(): assert True\n", encoding="utf-8")
    (suite / "test_lifecycle_reconfigure.py").write_text(
        "def test_sibling(): assert True\n", encoding="utf-8"
    )
    _commit(root, "seed real HA test suite")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")
    changed.write_text("def test_changed(): assert 1 == 1\n", encoding="utf-8")
    _commit(root, "change real HA test")

    plan = changes.make_plan(cwd=root)
    real_ha = next(check for check in plan.checks if check.name == "test-real-ha")

    assert plan.paths == ("tests/homeassistant/_lifecycle/test_lifecycle_setup.py",)
    assert real_ha.command[1] == "tests/homeassistant/_lifecycle"


def test_mixed_known_and_unmapped_release_paths_select_full(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    known = root / "scripts/repository/release/build_release.py"
    shared = root / "scripts/repository/release/__init__.py"
    known.parent.mkdir(parents=True)
    known.write_text("VALUE = 1\n", encoding="utf-8")
    shared.write_text("VALUE = 1\n", encoding="utf-8")
    _commit(root, "change release module and shared initializer")

    plan = changes.make_plan(cwd=root)

    assert plan.paths == (
        "scripts/repository/release/__init__.py",
        "scripts/repository/release/build_release.py",
    )
    assert plan.profiles == ("AUTOMATION", "FULL")
    assert "pre-commit-all" in {check.name for check in plan.checks}


def test_mixed_workflows_fail_when_one_required_mapping_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _repository(tmp_path)
    workflow_dir = root / ".github/workflows"
    workflow_dir.mkdir(parents=True)
    (workflow_dir / "promote-devel.yml").write_text(
        "name: promotion\n", encoding="utf-8"
    )
    (workflow_dir / "sync-main-to-devel.yml").write_text(
        "name: sync\n", encoding="utf-8"
    )
    mapped_test = root / "tests/repository/automation/test_promote_devel.py"
    mapped_test.parent.mkdir(parents=True)
    mapped_test.write_text("def test_mapping_exists(): pass\n", encoding="utf-8")
    _commit(root, "change two mapped workflows")
    monkeypatch.delitem(changes.WORKFLOW_TESTS, "sync-main-to-devel.yml")

    with pytest.raises(
        changes.ValidationError,
        match=r"required test mapping missing for workflow .+sync-main-to-devel\.yml",
    ):
        changes.make_plan(cwd=root)


def test_mixed_automation_paths_fail_when_one_required_mapping_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _repository(tmp_path)
    template = root / ".github/PULL_REQUEST_TEMPLATE.md"
    template.parent.mkdir(parents=True)
    template.write_text("# Pull request\n", encoding="utf-8")
    release = root / "scripts/repository/release/build_release.py"
    release.parent.mkdir(parents=True)
    release.write_text("VALUE = 1\n", encoding="utf-8")
    mapped_test = root / "tests/repository/automation/test_pr_body.py"
    mapped_test.parent.mkdir(parents=True)
    mapped_test.write_text("def test_mapping_exists(): pass\n", encoding="utf-8")
    _commit(root, "change PR template and release tooling")
    monkeypatch.delitem(
        changes.AUTOMATION_TESTS, "scripts/repository/release/build_release.py"
    )

    with pytest.raises(
        changes.ValidationError,
        match=r"required test mapping missing for automation path .+build_release\.py",
    ):
        changes.make_plan(cwd=root)


def test_unreviewed_translation_locale_selects_full_with_known_locale(
    tmp_path: Path,
) -> None:
    root = _repository(tmp_path)
    translations = root / "custom_components/allpowers_ble/translations"
    translations.mkdir(parents=True)
    (translations / "es.json").write_text("{}\n", encoding="utf-8")
    (translations / "fr.json").write_text("{}\n", encoding="utf-8")
    _commit(root, "change supported and unreviewed locales")

    plan = changes.make_plan(cwd=root)

    assert plan.paths == (
        "custom_components/allpowers_ble/translations/es.json",
        "custom_components/allpowers_ble/translations/fr.json",
    )
    assert plan.profiles == ("FULL", "TRANSLATION")
    assert "pre-commit-all" in {check.name for check in plan.checks}


def test_hil_build_identity_selects_full_catalog_in_real_git_repo(
    tmp_path: Path,
) -> None:
    root = _repository(tmp_path)
    environment = root / "scripts/hil/environment.py"
    environment.parent.mkdir(parents=True)
    environment.write_text("VALUE = 1\n", encoding="utf-8")
    _commit(root, "change HIL build identity")

    plan = changes.make_plan(cwd=root)
    names = {check.name for check in plan.checks}

    assert plan.paths == ("scripts/hil/environment.py",)
    assert plan.profiles == ("FULL",)
    assert names == set(changes.FULL_CHECKS)
    assert {"transaction-safety", "unit-review"} <= names


def test_managed_support_docs_run_read_only_check_for_editorial_and_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    root = _repository(tmp_path)
    project_root = Path(__file__).resolve().parents[3]
    for relative in baseline.SUPPORT_PATHS:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((project_root / relative).read_bytes())
    requirements = root / "requirements_test.txt"
    requirements.write_bytes((project_root / "requirements_test.txt").read_bytes())
    _commit(root, "seed valid managed support declarations")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")

    readme = root / baseline.README_EN
    readme.write_text(
        readme.read_text(encoding="utf-8") + "\nAn editorial note.\n",
        encoding="utf-8",
    )
    _commit(root, "make valid editorial README change")
    monkeypatch.setattr(changes, "ROOT", root)
    for name in ("pre-commit-changed", "markdown"):
        monkeypatch.setitem(
            changes.CHECKS,
            name,
            changes.Check(name, (sys.executable, "-c", "pass"), "isolated no-op"),
        )
    monkeypatch.setitem(
        changes.CHECKS,
        "support-baseline",
        changes.Check(
            "support-baseline",
            (
                sys.executable,
                "-m",
                "scripts.repository.ha_upgrade.sync_ha_test_deps",
                "--support-only",
                "--requirements",
                str(requirements),
            ),
            "managed support declaration validation",
            (("PYTHONPATH", str(project_root)), ("PYTHONDONTWRITEBYTECODE", "1")),
        ),
    )

    editorial_plan = changes.make_plan(cwd=root)

    assert editorial_plan.profiles == ("DOCS",)
    assert "support-baseline" in {check.name for check in editorial_plan.checks}
    assert changes.run_plan(editorial_plan) == 0
    assert "support declarations are synchronized" in capfd.readouterr().out

    readme.write_text(
        readme.read_text(encoding="utf-8").replace(baseline._README_START, "", 1),
        encoding="utf-8",
    )
    drift_plan = changes.make_plan(cwd=root)

    assert "support-baseline" in {check.name for check in drift_plan.checks}
    assert changes.run_plan(drift_plan) == 1
    assert "document must contain exactly one ordered" in capfd.readouterr().err
