"""Injected CLI dependencies for live HIL command orchestration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from collections.abc import Callable


@dataclass(frozen=True)
class LiveCommandServices:
    """Keep live command behavior independent from CLI module globals."""

    ha_client: Callable[..., Any]
    credential: Callable[..., tuple[str, str]]
    discovery: Callable[..., Any]
    device_list: Callable[..., None]
    device_fingerprint: Callable[..., str]
    execute_probe_trace: Callable[..., int]
    execute_tier_suite: Callable[..., int]
    execute_output_suite: Callable[..., int]
    execute_settings_suite: Callable[..., int]
    execute_recovery_suite: Callable[..., int]
    execute_soak_suite: Callable[..., int]
    onboard_export: Callable[..., int]
    pending_plan_status: Callable[..., tuple[str, str]]
    scenario_controls: Callable[..., dict[str, Any]]
    shell_join: Callable[..., str]
    shell_quote: Callable[..., str]
    save_private_trace: Callable[..., None]
    validate_trace_result: Callable[..., None]
    build_environment: Callable[..., dict[str, Any]]
    build_session: Callable[..., dict[str, Any]]
    evaluate_preflight: Callable[..., dict[str, Any]]
    choose_device: Callable[..., Any]
    datetime: Any
    load_scenario_checkpoint: Callable[..., Any]
    load_scenarios: Callable[..., Any]
    new_run_id: Callable[[], str]
    plan_as_dict: Callable[..., dict[str, Any]]
    plan_scenarios: Callable[..., Any]
    read_only_sample: Callable[..., dict[str, Any]]
    run_root: Callable[..., Any]
    sleep: Callable[[float], None]
    unknown: Callable[..., Any]
    write_run: Callable[..., Path]
    suites: tuple[str, ...]
    prompt: Callable[..., str]
