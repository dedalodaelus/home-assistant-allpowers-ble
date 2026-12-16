"""Dependency setup contracts for the opt-in pytest benchmark."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from packaging.requirements import InvalidRequirement, Requirement


def validate_pytest_benchmark_dependencies(
    errors: list[str], workflow: str, *, root: Path
) -> None:
    """Require benchmark setup to consume the test manifest without overrides."""
    try:
        document = yaml.safe_load(workflow)
    except yaml.YAMLError as error:
        errors.append(f"pytest benchmark workflow is invalid YAML: {error}")
        return
    jobs = document.get("jobs") if isinstance(document, dict) else None
    benchmark = jobs.get("benchmark") if isinstance(jobs, dict) else None
    steps = benchmark.get("steps") if isinstance(benchmark, dict) else None
    if not isinstance(steps, list):
        errors.append("pytest benchmark must define benchmark steps")
        return

    install_commands = [
        step.get("run", "")
        for step in steps
        if isinstance(step, dict)
        and step.get("name") == "Install test dependencies"
        and isinstance(step.get("run", ""), str)
    ]
    run_commands = [
        step["run"]
        for step in steps
        if isinstance(step, dict) and isinstance(step.get("run"), str)
    ]
    if len(install_commands) != 1 or not all(
        requirement in install_commands[0]
        for requirement in ("requirements_test.txt", "requirements_hil.txt")
    ):
        errors.append(
            "pytest benchmark dependency setup must install requirements_test.txt "
            "and requirements_hil.txt"
        )

    normalized_commands = [
        re.sub(r"\\\s*\n\s*", " ", command) for command in run_commands
    ]
    override = re.compile(
        r"(?i)\b(?:uv\s+pip|python\s+-m\s+pip|pip)\s+install\b"
        r"[^\n]*pytest[-_]xdist"
    )
    if any(override.search(command) for command in normalized_commands):
        errors.append(
            "pytest benchmark must not override pytest-xdist from requirements_test.txt"
        )

    try:
        requirements = (root / "requirements_test.txt").read_text(encoding="utf-8")
    except OSError as error:
        errors.append(
            f"failed reading requirements_test.txt for pytest benchmark: {error}"
        )
        return
    xdist = []
    for raw in requirements.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("-"):
            continue
        try:
            requirement = Requirement(stripped)
        except InvalidRequirement:
            continue
        if requirement.name.lower().replace("_", "-") == "pytest-xdist":
            xdist.append(requirement)
    if len(xdist) != 1:
        errors.append(
            "requirements_test.txt must declare pytest-xdist exactly once for benchmarks"
        )
