"""Runtime helpers for selected validation commands and their evidence."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def append_paths(
    command: tuple[str, ...], paths: tuple[str, ...]
) -> tuple[str, ...] | None:
    """Append paths only when a planned command does not already contain them."""
    if not paths:
        return None
    return command if any(path in command for path in paths) else (*command, *paths)


def actionlint_command(
    command: tuple[str, ...], changed_paths: tuple[str, ...], *, root: Path
) -> tuple[str, ...] | int | None:
    """Verify the Dockerfile-pinned Actionlint release and select workflows."""
    paths = tuple(
        path
        for path in changed_paths
        if path.startswith(".github/workflows/")
        and path.endswith((".yml", ".yaml"))
        and (root / path).is_file()
    )
    if not paths:
        return None
    try:
        expected = pinned_actionlint_version(root)
        version = subprocess.run(
            ("actionlint", "--version"),
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError:
        print("required tool unavailable: actionlint", file=sys.stderr)
        return 127
    except (OSError, ValueError) as error:
        print(f"cannot verify pinned Actionlint: {error}", file=sys.stderr)
        return 1
    if version.returncode or not version.stdout.startswith(expected + "\n"):
        print(
            f"Actionlint {expected} is required by .devcontainer/Dockerfile",
            file=sys.stderr,
        )
        return 1
    return append_paths(command, paths)


def pinned_actionlint_version(root: Path) -> str:
    """Read the single Actionlint version declaration from the Dev Container."""
    dockerfile = (root / ".devcontainer/Dockerfile").read_text(encoding="utf-8")
    versions = re.findall(
        r"^ARG ACTIONLINT_VERSION=([0-9]+\.[0-9]+\.[0-9]+)$",
        dockerfile,
        re.MULTILINE,
    )
    if len(versions) != 1:
        raise ValueError("Dockerfile must declare ACTIONLINT_VERSION exactly once")
    return versions[0]


def preserve_hil_report(report_root: Path) -> Path | None:
    """Copy a HIL report out of a disposable run directory, when present."""
    if not report_root.is_dir():
        return None
    evidence_root = Path(tempfile.mkdtemp(prefix="allpowers-hil-validation-"))
    evidence_root /= "transaction-safety"
    shutil.copytree(report_root, evidence_root)
    return evidence_root
