"""Regression tests for bounded related-suite selection."""

from __future__ import annotations

import os
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.repository.ha_upgrade import support_baseline as baseline
from scripts.repository.quality import validate_changes as changes
from scripts.repository.quality import validate_repository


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

    plan = changes.make_plan(cwd=root)

    assert plan.profiles == ("FULL",)
    assert "unit-remaining" in {check.name for check in plan.checks}
    if operation == "rename":
        expected_paths = {
            "scripts/check_version.py",
            "scripts/hil/console_interaction.py",
        }
    else:
        expected_path = (
            "scripts/new_helper.py"
            if operation == "add"
            else "scripts/check_version.py"
        )
        expected_paths = {expected_path}
    assert set(plan.paths) == expected_paths


def test_untracked_eof_hook_survives_full_mixed_plan_and_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    root = _repository(tmp_path)
    (root / ".pre-commit-config.yaml").write_text(
        "repos:\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      - id: markdown-final-newline\n"
        "        name: markdown final newline contract\n"
        "        entry: >-\n"
        '          python -c "import sys; p=sys.argv[1:]; bad=[x for x in p '
        "if x.endswith('.md') and not open(x,'rb').read().endswith(bytes([10]))]; "
        "print('missing final newline: '+','.join(bad)); raise SystemExit(bool(bad))\"\n"
        "        language: system\n",
        encoding="utf-8",
    )
    _commit(root, "seed final-newline hook")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")
    monkeypatch.setattr(changes, "ROOT", root)

    guide = root / "new-guide.md"
    guide.write_bytes(b"# Untracked guide")
    narrow = changes.make_plan(cwd=root)
    narrow_hook = next(
        check for check in narrow.checks if check.name == "pre-commit-changed"
    )
    assert narrow.profiles == ("DOCS",)
    assert "new-guide.md" in narrow_hook.command
    assert changes._run_check(narrow_hook, changed_paths=narrow.paths) == 1
    assert "missing final newline" in capfd.readouterr().out

    protocol = root / "custom_components/allpowers_ble/protocol/frame.py"
    protocol.parent.mkdir(parents=True)
    protocol.write_text("FRAME = 2\n", encoding="utf-8")
    _git(root, "add", "custom_components/allpowers_ble/protocol/frame.py")
    _git(root, "commit", "--quiet", "-m", "add full validation trigger")
    mixed = changes.make_plan(cwd=root)
    full_hook = next(
        check for check in mixed.checks if check.name == "pre-commit-changed"
    )
    assert "FULL" in mixed.profiles
    assert "new-guide.md" in full_hook.command
    assert "custom_components/allpowers_ble/protocol/frame.py" not in full_hook.command
    assert mixed.checks.index(full_hook) > next(
        index
        for index, check in enumerate(mixed.checks)
        if check.name == "pre-commit-all"
    )
    assert changes._run_check(full_hook, changed_paths=mixed.paths) == 1
    assert "missing final newline" in capfd.readouterr().out

    guide.write_bytes(b"# Untracked guide\n")
    recovered = changes.make_plan(cwd=root)
    recovered_hook = next(
        check for check in recovered.checks if check.name == "pre-commit-changed"
    )
    assert changes._run_check(recovered_hook, changed_paths=recovered.paths) == 0


def test_required_markdown_deletion_with_links_cleaned_selects_full_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repository(tmp_path)
    security = root / "SECURITY.md"
    readme = root / "README.md"
    security.write_text("# Security policy\n", encoding="utf-8")
    readme.write_text("# Project\n\n[Security](SECURITY.md)\n", encoding="utf-8")
    _commit(root, "seed required security document")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")

    security.unlink()
    readme.write_text("# Project\n", encoding="utf-8")
    _commit(root, "remove security reference and document")
    plan = changes.make_plan(cwd=root)

    assert plan.profiles == ("DOCS", "FULL")
    assert "repo" in {check.name for check in plan.checks}
    assert "markdown" in {check.name for check in plan.checks}

    integration = root / "custom_components/allpowers_ble"
    integration.mkdir(parents=True)
    monkeypatch.setattr(validate_repository, "ROOT", root)
    monkeypatch.setattr(validate_repository, "INTEGRATION_DIR", integration)
    monkeypatch.setattr(
        validate_repository, "REQUIRED_REPOSITORY_FILES", {"SECURITY.md"}
    )
    monkeypatch.setattr(validate_repository, "REQUIRED_INTEGRATION_FILES", set())
    errors: list[str] = []
    validate_repository.validate_required_files(errors)
    assert errors == ["missing repository file: SECURITY.md"]

    security.write_text("# Security policy\n", encoding="utf-8")
    _commit(root, "restore required security document")
    recovered = changes.make_plan(cwd=root)
    errors.clear()
    validate_repository.validate_required_files(errors)

    assert recovered.profiles == ("DOCS",)
    assert errors == []


def test_required_test_deletion_selects_full_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repository(tmp_path)
    required = "tests/_merge_gate/test_release_policy.py"
    required_path = root / required
    required_path.parent.mkdir(parents=True)
    required_path.write_text(
        "def test_policy_contract() -> None:\n    pass\n", encoding="utf-8"
    )
    _commit(root, "seed required release policy test")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")

    required_path.unlink()
    _commit(root, "delete required release policy test")
    plan = changes.make_plan(cwd=root)

    assert plan.paths == (required,)
    assert plan.profiles == ("FULL", "TEST")
    assert {"repo", "unit-remaining"} <= {check.name for check in plan.checks}

    integration = root / "custom_components/allpowers_ble"
    integration.mkdir(parents=True)
    monkeypatch.setattr(validate_repository, "ROOT", root)
    monkeypatch.setattr(validate_repository, "INTEGRATION_DIR", integration)
    monkeypatch.setattr(validate_repository, "REQUIRED_REPOSITORY_FILES", {required})
    monkeypatch.setattr(validate_repository, "REQUIRED_INTEGRATION_FILES", set())
    errors: list[str] = []
    validate_repository.validate_required_files(errors)
    assert errors == [f"missing repository file: {required}"]

    required_path.write_text(
        "def test_policy_contract() -> None:\n    pass\n", encoding="utf-8"
    )
    _commit(root, "restore required release policy test")
    recovered = changes.make_plan(cwd=root)
    errors.clear()
    validate_repository.validate_required_files(errors)

    assert recovered.profiles == ("NONE",)
    assert errors == []


def test_mixed_config_flow_and_transaction_suites_union_and_propagate_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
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
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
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
    assert "test_sibling_fails" in capfd.readouterr().out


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
    assert plan.profiles == ("FULL",)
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


def test_mixed_automation_inputs_fail_when_notice_mapping_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _repository(tmp_path)
    template = root / ".github/PULL_REQUEST_TEMPLATE.md"
    template.parent.mkdir(parents=True)
    template.write_text("# Pull request\n", encoding="utf-8")
    release = root / "THIRD_PARTY_NOTICES.md"
    release.write_text("VALUE = 1\n", encoding="utf-8")
    mapped_test = root / "tests/repository/automation/test_pr_body.py"
    mapped_test.parent.mkdir(parents=True)
    mapped_test.write_text("def test_mapping_exists(): pass\n", encoding="utf-8")
    fingerprint_test = root / "tests/hil/capture/test_fingerprint.py"
    fingerprint_test.parent.mkdir(parents=True)
    fingerprint_test.write_text("def test_mapping_exists(): pass\n", encoding="utf-8")
    _commit(root, "change PR template and release tooling")
    monkeypatch.delitem(changes.AUTOMATION_TESTS, "THIRD_PARTY_NOTICES.md")

    with pytest.raises(
        changes.ValidationError,
        match=r"required test mapping missing for automation path THIRD_PARTY_NOTICES\.md",
    ):
        changes.make_plan(cwd=root)


def test_community_translation_locale_selects_translation_profile(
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
    assert plan.profiles == ("TRANSLATION",)
    check_names = {check.name for check in plan.checks}
    assert "translation" in check_names
    assert "pre-commit-all" not in check_names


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


def _copy_markdown_repository(source: Path, destination: Path) -> None:
    shutil.copytree(source / "docs", destination / "docs")
    for relative in (
        "README.md",
        "README.es.md",
        "AGENTS.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
    ):
        shutil.copy2(source / relative, destination / relative)
    for relative in (
        ".github/PULL_REQUEST_TEMPLATE.md",
        ".github/PULL_REQUEST_TEMPLATE/promotion.md",
    ):
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / relative, target)
    shutil.copytree(source / "branding", destination / "branding")
    shutil.copytree(source / "tests/fixtures", destination / "tests/fixtures")


def test_full_plan_keeps_real_markdown_check_and_recovers_after_link_fix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    root = _repository(tmp_path)
    project_root = Path(__file__).resolve().parents[3]
    _copy_markdown_repository(project_root, root)
    protocol = root / "custom_components/allpowers_ble/protocol/frame.py"
    protocol.parent.mkdir(parents=True, exist_ok=True)
    protocol.write_text("FRAME = 1\n", encoding="utf-8")
    _commit(root, "seed real documentation consumers")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")

    guide = root / "docs/adding-models.md"
    original = guide.read_text(encoding="utf-8")
    guide.write_text(original + "\n[broken](missing-guide.md)\n", encoding="utf-8")
    protocol.write_text("FRAME = 2\n", encoding="utf-8")
    _commit(root, "mix full protocol and broken documentation")

    monkeypatch.setattr(changes, "ROOT", root)
    monkeypatch.setenv("PYTHONPATH", str(project_root))
    for name in changes.FULL_CHECKS:
        monkeypatch.setitem(
            changes.CHECKS,
            name,
            changes.Check(name, (sys.executable, "-c", "pass"), "isolated no-op"),
        )
    plan = changes.make_plan(cwd=root)
    names = tuple(check.name for check in plan.checks)

    assert set(plan.profiles) == {"DOCS", "FULL"}
    assert names[: len(changes.FULL_CHECKS)] == changes.FULL_CHECKS
    assert names[-1] == "markdown"
    markdown_check = plan.checks[-1]
    assert "docs/adding-models.md" in markdown_check.command
    assert changes.run_plan(plan) != 0
    assert "broken local markdown link" in capfd.readouterr().out

    guide.write_text(original, encoding="utf-8")
    _commit(root, "repair documentation link")
    recovered = changes.make_plan(cwd=root)
    assert changes.run_plan(recovered) == 0


def test_deleted_document_checks_incoming_links_and_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    root = _repository(tmp_path)
    project_root = Path(__file__).resolve().parents[3]
    _copy_markdown_repository(project_root, root)
    (root / "AGENTS.md").write_text("# Fixture agent instructions\n", encoding="utf-8")
    source = root / "docs/adding-models.md"
    target = root / "docs/removal-target.md"
    source.write_text(
        "# Fixture guide\n\n[local](removal-target.md)\n", encoding="utf-8"
    )
    target.write_text("# Removal target\n", encoding="utf-8")
    _commit(root, "seed linked document")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")
    target.unlink()
    _commit(root, "remove linked document")
    monkeypatch.setattr(changes, "ROOT", root)
    monkeypatch.setenv("PYTHONPATH", str(project_root))
    monkeypatch.setitem(
        changes.CHECKS,
        "pre-commit-changed",
        changes.Check("pre-commit-changed", (sys.executable, "-c", "pass"), "no-op"),
    )

    plan = changes.make_plan(cwd=root)
    names = {check.name for check in plan.checks}
    markdown_check = next(check for check in plan.checks if check.name == "markdown")

    assert plan.profiles == ("DOCS",)
    assert names == {"markdown"}
    assert "--removed-files" in markdown_check.command
    assert "docs/removal-target.md" in markdown_check.command
    assert changes.run_plan(plan) == 1
    assert "broken incoming markdown link" in capfd.readouterr().out

    source.write_text(
        source.read_text(encoding="utf-8").replace(
            "[local](removal-target.md)", "[local](adding-models.md)"
        ),
        encoding="utf-8",
    )
    _commit(root, "repair incoming document link")
    recovered = changes.make_plan(cwd=root)
    result = changes.run_plan(recovered)
    output = capfd.readouterr()
    assert result == 0, output


def test_documented_pylint_command_contract_fails_and_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    root = _repository(tmp_path)
    project_root = Path(__file__).resolve().parents[3]
    for relative in (
        "Makefile",
        "pyproject.toml",
        "CONTRIBUTING.md",
        "docs/development.md",
        ".github/workflows/ci.yml",
        "tests/repository/quality/test_pylint_policy.py",
    ):
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(project_root / relative, target)
    _commit(root, "seed documented lint contract")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")
    contributing = root / "CONTRIBUTING.md"
    correct = "PYTHONPATH=. pylint --errors-only --recursive=y custom_components scripts tests"
    broken = "PYTHONPATH=. pylint --errors-only tests"
    contributing.write_text(
        contributing.read_text(encoding="utf-8").replace(correct, broken, 1),
        encoding="utf-8",
    )
    _commit(root, "break documented Pylint command")
    monkeypatch.setattr(changes, "ROOT", root)
    monkeypatch.setenv("PYTHONPATH", str(project_root))
    for name in ("pre-commit-changed", "markdown"):
        monkeypatch.setitem(
            changes.CHECKS,
            name,
            changes.Check(name, (sys.executable, "-c", "pass"), "isolated no-op"),
        )

    plan = changes.make_plan(cwd=root)
    names = {check.name for check in plan.checks}
    assert plan.profiles == ("DOCS",)
    assert names == {"pre-commit-changed", "markdown", "documentation-tests"}
    assert not {"unit-remaining", "real-ha", "transaction-safety"} & names
    assert changes.run_plan(plan) != 0
    capfd.readouterr()

    contributing.write_text(
        contributing.read_text(encoding="utf-8").replace(broken, correct, 1),
        encoding="utf-8",
    )
    _commit(root, "restore documented Pylint command")
    recovered = changes.make_plan(cwd=root)
    assert changes.run_plan(recovered) == 0


def test_readiness_contract_runs_from_selected_docs_plan_and_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    root = _repository(tmp_path)
    project_root = Path(__file__).resolve().parents[3]
    _copy_markdown_repository(project_root, root)
    shutil.copy2(project_root / "pyproject.toml", root / "pyproject.toml")
    mapped_test = root / "tests/repository/quality/test_markdown_contracts.py"
    mapped_test.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(project_root / mapped_test.relative_to(root), mapped_test)
    quality = root / "docs/quality.md"
    _commit(root, "seed readiness contract")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")
    correct = "| Done | None |"
    broken = "| Unknown | None |"
    quality.write_text(
        quality.read_text(encoding="utf-8").replace(correct, broken, 1),
        encoding="utf-8",
    )
    _commit(root, "break readiness status")
    monkeypatch.setattr(changes, "ROOT", root)
    monkeypatch.setenv("PYTHONPATH", str(project_root))
    for name in ("pre-commit-changed", "markdown"):
        monkeypatch.setitem(
            changes.CHECKS,
            name,
            changes.Check(name, (sys.executable, "-c", "pass"), "isolated no-op"),
        )

    plan = changes.make_plan(cwd=root)
    names = {check.name for check in plan.checks}
    assert plan.profiles == ("DOCS",)
    assert names == {
        "pre-commit-changed",
        "markdown",
        "readiness-contract",
        "documentation-tests",
    }
    assert changes.run_plan(plan) != 0
    output = capfd.readouterr()
    assert "readiness status must be one of" in output.out + output.err, output.err

    quality.write_text(
        quality.read_text(encoding="utf-8").replace(broken, correct, 1),
        encoding="utf-8",
    )
    _commit(root, "restore readiness status")
    recovered = changes.make_plan(cwd=root)
    assert changes.run_plan(recovered) == 0


def test_promotion_template_consumer_fails_on_real_marker_and_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    root = _repository(tmp_path)
    project_root = Path(__file__).resolve().parents[3]
    shutil.copy2(project_root / "pyproject.toml", root / "pyproject.toml")
    template = root / ".github/PULL_REQUEST_TEMPLATE/promotion.md"
    template.parent.mkdir(parents=True)
    shutil.copy2(project_root / template.relative_to(root), template)
    test_module = root / "tests/repository/automation/test_promote_devel.py"
    test_module.parent.mkdir(parents=True)
    shutil.copy2(project_root / test_module.relative_to(root), test_module)
    _commit(root, "seed real promotion template consumer")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")
    correct = "<!-- GENERATED_COMMITS -->"
    template.write_text(
        template.read_text(encoding="utf-8").replace(correct, "<!-- removed -->", 1),
        encoding="utf-8",
    )
    _commit(root, "break real promotion marker")
    monkeypatch.setattr(changes, "ROOT", root)
    monkeypatch.setenv("PYTHONPATH", str(project_root))
    monkeypatch.setitem(
        changes.CHECKS,
        "pre-commit-changed",
        changes.Check(
            "pre-commit-changed", (sys.executable, "-c", "pass"), "isolated no-op"
        ),
    )
    monkeypatch.setitem(
        changes.CHECKS,
        "workflow-contracts",
        changes.Check("workflow-contracts", (sys.executable, "-c", "pass"), "no-op"),
    )

    plan = changes.make_plan(cwd=root)
    names = {check.name for check in plan.checks}
    assert plan.profiles == ("AUTOMATION",)
    assert names == {
        "pre-commit-changed",
        "automation-tests",
        "workflow-contracts",
    }
    assert any(
        "tests/repository/automation/test_promote_devel.py" in check.command
        for check in plan.checks
    )
    assert changes.run_plan(plan) != 0
    output = capfd.readouterr()
    assert "Promotion template must contain exactly one" in output.out + output.err

    template.write_text(
        template.read_text(encoding="utf-8").replace("<!-- removed -->", correct, 1),
        encoding="utf-8",
    )
    _commit(root, "restore real promotion marker")
    recovered = changes.make_plan(cwd=root)
    assert changes.run_plan(recovered) == 0


def test_hil_evidence_profile_runs_metadata_validator_and_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    root = _repository(tmp_path)
    project_root = Path(__file__).resolve().parents[3]
    matrix_path = root / "tests/hil/qualification_matrix.json"
    matrix_path.parent.mkdir(parents=True)
    source_matrix = project_root / "tests/hil/qualification_matrix.json"
    shutil.copytree(
        project_root / "tests/hil/fixtures",
        root / "tests/hil/fixtures",
    )
    shutil.copy2(source_matrix, matrix_path)
    shutil.copytree(
        project_root / "custom_components",
        root / "custom_components",
        dirs_exist_ok=True,
    )
    integrity_test = root / "tests/hil/importer/test_archive_integrity.py"
    integrity_test.parent.mkdir(parents=True)
    shutil.copy2(
        project_root / "tests/hil/importer/test_archive_integrity.py", integrity_test
    )
    payload = json.loads(matrix_path.read_text(encoding="utf-8"))
    report = next(
        root / evidence
        for revision in payload["revisions"]
        for run in revision["runs"]
        for evidence in run.get("evidence", [])
        if evidence.endswith("report.md")
    )
    original = report.read_bytes()
    _commit(root, "seed real HIL evidence and consumers")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")

    report.write_bytes(original + b"\nTampered evidence.\n")
    _commit(root, "tamper with HIL report")
    monkeypatch.setattr(changes, "ROOT", root)
    monkeypatch.setenv("PYTHONPATH", str(project_root))
    for name in ("pre-commit-changed", "hil-related", "hil-cli"):
        monkeypatch.setitem(
            changes.CHECKS,
            name,
            changes.Check(name, (sys.executable, "-c", "pass"), "isolated no-op"),
        )

    plan = changes.make_plan(cwd=root)
    names = {check.name for check in plan.checks}
    metadata_check = next(
        check for check in plan.checks if check.name == "hil-metadata"
    )
    assert plan.profiles == ("HIL",)
    assert {"hil-related", "hil-metadata", "hil-cli"} <= names
    assert "tests/hil/importer/test_archive_integrity.py" in " ".join(
        next(check for check in plan.checks if check.name == "hil-related").command
    )
    assert str(root) in metadata_check.command
    assert changes.run_plan(plan) != 0
    capfd.readouterr()

    report.write_bytes(original)
    _commit(root, "restore HIL report contents")
    recovered = changes.make_plan(cwd=root)
    assert changes.run_plan(recovered) == 0


def test_translation_plan_rejects_empty_command_message_and_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    root = _repository(tmp_path)
    project_root = Path(__file__).resolve().parents[3]
    source_dir = project_root / "custom_components/allpowers_ble"
    target_dir = root / "custom_components/allpowers_ble"
    target_dir.mkdir(parents=True)
    for relative in (
        "translations/en.json",
        "translations/es.json",
    ):
        target = target_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_dir / relative, target)
    _commit(root, "seed valid translation contracts")
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")
    english = target_dir / "translations/en.json"
    original = english.read_text(encoding="utf-8")
    payload = json.loads(original)
    payload["exceptions"]["command_timeout"]["message"] = ""
    english.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    _commit(root, "empty command timeout message")
    monkeypatch.setattr(changes, "ROOT", root)
    monkeypatch.setenv("PYTHONPATH", str(project_root))
    monkeypatch.setitem(
        changes.CHECKS,
        "pre-commit-changed",
        changes.Check("pre-commit-changed", (sys.executable, "-c", "pass"), "no-op"),
    )

    plan = changes.make_plan(cwd=root)
    names = {check.name for check in plan.checks}
    assert plan.profiles == ("TRANSLATION",)
    assert names == {"pre-commit-changed", "translation"}
    assert not {"unit-remaining", "real-ha", "transaction-safety"} & names
    assert changes.run_plan(plan) == 1
    assert "en exception 'command_timeout' must have a non-empty message" in (
        capfd.readouterr().err
    )

    english.write_text(original, encoding="utf-8")
    _commit(root, "restore command timeout message")
    recovered = changes.make_plan(cwd=root)
    assert changes.run_plan(recovered) == 0
