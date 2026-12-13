#!/usr/bin/env python3
"""Validate and publish a coordinated Home Assistant test-stack upgrade."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.repository.ha_upgrade.version import is_ha_version  # noqa: E402


class PublicationError(ValueError):
    """Raised when input or the publication operation is invalid."""


def _publish(version: str, supersedes_pr: int | None = None) -> str | None:
    """Publish the validated manifests using a scoped GitHub App token."""
    from scripts.ha_upgrade.publisher import (
        PublicationError as PublisherError,
        publish_upgrade,
    )

    repository = os.environ.get("GITHUB_REPOSITORY")
    source_sha = os.environ.get("PREPARATION_BASE_SHA")
    token = os.environ.get("GH_TOKEN")
    app_slug = os.environ.get("BOT_APP_SLUG")
    if not repository:
        raise PublicationError("GITHUB_REPOSITORY is required")
    if not source_sha:
        raise PublicationError("PREPARATION_BASE_SHA is required")
    if not token:
        raise PublicationError("GH_TOKEN from the GitHub App token step is required")
    if not app_slug:
        raise PublicationError(
            "BOT_APP_SLUG from the GitHub App token step is required"
        )
    try:
        return publish_upgrade(
            version,
            source_sha,
            repository,
            token,
            app_slug,
            supersedes_pr=supersedes_pr,
        )
    except PublisherError as err:
        raise PublicationError(str(err)) from err


def _reconcile(pr_number: int) -> list[str]:
    """Reconcile proposals after verifying the coordinated PR and devel baseline."""
    from scripts.ha_upgrade.advisories import reconcile_merged_upgrade
    from scripts.ha_upgrade.github import GitHubAPI, PublicationError as ApiError

    repository = os.environ.get("GITHUB_REPOSITORY")
    token = os.environ.get("GH_TOKEN")
    read_token = os.environ.get("GITHUB_TOKEN")
    app_slug = os.environ.get("BOT_APP_SLUG")
    if not repository or not token or not read_token or not app_slug:
        raise PublicationError(
            "GITHUB_REPOSITORY, GITHUB_TOKEN, GH_TOKEN, and BOT_APP_SLUG are required"
        )
    try:
        return reconcile_merged_upgrade(
            GitHubAPI(repository, read_token),
            pr_number,
            app_slug,
            repository=repository,
            write_api=GitHubAPI(repository, token),
        )
    except ApiError as err:
        raise PublicationError(str(err)) from err


def main(argv: list[str] | None = None) -> int:
    """Run version validation, publication, or advisory reconciliation."""
    args = sys.argv[1:] if argv is None else argv
    try:
        if args and args[0] == "validate-version" and len(args) in {2, 3}:
            if not is_ha_version(args[1]):
                raise PublicationError(
                    "HA_VERSION must be a plain three-part package version"
                )
            if len(args) == 3 and args[2]:
                _positive_ascii_pr_number(args[2])
            return 0
        if len(args) == 2 and args[0] == "publish":
            if not is_ha_version(args[1]):
                raise PublicationError(
                    "HA_VERSION must be a plain three-part package version"
                )
            supersedes_value = os.environ.get("SUPERSEDES_PR", "")
            supersedes_pr = (
                _positive_ascii_pr_number(supersedes_value)
                if supersedes_value
                else None
            )
            url = _publish(args[1], supersedes_pr)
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
        if len(args) == 2 and args[0] == "reconcile":
            if not args[1].isascii() or not args[1].isdecimal() or int(args[1]) <= 0:
                raise PublicationError(
                    "coordinated PR number must be a positive integer"
                )
            messages = _reconcile(int(args[1]))
            summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
            message = "\n".join(f"- {item}" for item in messages) + "\n"
            if summary_path:
                with Path(summary_path).open("a", encoding="utf-8") as summary:
                    summary.write("## Advisory proposal reconciliation\n\n" + message)
            else:
                print(message, end="")
            return 0
        print(
            "usage: prepare_ha_upgrade.py validate-version VERSION [SUPERSEDES_PR] | publish VERSION | reconcile COORDINATED_PR_NUMBER",
            file=sys.stderr,
        )
        return 2
    except PublicationError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


def _positive_ascii_pr_number(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or int(value) <= 0:
        raise PublicationError("supersedes-pr must be a positive ASCII PR number")
    return int(value)


if __name__ == "__main__":
    raise SystemExit(main())
