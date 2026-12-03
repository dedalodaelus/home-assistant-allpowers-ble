#!/usr/bin/env python3
"""Compatibility CLI for schema-v3 HIL qualification validation."""

from __future__ import annotations

import sys
from pathlib import Path
import json

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""} and str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.hil.qualification_schema import (  # noqa: E402
    BUILD_VERIFICATION,
    CAPTURE_COMPLETENESS,
    DEFAULT_MATRIX,
    MAC_ADDRESS,
    MATRIX_SCHEMA_VERSION,
    PROTOCOL_HEADER,
    REQUIRED_ROUTES,
    REQUIRED_SCENARIOS,
    REQUIRED_WRITE_CAPABILITIES,
    RUN_ROUTES,
    STATUSES,
    STATUS_REQUEST,
    STRICT_CAPABILITY_STATUSES,
    STRICT_SCENARIO_STATUSES,
    SUPPORTED_PROTOCOL_PROFILES,
    VALID_ECO_TIMEOUTS,
    VERIFIED_ROUTES,
    _check_date,
    _check_evidence,
    _error,
    _strings,
    _supports_documented_protocol,
    _valid_protocol_frame,
    _xor,
    parse_args,
    read_json,
)
from scripts.hil import qualification_context  # noqa: E402
from scripts.hil.qualification_provenance import (  # noqa: E402
    _archive_backed_run,
    _capture_rows,
    _evidence_digests,
    _valid_archive_provenance,
)
from scripts.hil.qualification_capture_public import (  # noqa: E402
    _has_bound_capture,
    _valid_public_scenario_capture,
    _valid_tier_capture_row,
)
from scripts.hil.qualification_frame_proofs import (  # noqa: E402
    _valid_public_frame_capture,
)
from scripts.hil.qualification_capture_bronze import (  # noqa: E402
    _capture_bound_fresh_telemetry,
    _has_bound_bronze_probe,
)
from scripts.hil.qualification_tier_proofs import (  # noqa: E402
    _check_feature_restoration,
    _check_output_transitions,
    _tier_artifact,
    _valid_final_output_restoration,
    _valid_restoration_capture,
    _valid_tier_soak,
)
from scripts.hil.qualification_review_core import (  # noqa: E402
    _check_physical_review,
    _check_result_map,
    _valid_reviewed_absence,
)
from scripts.hil.qualification_review_claims import (  # noqa: E402
    _check_bronze_evidence,
    _check_feature_contract,
)
from scripts.hil.qualification_run import _validate_run  # noqa: E402
from scripts.hil.qualification_matrix import _strict_candidate, validate_matrix  # noqa: E402

__all__ = [
    "ROOT",
    "BUILD_VERIFICATION",
    "CAPTURE_COMPLETENESS",
    "DEFAULT_MATRIX",
    "MAC_ADDRESS",
    "MATRIX_SCHEMA_VERSION",
    "PROTOCOL_HEADER",
    "REQUIRED_ROUTES",
    "REQUIRED_SCENARIOS",
    "REQUIRED_WRITE_CAPABILITIES",
    "RUN_ROUTES",
    "STATUSES",
    "STATUS_REQUEST",
    "STRICT_CAPABILITY_STATUSES",
    "STRICT_SCENARIO_STATUSES",
    "SUPPORTED_PROTOCOL_PROFILES",
    "VALID_ECO_TIMEOUTS",
    "VERIFIED_ROUTES",
    "qualification_context",
    "_archive_backed_run",
    "_capture_bound_fresh_telemetry",
    "_capture_rows",
    "_check_bronze_evidence",
    "_check_date",
    "_check_evidence",
    "_check_feature_contract",
    "_check_feature_restoration",
    "_check_output_transitions",
    "_check_physical_review",
    "_check_result_map",
    "_evidence_digests",
    "_error",
    "_has_bound_bronze_probe",
    "_has_bound_capture",
    "_strings",
    "_strict_candidate",
    "_supports_documented_protocol",
    "_tier_artifact",
    "_valid_archive_provenance",
    "_valid_final_output_restoration",
    "_valid_protocol_frame",
    "_valid_public_frame_capture",
    "_valid_public_scenario_capture",
    "_valid_restoration_capture",
    "_valid_reviewed_absence",
    "_valid_tier_capture_row",
    "_valid_tier_soak",
    "_validate_run",
    "_xor",
    "main",
    "parse_args",
    "read_json",
    "validate_matrix",
]


def main() -> int:
    args = parse_args()
    matrix_path = Path(args.matrix).resolve()
    if not matrix_path.is_file():
        print(f"Matrix file not found: {matrix_path}", file=sys.stderr)
        return 1
    try:
        payload = read_json(matrix_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Failed to load matrix file: {exc}", file=sys.stderr)
        return 1
    errors, summaries = validate_matrix(
        payload,
        matrix_path=matrix_path,
        require_pass=args.require_pass,
        max_age_days=args.max_age_days,
        route_scope=args.route,
        revision_scope=args.revision,
        firmware_scope=args.firmware,
        feature_scope=args.feature,
    )
    if errors:
        print("HIL qualification validation failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    print("HIL qualification validation passed")
    for summary in summaries:
        print(f"- {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
