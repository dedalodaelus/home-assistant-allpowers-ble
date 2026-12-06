"""Injected services for guided tier execution through the HIL CLI."""

from __future__ import annotations

from . import cli_common as _common
from .cli_capture import (
    _bronze_status_exchange,
    _bronze_status_freshness,
    _bronze_status_marker,
    _collect_physical_inventory_preflight,
    _reviewable_tier_step_artifact,
    _suite_services,
)
from .cli_preflight import (
    _candidate_step_needs_authorization,
    _pending_plan_status,
    _persist_exclusion_snapshot,
    _scenario_controls,
)


def _execute_tier_suite(
    api: _common.HAClient,
    args: _common.argparse.Namespace,
    device: _common.Device,
    environment: dict[str, _common.Any],
    output_dir: _common.Path,
    run_id: str,
    plan: dict[str, _common.Any],
    capabilities: _common.Mapping[str, _common.Any] | None,
    *,
    services: _common.TierExecutionServices | None = None,
) -> int:
    """Keep the established CLI/test entry point for guided tier execution."""
    tier_services = services or _common.TierExecutionServices(
        suite_services_factory=_suite_services,
        scenario_controls=_scenario_controls,
        execute_experimental_output_step=_common._execute_experimental_output_step,
        pending_plan_status=_pending_plan_status,
        persist_exclusion_snapshot=_persist_exclusion_snapshot,
        bronze_status_exchange=_bronze_status_exchange,
        bronze_status_freshness=_bronze_status_freshness,
        bronze_status_marker=_bronze_status_marker,
        candidate_step_needs_authorization=_candidate_step_needs_authorization,
        collect_physical_inventory_preflight=_collect_physical_inventory_preflight,
        reviewable_tier_step_artifact=_reviewable_tier_step_artifact,
    )
    return _common.run_tier_suite(
        api,
        args,
        device,
        environment,
        output_dir,
        run_id,
        plan,
        capabilities,
        tier_services,
    )
