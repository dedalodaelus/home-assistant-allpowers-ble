"""Select and run repository checks from the cumulative Git change impact."""

from __future__ import annotations

import argparse
import hashlib
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from .change_checks import (
    CHECKS,
    FULL_CHECKS,
    PROFILE_CHECKS,
    Check,
    deduplicate_consumer_test_checks,
    full_check_names,
)
from .change_runtime import (
    actionlint_command,
    append_paths,
    preserve_hil_report,
)
from .change_paths import (
    AUTOMATION_TESTS as AUTOMATION_TESTS,
    CHECK_ORDER,
    DOCUMENT_TESTS,
    HA_SUPPORT_DOCS,
    PROFILE_ORDER,
    REQUIRED_DOCUMENT_PATHS,
    RELEASE_INPUTS,
    WORKFLOW_TESTS as WORKFLOW_TESTS,
    classify_path,
    workflow_tests_are_inapplicable,
    related_test_candidates,
)
from .change_tasks import run_internal
from .change_tasks import record_unit_coverage_metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_BASE = "origin/devel"


@dataclass(frozen=True)
class Plan:
    """Resolved Git inputs and checks selected for one tree."""

    base: str
    target_sha: str
    head_sha: str
    merge_base: str | None
    paths: tuple[str, ...]
    profiles: tuple[str, ...]
    checks: tuple[Check, ...]
    reasons: tuple[tuple[str, str], ...]


class ValidationError(RuntimeError):
    """Git state or command input cannot be trusted for a selective plan."""


def _git(*arguments: str, cwd: Path = ROOT) -> bytes:
    result = subprocess.run(
        ("git", *arguments),
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValidationError(f"git {' '.join(arguments)} failed: {detail}")
    return result.stdout


def _nul_paths(data: bytes) -> set[str]:
    return {
        entry.decode("utf-8", errors="surrogateescape")
        for entry in data.split(b"\0")
        if entry
    }


def collect_changes(
    base: str, *, cwd: Path = ROOT
) -> tuple[str, str, str | None, tuple[str, ...]]:
    """Collect committed, staged, unstaged, and untracked paths conservatively."""
    target = (
        _git("rev-parse", "--verify", f"{base}^{{commit}}", cwd=cwd).decode().strip()
    )
    head = _git("rev-parse", "--verify", "HEAD^{commit}", cwd=cwd).decode().strip()
    merge_output = subprocess.run(
        ("git", "merge-base", target, head),
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if merge_output.returncode:
        merge = None
        committed: set[str] = set()
    else:
        merge = merge_output.stdout.decode().strip()
        committed = _nul_paths(
            _git(
                "diff",
                "--name-only",
                "-z",
                "--no-renames",
                merge,
                "HEAD",
                "--",
                cwd=cwd,
            )
        )
    staged = _nul_paths(
        _git("diff", "--cached", "--name-only", "-z", "--no-renames", "--", cwd=cwd)
    )
    unstaged = _nul_paths(
        _git("diff", "--name-only", "-z", "--no-renames", "--", cwd=cwd)
    )
    untracked = _nul_paths(
        _git("ls-files", "--others", "--exclude-standard", "-z", cwd=cwd)
    )
    unmerged = _git("ls-files", "--unmerged", "-z", cwd=cwd)
    if unmerged:
        raise ValidationError(
            "index contains unmerged paths; resolve conflicts before planning"
        )
    paths = tuple(sorted(committed | staged | unstaged | untracked))
    return target, head, merge, paths


def _checks_for(
    profiles: set[str],
    paths: tuple[str, ...],
    *,
    force_full: bool,
    root: Path = ROOT,
    untracked_paths: tuple[str, ...] = (),
) -> tuple[Check, ...]:
    selected = [
        name
        for profile in PROFILE_ORDER
        if profile in profiles
        for name in PROFILE_CHECKS.get(profile, ())
    ]
    if "AUTOMATION" in profiles and any(path in RELEASE_INPUTS for path in paths):
        selected.extend(
            ("build-release", "release-metadata", "archive-smoke", "archive-layout")
        )
    selected.extend(_resource_checks(profiles, paths))
    if "HA" in profiles and any("config_flow" in path for path in paths):
        selected.append("config-flow")
    if any(path in HA_SUPPORT_DOCS for path in paths):
        selected.append("support-baseline")
    if any(
        not (root / path).exists() and classify_path(path) in {"DOCS", "RESOURCE"}
        for path in paths
    ):
        selected.append("markdown")
    if any(path in DOCUMENT_TESTS for path in paths):
        selected.append("documentation-tests")
    if ".github/PULL_REQUEST_TEMPLATE.md" in paths:
        selected.append("markdown")
    if "docs/quality.md" in paths:
        selected.append("readiness-contract")
    if any(path.startswith("tests/_config_flow/") for path in paths):
        has_other_test_suite = any(
            path.startswith("tests/")
            and not path.startswith(("tests/_config_flow/", "tests/homeassistant/"))
            for path in paths
        )
        if not has_other_test_suite:
            selected = [name for name in selected if name != "test-related"]
        selected.append("config-flow")
    full = force_full or "FULL" in profiles
    if full and untracked_paths:
        selected.append("pre-commit-changed")
    if full:
        ordered = full_check_names(FULL_CHECKS, selected, CHECK_ORDER)
    else:
        order = {name: index for index, name in enumerate(CHECK_ORDER)}
        ordered = tuple(sorted(dict.fromkeys(selected), key=lambda name: order[name]))
    checks: list[Check] = []
    for name in ordered:
        check_paths = (
            untracked_paths if full and name == "pre-commit-changed" else paths
        )
        check = _specialize_check(name, check_paths, root=root)
        if check is not None:
            checks.append(check)
    return deduplicate_consumer_test_checks(checks)


def _resource_checks(profiles: set[str], paths: tuple[str, ...]) -> tuple[str, ...]:
    """Select consumers for shipped notices and distributed branding assets."""
    selected: list[str] = []
    if any(path in RELEASE_INPUTS for path in paths):
        selected.append("resource-fingerprint")
    if "RESOURCE" in profiles and any(
        path == "branding/assets-manifest.json"
        or path.startswith(
            (
                "branding/source/",
                "branding/assets/",
                "docs/assets/branding/",
                "custom_components/allpowers_ble/brand/",
            )
        )
        for path in paths
    ):
        selected.extend(("build-release", "archive-layout", "resource-fingerprint"))
    return tuple(selected)


def _specialize_check(name: str, paths: tuple[str, ...], *, root: Path) -> Check | None:
    """Bind a catalog entry to changed files or test paths."""
    check = CHECKS[name]
    if name in {
        "workflow-tests",
        "automation-tests",
        "test-related",
        "test-real-ha",
        "ha-fake",
        "ha-real",
        "hil-related",
        "documentation-tests",
        "resource-fingerprint",
    }:
        if name == "test-real-ha" and not any(
            path.startswith("tests/homeassistant/") for path in paths
        ):
            return None
        if name == "test-related" and not any(
            path.startswith("tests/") and not path.startswith("tests/homeassistant/")
            for path in paths
        ):
            return None
        tests = _related_tests(name, paths, root=root)
        if not tests:
            if name == "workflow-tests" and workflow_tests_are_inapplicable(paths):
                return None
            raise ValidationError(
                f"required test mapping for {name} produced no tests; use FULL"
            )
        scratch_id = hashlib.sha256(os.fsencode(root.resolve())).hexdigest()[:12]
        basetemp = f".pytest-tmp-change-impact-{scratch_id}"
        cachedir = f".pytest_cache-change-impact-{scratch_id}"
        return Check(
            check.name,
            (
                *check.command,
                *tests,
                f"--basetemp={basetemp}",
                "-o",
                f"cache_dir={cachedir}",
            ),
            check.reason,
            check.env,
            (basetemp, cachedir),
        )
    existing = tuple(path for path in paths if (root / path).is_file())
    if name == "pre-commit-changed":
        return (
            Check(check.name, (*check.command, *existing), check.reason)
            if existing
            else None
        )
    if name in {"ruff-changed", "format-changed", "mypy-changed", "pylint-changed"}:
        python_paths = tuple(path for path in existing if path.endswith(".py"))
        if not python_paths:
            return None
        return Check(
            check.name, (*check.command, *python_paths), check.reason, check.env
        )
    if name == "actionlint":
        workflow_paths = tuple(
            path
            for path in existing
            if path.startswith(".github/workflows/")
            and path.endswith((".yml", ".yaml"))
        )
        return Check(check.name, (*check.command, *workflow_paths), check.reason)
    if name == "markdown":
        markdown_paths = tuple(path for path in existing if path.endswith(".md"))
        asset_paths = tuple(
            path
            for path in existing
            if classify_path(path) == "DOCS" and not path.endswith(".md")
        )
        removed_targets = tuple(
            path
            for path in paths
            if not (root / path).is_file()
            and classify_path(path) in {"DOCS", "RESOURCE"}
        )
        if not (markdown_paths or asset_paths or removed_targets):
            return None
        return Check(
            check.name,
            (
                *check.command,
                "--files",
                *markdown_paths,
                "--removed-files",
                *removed_targets,
                "--asset-files",
                *asset_paths,
                "--root",
                str(root),
            ),
            check.reason,
        )
    if name == "readiness-contract":
        return Check(
            check.name,
            (*check.command, "--root", str(root)),
            check.reason,
        )
    if name == "translation":
        return Check(check.name, (*check.command, "--root", str(root)), check.reason)
    if name == "hil-metadata":
        return Check(check.name, (*check.command, str(root)), check.reason)
    return check


def make_plan(
    base: str = DEFAULT_BASE, *, force_full: bool = False, cwd: Path = ROOT
) -> Plan:
    """Resolve target/base diff, changed paths, profiles, and selected checks."""
    if base == "origin/main":
        force_full = True
    target, head, merge, paths = collect_changes(base, cwd=cwd)
    untracked_paths = tuple(
        sorted(
            _nul_paths(
                _git("ls-files", "--others", "--exclude-standard", "-z", cwd=cwd)
            )
        )
    )
    if merge is None:
        force_full = True
    deleted = tuple(path for path in paths if not (cwd / path).exists())
    if any(
        classify_path(path) not in {"DOCS", "RESOURCE"}
        or path in REQUIRED_DOCUMENT_PATHS
        for path in deleted
    ):
        force_full = True
    profiles = {classify_path(path) for path in paths}
    if not paths:
        profiles = {"NONE"}
    if force_full:
        profiles.add("FULL")
    reasons = tuple((path, classify_path(path)) for path in paths)
    return Plan(
        base,
        target,
        head,
        merge,
        paths,
        tuple(sorted(profiles)),
        _checks_for(
            profiles,
            paths,
            force_full=force_full,
            root=cwd,
            untracked_paths=untracked_paths,
        ),
        reasons,
    )


def _related_tests(
    profile: str, paths: tuple[str, ...], *, root: Path = ROOT
) -> tuple[str, ...]:
    """Map a workflow/source/test change to the narrowest maintained test suite."""
    try:
        candidates = related_test_candidates(profile, paths)
    except ValueError as ex:
        raise ValidationError(str(ex)) from ex
    missing = tuple(sorted(path for path in candidates if not (root / path).exists()))
    if missing:
        raise ValidationError(
            "required mapped test path is missing: " + ", ".join(missing)
        )
    return tuple(sorted(candidates))


def _print_plan(plan: Plan) -> None:
    print(f"base: {plan.base} ({plan.target_sha})")
    print(f"merge-base: {plan.merge_base or 'unavailable; full validation required'}")
    print(f"head: {plan.head_sha}")
    print(f"profiles: {', '.join(plan.profiles)}")
    print("changed paths:")
    for path, profile in plan.reasons:
        print(f"  {profile:13} {path}")
    if not plan.checks:
        print("checks: none (no changes detected)")
    else:
        print("checks:")
        for check in plan.checks:
            print(f"  {check.name}: {shlex.join(check.command)} — {check.reason}")
    selected = {check.name for check in plan.checks}
    if "FULL" not in plan.profiles:
        omissions: list[str] = []
        pytest_checks = {
            "workflow-tests",
            "automation-tests",
            "test-related",
            "test-real-ha",
            "ha-fake",
            "ha-real",
            "hil-related",
            "config-flow",
        }
        if not selected & pytest_checks:
            omissions.append("pytest suites (no affected test mapping)")
        else:
            if not selected & {"real-ha", "ha-real", "test-real-ha"}:
                omissions.append("real Home Assistant suite")
            if "unit-remaining" not in selected:
                omissions.append("remaining BLE unit suite")
        if not {"hil-related", "hil-metadata", "hil-cli"} & selected:
            omissions.append("HIL validation")
        if not {"build-release", "release-metadata", "archive-smoke"} & selected:
            omissions.append("release build and archive smoke")
        if "dependency" not in selected:
            omissions.append("dependency synchronization")
        if omissions:
            print(
                "omitted (no affected paths in selected profiles): "
                + "; ".join(omissions)
            )
    else:
        print(
            "omitted locally: hosted HACS, Hassfest, CodeQL, dependency review, and merge-gate evidence"
        )


def _run_check(check: Check, *, changed_paths: tuple[str, ...] = ()) -> int | None:
    command = _prepare_command(check, changed_paths)
    if command is None:
        print(f"{check.name}: SKIPPED (no applicable existing changed paths)")
        return None
    if isinstance(command, int):
        return command
    environment = os.environ.copy()
    environment.update(dict(check.env))
    before = _working_snapshot() if check.name.startswith("pre-commit") else None
    started = time.monotonic()
    print(f"\n== {check.name}: {shlex.join(command)}", flush=True)
    try:
        result = subprocess.run(command, cwd=ROOT, env=environment, check=False)
        code = result.returncode
        if code == 0 and check.name in {"unit-review", "unit-remaining"}:
            coverage_file = dict(check.env).get("COVERAGE_FILE")
            if coverage_file is not None:
                code = record_unit_coverage_metadata(coverage_file, root=ROOT)
    except FileNotFoundError as ex:
        print(f"required tool unavailable: {ex.filename}", file=sys.stderr)
        return 127
    finally:
        if check.name == "transaction-safety":
            evidence = preserve_hil_report(ROOT / ".pytest-tmp-transaction-safety")
            if evidence:
                print(f"preserved HIL simulation report: {evidence}", flush=True)
        for relative in check.cleanup_paths:
            path = ROOT / relative
            if path.is_dir():
                import shutil

                shutil.rmtree(path)
    elapsed = time.monotonic() - started
    if before is not None and code == 0 and before != _working_snapshot():
        print(
            "pre-commit modified the checkout; inspect, commit with verified signing, and rerun checks",
            file=sys.stderr,
        )
        code = 1
    print(f"{check.name}: {'PASS' if code == 0 else f'FAIL ({code})'} ({elapsed:.1f}s)")
    return code


def _prepare_command(
    check: Check, changed_paths: tuple[str, ...]
) -> tuple[str, ...] | int | None:
    """Resolve changed-file arguments and enforce pinned tools."""
    if check.name == "pip-check":
        return (*check.command, sys.executable)
    if check.name == "actionlint":
        return actionlint_command(check.command, changed_paths, root=ROOT)
    if check.name in {
        "mypy-changed",
        "pylint-changed",
        "ruff-changed",
        "format-changed",
    }:
        paths = tuple(
            path
            for path in changed_paths
            if path.endswith(".py") and (ROOT / path).is_file()
        )
        return append_paths(check.command, paths)
    if check.name == "pre-commit-changed":
        if len(check.command) > len(CHECKS["pre-commit-changed"].command):
            return check.command
        paths = tuple(path for path in changed_paths if (ROOT / path).is_file())
        return append_paths(check.command, paths)
    return check.command


def _working_snapshot() -> tuple[bytes, bytes, tuple[tuple[str, bytes], ...]]:
    """Capture tracked and untracked content so autofixes invalidate this run."""
    staged = _git("diff", "--cached", "--binary", cwd=ROOT)
    unstaged = _git("diff", "--binary", cwd=ROOT)
    paths = _nul_paths(
        _git("ls-files", "--others", "--exclude-standard", "-z", cwd=ROOT)
    )
    untracked = tuple(
        (path, (ROOT / path).read_bytes())
        for path in sorted(paths)
        if (ROOT / path).is_file()
    )
    return staged, unstaged, untracked


def run_plan(plan: Plan) -> int:
    """Execute a resolved plan once per named check and stop on failure."""
    if not plan.checks:
        print("No local checks selected: no changes detected.")
        return 0
    for check in plan.checks:
        code = _run_check(check, changed_paths=plan.paths)
        if code is None:
            continue
        if code:
            print(
                f"Validation stopped: {check.name} failed with status {code}.",
                file=sys.stderr,
            )
            return code
    return 0


def _parse_args(arguments: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--plan", action="store_true", help="print a read-only selective plan (default)"
    )
    mode.add_argument(
        "--full", action="store_true", help="force the full local validation plan"
    )
    mode.add_argument("--hil-cli-smoke", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--release-metadata", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--clean", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument(
        "--coverage-aggregate", action="store_true", help=argparse.SUPPRESS
    )
    parser.add_argument(
        "--base",
        default=DEFAULT_BASE,
        help="target branch or commit (default: origin/devel)",
    )
    parser.add_argument("--run", action="store_true", help="execute the selected plan")
    return parser.parse_args(arguments)


def main(arguments: Sequence[str] | None = None) -> int:
    """Print or execute change-aware validation."""
    options = _parse_args(arguments)
    for mode in ("hil_cli_smoke", "release_metadata", "clean", "coverage_aggregate"):
        if getattr(options, mode):
            return run_internal(f"--{mode.replace('_', '-')}")
    try:
        plan = make_plan(options.base, force_full=options.full, cwd=ROOT)
    except ValidationError as ex:
        print(f"Cannot determine a safe validation plan: {ex}", file=sys.stderr)
        return 2
    _print_plan(plan)
    return run_plan(plan) if options.run else 0


if __name__ == "__main__":
    raise SystemExit(main())
