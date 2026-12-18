"""Stable policy identifiers used by onboarding evidence checks.

Tier step and route vocabulary is owned by ``scripts.hil.tier_contract``; the
names below are kept for onboarding callers.
"""

from ..tier_contract import (
    BRONZE_REQUIRED_STEP_CONTRACTS,
    GUIDED_STEP_FEATURES,
    TIER_REQUIRED_STEP_IDS,
    VERIFIED_ROUTES,
)

__all__ = [
    "BRONZE_REQUIRED_STEP_CONTRACTS",
    "PASS_OUTCOMES",
    "TIER_OPTIONAL_ABSENCE_FEATURES",
    "TIER_REQUIRED_STEP_IDS",
    "VERIFIED_ROUTES",
]

PASS_OUTCOMES = {"pass", "not_applicable"}
TIER_OPTIONAL_ABSENCE_FEATURES = GUIDED_STEP_FEATURES
