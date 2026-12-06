"""HIL CLI setup, device selection, common preflight, and dispatch."""
# ruff: noqa: F401 - imported callables preserve the public CLI namespace for extracted modules and callers.

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
import hashlib
import json  # noqa: F401 - shared module object used by trace.py and CLI tests
import math
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
from time import monotonic, sleep
from typing import Any, Callable

from .api import HAAPIError, HAClient
from .capabilities import feature_write_authorized
from .evidence import export_archive, write_report
from .experimental_output import (
    _candidate_output_state,
    _execute_experimental_output_step,
)
from .interaction import (
    InteractionAdapter,
    interaction_available,
    present,
    prompt_text,
    use_interaction,
)
from .offline_commands import OfflineCommandServices, execute_offline_command
from .command_runtime import LiveCommandServices
from .live_commands import execute_live_command as _execute_live_command
from .importer import import_archive
from .tier_reviews import _isolated_run_summary, _isolated_run_tier  # noqa: F401
from .discovery import Device, choose_device, find_devices
from scripts.git import run_git_process
from .environment import (
    build_environment,
    build_session,
    check_ha_version,
    evaluate_preflight,
    new_run_id,
    read_only_sample,
    unknown,
)
from .onboard import assess_run_gate
from .storage import (
    load_scenario_checkpoint,
    run_root,
    write_run,
    write_scenario_progress,
)
from .runner import (
    correlate_transaction,
    plan as plan_scenarios,
    plan_as_dict,
    recovery_verdict,
    route_matches_request,
    soak_verdict,
    short_stability_verdict,
    verdict,
)
from .scenarios import SUITES, load_scenarios
from .suite_runtime import SuiteServices
from .trace import (
    _save_private_trace,
    _validate_trace_result,
)
from .tier_execution import run_tier_suite as _run_tier_suite
from .tier_runtime import TierExecutionServices

_SWITCH_CONTROLS = {"ac_output", "dc_output", "light", "eco_mode", "car_charger"}


def execute(
    args: argparse.Namespace,
    *,
    repo_root: Path | None = None,
    interaction: InteractionAdapter | None = None,
) -> int:
    """Execute a command with an optional presentation/input adapter."""
    with use_interaction(interaction):
        return _execute_command(args, repo_root=repo_root)


def _execute_command(args: argparse.Namespace, *, repo_root: Path | None = None) -> int:
    """Execute a validated command; credentials stay in memory for live commands."""
    from scripts.hil._qualification.context import resolve_root

    root = resolve_root(repo_root)
    if args.command in {"import", "tiers", "review"} and args.matrix is None:
        args.matrix = root / "tests" / "hil" / "qualification_matrix.json"
    if args.command == "onboard":
        if args.non_interactive or not interaction_available():
            raise HAAPIError("Onboarding requires an interactive terminal")
        args.onboarding = True
        args.command = "run"
        args.suite = "read-only"
        args.tier = None
        args.list_suites = False
        args.resume = None
        args.simulate = False
        args.dry_run = False
        args.scenario_id = None
        args.allow_keepalive_disabled = False
    offline_result = execute_offline_command(
        args,
        root,
        OfflineCommandServices(
            import_archive=import_archive,
            current_feature_branch=_current_feature_branch,
            print_import_resume_commands=_print_import_resume_commands,
            review_evidence_paths=_review_evidence_paths,
            review_checkout_safe=_review_checkout_safe,
            onboard_import_review=_onboard_import_review,
            write_report=write_report,
            export_archive=export_archive,
            prompt=_cli_prompt,
        ),
    )
    if offline_result is not None:
        return offline_result
    return _execute_live_command(
        args,
        root,
        LiveCommandServices(
            ha_client=HAClient,
            credential=_credential,
            discovery=_discovery,
            device_list=_device_list,
            device_fingerprint=_device_fingerprint,
            execute_probe_trace=_execute_probe_trace,
            execute_tier_suite=_execute_tier_suite,
            execute_output_suite=_execute_output_suite,
            execute_settings_suite=_execute_settings_suite,
            execute_recovery_suite=_execute_recovery_suite,
            execute_soak_suite=_execute_soak_suite,
            onboard_export=_onboard_export,
            pending_plan_status=_pending_plan_status,
            scenario_controls=_scenario_controls,
            shell_join=_shell_join,
            shell_quote=_shell_quote,
            save_private_trace=_save_private_trace,
            validate_trace_result=_validate_trace_result,
            build_environment=build_environment,
            build_session=build_session,
            evaluate_preflight=evaluate_preflight,
            choose_device=choose_device,
            datetime=datetime,
            load_scenario_checkpoint=load_scenario_checkpoint,
            load_scenarios=load_scenarios,
            new_run_id=new_run_id,
            plan_as_dict=plan_as_dict,
            plan_scenarios=plan_scenarios,
            read_only_sample=read_only_sample,
            run_root=run_root,
            sleep=sleep,
            unknown=unknown,
            write_run=write_run,
            suites=SUITES,
            prompt=_cli_prompt,
        ),
    )


def main(
    argv: list[str] | None = None,
    *,
    repo_root: Path | None = None,
    interaction: InteractionAdapter | None = None,
) -> int:
    """Parse and execute, with transport details never printed on failure."""
    args = make_parser().parse_args(argv)
    with use_interaction(interaction):
        try:
            return (
                execute(args)
                if repo_root is None
                else execute(args, repo_root=repo_root)
            )
        except (HAAPIError, KeyboardInterrupt, EOFError) as ex:
            if isinstance(ex, HAAPIError):
                present(f"HIL preflight failed: {ex}", file=sys.stderr)
            else:
                present("HIL preflight interrupted", file=sys.stderr)
            return 2


if __name__ == "__main__":
    raise SystemExit(main())


from .cli_preflight import make_parser as make_parser  # noqa: E402, F401 - compatibility re-export
from .cli_preflight import _shell_quote as _shell_quote  # noqa: E402, F401 - compatibility re-export
from .cli_preflight import _shell_join as _shell_join  # noqa: E402, F401 - compatibility re-export
from .cli_preflight import _control_value_available as _control_value_available  # noqa: E402, F401 - compatibility re-export
from .cli_preflight import _cli_prompt as _cli_prompt  # noqa: E402, F401 - compatibility re-export
from .cli_preflight import _credential as _credential  # noqa: E402, F401 - compatibility re-export
from .cli_preflight import _discovery as _discovery  # noqa: E402, F401 - compatibility re-export
from .cli_preflight import _scenario_controls as _scenario_controls  # noqa: E402, F401 - compatibility re-export
from .cli_preflight import _persist_exclusion_snapshot as _persist_exclusion_snapshot  # noqa: E402, F401 - compatibility re-export
from .cli_preflight import _pending_plan_status as _pending_plan_status  # noqa: E402, F401 - compatibility re-export
from .cli_preflight import (  # noqa: E402, F401
    _candidate_step_needs_authorization as _candidate_step_needs_authorization,
)  # noqa: E402, F401 - compatibility re-export
from .cli_preflight import _device_fingerprint as _device_fingerprint  # noqa: E402, F401 - compatibility re-export
from .cli_preflight import _has_verified_telemetry as _has_verified_telemetry  # noqa: E402, F401 - compatibility re-export
from .cli_preflight import _device_list as _device_list  # noqa: E402, F401 - compatibility re-export
from .cli_preflight import _select_probe as _select_probe  # noqa: E402, F401 - compatibility re-export
from .cli_capture import _probe_capture_command as _probe_capture_command  # noqa: E402, F401 - compatibility re-export
from .cli_capture import _execute_probe_trace as _execute_probe_trace  # noqa: E402, F401 - compatibility re-export
from .cli_capture import _bronze_status_exchange as _bronze_status_exchange  # noqa: E402, F401 - compatibility re-export
from .cli_capture import _bronze_status_marker as _bronze_status_marker  # noqa: E402, F401 - compatibility re-export
from .cli_capture import _bronze_status_freshness as _bronze_status_freshness  # noqa: E402, F401 - compatibility re-export
from .cli_capture import _execute_tier_suite as _execute_tier_suite  # noqa: E402, F401 - compatibility re-export
from .cli_capture import (  # noqa: E402, F401
    _collect_physical_inventory_preflight as _collect_physical_inventory_preflight,
)  # noqa: E402, F401 - compatibility re-export
from .cli_capture import _suite_services as _suite_services  # noqa: E402, F401 - compatibility re-export
from .cli_capture import _suite_prompt as _suite_prompt  # noqa: E402, F401 - compatibility re-export
from .cli_capture import (  # noqa: E402, F401
    _reviewable_tier_step_artifact as _reviewable_tier_step_artifact,
)  # noqa: E402, F401 - compatibility re-export
from .cli_suites import _execute_output_suite as _execute_output_suite  # noqa: E402, F401 - compatibility re-export
from .cli_suites import _execute_settings_write as _execute_settings_write  # noqa: E402, F401 - compatibility re-export
from .cli_suites import _execute_settings_suite as _execute_settings_suite  # noqa: E402, F401 - compatibility re-export
from .cli_suites import _execute_recovery_suite as _execute_recovery_suite  # noqa: E402, F401 - compatibility re-export
from .cli_suites import _execute_soak_suite as _execute_soak_suite  # noqa: E402, F401 - compatibility re-export
from .cli_review_support import _current_feature_branch as _current_feature_branch  # noqa: E402, F401 - compatibility re-export
from .cli_review_support import _review_checkout_safe as _review_checkout_safe  # noqa: E402, F401 - compatibility re-export
from .cli_review_support import _review_evidence_paths as _review_evidence_paths  # noqa: E402, F401 - compatibility re-export
from .cli_review_support import _matrix_evidence_paths as _matrix_evidence_paths  # noqa: E402, F401 - compatibility re-export
from .cli_review_support import (  # noqa: E402, F401
    _print_import_resume_commands as _print_import_resume_commands,
)  # noqa: E402, F401 - compatibility re-export
from .cli_review_support import _review_resume_command as _review_resume_command  # noqa: E402, F401 - compatibility re-export
from .cli_review_support import (  # noqa: E402, F401
    _print_offline_review_resume as _print_offline_review_resume,
)  # noqa: E402, F401 - compatibility re-export
from .cli_review_support import (  # noqa: E402, F401
    _verified_review_stage_paths as _verified_review_stage_paths,
)  # noqa: E402, F401 - compatibility re-export
from .cli_onboard_export import _onboard_export as _onboard_export  # noqa: E402, F401 - compatibility re-export
from .cli_import_review import _onboard_import_review as _onboard_import_review  # noqa: E402, F401 - compatibility re-export
from .cli_import_review_support import _public_bronze_summary as _public_bronze_summary  # noqa: E402, F401
from .cli_import_review_support import _write_hil_pr_handoff as _write_hil_pr_handoff  # noqa: E402, F401
