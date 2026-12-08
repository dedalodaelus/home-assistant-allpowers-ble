"""Extracted HIL CLI implementation helpers."""

from __future__ import annotations

from . import common as _common
from .preflight import _shell_join, _shell_quote
from .review_verification import (
    _review_claims_complete,
    _verified_revision_stage_paths,
)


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


def _validated_run_evidence_paths(
    revision: dict[str, _common.Any],
    run: dict[str, _common.Any],
    revision_id: str,
    run_id: str,
) -> list[str] | None:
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
    paths: list[str] = list(evidence)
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
    return _validated_run_evidence_paths(revision, run, revision_id, run_id)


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
    from ..importer import _reject_symlink_components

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
    # Validate all matrix evidence, but stage paths only for this run.
    stage_references: set[str] = set()
    digests: dict[str, str] = {}
    try:
        for matrix_revision in matrix.get("revisions", []):
            if not isinstance(matrix_revision, dict):
                return None
            matrix_revision_id = matrix_revision.get("id")
            if not isinstance(matrix_revision_id, str):
                return None
            result = _verified_revision_stage_paths(
                matrix_revision,
                matrix_revision_id,
                repo_root,
                revision_id,
                run_id,
            )
            if result is None:
                return None
            revision_references, revision_digests = result
            stage_references.update(revision_references)
            digests.update(revision_digests)
    except _common.HAAPIError, OSError, ValueError:
        return None

    if not _review_claims_complete(run, tier, digests):
        return None
    try:
        matrix_relative = matrix_path.relative_to(repo_root).as_posix()
        _reject_symlink_components(matrix_path, repo_root)
    except _common.HAAPIError, OSError, ValueError:
        return None
    return [matrix_relative, *sorted(stage_references)]
