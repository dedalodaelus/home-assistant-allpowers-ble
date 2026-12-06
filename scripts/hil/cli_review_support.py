"""Extracted HIL CLI implementation helpers."""

from __future__ import annotations

from . import cli_common as _common
from .cli_preflight import _shell_join, _shell_quote


def _current_feature_branch(
    repo_root: _common.Path,
    *,
    run_git: _common.Callable[..., _common.Any] = _common.run_git_process,
) -> str | None:
    """Return a current safe branch name from a clean checkout, if available."""
    try:
        branch_output = run_git(
            ["branch", "--show-current"],
            cwd=repo_root,
            text=True,
            check=True,
            timeout=3,
        ).stdout
        if not isinstance(branch_output, str):
            return None
        branch = branch_output.strip()
        status = run_git(
            ["status", "--porcelain"],
            cwd=repo_root,
            text=True,
            check=True,
            timeout=3,
        ).stdout
    except OSError, _common.subprocess.SubprocessError:
        return None
    if not isinstance(branch, str) or branch in {"", "devel", "main"} or status.strip():
        return None
    return branch


def _review_checkout_safe(
    repo_root: _common.Path, matrix_path: _common.Path, evidence_paths: list[str]
) -> bool:
    """Allow review writes only on a topic branch without unrelated changes."""
    try:
        allowed = {matrix_path.resolve().relative_to(repo_root.resolve()).as_posix()}
        if any(not isinstance(path, str) for path in evidence_paths):
            return False
        allowed.update(evidence_paths)
        branch_output = _common.run_git_process(
            ["branch", "--show-current"],
            cwd=repo_root,
            text=True,
            check=True,
            timeout=3,
        ).stdout
        if not isinstance(branch_output, str):
            _common.present("Cannot prepare a PR handoff from this checkout.")
            return False
        branch = branch_output.strip()
        status = _common.run_git_process(
            ["status", "--porcelain=v1", "--untracked-files=all", "-z"],
            cwd=repo_root,
            check=True,
            timeout=3,
            text=False,
        ).stdout
    except OSError, _common.subprocess.SubprocessError, ValueError:
        return False
    if branch in {"", "devel", "main"}:
        return False
    changed_paths: set[str] = set()
    if not isinstance(status, bytes):
        return False
    records = status.split(b"\0")
    index = 0
    while index < len(records):
        record = records[index]
        index += 1
        if not record:
            continue
        if len(record) < 4 or record[2:3] != b" ":
            return False
        status_code = record[:2]
        changed_paths.add(record[3:].decode("utf-8", errors="surrogateescape"))
        if b"R" in status_code or b"C" in status_code:
            if index >= len(records) or not records[index]:
                return False
            changed_paths.add(records[index].decode("utf-8", errors="surrogateescape"))
            index += 1
    return changed_paths <= allowed


def _review_evidence_paths(matrix_path: _common.Path, run_id: str) -> list[str] | None:
    """Load matrix-referenced public paths after finding one target run."""
    try:
        matrix = _common.json.loads(matrix_path.read_text(encoding="utf-8"))
    except OSError, UnicodeError, _common.json.JSONDecodeError:
        return None
    return _matrix_evidence_paths(matrix, run_id)


def _matrix_evidence_paths(matrix: _common.Any, run_id: str) -> list[str] | None:
    """Return only the target run's referenced evidence paths."""
    if not isinstance(matrix, dict) or not isinstance(matrix.get("revisions"), list):
        return None
    runs: list[tuple[dict[str, _common.Any], dict[str, _common.Any]]] = []
    for revision in matrix["revisions"]:
        if not isinstance(revision, dict) or not isinstance(revision.get("runs"), list):
            return None
        if any(not isinstance(run, dict) for run in revision["runs"]):
            return None
        runs.extend((revision, run) for run in revision["runs"])
    matches = [(revision, run) for revision, run in runs if run.get("run_id") == run_id]
    if len(matches) != 1:
        return None
    revision, run = matches[0]
    revision_id = revision.get("id")
    if (
        not isinstance(revision_id, str)
        or _common.re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", revision_id) is None
        or _common.re.fullmatch(r"archive-[a-f0-9]{64}", run_id) is None
    ):
        return None
    expected_run_dir = (
        _common.PurePosixPath("tests/hil/fixtures") / revision_id / "runs" / run_id
    )
    evidence = run.get("evidence")
    if (
        not isinstance(evidence, list)
        or not evidence
        or any(not isinstance(path, str) for path in evidence)
    ):
        return None
    paths: list[str] = [path for path in evidence if isinstance(path, str)]
    feature_contracts = revision.get("feature_contract", {})
    if not isinstance(feature_contracts, dict):
        return None
    for contract in feature_contracts.values():
        if not isinstance(contract, dict):
            return None
        references = contract.get("evidence", [])
        if not isinstance(references, list) or any(
            not isinstance(path, str) for path in references
        ):
            return None
        paths.extend(
            reference
            for reference in references
            if _common.PurePosixPath(reference).is_relative_to(expected_run_dir)
        )
    for section in (
        "bronze_evidence",
        "write_capabilities",
        "scenarios",
        "feature_presence",
    ):
        rows = run.get(section, {})
        if not isinstance(rows, dict):
            return None
        for record in rows.values():
            if not isinstance(record, dict):
                return None
            references = record.get("evidence", [])
            if not isinstance(references, list) or any(
                not isinstance(path, str) for path in references
            ):
                return None
            paths.extend(references)
    for reference in paths:
        relative = _common.PurePosixPath(reference)
        if (
            "\\" in reference
            or relative.is_absolute()
            or any(part in {"", ".", ".."} for part in relative.parts)
            or not relative.is_relative_to(expected_run_dir)
        ):
            return None
    return paths


def _print_import_resume_commands(
    archive_path: _common.Path,
    proposal: dict[str, _common.Any],
    *,
    repo_root: _common.Path,
    matrix_path: _common.Path,
    requested_tier: str = "bronze",
) -> None:
    """Print safe, exact offline commands to continue an exported acquisition."""
    run_id = proposal["run_id"]
    archive_path = archive_path.resolve()
    suffix = run_id.removeprefix("archive-")[-8:]
    branch = f"feat/hil-evidence-{suffix}"
    worktree = repo_root.parent / f"{repo_root.name}-hil-{suffix}"
    try:
        matrix = matrix_path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        _common.present(
            "Cannot resume safely: the qualification matrix is outside the checkout."
        )
        return
    _common.present(
        "The evidence ZIP is preserved; no tracked repository files were changed."
    )
    _common.present("Continue in a clean worktree created from origin/devel:")
    _common.present(
        "  "
        + _shell_join(
            [
                "git",
                "-C",
                repo_root,
                "worktree",
                "add",
                "-b",
                branch,
                worktree,
                "origin/devel",
            ]
        )
    )
    _common.present("  cd " + _shell_quote(worktree))
    _common.present(
        "  "
        + _shell_join(
            [
                "python",
                "-m",
                "scripts.hil",
                "import",
                archive_path,
                "--matrix",
                matrix,
                "--dry-run",
            ]
        )
    )
    _common.present(
        "  "
        + _shell_join(
            [
                "python",
                "-m",
                "scripts.hil",
                "import",
                archive_path,
                "--matrix",
                matrix,
                "--apply",
            ]
        )
    )
    matrix_path = _common.Path(matrix)
    if requested_tier in {"silver", "gold"}:
        _common.present("  " + _review_resume_command(matrix_path, run_id))
        _common.present(
            "  "
            + _review_resume_command(
                matrix_path, run_id, requested_tier, archive_path=archive_path
            )
        )
    else:
        _common.present(
            "  "
            + _review_resume_command(matrix_path, run_id, archive_path=archive_path)
        )


def _review_resume_command(
    matrix_path: _common.Path,
    run_id: str,
    tier: str = "bronze",
    *,
    archive_path: _common.Path | None = None,
) -> str:
    command = (
        "python -m scripts.hil review --matrix "
        f"{_shell_quote(matrix_path)} --run-id {_shell_quote(run_id)} --interactive"
    )
    if tier != "bronze":
        command += " --tier " + _shell_quote(tier)
    if archive_path is not None:
        command += " --archive " + _shell_quote(archive_path.resolve())
    return command


def _print_offline_review_resume(
    matrix_path: _common.Path,
    run_id: str,
    *,
    requested_tier: str,
    pending_tier: str,
    archive_path: _common.Path | None = None,
) -> None:
    """Print the ordered commands needed to finish an imported review offline."""
    tiers = [pending_tier]
    if pending_tier == "bronze" and requested_tier in {"silver", "gold"}:
        tiers.append(requested_tier)
    _common.present("To continue the offline review, run these commands in order:")
    for index, tier in enumerate(tiers):
        _common.present(
            "  "
            + _review_resume_command(
                matrix_path,
                run_id,
                tier,
                archive_path=(archive_path if index == len(tiers) - 1 else None),
            )
        )


def _verified_review_stage_paths(
    matrix: dict[str, _common.Any],
    matrix_path: _common.Path,
    repo_root: _common.Path,
    *,
    revision_id: str,
    run_id: str,
    tier: str = "bronze",
) -> list[str] | None:
    """Return only existing, digest-verified public files for one reviewed run."""
    from .importer import _reject_symlink_components
    from .review import CLAIMS

    if (
        _common.re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", revision_id) is None
        or _common.re.fullmatch(r"archive-[a-f0-9]{64}", run_id) is None
    ):
        return None
    matches = [
        run
        for revision in matrix.get("revisions", [])
        if isinstance(revision, dict) and revision.get("id") == revision_id
        for run in revision.get("runs", [])
        if isinstance(run, dict) and run.get("run_id") == run_id
    ]
    if len(matches) != 1:
        return None
    run = matches[0]
    # Verify every matrix artifact for a complete qualification view, but only
    # stage the target run's artifacts with this review.
    stage_references: set[str] = set()
    digests: dict[str, str] = {}
    try:
        for matrix_revision in matrix.get("revisions", []):
            if not isinstance(matrix_revision, dict):
                return None
            matrix_revision_id = matrix_revision.get("id")
            if (
                not isinstance(matrix_revision_id, str)
                or _common.re.fullmatch(
                    r"[a-z0-9][a-z0-9._-]{0,63}", matrix_revision_id
                )
                is None
            ):
                return None
            for matrix_run in matrix_revision.get("runs", []):
                if not isinstance(matrix_run, dict):
                    return None
                matrix_run_id = matrix_run.get("run_id")
                if (
                    not isinstance(matrix_run_id, str)
                    or _common.re.fullmatch(r"archive-[a-f0-9]{64}", matrix_run_id)
                    is None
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
                        evidence_refs = (
                            item.get("evidence") if isinstance(item, dict) else None
                        )
                        if isinstance(evidence_refs, list):
                            if any(
                                not isinstance(reference, str)
                                for reference in evidence_refs
                            ):
                                return None
                            run_references.update(evidence_refs)
                expected_run_dir = (
                    _common.PurePosixPath("tests/hil/fixtures")
                    / matrix_revision_id
                    / "runs"
                    / matrix_run_id
                )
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
                    if matrix_run_id == run_id:
                        digests[reference] = _common.hashlib.sha256(
                            target.read_bytes()
                        ).hexdigest()
                if matrix_run_id == run_id:
                    stage_references.update(run_references)
            feature_contracts = matrix_revision.get("feature_contract", {})
            if not isinstance(feature_contracts, dict):
                return None
            source_runs = {
                item.get("run_id"): item
                for item in matrix_revision.get("runs", [])
                if isinstance(item, dict)
            }
            for feature, contract in feature_contracts.items():
                if (
                    not isinstance(feature, str)
                    or not isinstance(contract, dict)
                    or contract.get("status") != "excluded"
                    or contract.get("safely_disabled") is not True
                ):
                    return None
                contract_references = contract.get("evidence")
                review = contract.get("physical_review")
                reviewed_digests = (
                    review.get("evidence_sha256") if isinstance(review, dict) else None
                )
                if (
                    not isinstance(contract_references, list)
                    or len(contract_references) != 1
                    or any(not isinstance(item, str) for item in contract_references)
                    or not isinstance(review, dict)
                    or review.get("outcome") != "confirmed_pass"
                    or not isinstance(reviewed_digests, dict)
                    or set(reviewed_digests) != set(contract_references)
                ):
                    return None
                for reference in contract_references:
                    relative = _common.PurePosixPath(reference)
                    fixture_prefix = (
                        _common.PurePosixPath("tests/hil/fixtures") / matrix_revision_id
                    )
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
                        artifact.get("source_run_id")
                        if isinstance(artifact, dict)
                        else None
                    )
                    source_run = source_runs.get(source_run_id)
                    expected_source_dir = fixture_prefix / "runs" / str(source_run_id)
                    if (
                        source_run is None
                        or not isinstance(source_run_id, str)
                        or _common.re.fullmatch(r"archive-[a-f0-9]{64}", source_run_id)
                        is None
                        or not relative.is_relative_to(expected_source_dir)
                        or artifact.get("artifact_type") != "feature_contract"
                        or artifact.get("revision_id") != matrix_revision_id
                        or artifact.get("model") != matrix_revision.get("model")
                        or artifact.get("hardware_revision")
                        != matrix_revision.get("hardware_version")
                        or artifact.get("feature") != feature
                        or artifact.get("safely_disabled") is not True
                        or artifact.get("rationale") != contract.get("rationale")
                        or artifact.get("source_archive_sha256")
                        != source_run.get("archive_sha256")
                    ):
                        return None
                    if matrix_revision_id == revision_id and source_run_id == run_id:
                        digests[reference] = digest
                        stage_references.add(reference)
    except _common.HAAPIError, OSError, ValueError:
        return None

    if tier == "bronze":
        bronze = run.get("bronze_evidence")
        if not isinstance(bronze, dict) or set(bronze) != set(CLAIMS):
            return None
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
                return None
    elif tier in {"silver", "gold"}:
        controls = run.get("write_capabilities")
        scenarios = run.get("scenarios")
        if not isinstance(controls, dict) or not isinstance(scenarios, dict):
            return None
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
        if not reviewed_controls and not reviewed_scenarios:
            return None
    else:
        return None
    try:
        matrix_relative = matrix_path.relative_to(repo_root).as_posix()
        _reject_symlink_components(matrix_path, repo_root)
    except _common.HAAPIError, OSError, ValueError:
        return None
    return [matrix_relative, *sorted(stage_references)]
