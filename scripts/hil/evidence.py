"""Backward-compatible imports for the focused HIL evidence pipeline modules."""

# These imports deliberately preserve the historical evidence module surface.
# ruff: noqa: F401

from __future__ import annotations

from .discovery import KNOWN_MODELS
from .evidence_archive_reader import verify_public_archive
from .evidence_archive_writer import (
    _atomic_write,
    _write_manifest,
    export_archive,
    write_report,
)
from .evidence_contract_proofs import (
    _bronze_capture_bounds,
    _bronze_numeric_measurements,
    _bronze_samples_fresh,
    _bronze_samples_have_numeric_rest_measurement,
    _parse_utc,
    _safe_utc,
    _verified_transaction_references,
)
from .evidence_projection import build_public
from .evidence_projection_artifacts import (
    _public_output_states,
    _public_setting_states,
    _public_tier_artifact,
)
from .evidence_projection_observation import _public_observation
from .evidence_projection_plan import _public_tier_plan
from .evidence_projection_privacy import (
    _public_read_only_telemetry,
    _safe_read_only_value,
    _safe_versioned,
)
from .evidence_report import _render_report
from .evidence_schema import (
    BINARY_KEYS,
    BRONZE_STATUS_REQUEST,
    DECLARATION_BY_ID,
    DECLARATIONS,
    EVENT_NAMES,
    MAX_ARCHIVE,
    MAX_FILE,
    MAX_MEMBERS,
    OUTCOMES,
    PREFLIGHT_CHECKS,
    PREFLIGHT_RESULTS,
    PUBLIC_EVENT_NAMES,
    PUBLIC_NAMES,
    PUBLIC_SCHEMA,
    REQUESTED_ROUTES,
    RUNTIME_CAPABILITIES,
    SCENARIO_IDS,
    SENSOR_KEYS,
    STEP_IDS,
    TIER_STEP_IDS,
    _declared_public_target_expected,
    _is_public_model,
    _is_public_read_only_value,
    _is_public_version,
    _load_public_json,
    _reject_duplicate_json_keys,
    _safe_fact_value,
    _valid_public_facts,
    _valid_status_measurement,
)
from .evidence_schema_observations import _valid_public_observation
from .evidence_schema_plan import _valid_public_tier_plan
from .evidence_schema_steps import _valid_guided_state, _valid_public_transaction
from .evidence_schema_tiers import _valid_public_tier_artifact
