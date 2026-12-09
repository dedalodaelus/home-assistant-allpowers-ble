"""Pinned analyzer execution and report parsing."""

from __future__ import annotations

import json
import os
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
RADON_RANKS = {"A", "B", "C", "D", "E", "F"}
ANALYSIS_POLICY: dict[str, dict[str, Any]] = {
    "radon": {
        "cc_min_rank": "C",
        "cc_max_rank": "F",
        "cc_test_min_rank": "A",
        "cc_test_max_rank": "F",
        "assertions_counted": True,
        "complexity_order": "SCORE",
        "show_complexity": True,
        "exclude_patterns": [],
        "ignore_patterns": [],
        "nested_closures_reported_separately": False,
        "mi_min_rank": "A",
        "mi_max_rank": "C",
        "multiline_strings_count_as_comments": True,
    },
    "vulture": {
        "minimum_confidence": 60,
        "sort_by_size": True,
        "exclude_patterns": [],
        "ignored_names": [],
        "ignored_decorators": [],
        "config_file": "scripts/quality_audit/vulture.toml",
    },
    "pylint": {
        "messages": list(PYLINT_MESSAGES),
        "max_branches": 15,
        "max_statements": 80,
        "min_similarity_lines": 4,
        "configuration": "/dev/null",
        "plugins": [],
        "python_version": "3.14",
        "output_format": "json",
        "reports": False,
        "score": False,
    },
}
VULTURE_CONFIG = Path(__file__).with_name("vulture.toml")


def _run(
    command: list[str], cwd: Path, *, env: dict[str, str] | None = None
) -> tuple[str, str, int, float]:
    started = time.monotonic()
    result = subprocess.run(
        command, cwd=cwd, env=env, capture_output=True, text=True, check=False
    )
    duration = time.monotonic() - started
    return result.stdout, result.stderr, result.returncode, duration


def _json_output(name: str, output: str) -> Any:
    try:
        return json.loads(output)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{name} returned invalid or missing JSON output") from error


def _radon_mapping(
    name: str,
    output: str,
    expected: set[str],
    root: Path,
    *,
    complete: bool,
    result_kind: str,
) -> dict[str, Any]:
    raw = _json_output(name, output)
    if not isinstance(raw, dict) or any(not isinstance(key, str) for key in raw):
        raise RuntimeError(f"{name} output must map source paths to results")
    results: dict[str, Any] = {}
    for path, value in raw.items():
        relative = _relative_source_path(path, root, name)
        if isinstance(value, dict) and "error" in value:
            raise RuntimeError(f"{name} failed for {relative}: {value['error']}")
        if result_kind == "complexity":
            if not isinstance(value, list) or any(
                not isinstance(block, dict)
                or not isinstance(block.get("name"), str)
                or block.get("type") not in {"class", "function", "method"}
                or block.get("rank") not in RADON_RANKS
                or not isinstance(block.get("complexity"), int)
                for block in value
            ):
                raise RuntimeError(
                    f"{name} returned malformed complexity results for {relative}"
                )
        elif (
            result_kind != "maintainability"
            or not isinstance(value, dict)
            or not isinstance(value.get("mi"), int | float)
            or value.get("rank") not in RADON_RANKS
        ):
            raise RuntimeError(f"{name} returned malformed results for {relative}")
        if relative in results:
            raise RuntimeError(f"{name} returned duplicate source path: {relative}")
        results[relative] = value
    if complete and set(results) != expected:
        raise RuntimeError(f"{name} output does not cover the full source inventory")
    if not set(results) <= expected:
        raise RuntimeError(
            f"{name} output contains unexpected or malformed source results"
        )
    return results


def _relative_source_path(path: str, root: Path, analyzer: str) -> str:
    candidate = Path(path)
    absolute = candidate if candidate.is_absolute() else root / candidate
    try:
        return absolute.resolve().relative_to(root.resolve()).as_posix()
    except ValueError as error:
        raise RuntimeError(
            f"{analyzer} returned a source path outside its inventory: {path}"
        ) from error


def _radon(root: Path, files: list[Path], policy_root: Path) -> dict[str, Any]:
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
        *(str(root / path) for path in cc_sources),
        "-x",
        "F",
        "-o",
        "SCORE",
    ]
    test_command = [
        "radon",
        "cc",
        "-s",
        "-j",
        "-x",
        "F",
        "-o",
        "SCORE",
        *(str(root / path) for path in test_sources),
    ]
    mi_command = [
        "radon",
        "mi",
        "-s",
        "-j",
        "-n",
        "A",
        "-x",
        "C",
        "-m",
        *(str(root / path) for path in cc_sources),
    ]
    environment = os.environ.copy()
    environment.pop("RADONCFG", None)
    environment["HOME"] = str(policy_root)
    cc_out, cc_err, cc_code, cc_time = _run(cc_command, policy_root, env=environment)
    test_out, test_err, test_code, test_time = _run(
        test_command, policy_root, env=environment
    )
    mi_out, mi_err, mi_code, mi_time = _run(mi_command, policy_root, env=environment)
    errors = [
        f"Radon command failed (exit {code}): {err.strip()}"
        for code, err in ((cc_code, cc_err), (test_code, test_err), (mi_code, mi_err))
        if code != 0
    ]
    if errors:
        raise RuntimeError("\n".join(errors))
    return {
        "integration_scripts": _radon_mapping(
            "Radon complexity",
            cc_out,
            owned_names,
            root,
            complete=False,
            result_kind="complexity",
        ),
        "tests": _radon_mapping(
            "Radon test complexity",
            test_out,
            test_names,
            root,
            complete=False,
            result_kind="complexity",
        ),
        "maintainability": _radon_mapping(
            "Radon maintainability",
            mi_out,
            owned_names,
            root,
            complete=True,
            result_kind="maintainability",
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


def parse_vulture_output(
    output: str, exit_code: int, root: Path
) -> list[dict[str, Any]]:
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
                "path": _relative_source_path(match.group(1), root, "Vulture"),
                "line": int(match.group(2)),
                "message": match.group(3),
                "confidence": int(match.group(4)),
            }
        )
    if exit_code == 3 and not findings:
        raise RuntimeError("Vulture reported findings status without findings")
    return findings


def _vulture(root: Path, files: list[Path], policy_root: Path) -> dict[str, Any]:
    command = [
        "vulture",
        *(str(root / path) for path in files),
        "--min-confidence",
        str(ANALYSIS_POLICY["vulture"]["minimum_confidence"]),
        "--sort-by-size",
        "--config",
        str(VULTURE_CONFIG.resolve()),
    ]
    output, error, code, duration = _run(command, policy_root)
    findings = parse_vulture_output(output, code, root)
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


def run_analyzers(root: Path, policy_root: Path) -> dict[str, Any]:
    """Run Radon, Vulture, and Pylint against one explicit source inventory."""
    if not policy_root.is_dir():
        raise ValueError(f"analyzer policy directory is missing: {policy_root}")
    if not VULTURE_CONFIG.is_file():
        raise ValueError(f"trusted Vulture policy is missing: {VULTURE_CONFIG}")
    files = source_files(root)
    radon = _radon(root, files, policy_root)
    vulture = _vulture(root, files, policy_root)
    pylint = _pylint(root, files)
    report: dict[str, Any] = {
        "source_files": [path.as_posix() for path in files],
        "source_count": len(files),
        "radon": radon,
        "vulture": vulture,
        "pylint": pylint,
        "policy": ANALYSIS_POLICY,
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
