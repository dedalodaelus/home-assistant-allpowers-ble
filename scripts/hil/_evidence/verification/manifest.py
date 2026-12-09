"""Validate the public archive manifest and its declared file inventory."""

from __future__ import annotations

import re
from typing import Any

from ...api import HAAPIError
from ..schema.common import PUBLIC_SCHEMA, _load_public_json, _safe_fact_value


def _validate_capture_counters(captures: Any) -> dict[str, Any]:
    capture_fields = {
        "count",
        "events",
        "frames",
        "dropped_events",
        "dropped_frames",
        "complete",
        "by_capture",
    }
    if (
        not isinstance(captures, dict)
        or set(captures) != capture_fields
        or any(
            type(captures.get(key)) is not int or captures[key] < 0
            for key in capture_fields - {"complete", "by_capture"}
        )
        or type(captures.get("complete")) is not bool
        or not isinstance(captures.get("by_capture"), list)
    ):
        raise HAAPIError("Invalid HIL archive counters")
    for capture in captures["by_capture"]:
        if (
            not isinstance(capture, dict)
            or set(capture)
            != {
                "capture_id",
                "events",
                "frames",
                "dropped_events",
                "dropped_frames",
                "complete",
                "route",
            }
            or not isinstance(capture.get("capture_id"), str)
            or re.fullmatch(r"capture-[0-9]{4}", capture["capture_id"]) is None
            or any(
                type(capture.get(key)) is not int or capture[key] < 0
                for key in ("events", "frames", "dropped_events", "dropped_frames")
            )
            or type(capture.get("complete")) is not bool
            or not isinstance(capture.get("route"), str)
            or capture.get("route")
            not in {"local_adapter", "active_proxy", "unverified", "mixed"}
        ):
            raise HAAPIError("Invalid HIL archive capture counters")
        if capture["complete"] and (
            capture["dropped_events"] > 0 or capture["dropped_frames"] > 0
        ):
            raise HAAPIError("Complete HIL capture declares dropped events or frames")
    return captures


def _validate_archive_manifest(
    data: dict[str, bytes],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    if "manifest.json" not in data:
        raise HAAPIError("HIL archive manifest missing")
    try:
        manifest = _load_public_json(data["manifest.json"])
    except (UnicodeError, ValueError) as exc:
        raise HAAPIError("Invalid HIL archive manifest") from exc
    if (
        not isinstance(manifest, dict)
        or set(manifest)
        != {
            "schema_version",
            "run_id",
            "toolkit_version",
            "toolkit_schema_version",
            "build_provenance",
            "privacy_policy",
            "validation",
            "export_confirmed",
            "qualification_status",
            "omissions",
            "captures",
            "files",
        }
        or type(manifest.get("schema_version")) is not int
        or manifest.get("schema_version") != PUBLIC_SCHEMA
        or type(manifest.get("toolkit_schema_version")) is not int
        or manifest.get("toolkit_schema_version") != PUBLIC_SCHEMA
        or manifest.get("toolkit_version") != "unversioned"
        or manifest.get("privacy_policy") != "allowlist"
        or manifest.get("validation") != "passed"
        or manifest.get("export_confirmed") is not True
        or manifest.get("qualification_status") != "inconclusive"
        or not isinstance(manifest.get("omissions"), list)
        or any(
            not isinstance(item, str)
            or item
            not in {
                "raw_frame_payloads",
                "private_identifiers",
                "unvalidated_trace_correlations",
                "missing_run_metadata",
                "trace_metadata_unavailable",
                "unknown_event_names_omitted",
                "unknown_source_fields",
            }
            for item in manifest["omissions"]
        )
    ):
        raise HAAPIError("Unsupported HIL archive manifest")
    if manifest.get("run_id") != "unavailable" and (
        not isinstance(manifest.get("run_id"), str)
        or re.fullmatch(r"[a-f0-9]{16}", manifest["run_id"]) is None
    ):
        raise HAAPIError("Invalid HIL archive run identity")
    build = manifest.get("build_provenance")
    legacy_build_keys = {
        "installed_manifest_version",
        "verification",
        "runner_checkout_commit",
    }
    current_build_keys = legacy_build_keys | {
        "installed_commit",
        "installed_fingerprint",
        "checkout_fingerprint",
        "verification_reason",
    }
    if (
        not isinstance(build, dict)
        or frozenset(build)
        not in {frozenset(legacy_build_keys), frozenset(current_build_keys)}
        or not isinstance(build.get("verification"), str)
        or build["verification"] not in {"verified", "unverified", "mismatch"}
        or (
            build["installed_manifest_version"] is not None
            and not _safe_fact_value(
                "installed_manifest_version", build["installed_manifest_version"]
            )
        )
        or (
            build["runner_checkout_commit"] is not None
            and not _safe_fact_value(
                "runner_checkout_commit", build["runner_checkout_commit"]
            )
        )
        or any(
            build[name] is not None and not _safe_fact_value(name, build[name])
            for name in current_build_keys - legacy_build_keys
            if name in build
        )
        or (
            "verification_reason" in build
            and build["verification_reason"] is not None
            and not _safe_fact_value(
                "verification_reason", build["verification_reason"]
            )
        )
    ):
        raise HAAPIError("Invalid HIL archive build provenance")
    try:
        environment_data = _load_public_json(data["environment.json"]).get("data", {})
        integration_facts = environment_data.get("integration", {})
    except (KeyError, AttributeError, UnicodeError, ValueError) as exc:
        raise HAAPIError("HIL archive build provenance has no environment") from exc
    if not isinstance(environment_data, dict) or not isinstance(
        integration_facts, dict
    ):
        raise HAAPIError("Invalid HIL archive integration facts")

    def environment_fact_value(name: str) -> str | None:
        fact = integration_facts.get(name)
        value = fact.get("value") if isinstance(fact, dict) else None
        return value if isinstance(value, str) else None

    expected_build = {
        "installed_manifest_version": environment_fact_value(
            "installed_manifest_version"
        ),
        "verification": environment_fact_value("build_match") or "unverified",
        "runner_checkout_commit": environment_fact_value("runner_checkout_commit"),
        "installed_commit": environment_fact_value("installed_commit"),
        "installed_fingerprint": environment_fact_value("installed_fingerprint"),
        "checkout_fingerprint": environment_fact_value("checkout_fingerprint"),
        "verification_reason": integration_facts.get("verification_reason", {}).get(
            "value"
        )
        if isinstance(integration_facts.get("verification_reason"), dict)
        else None,
    }
    if set(build) == legacy_build_keys:
        expected_build = {key: expected_build[key] for key in legacy_build_keys}
    if build != expected_build:
        raise HAAPIError("HIL archive build provenance disagrees with environment")
    captures = _validate_capture_counters(manifest.get("captures"))
    manifest_files = manifest.get("files")
    if not isinstance(manifest_files, list) or any(
        not isinstance(item, dict) or set(item) != {"name", "size", "sha256"}
        for item in manifest_files
    ):
        raise HAAPIError("Invalid HIL archive file manifest")
    listed = {item["name"]: item for item in manifest_files}
    if len(listed) != len(manifest_files):
        raise HAAPIError("Duplicate HIL archive file manifest entry")
    if set(listed) != set(data) - {"manifest.json"}:
        raise HAAPIError("HIL archive file list mismatch")
    return manifest, captures, listed
