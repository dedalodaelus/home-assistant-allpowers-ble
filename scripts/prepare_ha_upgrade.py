#!/usr/bin/env python3
"""Validate and publish a coordinated Home Assistant test-stack upgrade."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

UPGRADE_MANIFESTS = {
    "requirements_test.txt",
    "requirements/ha-candidate/requirements.txt",
}
BRANCH = "automation/ha-stack-upgrade"
BASE_BRANCH = "devel"
VERSION_PATTERN = re.compile(r"[0-9]+(?:\.[0-9]+){2}(?:[a-zA-Z0-9.+-]*)")


class UpgradeError(RuntimeError):
    """Raised when input or publication state is unsafe."""


def _run(*command: str, capture: bool = False) -> str:
    result = subprocess.run(
        command,
        check=False,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )
    if result.returncode:
        detail = (result.stderr or "").strip() if capture else ""
        raise UpgradeError(
            f"command failed ({result.returncode}): {command[0]} {detail}"
        )
    return result.stdout or ""


def validate_version(value: str) -> None:
    """Accept only explicit three-component package versions."""
    if VERSION_PATTERN.fullmatch(value) is None:
        raise UpgradeError("HA_VERSION must be a plain three-part package version")


def _publish(version: str) -> str | None:
    validate_version(version)
    repository = os.environ.get("GITHUB_REPOSITORY")
    if not repository:
        raise UpgradeError("GITHUB_REPOSITORY is required")

    _run("git", "config", "user.name", "github-actions[bot]")
    _run(
        "git",
        "config",
        "user.email",
        "41898282+github-actions[bot]@users.noreply.github.com",
    )
    _run("git", "add", *sorted(UPGRADE_MANIFESTS))
    changed = _run("git", "diff", "--cached", "--name-only", capture=True).splitlines()
    if not changed:
        return None
    unexpected = sorted(set(changed) - UPGRADE_MANIFESTS)
    if unexpected:
        raise UpgradeError(
            f"staged changes include files outside the upgrade manifests: {unexpected}"
        )

    _run(
        "git", "commit", "-m", f"build: coordinate Home Assistant {version} test stack"
    )
    _run("gh", "auth", "setup-git")
    existing_raw = _run(
        "gh",
        "pr",
        "list",
        "--repo",
        repository,
        "--head",
        BRANCH,
        "--state",
        "open",
        "--json",
        "number,baseRefName",
        capture=True,
    )
    try:
        existing_prs = json.loads(existing_raw)
    except json.JSONDecodeError as err:
        raise UpgradeError(
            "gh returned invalid JSON while locating the upgrade PR"
        ) from err
    if not isinstance(existing_prs, list):
        raise UpgradeError("gh returned an invalid upgrade PR list")
    wrong_base = [
        pr
        for pr in existing_prs
        if not isinstance(pr, dict) or pr.get("baseRefName") != BASE_BRANCH
    ]
    if wrong_base:
        raise UpgradeError(
            "an open upgrade-branch PR does not target devel; refusing to push"
        )
    if len(existing_prs) > 1:
        raise UpgradeError("multiple open upgrade PRs use the automation branch")

    _run("git", "push", "--force", "origin", f"HEAD:refs/heads/{BRANCH}")
    title = f"build: coordinate Home Assistant {version} test stack"
    body = (
        "## Summary\n\n"
        f"Selects Home Assistant {version} with the matching official pytest-homeassistant "
        f"{version} fixture and synchronizes HA-owned test pins from the selected component manifests.\n\n"
        "Prepared from trusted devel code after dependency resolution, uv pip check, HA drift check, "
        "pre-commit, fake HA/BLE tests, and real Home Assistant lifecycle tests passed.\n\n"
        "Review CI on this PR before merging. GitHub may require a maintainer to approve workflows "
        "started by GITHUB_TOKEN. Do not merge an informational ha-version-proposal Dependabot PR "
        "as the selected baseline.\n"
    )
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as body_file:
        body_file.write(body)
        body_path = Path(body_file.name)
    try:
        if existing_prs:
            number = str(existing_prs[0]["number"])
            _run(
                "gh",
                "pr",
                "edit",
                number,
                "--repo",
                repository,
                "--title",
                title,
                "--body-file",
                str(body_path),
            )
            return _run(
                "gh",
                "pr",
                "view",
                number,
                "--repo",
                repository,
                "--json",
                "url",
                "--jq",
                ".url",
                capture=True,
            ).strip()
        return _run(
            "gh",
            "pr",
            "create",
            "--repo",
            repository,
            "--base",
            BASE_BRANCH,
            "--head",
            BRANCH,
            "--title",
            title,
            "--body-file",
            str(body_path),
            capture=True,
        ).strip()
    finally:
        body_path.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    """Run version validation or the coordinated publication operation."""
    args = sys.argv[1:] if argv is None else argv
    try:
        if len(args) == 2 and args[0] == "validate-version":
            validate_version(args[1])
            return 0
        if len(args) == 2 and args[0] == "publish":
            url = _publish(args[1])
            summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
            if url:
                message = f"Coordinated upgrade PR: {url}\n"
            else:
                message = "The requested HA and fixture versions are already selected; no PR update is needed.\n"
            if summary_path:
                with Path(summary_path).open("a", encoding="utf-8") as summary:
                    summary.write(message)
            else:
                print(message, end="")
            return 0
        print(
            "usage: prepare_ha_upgrade.py validate-version VERSION | publish VERSION",
            file=sys.stderr,
        )
        return 2
    except UpgradeError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
