"""Command-line interface for local and hosted structural audits."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from scripts.quality_audit.analyzers import ANALYSIS_POLICY, run_analyzers
from scripts.quality_audit.report import write_reports
from scripts.quality_audit.source import (
    SOURCE_ROOTS,
    create_baseline_worktree,
    remove_baseline_worktree,
    require_clean_worktree,
    resolve_commit,
    resolve_tree,
    source_inventory_sha256,
    worktree_is_clean,
)

ROOT = Path(__file__).resolve().parents[2]


def _resolve_remote_ref(root: Path, ref: str) -> str:
    """Fetch one validated same-repository ref and print its immutable SHA."""
    if not ref or ref.startswith("-") or "\x00" in ref:
        raise ValueError("revision must be a non-empty branch, tag, or commit SHA")
    if len(ref) in {40, 64} and all(char in "0123456789abcdefABCDEF" for char in ref):
        subprocess.run(
            ["git", "-C", str(root), "fetch", "--quiet", "--no-tags", "origin", ref],
            check=True,
            capture_output=True,
            text=True,
        )
        return resolve_commit(root, ref)

    if ref.startswith("refs/heads/"):
        candidates = [ref]
    elif ref.startswith("refs/tags/"):
        candidates = [ref]
    elif ref.startswith("branch:"):
        candidates = [f"refs/heads/{ref.removeprefix('branch:')}"]
    elif ref.startswith("tag:"):
        candidates = [f"refs/tags/{ref.removeprefix('tag:')}"]
    else:
        candidates = [f"refs/heads/{ref}", f"refs/tags/{ref}"]

    for candidate in candidates:
        valid = subprocess.run(
            ["git", "check-ref-format", candidate],
            check=False,
            capture_output=True,
            text=True,
        )
        if valid.returncode:
            continue
        fetched = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "fetch",
                "--quiet",
                "--no-tags",
                "origin",
                candidate,
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        if fetched.returncode == 0:
            return resolve_commit(root, "FETCH_HEAD")
    raise ValueError(
        f"revision is not a branch, tag, or commit in this repository: {ref!r}"
    )


def _add_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source-root", type=Path, default=ROOT)
    parser.add_argument("--audit-sha")
    baseline = parser.add_mutually_exclusive_group()
    baseline.add_argument("--baseline-root", type=Path)
    baseline.add_argument("--baseline-ref")
    parser.add_argument("--baseline-sha")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument(
        "--evidence-kind",
        choices=("local", "manual", "promotion-ci"),
        default="local",
    )


def _default_output(root: Path, sha: str) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return root / ".quality-audit" / f"{sha[:12]}-{stamp}"


def _ensure_output_is_separate(output: Path, *source_roots: Path) -> None:
    output = output.resolve()
    for source_root in source_roots:
        resolved = source_root.resolve()
        analyzed = [resolved / relative for relative in SOURCE_ROOTS]
        if any(
            output == scope or output in scope.parents or scope in output.parents
            for scope in analyzed
        ):
            raise ValueError("audit reports must not overlap an analyzed source root")
    if output.exists() and any(output.iterdir()):
        raise ValueError(f"output directory already contains files: {output}")


def _run_audit(args: argparse.Namespace) -> int:
    source_root = args.source_root.resolve()
    checkout_sha = resolve_commit(source_root, "HEAD")
    candidate_sha = args.audit_sha or checkout_sha
    if candidate_sha.lower() != checkout_sha.lower():
        raise ValueError("audited SHA does not match the checked-out source revision")
    require_clean_worktree(source_root, "candidate")
    candidate_tree = resolve_tree(source_root, candidate_sha)
    output = (args.output_dir or _default_output(ROOT, candidate_sha)).resolve()
    baseline_root: Path | None = None
    baseline_sha: str | None = None
    temporary_worktree: Path | None = None
    _ensure_output_is_separate(output, source_root)
    if args.baseline_root is not None:
        baseline_root = args.baseline_root.resolve()
        baseline_sha = args.baseline_sha or resolve_commit(baseline_root, "HEAD")
        if baseline_sha.lower() != resolve_commit(baseline_root, "HEAD").lower():
            raise ValueError(
                "baseline SHA does not match the checked-out source revision"
            )
        require_clean_worktree(baseline_root, "baseline")
        _ensure_output_is_separate(output, baseline_root)
    elif args.baseline_ref:
        temp_parent = Path(tempfile.mkdtemp(prefix="quality-audit-baseline-"))
        temporary_worktree = temp_parent / "source"
        try:
            baseline_sha = create_baseline_worktree(
                source_root, args.baseline_ref, temporary_worktree
            )
            baseline_root = temporary_worktree
            _ensure_output_is_separate(output, baseline_root)
        except Exception:
            if baseline_root is not None and baseline_root.exists():
                remove_baseline_worktree(source_root, baseline_root)
            temp_parent.rmdir()
            raise
    baseline_tree = None
    if baseline_root is not None and baseline_sha is not None:
        try:
            baseline_head = resolve_commit(baseline_root, "HEAD")
            if baseline_sha.lower() != baseline_head.lower():
                raise ValueError(
                    "baseline SHA does not match the checked-out source revision"
                )
            baseline_tree = resolve_tree(baseline_root, baseline_sha)
        except Exception:
            if temporary_worktree is not None:
                remove_baseline_worktree(source_root, temporary_worktree)
                temporary_worktree.parent.rmdir()
            raise

    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="quality-audit-policy-") as name:
            policy_root = Path(name)
            candidate = run_analyzers(source_root, policy_root)
            baseline = (
                run_analyzers(baseline_root, policy_root)
                if baseline_root is not None
                else None
            )
            require_clean_worktree(source_root, "candidate")
            if baseline_root is not None:
                require_clean_worktree(baseline_root, "baseline")
            duration = time.monotonic() - started
            write_reports(
                output,
                source_root,
                candidate_sha,
                candidate_tree,
                source_inventory_sha256(source_root),
                worktree_is_clean(source_root),
                args.evidence_kind,
                candidate,
                baseline_sha,
                baseline_tree,
                source_inventory_sha256(baseline_root) if baseline_root else None,
                worktree_is_clean(baseline_root) if baseline_root else None,
                baseline,
                duration,
                ANALYSIS_POLICY,
            )
    finally:
        if temporary_worktree is not None:
            parent = temporary_worktree.parent
            remove_baseline_worktree(source_root, temporary_worktree)
            parent.rmdir()
    print(f"Quality audit completed: {output}")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the report-only release quality audit."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_parser = subparsers.add_parser(
        "run", help="analyze a checked-out source revision"
    )
    _add_run_arguments(run_parser)
    resolve_parser = subparsers.add_parser(
        "resolve-ref", help="resolve a same-repository branch, tag, or commit SHA"
    )
    resolve_parser.add_argument("--ref", required=True)
    resolve_parser.add_argument("--repository-root", type=Path, default=ROOT)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Validate CLI inputs and report analysis/configuration failures."""
    args = _parser().parse_args(argv)
    try:
        if args.command == "resolve-ref":
            print(_resolve_remote_ref(args.repository_root.resolve(), args.ref))
            return 0
        if args.baseline_sha and args.baseline_root is None:
            raise ValueError("--baseline-sha requires --baseline-root")
        return _run_audit(args)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"Quality audit failed: {error}", file=sys.stderr)
        return 1
