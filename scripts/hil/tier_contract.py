"""Public guided-tier evidence vocabulary, version 1.

This module is the single owner of the immutable identifiers and JSON scalar
contracts shared by guided plan generation, onboarding policy, public archive
schemas and review. It is deliberately free of package imports so that an
independent verifier can depend on it without depending on runtime decisions.

The values are frozen. Adding, removing or renaming a step, feature or state
value changes which public archives verify, so it requires an explicit schema
version and compatibility decision rather than an edit to a runtime table.
Membership in this vocabulary never grants execution permission: write
authorization remains with plan eligibility and the per-action backend grant.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

OUTPUT_FEATURES = ("ac_output", "dc_output", "light_output")
SETTING_FEATURES = ("eco_mode", "work_mode", "eco_timeout", "car_charger")

FEATURE_STATE_VALUES: Mapping[str, frozenset[object]] = MappingProxyType(
    {
        **{feature: frozenset({"on", "off"}) for feature in OUTPUT_FEATURES},
        "eco_mode": frozenset({False, True}),
        "work_mode": frozenset({0, 1, 2}),
        "eco_timeout": frozenset({1, 2, 4, 6}),
        "car_charger": frozenset({False, True}),
    }
)
_FEATURE_STATE_TYPES: Mapping[str, type] = MappingProxyType(
    {
        **dict.fromkeys(OUTPUT_FEATURES, str),
        "eco_mode": bool,
        "work_mode": int,
        "eco_timeout": int,
        "car_charger": bool,
    }
)


def valid_feature_state(feature: object, value: object) -> bool:
    """Return whether a public feature state has the exact JSON scalar type.

    The exact type check precedes membership, so booleans and equal floats are
    never accepted for integer states and unhashable values are never probed.
    """
    if not isinstance(feature, str) or feature not in _FEATURE_STATE_TYPES:
        return False
    return (
        type(value) is _FEATURE_STATE_TYPES[feature]
        and value in FEATURE_STATE_VALUES[feature]
    )
