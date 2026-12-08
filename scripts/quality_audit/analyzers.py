"""Pinned analyzer execution and report parsing."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import time
from typing import Any

from scripts.quality_audit.source import source_files

PYLINT_MESSAGES = (
    "duplicate-code",
    "unreachable",
    "too-many-branches",
    "too-many-statements",
)
PYLINT_EXPECTED_IDS = {"R0801", "W0101", "R0912", "R0915"}
PYLINT_FINDING_EXIT_BITS = 4 | 8 | 16
VULTURE_LINE = re.compile(r"^(.*?):(\d+): (.+) \((\d+)% confidence(?:, \d+ lines?)?\)$")
IGNORED_PYLINT_EXIT_BITS = 1 | 2 | 32


def _run(command: list[str], cwd: Path) -> tuple[str, str, int, float]:
    started = time.monotonic()
    result = subprocess.run(
        command, cwd=cwd, capture_output=True, text=True, check=False
    )
    duration = time.monotonic() - started
    return result.stdout, result.stderr, result.returncode, duration


def _json_output(name: str, output: str) -> Any:
    try:
        return json.loads(output)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{name} returned invalid or missing JSON output") from error


def _radon_mapping(
    name: str, output: str, expected: set[str], *, complete: bool
) -> dict[str, Any]:
    raw = _json_output(name, output)
    if not isinstance(raw, dict) or any(not isinstance(key, str) for key in raw):
        raise RuntimeError(f"{name} output must map source paths to results")
    if complete and set(raw) != expected:
        raise RuntimeError(f"{name} output does not cover the full source inventory")
    if not set(raw) <= expected or any(
        not isinstance(value, list | dict) for value in raw.values()
    ):
        raise RuntimeError(
            f"{name} output contains unexpected or malformed source results"
        )
    return raw


def _radon(root: Path, files: list[Path]) -> dict[str, Any]:
    cc_sources = [path for path in files if path.parts[0] != "tests"]
    test_sources = [path for path in files if path.parts[0] == "tests"]
    owned_names = {path.as_posix() for path in cc_sources}
    test_names = {path.as_posix() for path in test_sources}
    cc_command = [
        "radon",
        "cc",
        "-s",
        "-j",
        "-n",
        "C",
        *(str(path) for path in cc_sources),
    ]
    test_command = ["radon", "cc", "-s", "-j", *(str(path) for path in test_sources)]
    mi_command = ["radon", "mi", "-s", "-j", *(str(path) for path in cc_sources)]
    cc_out, cc_err, cc_code, cc_time = _run(cc_command, root)
    test_out, test_err, test_code, test_time = _run(test_command, root)
    mi_out, mi_err, mi_code, mi_time = _run(mi_command, root)
    errors = [
        f"Radon command failed (exit {code}): {err.strip()}"
        for code, err in ((cc_code, cc_err), (test_code, test_err), (mi_code, mi_err))
        if code != 0
    ]
    if errors:
        raise RuntimeError("\n".join(errors))
    return {
        "integration_scripts": _radon_mapping(
            "Radon complexity", cc_out, owned_names, complete=False
        ),
        "tests": _radon_mapping(
            "Radon test complexity", test_out, test_names, complete=False
        ),
        "maintainability": _radon_mapping(
            "Radon maintainability", mi_out, owned_names, complete=True
        ),
        "commands": [cc_command, test_command, mi_command],
        "exit_codes": {
            "complexity": cc_code,
            "test_complexity": test_code,
            "maintainability": mi_code,
        },
        "durations": {
            "complexity": cc_time,
            "test_complexity": test_time,
            "maintainability": mi_time,
        },
    }


def parse_vulture_output(output: str, exit_code: int) -> list[dict[str, Any]]:
    """Parse Vulture's documented location/confidence finding lines."""
    if exit_code not in {0, 3}:
        raise RuntimeError(f"Vulture execution failed with exit status {exit_code}")
    findings: list[dict[str, Any]] = []
    for line in output.splitlines():
        match = VULTURE_LINE.fullmatch(line)
        if match is None:
            raise RuntimeError(f"Vulture returned an unrecognized finding: {line!r}")
        findings.append(
            {
                "path": match.group(1),
                "line": int(match.group(2)),
                "message": match.group(3),
                "confidence": int(match.group(4)),
            }
        )
    if exit_code == 3 and not findings:
        raise RuntimeError("Vulture reported findings status without findings")
    return findings


def _vulture(root: Path, files: list[Path]) -> dict[str, Any]:
    command = [
        "vulture",
        *(str(path) for path in files),
        "--min-confidence",
        "60",
        "--sort-by-size",
    ]
    output, error, code, duration = _run(command, root)
    findings = parse_vulture_output(output, code)
    if error.strip():
        raise RuntimeError(f"Vulture wrote unexpected stderr: {error.strip()}")
    return {
        "findings": findings,
        "raw": output,
        "duration": duration,
        "command": command,
        "exit_code": code,
    }


def parse_pylint_output(output: str, exit_code: int) -> list[dict[str, Any]]:
    """Parse selected Pylint findings while rejecting execution diagnostics."""
    raw = _json_output("Pylint", output)
    if not isinstance(raw, list):
        raise RuntimeError("Pylint JSON output must be a list")
    findings: list[dict[str, Any]] = []
    for item in raw:
        if (
            not isinstance(item, dict)
            or item.get("message-id") not in PYLINT_EXPECTED_IDS
        ):
            raise RuntimeError("Pylint returned an unexpected diagnostic")
        findings.append(item)
    if exit_code & IGNORED_PYLINT_EXIT_BITS:
        raise RuntimeError(f"Pylint execution failed with exit status {exit_code}")
    if exit_code & ~PYLINT_FINDING_EXIT_BITS:
        raise RuntimeError(f"Pylint returned unknown exit status {exit_code}")
    if exit_code and not findings:
        raise RuntimeError("Pylint returned findings status without findings")
    return findings


def _pylint(root: Path, files: list[Path]) -> dict[str, Any]:
    command = [
        "pylint",
        # A checked-out audit target is analyzer input; do not execute plugins
        # or init hooks from its configuration. The report policy is explicit.
        "--rcfile=/dev/null",
        "--load-plugins=",
        "--py-version=3.14",
        "--disable=all",
        f"--enable={','.join(PYLINT_MESSAGES)}",
        "--max-branches=15",
        "--max-statements=80",
        "--min-similarity-lines=4",
        "--reports=n",
        "--score=n",
        "--output-format=json",
        *(str(path) for path in files),
    ]
    output, error, code, duration = _run(command, root)
    findings = parse_pylint_output(output, code)
    if error.strip():
        raise RuntimeError(f"Pylint wrote unexpected stderr: {error.strip()}")
    return {
        "findings": findings,
        "raw": output,
        "duration": duration,
        "command": command,
        "exit_code": code,
    }


def run_analyzers(root: Path) -> dict[str, Any]:
    """Run Radon, Vulture, and Pylint against one explicit source inventory."""
    files = source_files(root)
    radon = _radon(root, files)
    vulture = _vulture(root, files)
    pylint = _pylint(root, files)
    report: dict[str, Any] = {
        "source_files": [path.as_posix() for path in files],
        "source_count": len(files),
        "radon": radon,
        "vulture": vulture,
        "pylint": pylint,
    }
    report["commands"] = {
        "radon": radon["commands"],
        "vulture": vulture["command"],
        "pylint": pylint["command"],
    }
    report["exit_codes"] = {
        "radon": radon["exit_codes"],
        "vulture": vulture["exit_code"],
        "pylint": pylint["exit_code"],
    }
    return report
