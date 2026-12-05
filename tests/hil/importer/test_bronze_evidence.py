"""Bronze evidence proof and review boundary contracts."""

from __future__ import annotations
from scripts.hil._qualification import context as qualification_context
from datetime import UTC, datetime
import json
from pathlib import Path
import zipfile
import pytest
from scripts.hil.api import HAAPIError
from scripts.hil.evidence import verify_public_archive
from scripts.hil.importer import import_archive
from tests.hil.support.archives import _captured_archive, _matrix
from tests.hil.support.import_archive_fixtures import _rewrite_capture_archive


@pytest.mark.parametrize("packet_types", [("SettingsData",), ()])
def test_private_export_rejects_bronze_pass_without_decoded_status(
    tmp_path: Path, packet_types: tuple[str, ...]
) -> None:
    with pytest.raises(HAAPIError, match="Bronze protocol evidence binding failed"):
        _captured_archive(
            tmp_path / "source",
            "local_adapter",
            "1.1",
            "0123456789abcdef",
            bronze_reviewable=True,
            bronze_decoded_packet_types=packet_types,
            bronze_protocol_outcome="pass",
        )


@pytest.mark.parametrize("write_completion", ["missing", "write_error"])
def test_private_export_rejects_bronze_pass_without_successful_status_write(
    tmp_path: Path, write_completion: str
) -> None:
    with pytest.raises(HAAPIError, match="Bronze protocol evidence binding failed"):
        _captured_archive(
            tmp_path / "source",
            "local_adapter",
            "1.1",
            "0123456789abcdef",
            bronze_reviewable=True,
            bronze_write_completion=write_completion,
        )


def test_public_verifier_rejects_bronze_response_without_status_type(
    tmp_path: Path,
) -> None:
    archive = _captured_archive(
        tmp_path / "source",
        "local_adapter",
        "1.1",
        "0123456789abcdef",
        bronze_reviewable=True,
    )
    with zipfile.ZipFile(archive) as source:
        event_rows = [
            json.loads(line) for line in source.read("public/events.jsonl").splitlines()
        ]
    decoded = next(row for row in event_rows if row["event"] == "status_data_decoded")
    decoded["event"] = "notification_decoded"
    rewritten = _rewrite_capture_archive(
        archive,
        tmp_path / "untyped-bronze-response.zip",
        capture_updates={},
        member_updates={
            "events.jsonl": "".join(
                json.dumps(row, sort_keys=True) + "\n" for row in event_rows
            ).encode()
        },
    )
    with pytest.raises(
        HAAPIError, match="Bronze protocol evidence is not capture-bound"
    ):
        verify_public_archive(rewritten)


def test_public_verifier_rejects_bronze_response_without_write_completion(
    tmp_path: Path,
) -> None:
    archive = _captured_archive(
        tmp_path / "source",
        "local_adapter",
        "1.1",
        "0123456789abcdef",
        bronze_reviewable=True,
    )
    with zipfile.ZipFile(archive) as source:
        event_rows = [
            json.loads(line) for line in source.read("public/events.jsonl").splitlines()
        ]
    completion = next(row for row in event_rows if row["event"] == "write_ok")
    completion["event"] = "write_error"
    rewritten = _rewrite_capture_archive(
        archive,
        tmp_path / "uncompleted-bronze-write.zip",
        capture_updates={},
        member_updates={
            "events.jsonl": "".join(
                json.dumps(row, sort_keys=True) + "\n" for row in event_rows
            ).encode()
        },
    )
    with pytest.raises(
        HAAPIError, match="Bronze protocol evidence is not capture-bound"
    ):
        verify_public_archive(rewritten)


@pytest.mark.parametrize("write_completion", ["missing", "write_error"])
def test_bronze_review_stays_inconclusive_without_successful_status_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    write_completion: str,
) -> None:
    from scripts.hil.review import review_imported_run

    archive = _captured_archive(
        tmp_path / "source",
        "local_adapter",
        "1.1",
        "0123456789abcdef",
        bronze_reviewable=True,
        bronze_protocol_outcome="inconclusive",
        bronze_write_completion=write_completion,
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
    review_path = tmp_path / "uncompleted-write-review.json"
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
    assert '"tier": "unqualified"' in capsys.readouterr().out
    reviewed = json.loads(matrix_path.read_text(encoding="utf-8"))["revisions"][0][
        "runs"
    ][0]
    assert reviewed["bronze_evidence"]["protocol_probe"]["status"] == "inconclusive"
