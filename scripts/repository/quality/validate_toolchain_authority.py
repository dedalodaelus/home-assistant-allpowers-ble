"""Validate Python and uv version authority and its repository projections."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import yaml

PYTHON_WORKFLOWS = {
    ".github/workflows/release.yml": "tested revision",
    ".github/workflows/ci.yml": "tested revision",
    ".github/workflows/hil-qualification.yml": "tested revision",
    ".github/workflows/pytest-benchmark.yml": "tested revision",
    ".github/workflows/quality-audit.yml": "main",
    ".github/workflows/prepare-ha-upgrade.yml": "devel",
    ".github/workflows/reconcile-ha-advisories.yml": "devel",
}
UV_WORKFLOWS = {
    ".github/workflows/release.yml",
    ".github/workflows/ci.yml",
    ".github/workflows/pytest-benchmark.yml",
    ".github/workflows/quality-audit.yml",
    ".github/workflows/prepare-ha-upgrade.yml",
}
EXPLICIT_PYTHON_WORKFLOWS = {
    ".github/workflows/merge-gate.yml",
}
EXPLICIT_BOOTSTRAP_PYTHON = (3, 14)
VERSION = re.compile(r"^(\d+)\.(\d+)(?:\.\d+)?(?:[-+].*)?$")


def _python_minor(value: Any) -> tuple[int, int] | None:
    if not isinstance(value, str):
        return None
    match = VERSION.fullmatch(value.strip())
    return (int(match[1]), int(match[2])) if match else None


def _workflow(root: Path, relative: str, errors: list[str]) -> dict[str, Any] | None:
    try:
        data = yaml.safe_load((root / relative).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        errors.append(f"cannot read toolchain workflow {relative}: {error}")
        return None
    if not isinstance(data, dict):
        errors.append(f"toolchain workflow {relative} must contain a YAML mapping")
        return None
    return data


def _steps(data: dict[str, Any]) -> list[dict[str, Any]]:
    jobs = data.get("jobs")
    if not isinstance(jobs, dict):
        return []
    return [
        step
        for job in jobs.values()
        if isinstance(job, dict) and isinstance(job.get("steps"), list)
        for step in job["steps"]
        if isinstance(step, dict)
    ]


def _checkout_ref(steps: list[dict[str, Any]]) -> str | None:
    for step in steps:
        if str(step.get("uses", "")).startswith("actions/checkout@"):
            with_block = step.get("with", {})
            return (
                str(with_block.get("ref", "tested revision"))
                if isinstance(with_block, dict)
                else "tested revision"
            )
    return None


def _step_inputs(step: dict[str, Any]) -> dict[str, Any]:
    value = step.get("with")
    return value if isinstance(value, dict) else {}


def _validate_python_workflow(
    relative: str, expected_ref: str, steps: list[dict[str, Any]], errors: list[str]
) -> None:
    setups = [
        step
        for step in steps
        if str(step.get("uses", "")).startswith("actions/setup-python@")
    ]
    if not setups or any(
        _step_inputs(step).get("python-version-file") != ".python-version"
        or "python-version" in _step_inputs(step)
        for step in setups
    ):
        errors.append(f"{relative} must select Python through .python-version")
    actual_ref = _checkout_ref(steps)
    if actual_ref is None:
        errors.append(f"{relative} must check out source before tool setup")
    elif expected_ref != "tested revision" and actual_ref != expected_ref:
        errors.append(
            f"{relative} must check out trusted {expected_ref} before tool setup"
        )
    checkout_index = next(
        (
            i
            for i, step in enumerate(steps)
            if str(step.get("uses", "")).startswith("actions/checkout@")
        ),
        -1,
    )
    setup_indexes = [
        i
        for i, step in enumerate(steps)
        if str(step.get("uses", "")).startswith("actions/setup-python@")
    ]
    if checkout_index < 0 or not setup_indexes or checkout_index > min(setup_indexes):
        errors.append(f"{relative} must check out its source before Python setup")
    if relative == ".github/workflows/quality-audit.yml":
        _validate_quality_audit_order(steps, errors)


def _validate_quality_audit_order(
    steps: list[dict[str, Any]], errors: list[str]
) -> None:
    setup_indexes = [
        i
        for i, step in enumerate(steps)
        if str(step.get("uses", "")).startswith(
            ("actions/setup-python@", "astral-sh/setup-uv@")
        )
    ]
    candidate_indexes = [
        i
        for i, step in enumerate(steps)
        if str(step.get("uses", "")).startswith("actions/checkout@")
        and _step_inputs(step).get("path") in {"audit-source", "baseline-source"}
    ]
    if (
        not candidate_indexes
        or not setup_indexes
        or max(setup_indexes) > min(candidate_indexes)
    ):
        errors.append(
            "quality-audit must select Python and uv from its trusted main workspace before candidate checkouts"
        )


def _validate_uv_workflow(
    relative: str, steps: list[dict[str, Any]], errors: list[str]
) -> None:
    setups = [
        step
        for step in steps
        if str(step.get("uses", "")).startswith("astral-sh/setup-uv@")
    ]
    if not setups or any(
        _step_inputs(step).get("version-file") != "pyproject.toml"
        or "version" in _step_inputs(step)
        for step in setups
    ):
        errors.append(f"{relative} must select uv through pyproject.toml")


def _validate_explicit_python_workflow(
    relative: str, steps: list[dict[str, Any]], errors: list[str]
) -> None:
    setups = [
        step
        for step in steps
        if str(step.get("uses", "")).startswith("actions/setup-python@")
    ]
    if (
        len(setups) != 1
        or _python_minor(_step_inputs(setups[0]).get("python-version"))
        != EXPLICIT_BOOTSTRAP_PYTHON
    ):
        errors.append(f"{relative} must retain its explicit Python 3.14 bootstrap pin")


def _validate_workflow_inputs(root: Path, errors: list[str]) -> None:
    relative_paths = set(PYTHON_WORKFLOWS) | UV_WORKFLOWS | EXPLICIT_PYTHON_WORKFLOWS
    workflows: dict[str, list[dict[str, Any]]] = {}
    for relative in relative_paths:
        data = _workflow(root, relative, errors)
        if data is not None:
            workflows[relative] = _steps(data)

    for relative, expected_ref in PYTHON_WORKFLOWS.items():
        if relative in workflows:
            _validate_python_workflow(
                relative, expected_ref, workflows[relative], errors
            )
    for relative in UV_WORKFLOWS:
        if relative in workflows:
            _validate_uv_workflow(relative, workflows[relative], errors)
    for relative in EXPLICIT_PYTHON_WORKFLOWS:
        if relative in workflows:
            _validate_explicit_python_workflow(relative, workflows[relative], errors)


def validate_toolchain_authority(errors: list[str], *, root: Path) -> None:
    """Append errors for stale Docker/lint projections or non-native workflow pins."""
    try:
        python_text = (root / ".python-version").read_text(encoding="utf-8").strip()
        with (root / "pyproject.toml").open("rb") as source:
            project = tomllib.load(source)
        docker = (root / ".devcontainer/Dockerfile").read_text(encoding="utf-8")
    except (OSError, tomllib.TOMLDecodeError) as error:
        errors.append(f"cannot read Python/uv toolchain authority: {error}")
        return

    python_minor = _python_minor(python_text)
    if python_minor is None:
        errors.append(".python-version must declare a Python major.minor version")
        return
    tool = project.get("tool", {})
    ruff = tool.get("ruff", {}).get("target-version")
    mypy = tool.get("mypy", {}).get("python_version")
    pylint = tool.get("pylint", {}).get("main", {}).get("py-version")
    projections = {
        "Ruff": ("py" + "".join(map(str, python_minor)), ruff),
        "Mypy": (".".join(map(str, python_minor)), mypy),
        "Pylint": (".".join(map(str, python_minor)), pylint),
    }
    for name, (expected, actual) in projections.items():
        normalized = actual
        if name != "Ruff":
            normalized = ".".join(map(str, _python_minor(actual) or ()))
        if normalized != expected:
            errors.append(
                f"{name} Python target must match .python-version ({expected})"
            )

    docker_python = re.search(
        r"^ARG PYTHON_BASE_IMAGE_TAG=python:(\d+\.\d+)(?:\.\d+)?-", docker, re.MULTILINE
    )
    if docker_python is None or _python_minor(docker_python[1]) != python_minor:
        errors.append("Dev Container Python base tag must match .python-version")

    required = tool.get("uv", {}).get("required-version")
    exact_uv = (
        re.fullmatch(r"==\s*(\d+\.\d+\.\d+)", required.strip())
        if isinstance(required, str)
        else None
    )
    if exact_uv is None:
        errors.append("[tool.uv].required-version must be one exact == version pin")
    if (
        "COPY pyproject.toml .devcontainer/uv_requirement.py /tmp/uv-build/"
        not in docker
        or "python /tmp/uv-build/uv_requirement.py /tmp/uv-build/pyproject.toml"
        not in docker
        or re.search(r"^ARG UV_VERSION(?:=|$)", docker, re.MULTILINE)
    ):
        errors.append("Dev Container must read its uv requirement from pyproject.toml")

    _validate_workflow_inputs(root, errors)
