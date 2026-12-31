#!/usr/bin/env python3
"""Check that the Dependabot-only HA proposal matches the selected test baseline."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._shared.git import GitExecutionError, run_git_process  # noqa: E402
from scripts.repository.ha_upgrade.sync_ha_test_deps import (  # noqa: E402
    HA_DISTRIBUTION,
    selected_ha_version_from_requirements,
)
from scripts.repository.ha_upgrade.support_baseline import UPGRADE_PATHS  # noqa: E402

ACTIVE_REQUIREMENTS = ROOT / "requirements_test.txt"
CANDIDATE_REQUIREMENTS = ROOT / "requirements/ha-candidate/requirements.txt"
UPGRADE_MANIFEST_PATHS = frozenset(
    path for path in UPGRADE_PATHS if path != "hacs.json"
)


def validate_candidate(active_text: str, candidate_text: str) -> list[str]:
    """Reject proposals that are not exactly the selected HA version pin."""
    try:
        selected_ha = selected_ha_version_from_requirements(active_text)
    except ValueError as err:
        return [f"cannot read selected HA baseline: {err}"]

    candidate_lines = [
        line.strip()
        for line in candidate_text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    expected = f"{HA_DISTRIBUTION}=={selected_ha}"
    if candidate_lines != [expected]:
        return [
            "HA candidate manifest must contain only the selected baseline "
            f"({expected}); found {candidate_lines!r}"
        ]
    return []


def validate_proposal_update(config_text: str) -> list[str]:
    """Require a narrowly scoped, monthly advisory-only Dependabot entry."""
    try:
        config = yaml.safe_load(config_text)
    except yaml.YAMLError as err:
        return [f"invalid Dependabot YAML: {err}"]
    if not isinstance(config, dict) or not isinstance(config.get("updates"), list):
        return ["Dependabot configuration must define an updates list"]
    matches = [
        entry
        for entry in config["updates"]
        if isinstance(entry, dict)
        and entry.get("package-ecosystem") == "pip"
        and entry.get("directory") == "/requirements/ha-candidate"
    ]
    if len(matches) != 1:
        return ["Dependabot must define exactly one HA candidate update entry"]
    entry = matches[0]
    errors: list[str] = []
    if entry.get("target-branch") != "devel":
        errors.append("HA candidate Dependabot updates must target devel")
    if entry.get("allow") != [{"dependency-name": HA_DISTRIBUTION}]:
        errors.append("HA candidate updates must allow only homeassistant")
    schedule = entry.get("schedule")
    if not isinstance(schedule, dict) or schedule.get("interval") != "monthly":
        errors.append("HA candidate Dependabot updates must run monthly")
    if entry.get("open-pull-requests-limit") != 1:
        errors.append("HA candidate Dependabot open-PR limit must be one")
    if "ha-version-proposal" not in entry.get("labels", []):
        errors.append("HA candidate Dependabot PRs must use ha-version-proposal label")
    return errors


def _named_workflow_steps(steps: list[Any]) -> dict[str, dict[str, Any]]:
    named_steps: dict[str, dict[str, Any]] = {}
    for step in steps:
        if not isinstance(step, dict):
            continue
        name = step.get("name")
        if isinstance(name, str):
            named_steps[name] = step
    return named_steps


def _validate_workflow_commands(
    steps: list[Any],
    named_steps: dict[str, dict[str, Any]],
    run_commands: str,
    publisher_text: str,
    errors: list[str],
) -> None:
    checkout_refs = [
        step.get("with", {}).get("ref")
        for step in steps
        if isinstance(step, dict)
        and isinstance(step.get("uses"), str)
        and step["uses"].startswith("actions/checkout@")
    ]
    if checkout_refs != ["devel"]:
        errors.append("HA upgrade workflow must check out trusted devel code")
    _validate_environment_contract(named_steps, run_commands, publisher_text, errors)
    environment_step_name = "Create isolated Python 3.14 environment"
    environment_index = next(
        (
            index
            for index, step in enumerate(steps)
            if isinstance(step, dict) and step.get("name") == environment_step_name
        ),
        None,
    )
    if environment_index is not None:
        for name in (
            "Resolve selected Home Assistant and official fixture for generation",
            "Synchronize coordinated requirements",
            "Confirm only managed baseline files changed",
            "Mint scoped GitHub App publication token",
            "Create or update coordinated upgrade PR",
        ):
            step_index = next(
                (
                    index
                    for index, step in enumerate(steps)
                    if isinstance(step, dict) and step.get("name") == name
                ),
                None,
            )
            if step_index is None or step_index <= environment_index:
                errors.append(
                    "HA upgrade environment PATH must be registered before "
                    f"environment-dependent step: {name}"
                )
    validation_command = named_steps.get("Validate explicit version inputs", {}).get(
        "run", ""
    )
    if (
        "HA_VERSION" not in validation_command
        or "validate-version" not in validation_command
        or r'HA_VERSION_PATTERN = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")'
        not in publisher_text
        or "if not is_ha_version(args[1]):" not in publisher_text
    ):
        errors.append("HA upgrade workflow must validate a plain HA version input")
    if "FIXTURE_VERSION" in run_commands or "--fixture-version" in run_commands:
        errors.append("HA upgrade workflow must derive the fixture version from HA")
    if "pytest " in run_commands or "pre-commit" in run_commands:
        errors.append(
            "HA upgrade dispatch must leave tests and static analysis to ordinary PR CI"
        )
    if "uv pip check" in run_commands or "-r requirements_test.txt" in run_commands:
        errors.append(
            "HA upgrade dispatch must leave full test-stack resolution to ordinary PR CI"
        )


def _validate_environment_contract(
    named_steps: dict[str, dict[str, Any]],
    run_commands: str,
    publisher_text: str,
    errors: list[str],
) -> None:
    environment_step_name = "Create isolated Python 3.14 environment"
    environment_step = named_steps.get(environment_step_name)
    environment_command = (
        environment_step.get("run", "") if isinstance(environment_step, dict) else ""
    )
    create_venv = 'uv venv --python "$(command -v python)" .venv'
    register_venv_path = 'echo "$GITHUB_WORKSPACE/.venv/bin" >> "$GITHUB_PATH"'
    if (
        not isinstance(environment_command, str)
        or create_venv not in environment_command
        or register_venv_path not in environment_command
        or environment_command.index(create_venv)
        > environment_command.index(register_venv_path)
    ):
        errors.append(
            "HA upgrade workflow must register .venv/bin in GITHUB_PATH after creation"
        )
    if not isinstance(environment_command, str) or (
        'echo "python-version=$python_version" >> "$GITHUB_OUTPUT"'
        not in environment_command
    ):
        errors.append("HA upgrade workflow must record the created venv Python version")
    fixture_step = named_steps.get(
        "Resolve selected Home Assistant and official fixture for generation", {}
    )
    fixture_command = fixture_step.get("run", "")
    if (
        not isinstance(fixture_command, str)
        or '"homeassistant==${HA_VERSION}"' not in fixture_command
    ):
        errors.append(
            "HA upgrade workflow must resolve the selected HA pin and matching fixture for generation"
        )
    summary_step = named_steps.get("Summarize preparation phases", {})
    summary_env = summary_step.get("env", {})
    if (
        not isinstance(summary_env, dict)
        or summary_env.get("UPGRADE_PYTHON_VERSION")
        != "${{ steps.create_environment.outputs.python-version }}"
    ):
        errors.append(
            "HA upgrade diagnostics must report the created venv Python version"
        )
    if (
        not isinstance(summary_env, dict)
        or summary_env.get("UPGRADE_SOURCE_SHA")
        != "${{ steps.source-base.outputs.sha }}"
    ):
        errors.append(
            "HA upgrade diagnostics must report the exact preparation base SHA"
        )
    for required in (
        '"pytest-homeassistant[bluetooth]==${HA_VERSION}"',
        '--sync --ha-version "$HA_VERSION"',
        '"homeassistant==${HA_VERSION}"',
        'python scripts/prepare_ha_upgrade.py validate-version "$HA_VERSION" "$SUPERSEDES_PR"',
        'scripts/prepare_ha_upgrade.py publish "$HA_VERSION"',
    ):
        if required not in run_commands:
            errors.append(
                f"HA upgrade workflow is missing required command: {required}"
            )
    for required in (
        'BRANCH = "automation/ha-stack-upgrade"',
        'BASE_BRANCH = "devel"',
        'allowed_changed = {"requirements_test.txt", CANDIDATE_REQUIREMENTS}',
        '"requirements_test.txt",',
        'CANDIDATE_REQUIREMENTS = "requirements/ha-candidate/requirements.txt"',
        "validate_support_texts",
        "UPGRADE_PATHS",
        '"parents": [source_sha]',
        'verification.get("verified") is not True',
        "if current_sha != old_branch_sha:",
        "if not changed_paths:",
    ):
        if required not in publisher_text:
            errors.append(f"HA upgrade publisher is missing required guard: {required}")
    if '"git", "push"' in publisher_text or '"gh"' in publisher_text:
        errors.append(
            "HA upgrade publication must use the GitHub API, not git push or gh"
        )


def _validate_workflow_publication(
    steps: list[Any],
    named_steps: dict[str, dict[str, Any]],
    ci_events: Any,
    errors: list[str],
) -> None:
    if not isinstance(ci_events, dict) or "pull_request" not in ci_events:
        errors.append("CI must run on pull_request events for generated upgrade PRs")
    publication_index = next(
        (
            index
            for index, step in enumerate(steps)
            if isinstance(step, dict)
            and step.get("name") == "Create or update coordinated upgrade PR"
        ),
        None,
    )
    before_publication = (
        "Validate explicit version inputs",
        "Resolve selected Home Assistant and official fixture for generation",
        "Synchronize coordinated requirements",
        "Confirm only managed baseline files changed",
    )
    token_step = "Mint scoped GitHub App publication token"
    critical_names = (
        *before_publication,
        token_step,
        "Create or update coordinated upgrade PR",
    )
    if any(name not in named_steps for name in critical_names):
        errors.append(
            "HA upgrade workflow is missing required validation or publication steps"
        )
    elif publication_index is None or any(
        steps.index(named_steps[name]) >= publication_index
        for name in (*before_publication, token_step)
    ):
        errors.append("HA upgrade validation must pass before publishing the PR")
    for duplicate_check in (
        "Install full selected test requirements and verify resolution",
        "Run pre-commit hooks",
        "Validate generated upgrade",
        "Run fake HA/BLE tests",
        "Run real Home Assistant lifecycle tests",
    ):
        if duplicate_check in named_steps:
            errors.append(
                "HA upgrade dispatch must leave full compatibility checks to ordinary PR CI: "
                f"{duplicate_check}"
            )
    for name in critical_names:
        step = named_steps.get(name)
        if not isinstance(step, dict):
            continue
        if "if" in step:
            errors.append(
                f"HA upgrade critical step must not override success gating: {name}"
            )
        if step.get("continue-on-error") not in (None, False):
            errors.append(f"HA upgrade critical step must not ignore failure: {name}")


def validate_upgrade_workflow(
    workflow_text: str, ci_text: str, publisher_text: str | None = None
) -> list[str]:
    """Check the manual workflow's trusted source, inputs, permissions, and PR gate."""
    try:
        workflow = yaml.safe_load(workflow_text)
        ci = yaml.safe_load(ci_text)
    except yaml.YAMLError as err:
        return [f"invalid workflow YAML: {err}"]
    if not isinstance(workflow, dict) or not isinstance(ci, dict):
        return ["HA upgrade and CI workflows must be YAML mappings"]
    workflow_events = workflow.get("on", workflow.get(True, {}))
    ci_events = ci.get("on", ci.get(True, {}))
    errors: list[str] = []
    dispatch = (
        workflow_events.get("workflow_dispatch")
        if isinstance(workflow_events, dict)
        else None
    )
    inputs = dispatch.get("inputs") if isinstance(dispatch, dict) else None
    if not isinstance(inputs, dict) or set(inputs) != {"ha-version", "supersedes-pr"}:
        errors.append(
            "HA upgrade workflow must keep one HA version input and optional supersedes-pr"
        )
    else:
        supersedes_input = inputs.get("supersedes-pr")
        if (
            not isinstance(supersedes_input, dict)
            or supersedes_input.get("required") is not False
            or supersedes_input.get("type") != "string"
            or supersedes_input.get("default") != ""
        ):
            errors.append(
                "supersedes-pr must be an optional empty-default string input"
            )
    if isinstance(workflow_events, dict) and "pull_request_target" in workflow_events:
        errors.append("HA upgrade workflow must not use pull_request_target")
    if workflow.get("permissions") != {}:
        errors.append("HA upgrade workflow must keep default token permissions empty")

    jobs = workflow.get("jobs")
    job = jobs.get("prepare") if isinstance(jobs, dict) else None
    if not isinstance(job, dict):
        errors.append("HA upgrade workflow must define the prepare job")
        return errors
    if job.get("if") != "github.ref == 'refs/heads/main'":
        errors.append("HA upgrade workflow must dispatch from main")
    job_env = job.get("env")
    if not isinstance(job_env, dict) or job_env.get("PYTHONDONTWRITEBYTECODE") != "1":
        errors.append("HA upgrade job must not create Python bytecode caches")
    if job.get("permissions") != {"contents": "read"}:
        errors.append("HA upgrade job token must be read-only")
    steps = job.get("steps")
    steps = steps if isinstance(steps, list) else []
    named_steps = _named_workflow_steps(steps)
    run_commands = "\n".join(
        step.get("run", "") for step in steps if isinstance(step, dict)
    )
    if publisher_text is None:
        publisher_text = "\n".join(
            (ROOT / path).read_text(encoding="utf-8")
            for path in (
                "scripts/ha_upgrade/publisher.py",
                "scripts/ha_upgrade/publisher_support.py",
                "scripts/ha_upgrade/publication.py",
                "scripts/ha_upgrade/supersession.py",
                "scripts/ha_upgrade/remote.py",
                "scripts/repository/ha_upgrade/support_baseline.py",
                "scripts/repository/ha_upgrade/version.py",
                "scripts/repository/ha_upgrade/prepare_ha_upgrade.py",
            )
        )
    if "secrets.GITHUB_TOKEN" in workflow_text or "git push" in workflow_text:
        errors.append(
            "HA upgrade workflow must not publish with GITHUB_TOKEN or git push"
        )
    source_sha_step = named_steps.get("Record exact preparation base SHA")
    if (
        not isinstance(source_sha_step, dict)
        or source_sha_step.get("id") != "source-base"
        or "git rev-parse HEAD" not in str(source_sha_step.get("run", ""))
    ):
        errors.append(
            "HA upgrade workflow must record the exact source/preparation base SHA"
        )
    _validate_workflow_commands(
        steps, named_steps, run_commands, publisher_text, errors
    )
    _validate_app_token_step(steps, named_steps, errors)
    _validate_workflow_publication(steps, named_steps, ci_events, errors)
    return errors


def _validate_app_token_step(
    steps: list[Any],
    named_steps: dict[str, dict[str, Any]],
    errors: list[str],
) -> None:
    name = "Mint scoped GitHub App publication token"
    step = named_steps.get(name)
    if not isinstance(step, dict):
        errors.append("HA upgrade workflow must mint a scoped GitHub App token")
        return
    action = step.get("uses")
    if (
        not isinstance(action, str)
        or re.fullmatch(r"actions/create-github-app-token@[0-9a-f]{40}", action) is None
    ):
        errors.append("HA upgrade GitHub App token action must be pinned to a full SHA")
    if step.get("id") != "app-token":
        errors.append("HA upgrade GitHub App token step must expose app-token outputs")
    inputs = step.get("with")
    expected_inputs = {
        "client-id": "${{ vars.BOT_APP_CLIENT_ID }}",
        "private-key": "${{ secrets.BOT_APP_PRIVATE_KEY }}",
        "repositories": "home-assistant-allpowers-ble",
        "permission-contents": "write",
        "permission-pull-requests": "write",
    }
    if not isinstance(inputs, dict) or inputs != expected_inputs:
        errors.append(
            "HA upgrade token step must be repository-scoped with only required write permissions"
        )
    token_index = next(
        (index for index, item in enumerate(steps) if item is step), None
    )
    validation_index = next(
        (
            index
            for index, item in enumerate(steps)
            if isinstance(item, dict)
            and item.get("name") == "Confirm only managed baseline files changed"
        ),
        None,
    )
    if (
        token_index is None
        or validation_index is None
        or token_index <= validation_index
    ):
        errors.append("HA upgrade App token must be minted after all validation gates")
    if "if" in step or step.get("continue-on-error") not in (None, False):
        errors.append("HA upgrade App token step must retain success gating")


def validate_upgrade_paths(changed_paths: list[str]) -> list[str]:
    """Allow only the explicit managed Home Assistant baseline files to change."""
    unexpected = sorted(set(changed_paths) - UPGRADE_MANIFEST_PATHS)
    if unexpected:
        return [f"unexpected generated upgrade file(s): {unexpected}"]
    return []


def main() -> int:
    """Validate the committed active and advisory manifests."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--active", type=Path, default=ACTIVE_REQUIREMENTS)
    parser.add_argument("--candidate", type=Path, default=CANDIDATE_REQUIREMENTS)
    parser.add_argument(
        "--check-upgrade-paths",
        action="store_true",
        help="allow only the explicitly managed HA baseline files to change",
    )
    args = parser.parse_args()
    if args.check_upgrade_paths:
        try:
            status = run_git_process(
                ["status", "--porcelain=v1", "--untracked-files=all"],
                cwd=ROOT,
                check=True,
                text=True,
                timeout=3,
            )
        except GitExecutionError as err:
            print(
                f"error: cannot inspect generated upgrade files: {err}", file=sys.stderr
            )
            return 1
        if not isinstance(status.stdout, str):
            print("error: Git returned non-text changed paths", file=sys.stderr)
            return 1
        changed_paths = [line[3:] for line in status.stdout.splitlines()]
        errors = validate_upgrade_paths(changed_paths)
        if errors:
            for error in errors:
                print(f"error: {error}", file=sys.stderr)
            return 1
        print(
            "Generated upgrade changed only allowed managed baseline files "
            f"({len(set(changed_paths))} file(s))"
        )
        return 0

    try:
        errors = validate_candidate(
            args.active.read_text(encoding="utf-8"),
            args.candidate.read_text(encoding="utf-8"),
        )
        errors.extend(
            validate_proposal_update(
                (ROOT / ".github/dependabot.yml").read_text(encoding="utf-8")
            )
        )
        errors.extend(
            validate_upgrade_workflow(
                (ROOT / ".github/workflows/prepare-ha-upgrade.yml").read_text(
                    encoding="utf-8"
                ),
                (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"),
            )
        )
    except OSError as err:
        errors = [str(err)]
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    print("HA candidate manifest matches the selected baseline")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
