"""Independently review privacy-safe imported Bronze evidence."""

from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import re
import stat
import tempfile  # noqa: F401 - shared review namespace
from typing import Any

from .api import HAAPIError
from .evidence import _bronze_samples_fresh as _bronze_samples_fresh  # noqa: F401
from .interaction import present as present  # noqa: F401
from .importer import (
    _atomic_write as _atomic_write,  # noqa: F401
    _canonical_model as _canonical_model,  # noqa: F401
    _canonical_content_sha256,
    _reject_symlink_components,
)
from scripts.hil._qualification.context import DEFAULT_ROOT  # noqa: F401
from scripts import validate_hil_qualification as validation


CLAIMS = ("identity", "protocol_probe", "fresh_telemetry")
STATUS_REQUEST_HEX = validation.STATUS_REQUEST.hex()


def _json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise HAAPIError("Unable to read imported review evidence") from exc
    if not isinstance(value, dict):
        raise HAAPIError("Invalid imported review evidence")
    return value


def _evidence(run: dict[str, Any], root: Path, name: str) -> tuple[str, Path]:
    refs = run.get("evidence")
    matches = [
        item for item in refs or [] if isinstance(item, str) and Path(item).name == name
    ]
    if len(matches) != 1:
        raise HAAPIError(f"Imported run must contain one {name}")
    relative = matches[0]
    target = root / relative
    _reject_symlink_components(target, root)
    resolved = target.resolve(strict=True)
    try:
        resolved.relative_to(root.resolve())
    except ValueError as exc:
        raise HAAPIError("Imported evidence path escapes repository") from exc
    if not stat.S_ISREG(resolved.lstat().st_mode):
        raise HAAPIError("Imported evidence is not a regular file")
    return relative, resolved


def _verified_members(run: dict[str, Any], root: Path) -> dict[str, bytes]:
    _, manifest_path = _evidence(run, root, "manifest.json")
    manifest = _json(manifest_path)
    records = manifest.get("files")
    if not isinstance(records, list):
        raise HAAPIError("Imported manifest has no file list")
    members: dict[str, bytes] = {}
    for record in records:
        if (
            not isinstance(record, dict)
            or set(record) != {"name", "size", "sha256"}
            or not isinstance(record.get("name"), str)
            or Path(record["name"]).name != record["name"]
            or type(record.get("size")) is not int
            or record["size"] < 0
            or not isinstance(record.get("sha256"), str)
            or re.fullmatch(r"[a-f0-9]{64}", record["sha256"]) is None
        ):
            raise HAAPIError("Invalid imported manifest entry")
        _, path = _evidence(run, root, record["name"])
        content = path.read_bytes()
        if (
            len(content) != record["size"]
            or hashlib.sha256(content).hexdigest() != record["sha256"]
        ):
            raise HAAPIError("Imported evidence digest mismatch")
        members[record["name"]] = content
    members["manifest.json"] = manifest_path.read_bytes()
    if _canonical_content_sha256(members) != run.get("content_sha256"):
        raise HAAPIError("Imported archive content binding mismatch")
    return members


def _review_file(
    path: Path, run: dict[str, Any]
) -> tuple[str, str, str, dict[str, str]]:
    value = _json(path)
    legacy = value.get("schema_version") == 1
    expected = {
        "schema_version",
        "archive_sha256",
        "run_id",
        "reviewed_by",
        "reviewed_at",
        "claims",
    }
    if not legacy and "assurance" in value:
        expected.add("assurance")
    if (
        set(value) != expected
        or type(value.get("schema_version")) is not int
        or value.get("schema_version") not in {1, 2}
        or (
            "assurance" in value
            and value.get("assurance")
            not in {"operator_attested", "independently_reviewed"}
        )
        or value.get("archive_sha256") != run.get("archive_sha256")
        or not isinstance(value.get("archive_sha256"), str)
        or re.fullmatch(r"[a-f0-9]{64}", value["archive_sha256"]) is None
        or value.get("run_id") != run.get("run_id")
        or not isinstance(value.get("reviewed_by"), str)
        or re.fullmatch(r"[A-Za-z0-9_. -]{1,80}", value["reviewed_by"].strip()) is None
        or not isinstance(value.get("reviewed_at"), str)
        or not isinstance(value.get("claims"), dict)
        or set(value["claims"]) != set(CLAIMS)
        or any(
            not isinstance(value["claims"].get(key), str)
            or value["claims"][key] not in {"pass", "inconclusive"}
            for key in CLAIMS
        )
    ):
        raise HAAPIError("Review file does not match this imported run")
    try:
        timestamp = datetime.fromisoformat(value["reviewed_at"].replace("Z", "+00:00"))
        captured = datetime.fromisoformat(run["captured_at"].replace("Z", "+00:00"))
    except ValueError as exc:
        raise HAAPIError("Review timestamp is invalid") from exc
    if (
        timestamp.tzinfo is None
        or captured.tzinfo is None
        or timestamp.astimezone(UTC) < captured.astimezone(UTC)
        or timestamp.astimezone(UTC) > datetime.now(UTC)
    ):
        raise HAAPIError("Review timestamp must be timezone-aware and current")
    return (
        value["reviewed_by"].strip(),
        timestamp.isoformat(),
        value.get("assurance", "unknown"),
        value["claims"],
    )


_TIER_STEP_FEATURES = {
    "ac_output_cycle": "ac_output",
    "dc_output_cycle": "dc_output",
    "light_output_cycle": "light_output",
    "eco_mode_reversal": "eco_mode",
    "work_mode_reversal": "work_mode",
    "eco_timeout_reversal": "eco_timeout",
    "car_charger_reversal": "car_charger",
}


def _attained_tier(
    tier_result: dict[str, Any], revision: dict[str, Any], run: dict[str, Any]
) -> str:
    return next(
        (
            item["tier"]
            for item in tier_result.get("tiers", [])
            if item.get("scope", {}).get("revision_id") == revision.get("id")
            and item.get("scope", {}).get("firmware") == run.get("firmware_version")
            and item.get("scope", {}).get("observed_route") == run.get("route")
        ),
        "unqualified",
    )


def _attained_assurance(
    tier_result: dict[str, Any], revision: dict[str, Any], run: dict[str, Any]
) -> str:
    tier = _attained_tier(tier_result, revision, run)
    return next(
        (
            item.get("assurance", {}).get(tier, "unknown")
            for item in tier_result.get("tiers", [])
            if item.get("scope", {}).get("revision_id") == revision.get("id")
            and item.get("scope", {}).get("firmware") == run.get("firmware_version")
            and item.get("scope", {}).get("observed_route") == run.get("route")
        ),
        "unknown",
    )


from .review_tier_evidence import _tier_review_file as _tier_review_file  # noqa: E402, F401 - compatibility re-export
from .review_tier_evidence import (  # noqa: E402, F401
    _reconnect_review_candidate as _reconnect_review_candidate,
)  # noqa: E402, F401 - compatibility re-export
from .review_bronze import review_imported_run as review_imported_run  # noqa: E402, F401 - compatibility re-export
from .review_claim_support import _validate_review_matrix as _validate_review_matrix  # noqa: E402, F401 - compatibility re-export
from .review_claim_support import _matrix_evidence_paths as _matrix_evidence_paths  # noqa: E402, F401 - compatibility re-export
from .review_claim_support import _rows as _rows  # noqa: E402, F401 - compatibility re-export
from .review_claim_support import _claim_support as _claim_support  # noqa: E402, F401 - compatibility re-export
from .review_claim_support import _evidence_digests as _evidence_digests  # noqa: E402, F401 - compatibility re-export
from .review_claim_support import (  # noqa: E402, F401
    _suspend_legacy_tier_evidence as _suspend_legacy_tier_evidence,
)  # noqa: E402, F401 - compatibility re-export
from .review_claim_support import (  # noqa: E402, F401
    _suspend_legacy_bronze_evidence as _suspend_legacy_bronze_evidence,
)  # noqa: E402, F401 - compatibility re-export
from .review_claim_support import (  # noqa: E402, F401
    _record_suspended_legacy_reviews as _record_suspended_legacy_reviews,
)  # noqa: E402, F401 - compatibility re-export

from .review_tier import review_imported_tier_run as review_imported_tier_run  # noqa: E402, F401 - compatibility re-export
