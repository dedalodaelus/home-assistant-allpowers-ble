"""Typed inputs and results shared by guided tier execution modules."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from collections.abc import Callable

from ..suite_runtime import SuiteServices


@dataclass(frozen=True)
class TierExecutionServices:
    """Inject CLI-owned hooks while keeping execution modules independent."""

    suite_services_factory: Callable[[], SuiteServices]
    scenario_controls: Callable[..., dict[str, Any]]
    execute_experimental_output_step: Callable[..., dict[str, Any]]
    pending_plan_status: Callable[..., tuple[str, str]]
    persist_exclusion_snapshot: Callable[..., bool]
    bronze_status_exchange: Callable[..., Any]
    bronze_status_freshness: Callable[..., Any]
    bronze_status_marker: Callable[..., dict[str, Any]]
    candidate_step_needs_authorization: Callable[..., bool]
    collect_physical_inventory_preflight: Callable[..., Any]
    reviewable_tier_step_artifact: Callable[..., dict[str, Any] | None]


@dataclass(frozen=True)
class BronzeProbeOutcome:
    """Updated state after the read-only Bronze evidence step."""

    overall: int
    capabilities: Mapping[str, Any] | None
    features: dict[str, Any]
    runtime_controls: dict[str, Any]


@dataclass(frozen=True)
class ExclusionOutcome:
    """Updated planning state after rechecking an excluded feature."""

    overall: int
    capabilities: Mapping[str, Any] | None
    features: dict[str, Any]
    runtime_controls: dict[str, Any]
