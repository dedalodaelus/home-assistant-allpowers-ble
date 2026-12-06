"""Extracted evidence review logic."""

from __future__ import annotations

from . import review as _review


def _validate_review_matrix(
    matrix: dict[str, _review.Any],
    *,
    root: _review.Path,
    files: dict[_review.Path, bytes],
) -> list[str]:
    """Validate a dry-run proposal against temporary copies of public evidence."""
    with _review.tempfile.TemporaryDirectory(prefix="hil-tier-review-") as temporary:
        validation_root = _review.Path(temporary)
        for relative in _review._matrix_evidence_paths(matrix):
            source = root / relative
            _review._reject_symlink_components(source, root)
            try:
                source.resolve(strict=True).relative_to(root.resolve())
                content = source.read_bytes()
            except OSError, ValueError:
                continue
            destination = validation_root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
        for source, content in files.items():
            relative_path = source.relative_to(root)
            destination = validation_root / relative_path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
        candidate = validation_root / "qualification_matrix.json"
        candidate.write_text(_review.json.dumps(matrix), encoding="utf-8")
        errors, _ = _review.validation.validate_matrix(
            matrix,
            matrix_path=candidate,
            require_pass=False,
            max_age_days=None,
            repo_root=validation_root,
        )
    return errors


def _matrix_evidence_paths(matrix: dict[str, _review.Any]) -> set[str]:
    result: set[str] = set()

    def collect(value: _review.Any) -> None:
        if isinstance(value, dict):
            for item in value.values():
                collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)
        elif isinstance(value, str) and value.startswith("tests/hil/fixtures/"):
            result.add(value)

    collect(matrix)
    return result


def _rows(content: bytes) -> list[dict[str, _review.Any]]:
    result = []
    for line in content.splitlines():
        if not line:
            continue
        try:
            value = _review.json.loads(line)
        except (UnicodeError, ValueError) as exc:
            raise _review.HAAPIError("Imported GATT evidence is invalid") from exc
        if not isinstance(value, dict):
            raise _review.HAAPIError("Imported GATT evidence is invalid")
        result.append(value)
    return result


def _claim_support(
    claim: str,
    revision: dict[str, _review.Any],
    run: dict[str, _review.Any],
    members: dict[str, bytes],
) -> tuple[bool, list[str], dict[str, _review.Any]]:
    refs = run.get("evidence", [])
    bronze = _review.json.loads(members.get("tier-bronze-read-only.json", b"{}"))
    session = _review.json.loads(members.get("session.json", b"{}"))
    session = session.get("data", {})
    device = session.get("device", {})
    runtime = session.get("runtime_capabilities", {})
    manifest = _review.json.loads(members["manifest.json"])
    build = manifest.get("build_provenance", {})
    scope_checks = {
        "verified_observed_route": run.get("route")
        in _review.validation.VERIFIED_ROUTES,
        "complete_capture": run.get("capture_completeness") == "complete",
        "verified_build": run.get("build_verification") == "verified",
        "installed_checkout_match": run.get("installed_fingerprint")
        == run.get("checkout_fingerprint"),
        "valid_build_fingerprint": isinstance(run.get("build_fingerprint"), str)
        and _review.re.fullmatch(r"[a-f0-9]{64}", run["build_fingerprint"]) is not None,
        "session_matches_capture": run.get("captured_at") == session.get("started_at"),
        "session_id_present": run.get("session_id") not in {None, "", "unknown"},
        "read_only_session": session.get("mode") == "read_only_preflight",
        "runtime_available": isinstance(runtime, dict)
        and runtime.get("available") is True,
        "runtime_connected": isinstance(runtime, dict)
        and runtime.get("connected") is True,
        "status_fresh": isinstance(runtime, dict)
        and runtime.get("status_fresh") is True,
        "no_pending_transaction": isinstance(runtime, dict)
        and runtime.get("pending_transaction") is False,
        "manifest_build_verified": build.get("verification") == "verified",
    }
    supported_scope = all(scope_checks.values())
    identity = bool(
        isinstance(device, dict)
        and device.get("model", {}).get("verified") is True
        and device.get("model", {}).get("value")
        == revision.get("model", "").removeprefix("ALLPOWERS ")
        and device.get("hardware_version", {}).get("verified") is True
        and device.get("hardware_version", {}).get("value")
        == revision.get("hardware_version")
        and device.get("firmware_version", {}).get("verified") is True
        and device.get("firmware_version", {}).get("value")
        == run.get("firmware_version")
    )
    samples = bronze.get("samples", [])
    status_evidence = bronze.get("status_freshness")
    status_event = None
    if isinstance(status_evidence, dict):
        status_event = next(
            (
                row
                for row in _review._rows(members.get("events.jsonl", b""))
                if row.get("seq") == status_evidence.get("decoded_response_seq")
                and row.get("capture_id") == status_evidence.get("capture_id")
            ),
            None,
        )
    telemetry = bool(
        bronze.get("fresh_verified_samples") is True
        and bronze.get("physical_observation") == "plausible"
        and isinstance(samples, list)
        and all(
            any(
                key in {"battery", "input_power", "output_power", "remaining_time"}
                and isinstance(record, dict)
                and record.get("verified") is True
                and type(record.get("sample_age_seconds")) is int
                and record["sample_age_seconds"] >= 0
                for key, record in sample.get("telemetry", {}).items()
            )
            for sample in samples
            if isinstance(sample, dict)
        )
        and len(samples) == 2
        and _review._bronze_samples_fresh(
            samples,
            status_evidence=status_evidence,
            status_event=status_event,
            allow_missing_source=True,
        )
    )
    protocol = False
    protocol_evidence: list[str] = []
    capture_id = bronze.get("protocol_capture_id")
    generation = bronze.get("protocol_session_generation")
    status_seq = bronze.get("protocol_status_request_seq")
    write_ok_seq = bronze.get("protocol_status_write_ok_seq")
    decoded_seq = bronze.get("protocol_decoded_response_seq")
    if (
        bronze.get("protocol_probe") == "verified"
        and bronze.get("protocol_status_request_hex") == _review.STATUS_REQUEST_HEX
        and bronze.get("protocol_route") == run.get("route")
        and bronze.get("qualification_status") == "inconclusive"
        and isinstance(capture_id, str)
        and type(generation) is int
        and generation > 0
        and type(status_seq) is int
        and type(write_ok_seq) is int
        and type(decoded_seq) is int
    ):
        captures = manifest.get("captures", {}).get("by_capture", [])
        capture = next(
            (item for item in captures if item.get("capture_id") == capture_id), None
        )
        events = _review._rows(members.get("events.jsonl", b""))
        frames = _review._rows(members.get("frames.jsonl", b""))
        status = next(
            (
                row
                for row in events
                if row.get("capture_id") == capture_id
                and row.get("seq") == status_seq
                and row.get("event") == "write_attempt"
            ),
            None,
        )
        write_ok = next(
            (
                row
                for row in events
                if row.get("capture_id") == capture_id
                and row.get("seq") == write_ok_seq
                and row.get("event") == "write_ok"
            ),
            None,
        )
        decoded = next(
            (
                row
                for row in events
                if row.get("capture_id") == capture_id
                and row.get("seq") == decoded_seq
                and row.get("event") == "status_data_decoded"
            ),
            None,
        )
        frame = next(
            (
                row
                for row in frames
                if row.get("capture_id") == capture_id and row.get("seq") == status_seq
            ),
            None,
        )
        protocol = bool(
            supported_scope
            and capture
            and capture.get("complete") is True
            and capture.get("route") == run.get("route")
            and status
            and write_ok
            and decoded
            and status_seq < write_ok_seq
            and status_seq < decoded_seq
            and frame
            and frame.get("direction") == "tx"
            and frame.get("command_type") == "status_request"
            and frame.get("frame_validation") == "validated_tx"
            and status.get("session_generation") == decoded.get("session_generation")
            and status.get("session_generation") == write_ok.get("session_generation")
            and status.get("observed_route") == run.get("route")
            and write_ok.get("observed_route") == run.get("route")
            and decoded.get("observed_route") == run.get("route")
        )
        if protocol:
            protocol_evidence = [
                item
                for item in refs
                if isinstance(item, str)
                and _review.Path(item).name in {"events.jsonl", "frames.jsonl"}
            ]
    support = supported_scope and (
        identity
        if claim == "identity"
        else protocol
        if claim == "protocol_probe"
        else telemetry
    )
    evidence = [
        item
        for item in refs
        if isinstance(item, str)
        and _review.Path(item).name == "tier-bronze-read-only.json"
    ]
    if claim == "protocol_probe":
        evidence.extend(protocol_evidence)
    elif claim == "fresh_telemetry" and isinstance(status_evidence, dict):
        evidence.extend(
            item
            for item in refs
            if isinstance(item, str) and _review.Path(item).name == "events.jsonl"
        )
    return (
        support,
        evidence,
        {
            "identity": identity,
            "protocol_probe": protocol,
            "fresh_telemetry": telemetry,
            "scope": scope_checks,
        },
    )


def _evidence_digests(
    paths: list[str], files: dict[_review.Path, bytes], root: _review.Path
) -> dict[str, str]:
    result = {}
    for relative in paths:
        path = root / relative
        content = files.get(path)
        if content is None:
            content = path.read_bytes()
        result[relative] = _review.hashlib.sha256(content).hexdigest()
    return result


def _suspend_legacy_tier_evidence(
    run: dict[str, _review.Any],
) -> dict[str, _review.Any]:
    """Move unassured pre-v3 Silver evidence out of active qualification maps."""
    archived: dict[str, _review.Any] = {
        "scenarios": {},
        "write_capabilities": {},
        "feature_presence": {},
    }
    for category in ("scenarios", "write_capabilities"):
        results = run.get(category)
        if not isinstance(results, dict):
            continue
        for name, item in list(results.items()):
            review = item.get("physical_review") if isinstance(item, dict) else None
            if (
                isinstance(item, dict)
                and item.get("status") in {"pass", "fail"}
                and isinstance(review, dict)
                and "assurance" not in review
            ):
                archived[category][name] = _review.json.loads(_review.json.dumps(item))
                results[name] = {
                    "status": "inconclusive",
                    "evidence": [],
                    "rationale": "Legacy physical review is retained in review history pending explicit re-attestation.",
                }
    presence = run.get("feature_presence")
    capabilities = run.get("write_capabilities")
    if isinstance(presence, dict):
        for feature, item in list(presence.items()):
            if (
                not isinstance(item, dict)
                or item.get("status") not in {"present", "absent"}
                or "assurance" in item
            ):
                continue
            archived["feature_presence"][feature] = _review.json.loads(
                _review.json.dumps(item)
            )
            presence[feature] = {"status": "unknown", "evidence": []}
            if isinstance(capabilities, dict):
                capability = capabilities.get(feature)
                if (
                    isinstance(capability, dict)
                    and capability.get("status") == "not_applicable"
                ):
                    archived["write_capabilities"].setdefault(
                        feature, _review.json.loads(_review.json.dumps(capability))
                    )
                    capabilities[feature] = {
                        "status": "inconclusive",
                        "evidence": [],
                        "rationale": "Legacy physical absence review is retained in review history pending explicit re-attestation.",
                    }
    return {category: values for category, values in archived.items() if values}


def _suspend_legacy_bronze_evidence(
    run: dict[str, _review.Any],
) -> dict[str, _review.Any]:
    """Move unassured Bronze PASS records out of another run's active proof."""
    records = run.get("bronze_evidence")
    if not isinstance(records, dict):
        return {}
    archived = {}
    for claim, item in list(records.items()):
        review = item.get("physical_review") if isinstance(item, dict) else None
        if (
            not isinstance(item, dict)
            or item.get("status") != "pass"
            or not isinstance(review, dict)
            or "assurance" in review
        ):
            continue
        archived[claim] = _review.json.loads(_review.json.dumps(item))
        records[claim] = {
            "status": "inconclusive",
            "evidence": [],
            "rationale": "Legacy Bronze review is retained in review history pending explicit re-attestation.",
        }
    return archived


def _record_suspended_legacy_reviews(
    run: dict[str, _review.Any],
    *,
    bronze: dict[str, _review.Any],
    tier: dict[str, _review.Any],
) -> None:
    """Append unknown-provenance snapshots for evidence suspended in a run."""
    if not bronze and not tier:
        return
    history = run.get("review_history")
    if not isinstance(history, list):
        history = []
    archive_sha256 = run.get("archive_sha256")
    reviewed_at = run.get("captured_at")
    if bronze:
        history.append(
            {
                "tier": "bronze",
                "reviewed_by": "legacy review history",
                "reviewed_at": reviewed_at,
                "assurance": "unknown",
                "legacy_bronze_evidence": bronze,
                "archive_sha256": archive_sha256,
            }
        )
    if tier:
        history.append(
            {
                "tier": "silver",
                "reviewed_by": "legacy review history",
                "reviewed_at": reviewed_at,
                "assurance": "unknown",
                "legacy_tier_evidence": tier,
                "archive_sha256": archive_sha256,
            }
        )
    run["review_history"] = history
    run["qualification_status"] = "pending"
