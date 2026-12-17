"""Archive import, integrity, and rollback contracts."""

from __future__ import annotations
from scripts.hil._qualification import context as qualification_context
import hashlib
import json
from pathlib import Path
from typing import Any
import zipfile
import pytest
from scripts.hil.api import HAAPIError
from scripts.hil.evidence import build_public, export_archive, verify_public_archive
from scripts.hil.importer import import_archive
from scripts.hil.qualification import migrate_v2_to_v3
from scripts.hil.storage import write_run, write_scenario_progress
from scripts.hil.trace import _save_private_trace
from tests.hil.support.archives import _captured_archive, _fact, _matrix
from tests.hil.support.import_archive_fixtures import (
    _public_archive,
    _repack_archive,
    _rewrite_capture_archive,
)
from tests.hil.support.standard_tier_archive import _standard_tier_suite_archive


def test_v2_migration_preserves_runs_as_unqualified_history() -> None:
    source_run = {"run_id": "old", "qualification_status": "pass"}
    migrated = migrate_v2_to_v3(
        {
            "schema_version": 2,
            "generated_at": "2026-11-09",
            "revisions": [{"id": "r", "runs": [source_run]}],
        }
    )

    assert migrated["schema_version"] == 3
    assert migrated["revisions"][0]["legacy_v2_runs"] == [source_run]
    assert migrated["revisions"][0]["runs"] == []


def test_import_defaults_to_preview_and_apply_is_idempotent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    archive = _public_archive(tmp_path)
    matrix_path = _matrix(tmp_path / "tests" / "hil")
    source_matrix = (
        Path(__file__).resolve().parents[3] / "tests/hil/qualification_matrix.json"
    )
    source_before = source_matrix.read_bytes()

    assert import_archive(archive, repo_root=tmp_path) == 0
    preview = capsys.readouterr().out
    assert "no PASS results will be created" in preview
    assert "Observed route: unverified" in preview
    assert len(json.loads(matrix_path.read_text())["revisions"][0]["runs"]) == 0
    assert not (tmp_path / "tests" / "hil" / "fixtures").exists()

    assert import_archive(archive, apply=True, repo_root=tmp_path) == 0
    payload = json.loads(matrix_path.read_text(encoding="utf-8"))
    revision = payload["revisions"][0]
    assert revision["id"] == "r600-hw03"
    imported = revision["runs"][0]
    assert imported["qualification_status"] == "inconclusive"
    assert imported["firmware_version"] == "1.1"
    assert imported["route"] == "unverified"
    assert imported["capture_completeness"] == "unknown"
    assert imported["build_verification"] == "mismatch"
    assert imported["authorization_context"] == "unknown"
    assert imported["authorization_context_source"] == "archive_unverified"
    assert imported["installed_commit"] is None
    assert all(
        result["status"] == "inconclusive" for result in imported["scenarios"].values()
    )
    assert all(
        result["status"] == "inconclusive"
        for result in imported["write_capabilities"].values()
    )
    evidence = [tmp_path / item for item in imported["evidence"]]
    assert evidence and all(item.is_file() for item in evidence)
    assert source_matrix.read_bytes() == source_before

    assert import_archive(archive, apply=True, repo_root=tmp_path) == 0
    assert len(json.loads(matrix_path.read_text())["revisions"][0]["runs"]) == 1
    matrix_after_first_import = matrix_path.read_bytes()
    repackaged = _repack_archive(
        archive,
        tmp_path / "same-session-different-zip-metadata.zip",
        (2024, 1, 2, 3, 4, 6),
    )
    assert (
        hashlib.sha256(repackaged.read_bytes()).digest()
        != hashlib.sha256(archive.read_bytes()).digest()
    )
    assert (
        import_archive(
            repackaged, matrix_path=matrix_path, apply=True, repo_root=tmp_path
        )
        == 0
    )
    assert matrix_path.read_bytes() == matrix_after_first_import
    assert len(json.loads(matrix_path.read_text())["revisions"][0]["runs"]) == 1
    matrix_before_conflict = matrix_path.read_bytes()
    evidence[0].write_text("conflicting contents", encoding="utf-8")
    with pytest.raises(HAAPIError, match="Existing import evidence conflicts"):
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
    assert evidence[0].read_text(encoding="utf-8") == "conflicting contents"
    assert matrix_path.read_bytes() == matrix_before_conflict


def test_guided_tier_export_is_imported_as_unqualified_review_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hil.tiers import evaluate_tiers

    archive = _public_archive(
        tmp_path,
        guided_tier=True,
        guided_authorization_context="production",
    )
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)

    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    imported = json.loads(matrix_path.read_text(encoding="utf-8"))["revisions"][0][
        "runs"
    ][0]
    evidence_paths = [tmp_path / item for item in imported["evidence"]]
    guided_file = next(
        path for path in evidence_paths if path.name == "tier-execution.json"
    )
    public_execution = json.loads(guided_file.read_text(encoding="utf-8"))
    assert public_execution["attained_tier"] is None
    assert public_execution["qualification_status"] == "inconclusive"
    assert public_execution["steps"][0]["machine_evidence_sha256"]
    assert public_execution["steps"][0]["authorization_context"] == "production"
    assert (
        public_execution["steps"][0]["authorization_context_source"]
        == "runtime_production_authorized"
    )
    artifacts_file = next(
        path for path in evidence_paths if path.name == "tier-artifacts.json"
    )
    public_artifacts = json.loads(artifacts_file.read_text(encoding="utf-8"))
    assert public_artifacts["artifacts"][0]["content"]["kind"] == (
        "guided_step_evidence"
    )
    assert all(
        result["status"] == "inconclusive"
        for result in imported["write_capabilities"].values()
    )
    assert (
        evaluate_tiers(json.loads(matrix_path.read_text(encoding="utf-8")))["tiers"][0][
            "tier"
        ]
        == "unqualified"
    )
    assert imported["session_id"].startswith("archive-session-")
    assert "0123456789abcdef" not in imported["session_id"]


def test_guided_export_rejects_unverified_authorization_context(
    tmp_path: Path,
) -> None:
    with pytest.raises(HAAPIError, match="authorization provenance"):
        _public_archive(
            tmp_path,
            guided_tier=True,
            guided_authorization_context="unsupported",
        )


def test_import_rejects_duplicate_json_keys_without_writing(
    tmp_path: Path,
) -> None:
    archive = _public_archive(tmp_path / "source")
    tampered = tmp_path / "duplicate-device-key.zip"
    with zipfile.ZipFile(archive) as source:
        members = {name: source.read(name) for name in source.namelist()}

    session_name = "public/session.json"
    session = members[session_name].decode("utf-8")
    device_key = '"device": {'
    assert device_key in session
    session = session.replace(
        device_key,
        '"device": {"private_marker": "DO_NOT_IMPORT_PRIVATE_DATA"},\n'
        f"    {device_key}",
        1,
    )
    members[session_name] = session.encode("utf-8")

    manifest_name = "public/manifest.json"
    manifest = json.loads(members[manifest_name])
    session_record = next(
        entry for entry in manifest["files"] if entry["name"] == "session.json"
    )
    session_record["size"] = len(members[session_name])
    session_record["sha256"] = hashlib.sha256(members[session_name]).hexdigest()
    members[manifest_name] = json.dumps(manifest, sort_keys=True, indent=2).encode()
    with zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as target:
        for name, contents in members.items():
            target.writestr(name, contents)

    matrix_path = _matrix(tmp_path / "repo")
    matrix_before = matrix_path.read_bytes()
    fixture_tree = tmp_path / "repo" / "tests" / "hil" / "fixtures"
    assert not fixture_tree.exists()

    with pytest.raises(HAAPIError, match="Invalid HIL archive manifest|Malformed JSON"):
        import_archive(
            tampered, matrix_path=matrix_path, apply=True, repo_root=tmp_path / "repo"
        )

    assert matrix_path.read_bytes() == matrix_before
    assert not fixture_tree.exists()


@pytest.mark.parametrize(
    ("tamper", "expected_error"),
    [
        ("route", "HIL capture route conflicts with route observations"),
        (
            "dropped_events",
            "Complete HIL capture declares dropped events or frames",
        ),
        (
            "dropped_frames",
            "Complete HIL capture declares dropped events or frames",
        ),
    ],
)
def test_import_rejects_capture_metadata_conflicts_without_writing(
    tmp_path: Path, tamper: str, expected_error: str
) -> None:
    archive = _captured_archive(
        tmp_path / "source", "local_adapter", "1.1", "abcdef0123456789"
    )
    tampered = tmp_path / f"capture-{tamper}-conflict.zip"
    member_updates: dict[str, bytes] | None = None
    capture_updates: dict[str, dict[str, Any]]
    if tamper == "route":
        with zipfile.ZipFile(archive) as source:
            report = source.read("public/report.md")
        old_route = b"Observed GATT route: local_adapter"
        assert old_route in report
        member_updates = {
            "report.md": report.replace(
                old_route, b"Observed GATT route: active_proxy", 1
            )
        }
        capture_updates = {"capture-0001": {"route": "active_proxy"}}
    else:
        capture_updates = {"capture-0001": {"complete": True, tamper: 1}}
    _rewrite_capture_archive(
        archive,
        tampered,
        capture_updates=capture_updates,
        member_updates=member_updates,
    )

    repo_root = tmp_path / "repo"
    matrix_path = _matrix(repo_root)
    matrix_before = matrix_path.read_bytes()
    fixture_tree = repo_root / "tests" / "hil" / "fixtures"
    assert not fixture_tree.exists()
    with pytest.raises(HAAPIError, match=expected_error):
        import_archive(
            tampered, matrix_path=matrix_path, apply=True, repo_root=repo_root
        )
    assert matrix_path.read_bytes() == matrix_before
    assert not fixture_tree.exists()


def test_conflicting_run_identity_fails_before_writing_fixtures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hil import importer

    archive = _public_archive(tmp_path)
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    proposal = importer._build_proposal(archive, matrix_path, repo_root=tmp_path)
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
    conflicting_run = dict(proposal["run"])
    conflicting_run["evidence"] = []
    conflicting_run["reported_scenario_id"] = "different-run-content"
    matrix["revisions"][0]["runs"] = [conflicting_run]
    matrix_path.write_text(json.dumps(matrix, indent=2) + "\n", encoding="utf-8")
    matrix_before = matrix_path.read_bytes()

    with pytest.raises(HAAPIError, match="Source run identity conflicts"):
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
    assert matrix_path.read_bytes() == matrix_before
    assert not (tmp_path / "tests" / "hil" / "fixtures").exists()


def test_gold_shared_recovery_exports_after_intervening_setting_step(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent_run_id = "0123456789abcdef"
    child_run_id = "fedcba9876543210"
    parent_device = {
        "model": "R600",
        "hardware_version": "0.3",
        "firmware_version": "1.1",
    }
    parent_root = tmp_path / "guided-parent"
    parent_private = write_run(
        tmp_path,
        parent_root.name,
        {"schema_version": 1, "integration": {}},
        {
            "schema_version": 1,
            "run_id": parent_run_id,
            "qualification_status": "inconclusive",
            "mode": "read_only_preflight",
            "scenario_id": "read_only_snapshot",
            "started_at": "2026-11-09T12:00:00+00:00",
            "device": {
                key: _fact(value, "ha_device_registry")
                for key, value in parent_device.items()
            },
        },
    )
    child_private = write_run(
        tmp_path,
        f"tier_{child_run_id}",
        {"schema_version": 1, "integration": {}},
        {
            "run_id": child_run_id,
            "parent_tier_run_id": parent_run_id,
            "tier_step_id": "basic_reconnect",
            "requested_route": "local_adapter",
            "device": parent_device,
        },
    )
    write_scenario_progress(
        child_private,
        child_run_id,
        "recovery_reconnect",
        "a" * 64,
        [
            {
                "step_id": "baseline",
                "outcome": "pass",
                "session_generation": 1,
                "connected": True,
                "status_fresh": True,
            },
            {
                "step_id": "operator_action",
                "outcome": "pass",
                "action": "route interruption and restoration",
                "operator_confirmed": True,
            },
            {
                "step_id": "recovered_session",
                "outcome": "pass",
                "session_generation_before": 1,
                "session_generation_after": 2,
                "disconnect_observed": True,
                "connected": True,
                "status_fresh": True,
                "route_verified": True,
                "trace_complete": True,
                "fresh_status_telemetry": True,
            },
        ],
    )

    stamp = "2026-11-09T12:00:01+00:00"
    common = {
        "schema_version": 2,
        "run_id": child_run_id,
        "scenario_id": "recovery_reconnect",
        "layer": "gatt_api",
        "session_generation": 1,
        "observed_route": "local_adapter",
    }
    route_proof = {
        "backend_kind": "bluez",
        "evidence": "bluez_device_path",
        "adapter_id": "hci0",
    }
    events = [
        {
            **common,
            "seq": 1,
            "utc": stamp,
            "elapsed_ms": 0.0,
            "event": "route_observed",
            **route_proof,
        },
        {
            **common,
            "seq": 2,
            "utc": stamp,
            "elapsed_ms": 1.0,
            "event": "notification_received",
        },
    ]
    trace = {
        "schema_version": 2,
        "capture_scope": "runtime_entry",
        "capture_id": f"capture-{child_run_id}",
        "run_id": child_run_id,
        "scenario_id": "recovery_reconnect",
        "requested_route": "local_adapter",
        "capture_layer": "gatt_api_not_rf",
        "private_raw_bytes": True,
        "has_gatt_frames": True,
        "closed": True,
        "expired": False,
        "termination_reason": "requested_stop",
        "qualification_allowed": False,
        "observed_route": "local_adapter",
        "complete": True,
        "dropped_events": 0,
        "dropped_frames": 0,
        "event_count": len(events),
        "frame_count": 1,
        "events": events,
        "frames": [
            {
                **events[1],
                "direction": "rx",
                "command_type": "unknown",
                "frame_validation": "unvalidated_chunk",
                "hex": "aa55",
            }
        ],
        "route_observations": [
            {
                "session_generation": 1,
                "seq": 1,
                "utc": stamp,
                "elapsed_ms": 0.0,
                "observed_route": "local_adapter",
                **route_proof,
            }
        ],
    }
    trace_dir = child_private / "traces" / "recovery_reconnect_1"
    trace_dir.mkdir(parents=True)
    _save_private_trace(trace_dir, trace)
    checkpoint = child_private / "checkpoint.json"
    evidence_paths = [
        checkpoint,
        trace_dir / "trace.json",
    ]
    execution = {
        "schema_version": 1,
        "run_id": parent_run_id,
        "requested_tier": "gold",
        "requested_route": "local_adapter",
        "device": parent_device,
        "review_state": "pending",
        "steps": [
            {
                "step_id": "basic_reconnect",
                "scenario_id": "recovery_reconnect",
                "outcome": "pass",
                "human_review": "pending",
                "evidence_run": f"../../tier_{child_run_id}/private",
                "machine_evidence": [
                    {
                        "path": f"../../tier_{child_run_id}/private/{path.relative_to(child_private).as_posix()}",
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    }
                    for path in evidence_paths
                ],
            },
            {
                "step_id": "eco_mode_reversal",
                "scenario_id": "settings_eco_mode",
                "outcome": "blocked",
                "human_review": "pending",
            },
            {
                "step_id": "guarded_recovery",
                "scenario_id": "recovery_reconnect",
                "outcome": "shared_evidence",
                "evidence_run": f"../../tier_{child_run_id}/private",
            },
        ],
    }
    (parent_private / "tier-execution.json").write_text(json.dumps(execution))

    archive = export_archive(parent_root, confirmed=True)
    capsys.readouterr()
    verified, public, _digest = verify_public_archive(archive, include_contents=True)
    assert isinstance(verified, dict)
    assert isinstance(public, dict)
    assert verified["qualification_status"] == "inconclusive"
    tier = json.loads(public["tier-execution.json"])
    assert [step["outcome"] for step in tier["steps"]] == [
        "pass",
        "blocked",
        "shared_evidence",
    ]
    assert len(tier["steps"][0]["machine_evidence"]) == 4
    child_session_path = child_private / "session.json"
    child_session = json.loads(child_session_path.read_text())
    child_session["parent_tier_run_id"] = "1111111111111111"
    child_session_path.write_text(json.dumps(child_session))
    with pytest.raises(HAAPIError, match="child run identity"):
        build_public(parent_root)


def test_modified_contents_for_same_source_run_fail_without_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    repo_root = tmp_path / "repo"
    matrix_path = _matrix(repo_root)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", repo_root)
    first = _public_archive(tmp_path / "first")
    changed = _public_archive(tmp_path / "changed", installed_version="1.2.4")
    changed_scope = _public_archive(tmp_path / "changed-scope", firmware_version="1.2")
    assert (
        import_archive(first, matrix_path=matrix_path, apply=True, repo_root=repo_root)
        == 0
    )
    matrix_before = matrix_path.read_bytes()
    revision = json.loads(matrix_before)["revisions"][0]
    imported = revision["runs"][0]
    evidence_before = {
        path: (repo_root / path).read_bytes() for path in imported["evidence"]
    }

    with pytest.raises(
        HAAPIError, match="Source run identity conflicts with existing contents"
    ):
        import_archive(
            changed, matrix_path=matrix_path, apply=True, repo_root=repo_root
        )

    assert matrix_path.read_bytes() == matrix_before
    assert {path: (repo_root / path).read_bytes() for path in evidence_before} == (
        evidence_before
    )
    with pytest.raises(
        HAAPIError,
        match="Source run identity conflicts with existing firmware or route scope",
    ):
        import_archive(
            changed_scope,
            matrix_path=matrix_path,
            apply=True,
            repo_root=repo_root,
        )
    assert matrix_path.read_bytes() == matrix_before
    assert {path: (repo_root / path).read_bytes() for path in evidence_before} == (
        evidence_before
    )


def test_missing_source_run_id_uses_canonical_member_content_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    repo_root = tmp_path / "repo"
    matrix_path = _matrix(repo_root)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", repo_root)
    archive = _public_archive(tmp_path / "source-unavailable", source_run_id=None)
    repackaged = _repack_archive(
        archive,
        tmp_path / "source-unavailable-repacked.zip",
        (2022, 6, 8, 10, 12, 14),
    )

    assert (
        import_archive(
            archive, matrix_path=matrix_path, apply=True, repo_root=repo_root
        )
        == 0
    )
    first_matrix = matrix_path.read_bytes()
    assert (
        import_archive(
            repackaged, matrix_path=matrix_path, apply=True, repo_root=repo_root
        )
        == 0
    )
    assert matrix_path.read_bytes() == first_matrix
    runs = json.loads(first_matrix)["revisions"][0]["runs"]
    assert len(runs) == 1
    assert runs[0]["source_run_id"] is None
    assert runs[0]["content_sha256"]


def test_fixture_collision_does_not_overwrite_or_leave_partial_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hil import importer

    archive = _public_archive(tmp_path)
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    proposal = importer._build_proposal(archive, matrix_path, repo_root=tmp_path)
    destinations = list(proposal["destination_files"].items())
    first_path = destinations[0][0]
    collision_path = destinations[1][0]
    collision_path.parent.mkdir(parents=True)
    collision_path.write_bytes(b"pre-existing unrelated evidence")
    matrix_before = matrix_path.read_bytes()

    with pytest.raises(HAAPIError, match="Evidence file collision"):
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
    assert collision_path.read_bytes() == b"pre-existing unrelated evidence"
    assert not first_path.exists()
    assert matrix_path.read_bytes() == matrix_before


def test_failed_matrix_validation_rolls_back_imported_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hil import importer

    archive = _public_archive(tmp_path)
    matrix_path = _matrix(tmp_path)
    before = matrix_path.read_bytes()
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    validate_original = importer.validate_matrix
    validation_calls = 0

    def fail_after_file_writes(
        *args: Any, **kwargs: Any
    ) -> tuple[list[str], list[str]]:
        nonlocal validation_calls
        validation_calls += 1
        if validation_calls == 1:
            return validate_original(*args, **kwargs)
        return ["forced validation failure"], []

    monkeypatch.setattr(importer, "validate_matrix", fail_after_file_writes)

    with pytest.raises(HAAPIError, match="Proposed matrix is invalid"):
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
    assert matrix_path.read_bytes() == before
    assert not (tmp_path / "tests" / "hil" / "fixtures").exists()


def test_exported_captures_import_with_route_firmware_and_steps_scoped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hil.cli import main

    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    archives = [
        _captured_archive(tmp_path, "local_adapter", "1.1", "0123456789abcdef"),
        _captured_archive(tmp_path, "active_proxy", "1.2", "fedcba9876543210"),
        _captured_archive(
            tmp_path,
            ["local_adapter", "active_proxy"],
            "1.3",
            "0011223344556677",
        ),
    ]

    matrix_before = matrix_path.read_bytes()
    assert (
        main(
            [
                "import",
                str(archives[0]),
                "--matrix",
                str(matrix_path),
                "--dry-run",
            ]
        )
        == 0
    )
    assert matrix_path.read_bytes() == matrix_before
    assert not (tmp_path / "tests" / "hil" / "fixtures").exists()

    for archive in archives:
        assert (
            import_archive(
                archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path
            )
            == 0
        )

    revision = json.loads(matrix_path.read_text(encoding="utf-8"))["revisions"][0]
    imported = revision["runs"]
    assert len(imported) == 3
    assert {(run["route"], run["firmware_version"]) for run in imported} == {
        ("local_adapter", "1.1"),
        ("active_proxy", "1.2"),
        ("mixed", "1.3"),
    }
    assert len({run["run_id"] for run in imported}) == 3
    for run in imported:
        assert run["qualification_status"] == "inconclusive"
        assert run["capture_completeness"] == "complete"
        assert run["reported_scenario_id"] == "read_only_snapshot"
        assert run["reported_step_ids"] == ["route_evidence"]
        assert {Path(path).name for path in run["evidence"]} >= {
            "events.jsonl",
            "frames.jsonl",
            "manifest.json",
            "scenarios.json",
        }
        assert all((tmp_path / evidence).is_file() for evidence in run["evidence"])


def test_public_archive_members_match_pre_refactor_baseline(tmp_path: Path) -> None:
    """Keep representative public archive members byte-identical across refactors."""

    expected = {
        "capture": {
            "environment.json": "b4a8b36edc4a6e28a277bf8f010fd650418f200fb46405de0ea4993cd375c6f1",
            "events.jsonl": "8432bc46e4af4023dff74cb995f890c3160e64e9e19efadbc6ff18d2999b26cf",
            "frames.jsonl": "72bbb150eb8067515af42230ed0135a79f38a393e53868ea301f6bd84bcbed32",
            "manifest.json": "83cf0c385e5a36e951c7204f472bbcdc4b72b2d7cd05ff1d59b87ccd73039e37",
            "report.md": "7538e3d97404f5d1084517f246ceda67476218cb0225f3a2adefd7ac53094ed1",
            "scenarios.json": "b7f57d60372c6f89f7904add444d9b47e1e780c39a64c2a458b67a65f8b7c11e",
            "session.json": "7e3a6b27d7a5a4e7289469b807e5a75380bec388124b67393c948cfbba3c4212",
        },
        "guided": {
            "environment.json": "6c5a12f54265db3d46cd31a138b2586c128dc872995c29ce56a044f15b158f5f",
            "manifest.json": "1e4e63b978faa2ec6879cb12c73f35a7bd7c2ea7e17d7f083f5ce3ccd366d0c2",
            "report.md": "dcf414d6fa145eb710765326487a314d62f13edaf9e5a1b9f1abb0fdedb65542",
            "session.json": "728be4dad4f38187d6d4c32e6f18c7676b79a7ac3a0bb9c750a298b7b7545bfa",
            "tier-artifacts.json": "1651047c11a44b2133b98c3cb112c9b7097b80e29a8a8e40cd7785bcafe280ee",
            "tier-execution.json": "d78192e5701eb6f1033fb0c009c5af525b597d4e0a7b8b43d7400a1b552bb57e",
        },
    }
    archives = {
        "capture": _captured_archive(
            tmp_path / "capture", "local_adapter", "1.1", "0123456789abcdef"
        ),
        "guided": _public_archive(tmp_path / "guided", guided_tier=True),
    }
    for fixture, archive in archives.items():
        with zipfile.ZipFile(archive) as archive_file:
            actual = {
                name.removeprefix("public/"): hashlib.sha256(
                    archive_file.read(name)
                ).hexdigest()
                for name in sorted(archive_file.namelist())
            }
        assert actual == expected[fixture]


def test_archive_rejects_capture_route_conflicting_with_event_metadata(
    tmp_path: Path,
) -> None:
    archive = _captured_archive(
        tmp_path / "source", "local_adapter", "1.1", "0123456789abcdef"
    )
    with zipfile.ZipFile(archive) as source:
        members = {name: source.read(name) for name in source.namelist()}
    events = [json.loads(line) for line in members["public/events.jsonl"].splitlines()]
    assert events[0]["observed_route"] == "local_adapter"
    events[0]["observed_route"] = "active_proxy"
    members["public/events.jsonl"] = b"".join(
        (json.dumps(event, sort_keys=True) + "\n").encode() for event in events
    )
    manifest = json.loads(members["public/manifest.json"])
    event_file = next(
        item for item in manifest["files"] if item["name"] == "events.jsonl"
    )
    event_file["size"] = len(members["public/events.jsonl"])
    event_file["sha256"] = hashlib.sha256(members["public/events.jsonl"]).hexdigest()
    members["public/manifest.json"] = (
        json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    ).encode()
    tampered = tmp_path / "route-metadata-conflict.zip"
    with zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as target:
        for name, payload in members.items():
            target.writestr(name, payload)

    with pytest.raises(
        HAAPIError, match="capture route conflicts with route observations"
    ):
        verify_public_archive(tampered)


def test_higher_tier_trace_metadata_route_mismatch_fails_closed(
    tmp_path: Path,
) -> None:
    """An otherwise valid tier trace cannot contradict its event route."""
    from scripts.hil.evidence import verify_public_archive

    matrix_path = _matrix(tmp_path)
    matrix_before = matrix_path.read_bytes()

    positive = _standard_tier_suite_archive(tmp_path / "positive")
    verify_public_archive(positive)
    with zipfile.ZipFile(positive) as archive:
        artifacts = json.loads(archive.read("public/tier-artifacts.json"))
    trace = next(
        item["content"]
        for item in artifacts["artifacts"]
        if item.get("content", {}).get("kind") == "gatt_trace_metadata"
    )
    assert trace["observed_route"] == "local_adapter"
    assert {event["observed_route"] for event in trace["events"]} == {"local_adapter"}

    with pytest.raises(
        HAAPIError, match="Guided child GATT trace failed validation"
    ) as exc:
        _standard_tier_suite_archive(
            tmp_path / "metadata-mismatch", trace_metadata_route="active_proxy"
        )
    trace_paths = list(
        (tmp_path / "metadata-mismatch" / "source").glob(
            "tier_*/private/traces/action_*/trace.json"
        )
    )
    assert trace_paths
    mismatched_trace = json.loads(trace_paths[0].read_text(encoding="utf-8"))
    assert mismatched_trace["requested_route"] == "local_adapter"
    assert mismatched_trace["observed_route"] == "active_proxy"
    event_rows = [
        json.loads(line)
        for line in (trace_paths[0].parent / "events.jsonl").read_text().splitlines()
    ]
    assert {event["observed_route"] for event in event_rows} == {"local_adapter"}
    assert isinstance(exc.value.__cause__, HAAPIError)
    assert (
        str(exc.value.__cause__)
        == "Connected route summary disagrees with its evidence"
    )
    assert matrix_path.read_bytes() == matrix_before


@pytest.mark.parametrize("import_preview", [False, True], ids=["verifier", "import"])
def test_archive_digest_and_members_use_one_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, import_preview: bool
) -> None:
    from types import SimpleNamespace

    from scripts.hil import importer
    from scripts.hil._evidence import archive_io

    archive = _public_archive(tmp_path / "original")
    replacement = _public_archive(
        tmp_path / "replacement",
        source_run_id="0123456789abcdea",
        firmware_version="1.2",
    )
    original_bytes = archive.read_bytes()
    replacement_bytes = replacement.read_bytes()
    inode = archive.stat().st_ino
    expected_digest = hashlib.sha256(original_bytes).hexdigest()
    original_result = verify_public_archive(archive, include_contents=True)
    assert isinstance(original_result, tuple)
    assert verify_public_archive(replacement) != original_result[0]

    def rewrite_after_hash(data: bytes) -> Any:
        assert data == original_bytes
        digest = hashlib.sha256(data)
        archive.write_bytes(replacement_bytes)
        assert archive.stat().st_ino == inode
        return digest

    if import_preview:
        matrix_path = _matrix(tmp_path)
        matrix_before = matrix_path.read_bytes()
        expected = importer._build_proposal(archive, matrix_path, repo_root=tmp_path)
        monkeypatch.setattr(
            archive_io, "hashlib", SimpleNamespace(sha256=rewrite_after_hash)
        )
        proposal = importer._build_proposal(archive, matrix_path, repo_root=tmp_path)
        assert proposal["run"]["archive_sha256"] == expected_digest
        assert proposal["run"]["content_sha256"] == expected["run"]["content_sha256"]
        assert proposal["destination_files"] == expected["destination_files"]
        assert matrix_path.read_bytes() == matrix_before
    else:
        monkeypatch.setattr(
            archive_io, "hashlib", SimpleNamespace(sha256=rewrite_after_hash)
        )
        assert verify_public_archive(archive, include_contents=True) == (
            original_result[0],
            original_result[1],
            expected_digest,
        )
    assert archive.read_bytes() == replacement_bytes
