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


def _publish(version: str) -> str | None:
    """Publish the validated manifests using a scoped GitHub App token."""
    from scripts.ha_upgrade.publisher import (
        PublicationError as PublisherError,
        publish_upgrade,
    )

    repository = os.environ.get("GITHUB_REPOSITORY")
    tested_sha = os.environ.get("TESTED_BASE_SHA")
    token = os.environ.get("GH_TOKEN")
    app_slug = os.environ.get("BOT_APP_SLUG")
    if not repository:
        raise PublicationError("GITHUB_REPOSITORY is required")
    if not tested_sha:
        raise PublicationError("TESTED_BASE_SHA is required")
    if not token:
        raise PublicationError("GH_TOKEN from the GitHub App token step is required")
    if not app_slug:
        raise PublicationError(
            "BOT_APP_SLUG from the GitHub App token step is required"
        )
    try:
        return publish_upgrade(version, tested_sha, repository, token, app_slug)
    except PublisherError as err:
        raise PublicationError(str(err)) from err


def main(argv: list[str] | None = None) -> int:
    """Run version validation or the coordinated publication operation."""
    args = sys.argv[1:] if argv is None else argv
    try:
        if len(args) == 2 and args[0] == "validate-version":
            if not is_ha_version(args[1]):
                raise PublicationError(
                    "HA_VERSION must be a plain three-part package version"
                )
            return 0
        if len(args) == 2 and args[0] == "publish":
            if not is_ha_version(args[1]):
                raise PublicationError(
                    "HA_VERSION must be a plain three-part package version"
                )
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
    except PublicationError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
