#!/usr/bin/env python3
"""Compatibility CLI for schema-v3 HIL qualification validation."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if __package__ in {None, ""} and str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.hil._qualification import context as qualification_context  # noqa: E402
from scripts.hil._qualification.proofs.bronze import (  # noqa: E402
    _capture_bound_fresh_telemetry,
    _has_bound_bronze_probe,
)
from scripts.hil._qualification.proofs.captures import (  # noqa: E402
    _has_bound_capture,
    _valid_public_scenario_capture,
    _valid_tier_capture_row,
)
from scripts.hil._qualification.proofs.frames import (  # noqa: E402
    _valid_protocol_frame,
    _valid_public_frame_capture,
    _xor,
)
from scripts.hil._qualification.proofs.restoration import (  # noqa: E402
    _check_feature_restoration,
    _check_output_transitions,
    _tier_artifact,
    _valid_final_output_restoration,
    _valid_restoration_capture,
)
from scripts.hil._qualification.proofs.soak import _valid_tier_soak  # noqa: E402
from scripts.hil._qualification.provenance import (  # noqa: E402
    _archive_backed_run,
    _capture_rows,
    _check_evidence,
    _evidence_digests,
    _valid_archive_provenance,
)
from scripts.hil._qualification.schema import (  # noqa: E402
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
    STATUS_REQUEST,
    STATUSES,
    STRICT_CAPABILITY_STATUSES,
    STRICT_SCENARIO_STATUSES,
    SUPPORTED_PROTOCOL_PROFILES,
    VALID_ECO_TIMEOUTS,
    VERIFIED_ROUTES,
    _check_date,
    _error,
    _strings,
    _supports_documented_protocol,
    read_json,
)
from scripts.hil._qualification.validation.matrix import (  # noqa: E402
    _strict_candidate,
    validate_matrix,
)
from scripts.hil._qualification.validation.review_claims import (  # noqa: E402
    _check_bronze_evidence,
    _check_feature_contract,
)
from scripts.hil._qualification.validation.review_core import (  # noqa: E402
    _check_physical_review,
    _check_result_map,
    _valid_reviewed_absence,
)
from scripts.hil._qualification.validation.run import _validate_run  # noqa: E402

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


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", default=str(DEFAULT_MATRIX))
    parser.add_argument("--repo-root", type=Path)
    parser.add_argument(
        "--require-pass",
        action="store_true",
        help="Require reviewed eligible scoped passes; evidence does not expire by age",
    )
    parser.add_argument("--route", choices=sorted(VERIFIED_ROUTES))
    parser.add_argument(
        "--revision", help="Limit strict qualification to one revision ID"
    )
    parser.add_argument(
        "--firmware", help="Limit strict qualification to one firmware version"
    )
    parser.add_argument("--feature", choices=REQUIRED_WRITE_CAPABILITIES)
    parser.add_argument(
        "--max-age-days",
        type=int,
        default=None,
        help="Opt-in evidence freshness audit; support qualification does not expire by age",
    )
    args = parser.parse_args()
    if args.max_age_days is not None and args.max_age_days < 0:
        parser.error("--max-age-days must be a non-negative integer")
    scope_values = (args.revision, args.firmware, args.route, args.feature)
    if any(scope_values) and not all(scope_values):
        parser.error(
            "--revision, --firmware, --route, and --feature must be supplied together"
        )
    if any(scope_values) and not args.require_pass:
        parser.error("scoped qualification requires --require-pass")
    return args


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
        repo_root=qualification_context.resolve_root(args.repo_root),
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
