"""Repository validation contracts for documentation and workflow policy."""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path
from typing import Any

import yaml
from scripts.repository.quality.validate_benchmark_contract import (
    validate_pytest_benchmark_dependencies,
)

ROOT = Path(__file__).resolve().parents[3]
DEPENDABOT_TARGET_BRANCH = re.compile(r"^\s*target-branch:\s*(\S+)\s*$", re.MULTILINE)
RELEASE_MAIN_PUSH_BRANCH = re.compile(
    r"^\s*branches:\s*\n\s*-\s*main\s*$", re.MULTILINE
)
RELEASE_MAIN_IF_GUARD = re.compile(
    r"^\s*if:\s*github\.ref\s*==\s*['\"]refs/heads/main['\"]\s*$",
    re.MULTILINE,
)
RELEASE_TAG_TRIGGER = re.compile(r"^\s*tags:\s*$", re.MULTILINE)
RELEASE_TAGGED_JOB = re.compile(r"^\s*tagged-release:\s*$", re.MULTILINE)
BLOCKED_RUFF_IGNORE_RULES = {"ALL"}
BLOCKED_REPO_CODE_GLOBS = {
    "*",
    "custom_components",
    "custom_components.*",
    "scripts",
    "scripts.*",
    "tests",
    "tests.*",
}


def _read_contract_text(errors: list[str], relative: str, label: str) -> str:
    try:
        return (ROOT / relative).read_text(encoding="utf-8")
    except OSError as ex:
        errors.append(f"failed reading {label}: {ex}")
        return ""


def _validate_dependabot_contract(
    errors: list[str], dependabot: str, *, validate_ha_candidate: bool = True
) -> None:
    if not dependabot:
        return
    targets = DEPENDABOT_TARGET_BRANCH.findall(dependabot)
    if not targets:
        errors.append("dependabot.yml must define at least one target-branch")
    for index, target in enumerate(targets, start=1):
        if target != "devel":
            errors.append(
                f"dependabot target-branch must be devel (entry {index} is {target!r})"
            )
    try:
        requirements = (ROOT / "requirements_test.txt").read_text(encoding="utf-8")
        from scripts.repository.ha_upgrade.sync_ha_test_deps import (
            validate_dependabot_ignores,
        )

        errors.extend(validate_dependabot_ignores(requirements, dependabot))
    except OSError as ex:
        errors.append(f"failed reading requirements_test.txt: {ex}")
    if validate_ha_candidate:
        try:
            from scripts.repository.ha_upgrade.validate_ha_candidate import (
                validate_candidate,
                validate_proposal_update,
            )

            active = (ROOT / "requirements_test.txt").read_text(encoding="utf-8")
            candidate = (ROOT / "requirements/ha-candidate/requirements.txt").read_text(
                encoding="utf-8"
            )
            errors.extend(validate_candidate(active, candidate))
            errors.extend(validate_proposal_update(dependabot))
        except OSError as ex:
            errors.append(f"failed reading HA candidate requirements: {ex}")


def _validate_release_contract(errors: list[str], workflow: str) -> None:
    checks = (
        (RELEASE_MAIN_PUSH_BRANCH, "release workflow must trigger push branch on main"),
        (
            RELEASE_MAIN_IF_GUARD,
            "release-please job must remain guarded to refs/heads/main",
        ),
    )
    for pattern, message in checks:
        if pattern.search(workflow) is None:
            errors.append(message)
    if RELEASE_TAG_TRIGGER.search(workflow) is not None:
        errors.append("release workflow must not publish from pushed tags")
    if RELEASE_TAGGED_JOB.search(workflow) is not None:
        errors.append("release workflow must not define a tagged-release job")
    label = "release workflow"
    required = (
        "scripts/validate_release_metadata.py",
        "dist/allpowers_ble.zip.sha256",
        "scripts/smoke_release_archive.py",
        "scripts.repository.release.publish_release_assets",
    )
    _validate_required_tokens(errors, workflow, required, label)
    _validate_forbidden_tokens(
        errors, workflow, ("--clobber", "include-v-in-tag"), label
    )


def _validate_required_tokens(
    errors: list[str], workflow: str, required: tuple[str, ...], label: str
) -> None:
    for token in required:
        if token not in workflow:
            errors.append(f"{label} must contain {token!r}")


def _validate_forbidden_tokens(
    errors: list[str], workflow: str, forbidden: tuple[str, ...], label: str
) -> None:
    for token in forbidden:
        if token in workflow:
            errors.append(f"{label} must not contain {token!r}")


def _validate_promotion_contract(errors: list[str], workflow: str) -> None:
    required = (
        "workflow_dispatch:",
        "github.ref == 'refs/heads/main'",
        "contents: read",
        "pull-requests: write",
        "GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}",
        "python3 -m scripts.promote_devel",
    )
    _validate_required_tokens(errors, workflow, required, "promotion workflow")
    _validate_forbidden_tokens(
        errors,
        workflow,
        ("pull_request_target", "create-github-app-token", "PROMOTION_APP_"),
        "promotion workflow",
    )


def _validate_merge_gate_contract(errors: list[str]) -> None:
    workflow = _read_contract_text(
        errors, ".github/workflows/merge-gate.yml", ".github/workflows/merge-gate.yml"
    )
    required = (
        "name: Merge gate",
        "name: Gate all required checks",
        "timeout-minutes: 50",
        "contents: read",
        "checks: read",
        "pull-requests: read",
        "actions: read",
        "${{ github.sha }}",
        "persist-credentials: false",
        "python -m scripts.merge_gate",
        "actions/checkout@",
        "actions/setup-python@",
        "amannn/action-semantic-pull-request@",
        "if: github.event.action == 'edited' && github.event.changes.title != null",
    )
    _validate_required_tokens(errors, workflow, required, "Merge gate workflow")
    if "actions/github-script" in workflow:
        errors.append("Merge gate policy logic must remain in the Python module")
    if "pull_request_target" in workflow or "contents: write" in workflow:
        errors.append(
            "Merge gate must retain its read-only pull_request trust boundary"
        )
    ci = _read_contract_text(errors, ".github/workflows/ci.yml", "CI workflow")
    if "pytest tests/_merge_gate" not in ci:
        errors.append("CI must execute the Merge gate behavior tests")


def _validate_ci_triggers(errors: list[str], workflow: dict[str, Any]) -> None:
    triggers = workflow.get("on")
    if not isinstance(triggers, dict):
        errors.append("CI workflow must retain push and pull_request triggers")
        return
    push = triggers.get("push")
    branches = push.get("branches") if isinstance(push, dict) else None
    if not isinstance(branches, list) or not {"main", "devel"} <= set(branches):
        errors.append("CI push trigger must include both main and devel branches")
    if "pull_request" not in triggers:
        errors.append("CI workflow must retain its pull_request trigger")


def _validate_ci_run_name(errors: list[str], run_name: Any) -> None:
    required_markers = (
        "evidence w=ci j=quality pr=${{ github.event.pull_request.number }}",
        "r=${{ github.repository }}",
        "b=${{ github.event.pull_request.base.sha }}",
        "h=${{ github.event.pull_request.head.sha }}",
        "s=${{ github.sha }}",
        "github.event_name == 'push'",
        "event=push branch={0}",
        "github.ref_name",
    )
    if not isinstance(run_name, str) or not all(
        marker in run_name for marker in required_markers
    ):
        errors.append(
            "CI run-name must preserve PR evidence and identify push event, branch, and SHA"
        )


def _validate_ci_config_flow_step(errors: list[str], step: dict[str, Any]) -> None:
    if "if" in step:
        errors.append("CI config-flow step must run for pushes and pull requests")
    if str(step.get("continue-on-error", "")).lower() == "true":
        errors.append("CI config-flow step must not ignore test failures")
    run = step.get("run")
    if not isinstance(run, str) or not all(
        marker in run
        for marker in (
            "pytest tests/_config_flow",
            "--cov=custom_components.allpowers_ble.config_flow",
            "--cov=custom_components.allpowers_ble._config_flow.options",
            "--cov=custom_components.allpowers_ble._config_flow.reconfigure",
            "--cov=custom_components.allpowers_ble._config_flow.discovery",
        )
    ):
        errors.append(
            "CI config-flow step must run the complete config-flow test suite"
        )
    elif "--cov-branch" not in run:
        errors.append("CI config-flow step must retain branch coverage enforcement")
    elif "--cov-fail-under=100" not in run:
        errors.append("CI config-flow step must retain 100% line and branch coverage")
    env = step.get("env")
    if not isinstance(env, dict) or env.get("USE_REAL_HOMEASSISTANT") != "0":
        errors.append("CI config-flow step must retain its fake Home Assistant mode")


def _validate_ci_config_flow_contract(errors: list[str], jobs: dict[str, Any]) -> None:
    short_validation = jobs.get("short_validation")
    if not isinstance(short_validation, dict):
        errors.append("CI must retain the short validation job")
        return
    if "if" in short_validation:
        errors.append("CI short_validation job must run for pushes and pull requests")
    steps = short_validation.get("steps")
    config_flow_steps = (
        [
            step
            for step in steps
            if isinstance(step, dict) and step.get("id") == "config_flow_tests"
        ]
        if isinstance(steps, list)
        else []
    )
    if len(config_flow_steps) != 1:
        errors.append("CI short validation must define one config_flow_tests step")
        return
    _validate_ci_config_flow_step(errors, config_flow_steps[0])


def _validate_ci_jobs(errors: list[str], jobs: Any) -> None:
    if not isinstance(jobs, dict):
        errors.append("CI workflow must define its ordinary validation jobs")
        return
    required_jobs = {
        "quality",
        "short_validation",
        "unit_tests",
        "real_ha_tests",
        "release_validation",
    }
    if not required_jobs <= jobs.keys():
        errors.append("CI must retain all ordinary validation jobs for devel pushes")
        return
    aggregate = jobs.get("quality_aggregate")
    if not isinstance(aggregate, dict):
        errors.append("CI must retain the required aggregate validation job")
        return
    needs = aggregate.get("needs")
    if not isinstance(needs, list) or not required_jobs <= set(needs):
        errors.append("CI aggregate must require every ordinary validation job")
    if aggregate.get("name") != "Python, tests, and release validation":
        errors.append("CI must preserve the required aggregate check name")
    _validate_ci_config_flow_contract(errors, jobs)


def _validate_ci_post_merge_contract(errors: list[str]) -> None:
    """Keep push validation on both permanent branches and PR evidence distinct."""
    source = _read_contract_text(errors, ".github/workflows/ci.yml", "CI workflow")
    if not source:
        return
    try:
        workflow = yaml.load(source, Loader=yaml.BaseLoader)
    except yaml.YAMLError as ex:
        errors.append(f"CI workflow is not valid YAML: {ex}")
        return
    if not isinstance(workflow, dict):
        errors.append("CI workflow must contain a YAML mapping")
        return
    _validate_ci_triggers(errors, workflow)
    _validate_ci_run_name(errors, workflow.get("run-name"))
    _validate_ci_jobs(errors, workflow.get("jobs"))


def _validate_sync_contract(errors: list[str], workflow: str) -> None:
    required = (
        "push:",
        "workflow_dispatch:",
        "github.ref == 'refs/heads/main'",
        "contents: read",
        "pull-requests: write",
        "GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}",
        "python3 -m scripts.sync_main_to_devel",
        "cancel-in-progress: false",
    )
    _validate_required_tokens(errors, workflow, required, "main-to-devel sync workflow")
    forbidden = (
        "pull_request_target",
        "contents: write",
        "create-github-app-token",
        "gh pr merge",
        "git push",
        "git rebase",
        "git cherry-pick",
        "force-with-lease",
    )
    _validate_forbidden_tokens(
        errors, workflow, forbidden, "main-to-devel sync workflow"
    )
    _validate_merge_gate_contract(errors)


def _validate_quality_audit_contract(errors: list[str]) -> None:
    ci = _read_contract_text(errors, ".github/workflows/ci.yml", "CI workflow")
    ci_required = (
        "if: github.event_name == 'pull_request' && github.event.pull_request.base.ref == 'main'",
        "python -m scripts.quality_audit run",
        '--baseline-ref "$BASELINE_SHA"',
        "--evidence-kind promotion-ci",
        "structural-quality-${{ github.sha }}",
        "if-no-files-found: error",
    )
    _validate_required_tokens(errors, ci, ci_required, "CI structural audit")
    if "name: Python, tests, and release validation" not in ci:
        errors.append(
            "structural audit must remain inside the required aggregate CI workflow"
        )

    workflow = _read_contract_text(
        errors, ".github/workflows/quality-audit.yml", "Release quality audit workflow"
    )
    required = (
        "name: Release quality audit",
        "workflow_dispatch:",
        "default: devel",
        "default: main",
        "github.ref == 'refs/heads/main'",
        "contents: read",
        "persist-credentials: false",
        "scripts.quality_audit resolve-ref",
        "python -m scripts.quality_audit run",
        "--baseline-root",
        "--evidence-kind manual",
        "if-no-files-found: error",
    )
    _validate_required_tokens(errors, workflow, required, "manual structural audit")
    _validate_forbidden_tokens(
        errors,
        workflow,
        (
            "pull_request:",
            "pull_request_target",
            "contents: write",
            "pull-requests: write",
            "secrets.",
            "GH_TOKEN",
            "concurrency:",
            "gh release",
            "git push",
        ),
        "manual structural audit",
    )
    for action in re.findall(r"^\s*uses:\s*(\S+)", workflow, re.MULTILINE):
        if re.fullmatch(r"[^@\s]+@[0-9a-f]{40}", action) is None:
            errors.append(
                f"manual structural audit action is not immutably pinned: {action}"
            )

    try:
        requirements = (ROOT / "requirements_test.txt").read_text(encoding="utf-8")
        hil_requirements = (ROOT / "requirements_hil.txt").read_text(encoding="utf-8")
    except OSError as ex:
        errors.append(f"failed reading audit dependency requirements: {ex}")
        return
    for package in ("radon==6.0.1", "vulture==2.16"):
        if package not in requirements:
            errors.append(f"requirements_test.txt must pin {package}")
        if package.split("==", 1)[0] in hil_requirements:
            errors.append(
                f"{package.split('==', 1)[0]} must remain a development-only dependency"
            )


def _validate_quality_workflow_contract(errors: list[str]) -> None:
    """Keep the automatic and manual structural-audit paths reproducible."""
    _validate_quality_audit_contract(errors)


def _validate_pytest_benchmark_contract(errors: list[str]) -> None:
    """Keep #419's benchmark opt-in, read-only, and isolated from required CI."""
    relative = ".github/workflows/pytest-benchmark.yml"
    workflow = _read_contract_text(errors, relative, "pytest benchmark workflow")
    if not workflow:
        return
    required = (
        "name: Pytest parallelism benchmark",
        "branches:",
        "- ci/issue-419-pytest-benchmark",
        "paths:",
        "- .github/workflows/pytest-benchmark.yml",
        "permissions: {}",
        "name: Isolated pytest benchmarks (opt-in)",
        "runs-on: ubuntu-latest",
        "timeout-minutes: 120",
        "contents: read",
        "--durations=0",
        "--dist=loadfile",
        "if: always()",
        "actions/upload-artifact@",
        "retention-days: 14",
    )
    _validate_required_tokens(errors, workflow, required, "pytest benchmark")
    _validate_forbidden_tokens(
        errors,
        workflow,
        (
            "pull_request:",
            "pull_request_target:",
            "contents: write",
            "pull-requests: write",
            "secrets.",
            "GH_TOKEN",
            "git push",
            "gh release",
        ),
        "pytest benchmark",
    )
    validate_pytest_benchmark_dependencies(errors, workflow, root=ROOT)
    if workflow.count('--junitxml="$JUNIT_FILE"') != 18:
        errors.append("pytest benchmark must retain one JUnit report per test run")
    if workflow.count("--durations=0") != 18:
        errors.append("pytest benchmark must retain complete per-test timings")
    if workflow.count("--dist=loadfile") != 12:
        errors.append("pytest benchmark must compare two and four xdist workers")
    if workflow.count("-n 0") != 6:
        errors.append("pytest benchmark must include six serial control runs")
    if re.search(r"^\s*continue-on-error: true$", workflow, re.MULTILINE) is None:
        errors.append("pytest benchmark failures must be collected and gated")
    for action in re.findall(r"^\s*uses:\s*(\S+)", workflow, re.MULTILINE):
        if re.fullmatch(r"[^@\s]+@[0-9a-f]{40}", action) is None:
            errors.append(f"pytest benchmark action is not immutably pinned: {action}")


def validate_branch_workflow_contract(
    errors: list[str], *, validate_ha_candidate: bool = True
) -> None:
    """Enforce repository branch workflow invariants used by CI/release."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    sys.dont_write_bytecode = True
    dependabot = _read_contract_text(
        errors, ".github/dependabot.yml", ".github/dependabot.yml"
    )
    _validate_dependabot_contract(
        errors, dependabot, validate_ha_candidate=validate_ha_candidate
    )
    release = _read_contract_text(
        errors, ".github/workflows/release.yml", ".github/workflows/release.yml"
    )
    if release:
        _validate_release_contract(errors, release)
    promotion = _read_contract_text(
        errors,
        ".github/workflows/promote-devel.yml",
        ".github/workflows/promote-devel.yml",
    )
    if promotion:
        _validate_promotion_contract(errors, promotion)
    sync = _read_contract_text(
        errors,
        ".github/workflows/sync-main-to-devel.yml",
        ".github/workflows/sync-main-to-devel.yml",
    )
    if sync:
        _validate_sync_contract(errors, sync)
    _validate_ci_post_merge_contract(errors)
    _validate_quality_workflow_contract(errors)
    _validate_pytest_benchmark_contract(errors)


def _module_list(value: Any) -> list[str]:
    """Normalize mypy module override values to a string list."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def _validate_mypy_contract(errors: list[str], mypy_config: dict[str, Any]) -> None:
    if mypy_config.get("ignore_missing_imports") is True:
        errors.append(
            "tool.mypy.ignore_missing_imports must stay false; "
            "use explicit per-module overrides"
        )
    if mypy_config.get("follow_imports") == "skip":
        errors.append(
            "tool.mypy.follow_imports must not be 'skip'; "
            "integration-owned imports must stay type-checked"
        )
    overrides = mypy_config.get("overrides", [])
    if isinstance(overrides, dict):
        overrides = [overrides]
    if not isinstance(overrides, list):
        errors.append("tool.mypy.overrides must be a table or array of tables")
        return
    for index, override in enumerate(overrides, start=1):
        if not isinstance(override, dict):
            errors.append(f"tool.mypy.overrides entry {index} must be a table")
            continue
        if override.get("ignore_missing_imports") is not True:
            continue
        blocked = [
            module
            for module in _module_list(override.get("module"))
            if module in BLOCKED_REPO_CODE_GLOBS
        ]
        for module in blocked:
            errors.append(
                "tool.mypy.overrides uses ignore_missing_imports on "
                f"integration-owned scope {module!r} (entry {index})"
            )


def _validate_ruff_contract(errors: list[str], tool_config: dict[str, Any]) -> None:
    ruff_config = tool_config.get("ruff")
    if not isinstance(ruff_config, dict):
        return
    lint_config = ruff_config.get("lint")
    if not isinstance(lint_config, dict):
        return
    ignored_rules = lint_config.get("ignore", [])
    if isinstance(ignored_rules, str):
        ignored_rules = [ignored_rules]
    if isinstance(ignored_rules, list):
        forbidden = sorted(
            rule
            for rule in ignored_rules
            if isinstance(rule, str) and rule in BLOCKED_RUFF_IGNORE_RULES
        )
        if forbidden:
            errors.append(
                f"tool.ruff.lint.ignore contains forbidden broad ignores: {forbidden}"
            )
    per_file_ignores = lint_config.get("per-file-ignores", {})
    if not isinstance(per_file_ignores, dict):
        errors.append("tool.ruff.lint.per-file-ignores must be a table")
        return
    for pattern in per_file_ignores:
        if isinstance(pattern, str) and pattern in {
            "*",
            "custom_components/*",
            "custom_components/**",
        }:
            errors.append(
                "tool.ruff.lint.per-file-ignores must not disable checks "
                f"for integration code via pattern {pattern!r}"
            )


def validate_static_analysis_contract(errors: list[str]) -> None:
    """Reject broad static-analysis ignores that hide integration-owned code."""
    pyproject_path = ROOT / "pyproject.toml"
    try:
        pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as ex:
        errors.append(f"failed reading pyproject.toml for static-analysis checks: {ex}")
        return
    tool_config = pyproject.get("tool")
    if not isinstance(tool_config, dict):
        errors.append("pyproject.toml must define a [tool] table")
        return
    mypy_config = tool_config.get("mypy")
    if not isinstance(mypy_config, dict):
        errors.append("pyproject.toml must define a [tool.mypy] table")
        return
    _validate_mypy_contract(errors, mypy_config)
    _validate_ruff_contract(errors, tool_config)
