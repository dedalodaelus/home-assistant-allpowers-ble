"""Low-level imports shared by extracted HIL CLI helpers."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from time import monotonic, sleep
from typing import Any

from scripts._shared.git import run_git_process

from .._tiers.execution import run_tier_suite
from .._tiers.reviews import _isolated_run_summary, _isolated_run_tier
from .._tiers.runtime import TierExecutionServices
from ..api import HAAPIError, HAClient
from ..capabilities import feature_write_authorized
from ..command_runtime import LiveCommandServices
from ..discovery import Device, find_devices
from ..environment import (
    build_environment,
    build_session,
    evaluate_preflight,
    new_run_id,
    read_only_sample,
    unknown,
)
from ..ha_version import check_ha_version
from ..evidence import export_archive, write_report
from ..experimental_output import (
    _candidate_output_state,
    _execute_experimental_output_step,
)
from ..importer import import_archive
from ..interaction import (
    InteractionAdapter,
    interaction_available,
    present,
    prompt_text,
    use_interaction,
)
from ..live_commands import execute_live_command
from ..offline_commands import OfflineCommandServices, execute_offline_command
from ..onboard import assess_run_gate
from ..runner import (
    correlate_transaction,
    plan_as_dict,
    recovery_verdict,
    route_matches_request,
    short_stability_verdict,
    soak_verdict,
    verdict,
)
from ..runner import (
    plan as plan_scenarios,
)
from ..scenarios import SUITES, load_scenarios
from ..storage import (
    load_scenario_checkpoint,
    run_root,
    write_run,
    write_scenario_progress,
)
from ..suite_runtime import SuiteServices
from ..trace import _save_private_trace, _validate_trace_result

__all__ = (
    "argparse",
    "Mapping",
    "Sequence",
    "UTC",
    "datetime",
    "hashlib",
    "json",
    "math",
    "os",
    "Path",
    "PurePosixPath",
    "re",
    "shutil",
    "stat",
    "subprocess",
    "sys",
    "monotonic",
    "sleep",
    "Any",
    "Callable",
    "run_git_process",
    "HAAPIError",
    "HAClient",
    "feature_write_authorized",
    "LiveCommandServices",
    "Device",
    "find_devices",
    "build_environment",
    "build_session",
    "check_ha_version",
    "evaluate_preflight",
    "new_run_id",
    "read_only_sample",
    "unknown",
    "export_archive",
    "write_report",
    "_candidate_output_state",
    "_execute_experimental_output_step",
    "import_archive",
    "InteractionAdapter",
    "interaction_available",
    "present",
    "prompt_text",
    "use_interaction",
    "execute_live_command",
    "OfflineCommandServices",
    "execute_offline_command",
    "assess_run_gate",
    "correlate_transaction",
    "plan_scenarios",
    "plan_as_dict",
    "recovery_verdict",
    "route_matches_request",
    "soak_verdict",
    "short_stability_verdict",
    "verdict",
    "SUITES",
    "load_scenarios",
    "load_scenario_checkpoint",
    "run_root",
    "write_run",
    "write_scenario_progress",
    "SuiteServices",
    "run_tier_suite",
    "_isolated_run_summary",
    "_isolated_run_tier",
    "TierExecutionServices",
    "_save_private_trace",
    "_validate_trace_result",
)
