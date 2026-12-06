"""Repository validation contracts for documentation and workflow policy."""

from __future__ import annotations

# These functions run after validate_repository.main() disables bytecode writes.
# ruff: noqa: F403, F405
from scripts.validate_repository import *


def validate_branch_workflow_contract(errors: list[str]) -> None:
    """Enforce repository branch workflow invariants used by CI/release."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    sys.dont_write_bytecode = True
    from scripts.sync_ha_test_deps import validate_dependabot_ignores

    try:
        dependabot = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    except OSError as ex:
        errors.append(f"failed reading .github/dependabot.yml: {ex}")
        dependabot = ""

    if dependabot:
        targets = DEPENDABOT_TARGET_BRANCH.findall(dependabot)
        if not targets:
            errors.append("dependabot.yml must define at least one target-branch")
        for index, target in enumerate(targets, start=1):
            if target != "devel":
                errors.append(
                    "dependabot target-branch must be devel "
                    f"(entry {index} is {target!r})"
                )
        try:
            requirements = (ROOT / "requirements_test.txt").read_text(encoding="utf-8")
            errors.extend(validate_dependabot_ignores(requirements, dependabot))
        except OSError as ex:
            errors.append(f"failed reading requirements_test.txt: {ex}")

    try:
        from scripts.validate_ha_candidate import (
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

    try:
        release_workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(
            encoding="utf-8"
        )
    except OSError as ex:
        errors.append(f"failed reading .github/workflows/release.yml: {ex}")
        release_workflow = ""

    if release_workflow:
        if RELEASE_MAIN_PUSH_BRANCH.search(release_workflow) is None:
            errors.append("release workflow must trigger push branch on main")
        if RELEASE_MAIN_IF_GUARD.search(release_workflow) is None:
            errors.append("release-please job must remain guarded to refs/heads/main")
        if RELEASE_TAG_TRIGGER.search(release_workflow) is not None:
            errors.append("release workflow must not publish from pushed tags")
        if RELEASE_TAGGED_JOB.search(release_workflow) is not None:
            errors.append("release workflow must not define a tagged-release job")
        if RELEASE_METADATA_VALIDATION_STEP.search(release_workflow) is None:
            errors.append(
                "release workflow must validate release metadata before upload"
            )
        if RELEASE_CHECKSUM_ASSET.search(release_workflow) is None:
            errors.append(
                "release workflow must upload checksum asset for allpowers_ble.zip"
            )

    try:
        promotion_workflow = (
            ROOT / ".github" / "workflows" / "promote-devel.yml"
        ).read_text(encoding="utf-8")
    except OSError as ex:
        errors.append(f"failed reading .github/workflows/promote-devel.yml: {ex}")
        promotion_workflow = ""
    if promotion_workflow:
        for required in (
            "workflow_dispatch:",
            "github.ref == 'refs/heads/main'",
            "contents: read",
            "pull-requests: write",
            "GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}",
            "python3 -m scripts.promote_devel",
        ):
            if required not in promotion_workflow:
                errors.append(f"promotion workflow must contain {required!r}")
        for forbidden in (
            "pull_request_target",
            "create-github-app-token",
            "PROMOTION_APP_",
        ):
            if forbidden in promotion_workflow:
                errors.append(f"promotion workflow must not contain {forbidden!r}")

    try:
        sync_workflow = (
            ROOT / ".github" / "workflows" / "sync-main-to-devel.yml"
        ).read_text(encoding="utf-8")
    except OSError as ex:
        errors.append(f"failed reading .github/workflows/sync-main-to-devel.yml: {ex}")
        sync_workflow = ""
    if sync_workflow:
        for required in (
            "push:",
            "workflow_dispatch:",
            "github.ref == 'refs/heads/main'",
            "contents: read",
            "pull-requests: write",
            "GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}",
            "python3 -m scripts.sync_main_to_devel",
            "cancel-in-progress: false",
        ):
            if required not in sync_workflow:
                errors.append(f"main-to-devel sync workflow must contain {required!r}")
        for forbidden in (
            "pull_request_target",
            "contents: write",
            "create-github-app-token",
            "gh pr merge",
            "git push",
            "git rebase",
            "git cherry-pick",
            "force-with-lease",
        ):
            if forbidden in sync_workflow:
                errors.append(
                    f"main-to-devel sync workflow must not contain {forbidden!r}"
                )

        try:
            merge_gate = (ROOT / ".github" / "workflows" / "merge-gate.yml").read_text(
                encoding="utf-8"
            )
        except OSError as ex:
            errors.append(f"failed reading .github/workflows/merge-gate.yml: {ex}")
            merge_gate = ""
        for required in (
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
        ):
            if required not in merge_gate:
                errors.append(f"Merge gate workflow must retain {required!r}")
        if "actions/github-script" in merge_gate:
            errors.append("Merge gate policy logic must remain in the Python module")
        if "pull_request_target" in merge_gate or "contents: write" in merge_gate:
            errors.append(
                "Merge gate must retain its read-only pull_request trust boundary"
            )
        try:
            ci_workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
                encoding="utf-8"
            )
        except OSError as ex:
            errors.append(f"failed reading CI workflow for Merge gate tests: {ex}")
            ci_workflow = ""
        if "pytest tests/test_merge_gate.py" not in ci_workflow:
            errors.append("CI must execute the Merge gate behavior tests")


def _module_list(value: Any) -> list[str]:
    """Normalize mypy module override values to a string list."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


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
        overrides = []

    for index, override in enumerate(overrides, start=1):
        if not isinstance(override, dict):
            errors.append(f"tool.mypy.overrides entry {index} must be a table")
            continue
        if override.get("ignore_missing_imports") is not True:
            continue
        for module in _module_list(override.get("module")):
            if module in BLOCKED_REPO_CODE_GLOBS:
                errors.append(
                    "tool.mypy.overrides uses ignore_missing_imports on "
                    f"integration-owned scope {module!r} (entry {index})"
                )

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
        if not isinstance(pattern, str):
            continue
        if pattern in {"*", "custom_components/*", "custom_components/**"}:
            errors.append(
                "tool.ruff.lint.per-file-ignores must not disable checks "
                f"for integration code via pattern {pattern!r}"
            )
