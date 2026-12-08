"""Verification of imported review evidence paths and claims."""

from __future__ import annotations

from . import common as _common


def _verified_matrix_run_paths(
    matrix_run: dict[str, _common.Any],
    revision_id: str,
    repo_root: _common.Path,
    target_run_id: str,
) -> tuple[set[str], dict[str, str]] | None:
    from ..importer import _reject_symlink_components

    matrix_run_id = matrix_run.get("run_id")
    if (
        not isinstance(matrix_run_id, str)
        or _common.re.fullmatch(r"archive-[a-f0-9]{64}", matrix_run_id) is None
    ):
        return None
    references = matrix_run.get("evidence")
    if (
        not isinstance(references, list)
        or not references
        or any(not isinstance(item, str) for item in references)
        or len(set(references)) != len(references)
    ):
        return None
    run_references = set(references)
    for section in (
        "bronze_evidence",
        "write_capabilities",
        "scenarios",
        "feature_presence",
    ):
        rows = matrix_run.get(section)
        if not isinstance(rows, dict):
            continue
        for item in rows.values():
            evidence_refs = item.get("evidence") if isinstance(item, dict) else None
            if not isinstance(evidence_refs, list):
                continue
            if any(not isinstance(reference, str) for reference in evidence_refs):
                return None
            run_references.update(evidence_refs)
    expected_run_dir = (
        _common.PurePosixPath("tests/hil/fixtures")
        / revision_id
        / "runs"
        / matrix_run_id
    )
    digests = {}
    for reference in run_references:
        relative = _common.PurePosixPath(reference)
        if (
            "\\" in reference
            or relative.is_absolute()
            or any(part in {"", ".", ".."} for part in relative.parts)
            or not relative.is_relative_to(expected_run_dir)
        ):
            return None
        target = repo_root.joinpath(*relative.parts)
        _reject_symlink_components(target, repo_root)
        metadata = target.lstat()
        if not _common.stat.S_ISREG(metadata.st_mode):
            return None
        if matrix_run_id == target_run_id:
            digests[reference] = _common.hashlib.sha256(target.read_bytes()).hexdigest()
    return run_references, digests


def _verified_contract_artifact(
    feature: str,
    contract: _common.Any,
    revision: dict[str, _common.Any],
    revision_id: str,
    repo_root: _common.Path,
    source_runs: dict[str, dict[str, _common.Any]],
) -> tuple[str, str, str] | None:
    from ..importer import _reject_symlink_components

    if (
        not isinstance(feature, str)
        or not isinstance(contract, dict)
        or contract.get("status") != "excluded"
        or contract.get("safely_disabled") is not True
    ):
        return None
    references = contract.get("evidence")
    review = contract.get("physical_review")
    reviewed_digests = (
        review.get("evidence_sha256") if isinstance(review, dict) else None
    )
    if (
        not isinstance(references, list)
        or len(references) != 1
        or any(not isinstance(item, str) for item in references)
        or not isinstance(review, dict)
        or review.get("outcome") != "confirmed_pass"
        or not isinstance(reviewed_digests, dict)
        or set(reviewed_digests) != set(references)
    ):
        return None
    reference = references[0]
    relative = _common.PurePosixPath(reference)
    fixture_prefix = _common.PurePosixPath("tests/hil/fixtures") / revision_id
    if (
        "\\" in reference
        or relative.is_absolute()
        or any(part in {"", ".", ".."} for part in relative.parts)
        or not relative.is_relative_to(fixture_prefix / "runs")
    ):
        return None
    target = repo_root.joinpath(*relative.parts)
    _reject_symlink_components(target, repo_root)
    metadata = target.lstat()
    if not _common.stat.S_ISREG(metadata.st_mode):
        return None
    content = target.read_bytes()
    digest = _common.hashlib.sha256(content).hexdigest()
    if reviewed_digests.get(reference) != digest:
        return None
    artifact = _common.json.loads(content)
    source_run_id = (
        artifact.get("source_run_id") if isinstance(artifact, dict) else None
    )
    if not isinstance(source_run_id, str) or not isinstance(artifact, dict):
        return None
    source_run = source_runs.get(source_run_id)
    expected_source_dir = fixture_prefix / "runs" / str(source_run_id)
    if (
        source_run is None
        or _common.re.fullmatch(r"archive-[a-f0-9]{64}", source_run_id) is None
        or not relative.is_relative_to(expected_source_dir)
        or artifact.get("artifact_type") != "feature_contract"
        or artifact.get("revision_id") != revision_id
        or artifact.get("model") != revision.get("model")
        or artifact.get("hardware_revision") != revision.get("hardware_version")
        or artifact.get("feature") != feature
        or artifact.get("safely_disabled") is not True
        or artifact.get("rationale") != contract.get("rationale")
        or artifact.get("source_archive_sha256") != source_run.get("archive_sha256")
    ):
        return None
    return reference, digest, source_run_id


def _verified_revision_stage_paths(
    revision: dict[str, _common.Any],
    revision_id: str,
    repo_root: _common.Path,
    target_revision_id: str,
    target_run_id: str,
) -> tuple[set[str], dict[str, str]] | None:
    if (
        not isinstance(revision_id, str)
        or _common.re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", revision_id) is None
    ):
        return None
    references_for_stage = set()
    digests = {}
    runs = revision.get("runs", [])
    if not isinstance(runs, list):
        return None
    for matrix_run in runs:
        if not isinstance(matrix_run, dict):
            return None
        result = _verified_matrix_run_paths(
            matrix_run, revision_id, repo_root, target_run_id
        )
        if result is None:
            return None
        run_references, run_digests = result
        if (
            revision_id == target_revision_id
            and matrix_run.get("run_id") == target_run_id
        ):
            references_for_stage.update(run_references)
            digests.update(run_digests)
    feature_contracts = revision.get("feature_contract", {})
    if not isinstance(feature_contracts, dict):
        return None
    source_runs: dict[str, dict[str, _common.Any]] = {}
    for item in runs:
        if isinstance(item, dict) and isinstance(item.get("run_id"), str):
            source_runs[item["run_id"]] = item
    for feature, contract in feature_contracts.items():
        verified = _verified_contract_artifact(
            feature, contract, revision, revision_id, repo_root, source_runs
        )
        if verified is None:
            return None
        reference, digest, source_run_id = verified
        if revision_id == target_revision_id and source_run_id == target_run_id:
            digests[reference] = digest
            references_for_stage.add(reference)
    return references_for_stage, digests


def _review_claims_complete(
    run: dict[str, _common.Any], tier: str, digests: dict[str, str]
) -> bool:
    from ..review import CLAIMS

    if tier == "bronze":
        bronze = run.get("bronze_evidence")
        if not isinstance(bronze, dict) or set(bronze) != set(CLAIMS):
            return False
        for claim in CLAIMS:
            item = bronze.get(claim)
            review = item.get("physical_review") if isinstance(item, dict) else None
            claim_refs = item.get("evidence") if isinstance(item, dict) else None
            if (
                not isinstance(item, dict)
                or item.get("status") != "pass"
                or not isinstance(review, dict)
                or review.get("outcome") != "confirmed_pass"
                or not isinstance(review.get("reviewed_by"), str)
                or not review["reviewed_by"].strip()
                or not isinstance(claim_refs, list)
                or not claim_refs
                or any(
                    not isinstance(reference, str) or reference not in digests
                    for reference in claim_refs
                )
                or review.get("evidence_sha256")
                != {reference: digests[reference] for reference in sorted(claim_refs)}
                or item.get("claim_artifact") not in claim_refs
            ):
                return False
        return True
    if tier not in {"silver", "gold"}:
        return False
    controls = run.get("write_capabilities")
    scenarios = run.get("scenarios")
    if not isinstance(controls, dict) or not isinstance(scenarios, dict):
        return False
    reviewed_controls = [
        item
        for item in controls.values()
        if isinstance(item, dict)
        and item.get("status") == "pass"
        and isinstance(item.get("physical_review"), dict)
    ]
    reviewed_scenarios = [
        item
        for item in scenarios.values()
        if isinstance(item, dict)
        and item.get("status") == "pass"
        and isinstance(item.get("physical_review"), dict)
    ]
    return bool(reviewed_controls or reviewed_scenarios)
