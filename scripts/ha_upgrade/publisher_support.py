"""Shared names and managed paths for coordinated HA upgrade publishing."""

from __future__ import annotations

from scripts.repository.ha_upgrade.support_baseline import UPGRADE_PATHS
from scripts.repository.ha_upgrade.version import HA_VERSION_PATTERN

UPGRADE_MANIFESTS = UPGRADE_PATHS
BRANCH = "automation/ha-stack-upgrade"
BASE_BRANCH = "devel"
VERSION_PATTERN = HA_VERSION_PATTERN


def _pr_title(version: str) -> str:
    """Return the stable title used by verified upgrade commits and PRs."""
    return f"build: coordinate Home Assistant {version} test stack"
