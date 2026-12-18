"""Check that archive validation gates CI upload and release publication."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.repository.quality.validate_workflow_contracts import (
    _validate_release_contract,
)

RELEASE_WORKFLOW = Path(".github/workflows/release.yml")


def test_release_smoke_uses_candidate_and_precedes_candidate_upload() -> None:
    workflow = yaml.safe_load(
        Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    jobs = workflow["jobs"]
    quality = jobs["quality_aggregate"]
    release = jobs["release_validation"]
    steps: list[dict[str, Any]] = release["steps"]
    assert "release_validation" in quality["needs"]
    assert "needs" not in release
    names = [step.get("name") for step in steps]
    smoke_index = names.index(
        "Smoke test installed release archive with real Home Assistant"
    )
    upload_index = names.index("Upload release candidate")
    smoke = steps[smoke_index]

    assert smoke_index > names.index("Release metadata dry-run (non-publishing)")
    assert smoke_index < upload_index
    assert "scripts/smoke_release_archive.py" in smoke["run"]
    assert "--archive dist/allpowers_ble.zip" in smoke["run"]
    assert "--checksum dist/allpowers_ble.zip.sha256" in smoke["run"]
    assert smoke.get("env", {}).get("PYTHONDONTWRITEBYTECODE") == "1"


def test_release_candidate_runs_all_validations_before_handoff() -> None:
    workflow = yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding="utf-8"))
    candidate = workflow["jobs"]["build-candidate"]
    assert candidate["permissions"] == {"contents": "read"}
    assert candidate["needs"] == "release-please"
    assert "needs.release-please.result == 'success'" in candidate["if"]
    steps = candidate["steps"]
    order = [
        next(index for index, step in enumerate(steps) if needle in step.get(key, ""))
        for key, needle in (
            ("uses", "actions/checkout@"),
            ("run", "git merge-base --is-ancestor"),
            ("run", "scripts/check_version.py"),
            ("run", "scripts/build_release.py"),
            ("run", "scripts/validate_release_metadata.py"),
            ("run", "scripts/smoke_release_archive.py"),
            ("run", "scripts/validate_repository.py --release-archive"),
            ("run", "sha256=%s"),
            ("uses", "actions/upload-artifact@"),
        )
    ]
    assert order == sorted(set(order))
    checkout, _, _, _, metadata, smoke, _, digest, upload = (
        steps[index] for index in order
    )
    assert checkout["with"] == {
        "ref": "refs/tags/${{ steps.select-tag.outputs.tag }}",
        "fetch-depth": 0,
        "persist-credentials": False,
    }
    assert "--write-checksum --verify-checksum" in metadata["run"]
    assert smoke["env"]["PYTHONDONTWRITEBYTECODE"] == "1"
    assert "--archive dist/allpowers_ble.zip" in smoke["run"]
    assert "--checksum dist/allpowers_ble.zip.sha256" in smoke["run"]
    for index in order:
        assert "if" not in steps[index]
        assert not steps[index].get("continue-on-error", False)
    assert digest["id"] == "digest"
    assert candidate["outputs"]["sha256"] == "${{ steps.digest.outputs.sha256 }}"
    assert candidate["outputs"]["commit"] == "${{ steps.revision.outputs.commit }}"
    assert candidate["outputs"]["tree"] == "${{ steps.revision.outputs.tree }}"
    assert upload["with"]["path"].splitlines() == [
        "dist/allpowers_ble.zip",
        "dist/allpowers_ble.zip.sha256",
    ]
    assert upload["with"]["if-no-files-found"] == "error"


def test_trusted_publisher_requires_successful_candidate_and_uses_its_outputs() -> None:
    workflow = yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    publishing = jobs["publish-assets"]
    assert workflow["permissions"] == {}
    assert {
        name for name, job in jobs.items() if job["permissions"]["contents"] == "write"
    } == {"release-please", "publish-assets"}
    assert "build-candidate" in publishing["needs"]
    assert (
        publishing["if"]
        == "${{ !cancelled() && needs.build-candidate.result == 'success' }}"
    )
    candidate_upload = next(
        step
        for step in jobs["build-candidate"]["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
    )
    checkout, _, download, publish, _ = publishing["steps"]
    assert checkout["with"] == {
        "ref": "${{ github.sha }}",
        "persist-credentials": False,
    }
    assert download["uses"].startswith("actions/download-artifact@")
    assert (
        download["with"]["name"]
        == candidate_upload["with"]["name"]
        == "release-candidate"
    )
    assert download["with"]["path"] == "${{ runner.temp }}/release-candidate"
    for variable, output, argument in (
        ("TAG", "tag", "tag"),
        ("SHA256", "sha256", "sha256"),
        ("COMMIT", "commit", "commit"),
    ):
        assert (
            publish["env"][variable]
            == f"${{{{ needs.build-candidate.outputs.{output} }}}}"
        )
        assert f'--{argument} "${variable}"' in publish["run"]
    assert (
        "python -m scripts.repository.release.publish_release_assets" in publish["run"]
    )
    assert "args+=(--dry-run)" in publish["run"]
    assert publish["env"]["DRY_RUN"] == (
        "${{ github.event_name == 'workflow_dispatch' && inputs.tag != '' && inputs.dry_run }}"
    )


def test_tagged_dispatch_bypasses_release_please_and_passes_tag_via_environment() -> (
    None
):
    source = RELEASE_WORKFLOW.read_text(encoding="utf-8")
    workflow = yaml.safe_load(source)
    jobs = workflow["jobs"]
    dispatch = workflow[True]["workflow_dispatch"]["inputs"]
    assert dispatch["tag"]["default"] == ""
    assert dispatch["dry_run"]["default"] is True
    assert jobs["release-please"]["if"] == "github.ref == 'refs/heads/main'"
    (release_step,) = jobs["release-please"]["steps"]
    assert (
        release_step["if"]
        == "github.event_name != 'workflow_dispatch' || inputs.tag == ''"
    )
    assert "github.ref == 'refs/heads/main'" in jobs["build-candidate"]["if"]
    assert (
        "needs.release-please.outputs.release_created == 'true'"
        in jobs["build-candidate"]["if"]
    )
    assert (
        "github.event_name == 'workflow_dispatch' && inputs.tag != ''"
        in jobs["build-candidate"]["if"]
    )
    tag_step = jobs["build-candidate"]["steps"][0]
    assert tag_step["env"] == {
        "CREATED_TAG": "${{ needs.release-please.outputs.tag_name }}",
        "REQUESTED_TAG": "${{ inputs.tag }}",
    }
    assert 'git check-ref-format "refs/tags/$TAG"' in tag_step["run"]
    for job in jobs.values():
        assert all("${{" not in step.get("run", "") for step in job["steps"])
    assert "--clobber" not in source
    assert "include-v-in-tag" not in source


@pytest.mark.parametrize(
    ("before", "after", "error"),
    [
        ("--verify-checksum", "--verify-checksum --clobber", "--clobber"),
        (
            "scripts/smoke_release_archive.py",
            "scripts/unrelated.py",
            "scripts/smoke_release_archive.py",
        ),
    ],
)
def test_release_contract_rejects_unsafe_workflow_mutations(
    before: str, after: str, error: str
) -> None:
    source = RELEASE_WORKFLOW.read_text(encoding="utf-8")
    errors: list[str] = []
    _validate_release_contract(errors, source)
    assert not errors

    _validate_release_contract(errors, source.replace(before, after))
    assert any(error in message for message in errors)
