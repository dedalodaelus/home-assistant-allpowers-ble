"""Bronze review, attestation, and re-review contracts."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from scripts.hil._qualification import context as qualification_context
from scripts.hil.api import HAAPIError
from scripts.hil.evidence import verify_public_archive
from scripts.hil.importer import import_archive

from tests.hil.support.archives import _captured_archive, _matrix
from tests.hil.support.import_review_fixtures import _tty


@pytest.mark.parametrize(
    ("packet_types", "protocol_outcome", "stale_rest_fallback"),
    [
        (("StatusData",), "pass", False),
        (("SettingsData",), "inconclusive", False),
        ((), "inconclusive", False),
        (("StatusData",), "pass", True),
    ],
)
def test_export_import_and_independent_bronze_review_requires_status_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    packet_types: tuple[str, ...],
    protocol_outcome: str,
    stale_rest_fallback: bool,
) -> None:
    from scripts.hil import qualification_validation as validate_hil_qualification
    from scripts.hil.review import review_imported_run

    archive = _captured_archive(
        tmp_path / "source",
        "local_adapter",
        "1.1",
        "0123456789abcdef",
        bronze_reviewable=True,
        bronze_decoded_packet_types=packet_types,
        bronze_protocol_outcome=protocol_outcome,
        stale_rest_fallback=stale_rest_fallback,
    )

    _, public_members, _ = verify_public_archive(archive, include_contents=True)
    assert isinstance(public_members, dict)
    bronze_public = json.loads(public_members["tier-bronze-read-only.json"])
    public_events = [
        json.loads(line) for line in public_members["events.jsonl"].splitlines()
    ]
    decoded_event = next(
        row
        for row in public_events
        if row["event"] in {"status_data_decoded", "notification_decoded"}
    )
    if packet_types == ("StatusData",):
        assert bronze_public["protocol_probe"] == "verified"
        assert decoded_event["event"] == "status_data_decoded"
        assert "decoded_packet_types" not in decoded_event
    else:
        assert bronze_public["protocol_probe"] == "inconclusive"
        assert decoded_event["event"] == "notification_decoded"
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    imported = json.loads(matrix_path.read_text(encoding="utf-8"))["revisions"][0][
        "runs"
    ][0]
    review_path = tmp_path / "bronze-review.json"
    review_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "assurance": "independently_reviewed",
                "archive_sha256": imported["archive_sha256"],
                "run_id": imported["run_id"],
                "reviewed_by": "independent reviewer",
                "reviewed_at": datetime.now(UTC).isoformat(),
                "claims": {
                    claim: "pass"
                    for claim in ("identity", "protocol_probe", "fresh_telemetry")
                },
            }
        ),
        encoding="utf-8",
    )
    mismatched_review = tmp_path / "mismatched-review.json"
    mismatched_review.write_text(
        json.dumps(
            json.loads(review_path.read_text(encoding="utf-8"))
            | {"archive_sha256": "0" * 64}
        ),
        encoding="utf-8",
    )
    before_review = matrix_path.read_bytes()
    with pytest.raises(HAAPIError, match="does not match"):
        review_imported_run(
            matrix_path,
            run_id=imported["run_id"],
            review_file=mismatched_review,
            apply=True,
            repo_root=tmp_path,
        )
    assert matrix_path.read_bytes() == before_review

    assert (
        review_imported_run(
            matrix_path,
            run_id=imported["run_id"],
            review_file=review_path,
            repo_root=tmp_path,
        )
        == 0
    )
    assert '"applied": false' in capsys.readouterr().out
    assert (
        json.loads(matrix_path.read_text())["revisions"][0]["runs"][0].get(
            "bronze_evidence"
        )
        is None
    )

    assert (
        review_imported_run(
            matrix_path,
            run_id=imported["run_id"],
            review_file=review_path,
            apply=True,
            repo_root=tmp_path,
        )
        == 0
    )
    review_output = capsys.readouterr().out
    assert review_output.count('"offline_regression_gate"') == 1
    reviewed = json.loads(matrix_path.read_text(encoding="utf-8"))["revisions"][0][
        "runs"
    ][0]
    expected_status = "pass" if packet_types == ("StatusData",) else "inconclusive"
    assert {
        key: value["status"] for key, value in reviewed["bronze_evidence"].items()
    } == {
        "identity": "pass",
        "protocol_probe": expected_status,
        "fresh_telemetry": "pass",
    }
    if expected_status == "pass":
        assert '"tier": "bronze"' in review_output, review_output
        if stale_rest_fallback:
            claim_path = (
                tmp_path
                / reviewed["bronze_evidence"]["fresh_telemetry"]["claim_artifact"]
            )
            claim = json.loads(claim_path.read_text(encoding="utf-8"))
            assert claim["sample_age_seconds"] == 816
            assert claim["freshness_basis"] == "capture_bound_status"
    else:
        assert '"tier": "unqualified"' in review_output
        assert '"protocol_probe": "inconclusive"' in review_output
    if expected_status == "pass":
        capture_path = (
            tmp_path / reviewed["bronze_evidence"]["protocol_probe"]["capture_evidence"]
        )
        capture_rows = [
            json.loads(line) for line in capture_path.read_text().splitlines() if line
        ]
        assert [row["session_generation"] for row in capture_rows] == [7, 7, 7]
        assert [row["event"] for row in capture_rows] == [
            "write_attempt",
            "status_data_decoded",
            "write_ok",
        ]
        assert all("physical_outcome" not in row for row in capture_rows)
    errors, _ = validate_hil_qualification.validate_matrix(
        json.loads(matrix_path.read_text()),
        matrix_path=matrix_path,
        require_pass=False,
        max_age_days=None,
    )
    assert errors == []
    reviewed_matrix = matrix_path.read_bytes()
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    assert matrix_path.read_bytes() == reviewed_matrix
    assert (
        json.loads(matrix_path.read_text())["revisions"][0]["runs"][0][
            "bronze_evidence"
        ]
        == reviewed["bronze_evidence"]
    )


def test_review_cannot_upgrade_archive_with_missing_machine_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hil.review import review_imported_run

    archive = _captured_archive(
        tmp_path / "source", "local_adapter", "1.1", "0123456789abcdef"
    )
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    imported = json.loads(matrix_path.read_text())["revisions"][0]["runs"][0]
    review_path = tmp_path / "bronze-review.json"
    review_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "assurance": "independently_reviewed",
                "archive_sha256": imported["archive_sha256"],
                "run_id": imported["run_id"],
                "reviewed_by": "independent reviewer",
                "reviewed_at": datetime.now(UTC).isoformat(),
                "claims": {
                    claim: "pass"
                    for claim in ("identity", "protocol_probe", "fresh_telemetry")
                },
            }
        ),
        encoding="utf-8",
    )
    assert (
        review_imported_run(
            matrix_path,
            run_id=imported["run_id"],
            review_file=review_path,
            apply=True,
            repo_root=tmp_path,
        )
        == 0
    )
    reviewed = json.loads(matrix_path.read_text())["revisions"][0]["runs"][0]
    assert all(
        item["status"] == "inconclusive"
        for item in reviewed["bronze_evidence"].values()
    )


@pytest.mark.parametrize(
    ("mode", "reviewer", "assurance"),
    [
        ("2", "independent reviewer", "independently_reviewed"),
        ("1", "HIL operator", "operator_attested"),
    ],
)
def test_interactive_review_imports_reviews_and_qualifies_bronze(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    reviewer: str,
    assurance: str,
) -> None:
    from scripts.hil import qualification_validation as validate_hil_qualification
    from scripts.hil.review_wizard import interactive_review
    from scripts.hil.tiers import evaluate_tiers

    archive = _captured_archive(
        tmp_path / "source",
        "local_adapter",
        "1.1",
        "0123456789abcdef",
        bronze_reviewable=True,
        bronze_decoded_packet_types=("StatusData",),
        bronze_protocol_outcome="pass",
    )
    original_archive_sha256 = hashlib.sha256(archive.read_bytes()).hexdigest()
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    run_id = json.loads(matrix_path.read_text())["revisions"][0]["runs"][0]["run_id"]

    class TTY:
        @staticmethod
        def isatty() -> bool:
            return True

    answers = [mode, reviewer, "yes"]
    if assurance == "independently_reviewed":
        answers.append("yes")
    answers.extend(["pass", "yes", "pass", "yes", "pass", "yes", "APPLY REVIEW"])
    answer_iter = iter(answers)
    monkeypatch.setattr("sys.stdin", TTY())
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answer_iter))
    from scripts.hil.review import review_imported_run as strict_review

    backend_output: list[str] = []

    def capture_backend(*args: Any, **kwargs: Any) -> int:
        result = strict_review(*args, **kwargs)
        backend_output.append(capsys.readouterr().out)
        return result

    monkeypatch.setattr(
        "scripts.hil.review_wizard.review_imported_run", capture_backend
    )
    assert interactive_review(matrix_path, run_id=run_id, repo_root=tmp_path) == 0
    reviewed = json.loads(matrix_path.read_text())
    run = reviewed["revisions"][0]["runs"][0]
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == original_archive_sha256
    assert run["review_history"][-1]["assurance"] == assurance
    assert {claim["status"] for claim in run["bronze_evidence"].values()} == {"pass"}
    assert {
        claim["physical_review"]["assurance"]
        for claim in run["bronze_evidence"].values()
    } == {assurance}
    errors, _ = validate_hil_qualification.validate_matrix(
        reviewed, matrix_path=matrix_path, require_pass=False, max_age_days=None
    )
    assert errors == []
    tier = evaluate_tiers(reviewed)["tiers"][0]
    assert tier["tier"] == "bronze"
    assert tier["assurance"]["bronze"] == assurance
    audit_files = list((tmp_path / "hil-results" / "bronze-reviews").glob("*.json"))
    assert len(audit_files) == 1
    audit = json.loads(audit_files[0].read_text())
    assert set(audit) == {
        "schema_version",
        "archive_sha256",
        "run_id",
        "reviewed_by",
        "reviewed_at",
        "assurance",
        "claims",
    }
    assert len(backend_output) == 2
    assert '"current_attained_tier": "unqualified"' in backend_output[0]
    assert '"attained_tier"' not in backend_output[0]
    assert '"attained_tier": "bronze"' in backend_output[1]


def test_legacy_bronze_review_without_assurance_stays_inconclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hil.review import review_imported_run
    from scripts.hil.tiers import evaluate_tiers

    archive = _captured_archive(
        tmp_path / "source",
        "local_adapter",
        "1.1",
        "0123456789abcdef",
        bronze_reviewable=True,
        bronze_decoded_packet_types=("StatusData",),
        bronze_protocol_outcome="pass",
    )
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    run = json.loads(matrix_path.read_text())["revisions"][0]["runs"][0]
    review_path = tmp_path / "legacy-review.json"
    review_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "archive_sha256": run["archive_sha256"],
                "run_id": run["run_id"],
                "reviewed_by": "reviewer",
                "reviewed_at": datetime.now(UTC).isoformat(),
                "claims": {
                    claim: "pass"
                    for claim in ("identity", "protocol_probe", "fresh_telemetry")
                },
            }
        ),
        encoding="utf-8",
    )
    assert (
        review_imported_run(
            matrix_path,
            run_id=run["run_id"],
            review_file=review_path,
            apply=True,
            repo_root=tmp_path,
        )
        == 0
    )
    reviewed = json.loads(matrix_path.read_text())
    result = reviewed["revisions"][0]["runs"][0]
    assert {item["status"] for item in result["bronze_evidence"].values()} == {
        "inconclusive"
    }
    assert result["review_history"][-1]["assurance"] == "unknown"
    assert evaluate_tiers(reviewed)["tiers"][0]["tier"] == "unqualified"


@pytest.mark.parametrize("review_surface", ["backend", "interactive"])
def test_existing_legacy_bronze_pass_can_be_reattested_offline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    review_surface: str,
) -> None:
    from scripts.hil import qualification_validation as validate_hil_qualification
    from scripts.hil.review import review_imported_run
    from scripts.hil.tiers import evaluate_tiers

    archive = _captured_archive(
        tmp_path / "source",
        "local_adapter",
        "1.1",
        "0123456789abcdef",
        bronze_reviewable=True,
        bronze_decoded_packet_types=("StatusData",),
        bronze_protocol_outcome="pass",
    )
    archive_sha256 = hashlib.sha256(archive.read_bytes()).hexdigest()
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    assert (
        import_archive(archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path)
        == 0
    )
    run = json.loads(matrix_path.read_text())["revisions"][0]["runs"][0]
    initial_review_path = tmp_path / "initial-independent-review.json"
    initial_review_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "assurance": "independently_reviewed",
                "archive_sha256": run["archive_sha256"],
                "run_id": run["run_id"],
                "reviewed_by": "independent reviewer",
                "reviewed_at": datetime.now(UTC).isoformat(),
                "claims": {
                    claim: "pass"
                    for claim in ("identity", "protocol_probe", "fresh_telemetry")
                },
            }
        ),
        encoding="utf-8",
    )
    assert (
        review_imported_run(
            matrix_path,
            run_id=run["run_id"],
            review_file=initial_review_path,
            apply=True,
            repo_root=tmp_path,
        )
        == 0
    )

    legacy = json.loads(matrix_path.read_text())
    legacy_run = legacy["revisions"][0]["runs"][0]
    old_physical_reviews = {}
    for claim, item in legacy_run["bronze_evidence"].items():
        physical_review = item["physical_review"]
        old_physical_reviews[claim] = json.loads(json.dumps(physical_review))
        physical_review.pop("assurance")
    legacy_run["review_history"] = []
    matrix_path.write_text(json.dumps(legacy, indent=2) + "\n", encoding="utf-8")

    strict_errors, _ = validate_hil_qualification.validate_matrix(
        legacy, matrix_path=matrix_path, require_pass=False, max_age_days=None
    )
    assert any(
        "physical_review must record valid assurance" in error
        for error in strict_errors
    )
    assert evaluate_tiers(legacy)["tiers"][0]["tier"] == "unqualified"

    if review_surface == "backend":
        operator_review = tmp_path / "operator-reattestation.json"
        operator_review.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "assurance": "operator_attested",
                    "archive_sha256": legacy_run["archive_sha256"],
                    "run_id": legacy_run["run_id"],
                    "reviewed_by": "original HIL operator",
                    "reviewed_at": datetime.now(UTC).isoformat(),
                    "claims": {
                        claim: "pass"
                        for claim in ("identity", "protocol_probe", "fresh_telemetry")
                    },
                }
            ),
            encoding="utf-8",
        )
        assert (
            review_imported_run(
                matrix_path,
                run_id=legacy_run["run_id"],
                review_file=operator_review,
                apply=True,
                repo_root=tmp_path,
            )
            == 0
        )
    else:
        from scripts.hil.review_wizard import interactive_review

        class TTY:
            @staticmethod
            def isatty() -> bool:
                return True

        answers = iter(
            [
                "1",
                "original HIL operator",
                "yes",
                "pass",
                "yes",
                "pass",
                "yes",
                "pass",
                "yes",
                "APPLY REVIEW",
            ]
        )
        monkeypatch.setattr("sys.stdin", TTY())
        monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
        assert (
            interactive_review(
                matrix_path,
                run_id=legacy_run["run_id"],
                tier="bronze",
                repo_root=tmp_path,
            )
            == 0
        )

    reviewed = json.loads(matrix_path.read_text())
    reviewed_run = reviewed["revisions"][0]["runs"][0]
    errors, _ = validate_hil_qualification.validate_matrix(
        reviewed, matrix_path=matrix_path, require_pass=False, max_age_days=None
    )
    assert errors == []
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == archive_sha256
    assert all(
        item["status"] == "pass"
        and item["physical_review"]["assurance"] == "operator_attested"
        for item in reviewed_run["bronze_evidence"].values()
    )
    history = reviewed_run["review_history"]
    legacy_history = next(
        item for item in history if item.get("assurance") == "unknown"
    )
    expected_legacy_reviews = json.loads(json.dumps(old_physical_reviews))
    for physical_review in expected_legacy_reviews.values():
        physical_review.pop("assurance")
    assert legacy_history["legacy_physical_reviews"] == expected_legacy_reviews
    assert history[-1]["assurance"] == "operator_attested"
    bronze = evaluate_tiers(reviewed)["tiers"][0]
    assert bronze["tier"] == "bronze"
    assert bronze["assurance"]["bronze"] == "operator_attested"


def test_multi_run_legacy_bronze_reviews_can_be_reattested_sequentially(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hil import qualification_validation as validate_hil_qualification
    from scripts.hil.review import review_imported_run
    from scripts.hil.review_wizard import interactive_review
    from scripts.hil.tiers import evaluate_tiers

    archives = {
        "local_adapter": _captured_archive(
            tmp_path / "local-source",
            "local_adapter",
            "1.1",
            "0123456789abcdef",
            bronze_reviewable=True,
        ),
        "active_proxy": _captured_archive(
            tmp_path / "proxy-source",
            "active_proxy",
            "1.1",
            "fedcba9876543210",
            bronze_reviewable=True,
        ),
    }
    archive_digests = {
        route: hashlib.sha256(path.read_bytes()).hexdigest()
        for route, path in archives.items()
    }
    matrix_path = _matrix(tmp_path)
    monkeypatch.setattr(qualification_context, "DEFAULT_ROOT", tmp_path)
    runs = {}
    for route, archive in archives.items():
        assert (
            import_archive(
                archive, matrix_path=matrix_path, apply=True, repo_root=tmp_path
            )
            == 0
        )
        matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
        run = next(
            item
            for revision in matrix["revisions"]
            for item in revision["runs"]
            if item["route"] == route
        )
        review_path = tmp_path / f"{route}-initial-review.json"
        reviewed_at = datetime.now(UTC).isoformat()
        reviewer = f"initial {route} reviewer"
        review_payload = {
            "schema_version": 2,
            "assurance": "independently_reviewed",
            "archive_sha256": run["archive_sha256"],
            "run_id": run["run_id"],
            "reviewed_by": reviewer,
            "reviewed_at": reviewed_at,
            "claims": {
                claim: "pass"
                for claim in ("identity", "protocol_probe", "fresh_telemetry")
            },
        }
        review_path.write_text(json.dumps(review_payload), encoding="utf-8")
        assert (
            review_imported_run(
                matrix_path,
                run_id=run["run_id"],
                review_file=review_path,
                apply=True,
                repo_root=tmp_path,
            )
            == 0
        )
        runs[route] = {
            "run_id": run["run_id"],
            "reviewed_by": reviewer,
            "reviewed_at": reviewed_at,
        }

    legacy = json.loads(matrix_path.read_text(encoding="utf-8"))
    legacy_records = {}
    legacy_audits: dict[str, tuple[Path, bytes]] = {}
    legacy_histories = {}
    audit_dir = tmp_path / "hil-results" / "bronze-reviews"
    audit_dir.mkdir(parents=True)
    for route, facts in runs.items():
        run = next(
            item
            for revision in legacy["revisions"]
            for item in revision["runs"]
            if item["run_id"] == facts["run_id"]
        )
        for item in run["bronze_evidence"].values():
            physical_review = item["physical_review"]
            physical_review.pop("assurance")
            physical_review.pop("evidence_sha256")
            physical_review["reviewer_independent_from_operator"] = True
        legacy_records[route] = json.loads(json.dumps(run["bronze_evidence"]))
        history = next(
            item for item in run["review_history"] if item.get("tier") == "bronze"
        )
        history.pop("assurance")
        history["reviewer_independent_from_operator"] = True
        legacy_histories[route] = json.loads(json.dumps(run["review_history"]))
        audit_path = audit_dir / f"{facts['run_id']}-schema-v1.json"
        audit_payload = {
            "schema_version": 1,
            "archive_sha256": run["archive_sha256"],
            "run_id": run["run_id"],
            "reviewed_by": facts["reviewed_by"],
            "reviewed_at": facts["reviewed_at"],
            "reviewer_independent_from_operator": True,
            "claims": {
                claim: "pass"
                for claim in ("identity", "protocol_probe", "fresh_telemetry")
            },
        }
        audit_path.write_text(json.dumps(audit_payload, indent=2) + "\n")
        legacy_audits[route] = (audit_path, audit_path.read_bytes())
    matrix_path.write_text(
        json.dumps(legacy, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    strict_errors, _ = validate_hil_qualification.validate_matrix(
        legacy, matrix_path=matrix_path, require_pass=False, max_age_days=None
    )
    assert any(
        "physical_review must record valid assurance" in e for e in strict_errors
    )

    from scripts.hil.cli import _isolated_run_tier

    assert all(
        _isolated_run_tier(
            legacy,
            revision_id="r600-hw03",
            run_id=facts["run_id"],
            firmware="1.1",
            route=route,
        )
        == "unqualified"
        for route, facts in runs.items()
    )
    _tty(monkeypatch)

    def reattest(route: str) -> dict[str, Any]:
        facts = runs[route]
        answers = iter(
            [
                "1",
                f"operator {route}",
                "yes",
                *(answer for _ in range(3) for answer in ("pass", "yes")),
                "APPLY REVIEW",
            ]
        )
        monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
        assert (
            interactive_review(
                matrix_path,
                run_id=facts["run_id"],
                tier="bronze",
                repo_root=tmp_path,
            )
            == 0
        )
        reviewed = json.loads(matrix_path.read_text(encoding="utf-8"))
        errors, _ = validate_hil_qualification.validate_matrix(
            reviewed, matrix_path=matrix_path, require_pass=False, max_age_days=None
        )
        assert errors == []
        assert (
            hashlib.sha256(archives[route].read_bytes()).hexdigest()
            == archive_digests[route]
        )
        for audit_path, audit_bytes in legacy_audits.values():
            assert audit_path.read_bytes() == audit_bytes
        for prior_route, prior_history in legacy_histories.items():
            current_run = next(
                item
                for revision in reviewed["revisions"]
                for item in revision["runs"]
                if item["run_id"] == runs[prior_route]["run_id"]
            )
            assert all(
                entry in current_run["review_history"] for entry in prior_history
            )
        return reviewed

    after_first = reattest("local_adapter")
    assert (
        _isolated_run_tier(
            after_first,
            revision_id="r600-hw03",
            run_id=runs["local_adapter"]["run_id"],
            firmware="1.1",
            route="local_adapter",
        )
        == "bronze"
    )
    proxy_run = next(
        item
        for revision in after_first["revisions"]
        for item in revision["runs"]
        if item["run_id"] == runs["active_proxy"]["run_id"]
    )
    assert {item["status"] for item in proxy_run["bronze_evidence"].values()} == {
        "inconclusive"
    }
    assert (
        _isolated_run_tier(
            after_first,
            revision_id="r600-hw03",
            run_id=runs["active_proxy"]["run_id"],
            firmware="1.1",
            route="active_proxy",
        )
        == "unqualified"
    )
    proxy_legacy_history = next(
        item
        for item in proxy_run["review_history"]
        if item.get("legacy_bronze_evidence")
    )
    assert proxy_legacy_history["assurance"] == "unknown"
    assert (
        proxy_legacy_history["legacy_bronze_evidence"] == legacy_records["active_proxy"]
    )
    assert {item["status"] for item in proxy_run["bronze_evidence"].values()} == {
        "inconclusive"
    }

    after_second = reattest("active_proxy")
    assert all(
        _isolated_run_tier(
            after_second,
            revision_id="r600-hw03",
            run_id=facts["run_id"],
            firmware="1.1",
            route=route,
        )
        == "bronze"
        for route, facts in runs.items()
    )
    for route, facts in runs.items():
        run = next(
            item
            for revision in after_second["revisions"]
            for item in revision["runs"]
            if item["run_id"] == facts["run_id"]
        )
        assert run["archive_sha256"] == next(
            old["archive_sha256"]
            for revision in legacy["revisions"]
            for old in revision["runs"]
            if old["run_id"] == facts["run_id"]
        )
        assert set(run["evidence"]) >= {
            path for item in legacy_records[route].values() for path in item["evidence"]
        }
    assert evaluate_tiers(after_second)["tiers"]
