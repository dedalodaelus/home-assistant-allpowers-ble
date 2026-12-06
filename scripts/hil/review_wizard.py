"""Offline interactive front end for the strict imported Bronze reviewer."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
import re
from typing import Any
from .api import HAAPIError
from .guided import (
    capability_identity_matches_session as capability_identity_matches_session,
)  # noqa: F401 - shared wizard namespace
from .importer import _canonical_model as _canonical_model, _reject_symlink_components  # noqa: F401 - shared wizard namespace
from .interaction import interaction_available, present, prompt_text
from .review import (
    CLAIMS,
    _claim_support,
    _reconnect_review_candidate,  # noqa: F401 - shared wizard namespace
    _verified_members,
    review_imported_run,
)
from scripts import validate_hil_qualification as validation

_SCOPE_LABELS = {
    "verified_observed_route": "observed BLE route is not verified",
    "complete_capture": "capture is not complete",
    "verified_build": "installed build is not verified",
    "installed_checkout_match": "installed and checkout fingerprints differ",
    "valid_build_fingerprint": "build fingerprint is invalid",
    "session_matches_capture": "session timestamp does not match the capture",
    "session_id_present": "session ID is missing or unknown",
    "read_only_session": "session is not a read-only preflight",
    "runtime_available": "runtime availability is not verified",
    "runtime_connected": "runtime connection is not verified",
    "status_fresh": "runtime status is not fresh",
    "no_pending_transaction": "a runtime transaction is pending",
    "manifest_build_verified": "archive build provenance is not verified",
}
_CLAIM_LABELS = {
    "identity": "model, hardware revision, and firmware identity are not all verified",
    "protocol_probe": "the complete status request and decoded status response are not verified",
    "fresh_telemetry": "fresh, verified, plausible telemetry samples are not established",
}
_FEATURE_STEPS = {
    "ac_output_cycle": "ac_output",
    "dc_output_cycle": "dc_output",
    "light_output_cycle": "light_output",
    "eco_mode_reversal": "eco_mode",
    "work_mode_reversal": "work_mode",
    "eco_timeout_reversal": "eco_timeout",
    "car_charger_reversal": "car_charger",
}


def _confirm(message: str) -> bool:
    """Ask a closed yes/no question with a safe no default."""
    return (
        prompt_text(message, choices=("yes", "no"), default="no").strip().lower()
        == "yes"
    )


def _trace_operation_reference(
    action: dict[str, Any],
    traces_by_digest: dict[str, Any],
    *,
    feature: str,
    state: Any,
    route: str,
    action_index: int | None = None,
    action_stage: str | None = None,
    step_id: str | None = None,
) -> dict[str, Any] | None:
    """Find a validated TX and matching transaction events in the action's trace."""
    state_key = (
        "output_states"
        if feature in {"ac_output", "dc_output", "light_output"}
        else "setting_states"
    )
    expected_state = state == "on" if state in {"on", "off"} else state
    generation = action.get("session_generation")
    transaction = action.get("transaction")
    if not isinstance(transaction, dict):
        return None
    transaction_sha256 = transaction.get("transaction_sha256")
    write_seq, submitted_seq, confirmed_seq = (
        transaction.get("write_seq"),
        transaction.get("submitted_seq"),
        transaction.get("confirmed_seq"),
    )
    transaction_kind = "output" if state_key == "output_states" else "settings"
    if not all(
        type(seq) is int and seq >= 1
        for seq in (write_seq, submitted_seq, confirmed_seq)
    ):
        return None
    if (
        transaction.get("kind") != transaction_kind
        or transaction.get("session_generation") != generation
        or not isinstance(transaction_sha256, str)
        or re.fullmatch(r"[a-f0-9]{64}", transaction_sha256) is None
        or not isinstance(write_seq, int)
        or not isinstance(submitted_seq, int)
        or not isinstance(confirmed_seq, int)
        or not write_seq < submitted_seq < confirmed_seq
    ):
        return None
    for digest in action.get("trace_evidence_sha256", []):
        trace = traces_by_digest.get(digest)
        if (
            not isinstance(trace, dict)
            or trace.get("kind") != "gatt_trace_metadata"
            or trace.get("complete") is not True
            or trace.get("dropped_events") != 0
            or trace.get("dropped_frames") != 0
            or trace.get("observed_route") != route
        ):
            continue
        for frame in trace.get("frames", []):
            if not isinstance(frame, dict):
                continue
            states = frame.get(state_key)
            frame_matches = (
                frame.get("event") == "write_attempt"
                and frame.get("direction") == "tx"
                and frame.get("frame_validation") == "validated_tx"
                and frame.get("session_generation") == generation
                and frame.get("seq") == write_seq
                and frame.get("transaction_sha256") == transaction_sha256
                and frame.get("command_type")
                == (
                    "output_control"
                    if state_key == "output_states"
                    else "settings_control"
                )
                and isinstance(states, dict)
                and states.get(feature) == expected_state
                and isinstance(frame.get("frame_sha256"), str)
            )
            if not frame_matches:
                continue
            events = trace.get("events", [])
            write = next(
                (
                    event
                    for event in events
                    if isinstance(event, dict)
                    and event.get("seq") == write_seq
                    and event.get("event") == "write_attempt"
                    and event.get("session_generation") == generation
                    and event.get("observed_route") == route
                    and event.get("transaction_sha256") == transaction_sha256
                ),
                None,
            )
            submitted = [
                event
                for event in events
                if isinstance(event, dict)
                and event.get("event") == "transaction_submitted"
                and event.get("session_generation") == generation
                and event.get("transaction_kind") == transaction_kind
                and event.get("observed_route") == route
                and event.get("transaction_sha256") == transaction_sha256
                and event.get("seq") == submitted_seq
            ]
            confirmed = [
                event
                for event in events
                if isinstance(event, dict)
                and event.get("event") == "transaction_confirmed"
                and event.get("session_generation") == generation
                and event.get("observed_route") == route
                and event.get("transaction_sha256") == transaction_sha256
                and event.get("transaction_reason") == "matching_validated_telemetry"
                and event.get("seq") == confirmed_seq
            ]
            if write is not None and len(submitted) == 1 and len(confirmed) == 1:
                reference = {
                    "trace_sha256": digest,
                    "frame_sha256": frame["frame_sha256"],
                    "frame_seq": frame["seq"],
                    "transaction_sha256": transaction_sha256,
                    "session_generation": generation,
                }
                if action_index is not None:
                    reference["source_action_index"] = action_index
                    reference["action_stage"] = action_stage or (
                        "transition" if action_index == 0 else "restoration"
                    )
                if step_id is not None:
                    reference["source_step_id"] = step_id
                reference["requested_state"] = expected_state
                return reference
    return None


def _has_trace_operation(
    action: dict[str, Any],
    traces_by_digest: dict[str, Any],
    *,
    feature: str,
    state: Any,
    route: str,
) -> bool:
    return (
        _trace_operation_reference(
            action,
            traces_by_digest,
            feature=feature,
            state=state,
            route=route,
        )
        is not None
    )


def _load_run(
    matrix_path: Path,
    run_id: str,
    root: Path,
    *,
    allow_legacy_bronze_review: bool = False,
    allow_legacy_tier_review: bool = False,
) -> tuple[dict, dict]:
    matrix_path = matrix_path.absolute()
    _reject_symlink_components(matrix_path, root)
    try:
        matrix_path.relative_to(root)
        matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    except (ValueError, OSError, UnicodeError) as exc:
        raise HAAPIError("Unable to read in-repository qualification matrix") from exc
    if not isinstance(matrix, dict) or matrix.get("schema_version") != 3:
        raise HAAPIError("Qualification matrix must use schema v3")
    errors, _ = validation.validate_matrix(
        matrix,
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
        allow_legacy_bronze_review=allow_legacy_bronze_review,
        allow_legacy_tier_review=allow_legacy_tier_review,
        repo_root=root,
    )
    if errors:
        raise HAAPIError("Qualification matrix validation failed: " + "; ".join(errors))
    matches = [
        (revision, run)
        for revision in matrix.get("revisions", [])
        if isinstance(revision, dict)
        for run in revision.get("runs", [])
        if isinstance(run, dict) and run.get("run_id") == run_id
    ]
    if not run_id.startswith("archive-") or len(matches) != 1:
        raise HAAPIError("Imported archive run is absent or ambiguous")
    return matches[0]


def _prompt_claim(claim: str, support: bool, failures: list[str]) -> str:
    if not support:
        present(f"  Preflight blockers: {'; '.join(failures)}")
        present("  This claim is unavailable and will remain inconclusive.")
        return "inconclusive"
    answer = (
        prompt_text(
            "  Evidence decision [inconclusive/pass] (default inconclusive): ",
            choices=("inconclusive", "pass"),
            default="inconclusive",
        )
        .strip()
        .lower()
    )
    if answer in {"", "n", "no", "unknown", "inconclusive"}:
        return "inconclusive"
    if answer != "pass":
        present("  Invalid answer; keeping claim inconclusive.")
        return "inconclusive"
    if not _confirm(
        "  Confirm this claim is supported by inspected physical evidence? [no/yes]: "
    ):
        return "inconclusive"
    return "pass"


def interactive_review(
    matrix_path: Path,
    *,
    run_id: str,
    tier: str = "bronze",
    repo_root: Path | None = None,
    expected_assurance: str | None = None,
) -> int:
    """Collect offline physical review decisions, dry-run them, then apply on consent."""
    root = (repo_root or Path(__file__).resolve().parents[2]).absolute()
    if not interaction_available():
        raise HAAPIError("Interactive review requires a TTY")
    if expected_assurance not in {
        None,
        "operator_attested",
        "independently_reviewed",
    }:
        raise HAAPIError("Unsupported expected review assurance")
    revision, run = _load_run(
        matrix_path,
        run_id,
        root,
        allow_legacy_bronze_review=tier in {"bronze", "silver", "gold"},
        allow_legacy_tier_review=tier in {"bronze", "silver", "gold"},
    )
    members = _verified_members(run, root)
    if tier != "bronze":
        return _interactive_higher_tier_review(
            tier=tier,
            run=run,
            revision=revision,
            members=members,
            repo_root=root,
            matrix_path=matrix_path,
            expected_assurance=expected_assurance,
        )
    present(
        "Offline physical evidence attestation (this is not cryptographic attestation)."
    )
    present(
        f"Model / hardware / firmware: {revision.get('model')} / {revision.get('hardware_version')} / {run.get('firmware_version')}"
    )
    present(f"Observed BLE route: {run.get('route')}")
    present(f"Run ID: {run_id}")
    present(f"Archive SHA-256: {run.get('archive_sha256')}")
    present(
        f"Installed build: {run.get('build_verification')} ({run.get('installed_fingerprint')})"
    )
    present(f"Capture completeness: {run.get('capture_completeness')}")
    present("Verified public evidence files:")
    for relative in sorted(
        path for path in run.get("evidence", []) if isinstance(path, str)
    ):
        present(f"  {relative}")
    if expected_assurance is None:
        present("Assurance: [1] operator_attested  [2] independently_reviewed")
        mode = (
            prompt_text(
                "Choose assurance (default: inconclusive): ",
                choices=("1", "2"),
                default="inconclusive",
            )
            .strip()
            .lower()
        )
        assurance = {
            "1": "operator_attested",
            "operator_attested": "operator_attested",
            "2": "independently_reviewed",
            "independently_reviewed": "independently_reviewed",
        }.get(mode, "unknown")
    else:
        assurance = expected_assurance
        present(f"Assurance selected by onboarding: {assurance}")
    reviewer = prompt_text("Person attesting (public identifier): ").strip()
    if re.fullmatch(r"[A-Za-z0-9_. -]{1,80}", reviewer) is None:
        raise HAAPIError(
            "Reviewer must be a nonempty public identifier of at most 80 characters"
        )
    inspected = (
        "yes"
        if _confirm(
            "Inspected the real-device evidence and can substantiate this assurance? [no/yes] (default no): "
        )
        else "no"
    )
    if assurance == "independently_reviewed":
        independent = _confirm(
            "Explicitly declare that you are a different person from the HIL operator? [no/yes] (default no): "
        )
        if not independent:
            assurance = "unknown"
    else:
        independent = False
    can_attest = inspected == "yes" and assurance != "unknown"
    claims: dict[str, str] = {}
    for claim in CLAIMS:
        supported, evidence, checks = _claim_support(claim, revision, run, members)
        present(
            f"{claim}: objective preflight {'supported' if supported else 'not supported'}"
        )
        present(
            f"  Evidence references checked: {', '.join(evidence) if evidence else 'none'}"
        )
        failures = [
            label
            for key, label in _SCOPE_LABELS.items()
            if checks["scope"].get(key) is False
        ]
        if checks.get(claim) is False:
            failures.append(_CLAIM_LABELS[claim])
        if can_attest:
            claims[claim] = _prompt_claim(claim, supported, failures)
        else:
            present(
                "  Assurance or evidence inspection was not confirmed; keeping inconclusive."
            )
            claims[claim] = "inconclusive"
    payload = {
        "schema_version": 2,
        "archive_sha256": run["archive_sha256"],
        "run_id": run["run_id"],
        "reviewed_by": reviewer,
        "reviewed_at": datetime.now(UTC).isoformat(),
        "assurance": assurance,
        "claims": claims,
    }
    audit_dir = root / "hil-results" / "bronze-reviews"
    _reject_symlink_components(audit_dir, root)
    audit_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    audit_path = audit_dir / f"{run_id}-{stamp}.json"
    _reject_symlink_components(audit_path, root)
    try:
        with audit_path.open("x", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2)
            stream.write("\n")
    except OSError as exc:
        raise HAAPIError("Unable to save local review audit copy") from exc
    present(f"Review audit copy: {audit_path.relative_to(root)}")
    review_imported_run(
        matrix_path, run_id=run_id, review_file=audit_path, apply=False, repo_root=root
    )
    if (
        prompt_text(
            "Type APPLY REVIEW to update the matrix (anything else cancels): ",
            choices=("APPLY REVIEW",),
        ).strip()
        != "APPLY REVIEW"
    ):
        present("Review cancelled; qualification matrix unchanged.")
        return 2
    return review_imported_run(
        matrix_path, run_id=run_id, review_file=audit_path, apply=True, repo_root=root
    )


from .review_wizard_tier import (  # noqa: E402, F401
    _interactive_higher_tier_review as _interactive_higher_tier_review,
)  # noqa: E402, F401 - compatibility re-export
