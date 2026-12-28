"""Tests for Python and uv authority projections."""

from __future__ import annotations

import shutil
import tomllib
from pathlib import Path

from scripts.repository.quality.validate_toolchain_authority import (
    validate_toolchain_authority,
)

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = (
    ".github/workflows/ci.yml",
    ".github/workflows/hil-qualification.yml",
    ".github/workflows/pytest-benchmark.yml",
    ".github/workflows/quality-audit.yml",
    ".github/workflows/prepare-ha-upgrade.yml",
    ".github/workflows/reconcile-ha-advisories.yml",
    ".github/workflows/release.yml",
    ".github/workflows/merge-gate.yml",
)


def _copy_contract(root: Path, destination: Path) -> Path:
    for relative in (
        ".devcontainer/Dockerfile",
        "pyproject.toml",
        ".python-version",
        *WORKFLOWS,
    ):
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / relative, target)
    return destination


def _errors(root: Path) -> list[str]:
    errors: list[str] = []
    validate_toolchain_authority(errors, root=root)
    return errors


def test_current_authorities_and_workflow_consumers_are_valid(tmp_path: Path) -> None:
    root = _copy_contract(ROOT, tmp_path)

    assert _errors(root) == []


def test_equivalent_python_version_spellings_are_normalized(tmp_path: Path) -> None:
    root = _copy_contract(ROOT, tmp_path)
    (root / ".python-version").write_text("3.15.0\n", encoding="utf-8")
    docker = root / ".devcontainer/Dockerfile"
    docker.write_text(
        docker.read_text(encoding="utf-8").replace(
            "python:3.14-slim", "python:3.15.1-slim"
        ),
        encoding="utf-8",
    )
    project = root / "pyproject.toml"
    project.write_text(
        project.read_text(encoding="utf-8")
        .replace('target-version = "py314"', 'target-version = "py315"')
        .replace('python_version = "3.14"', 'python_version = "3.15.0"')
        .replace('py-version = "3.14"', 'py-version = "3.15"'),
        encoding="utf-8",
    )

    assert _errors(root) == []


def test_authoritative_python_change_rejects_stale_projections(tmp_path: Path) -> None:
    root = _copy_contract(ROOT, tmp_path)
    (root / ".python-version").write_text("3.15\n", encoding="utf-8")

    errors = _errors(root)

    assert any("Dev Container Python" in error for error in errors)
    assert any("Ruff Python target" in error for error in errors)
    assert any("Mypy Python target" in error for error in errors)
    assert any("Pylint Python target" in error for error in errors)


def test_candidate_audit_files_cannot_change_trusted_tool_selection(
    tmp_path: Path,
) -> None:
    root = _copy_contract(ROOT, tmp_path / "checkout")
    candidate = root / "audit-source"
    candidate.mkdir()
    (candidate / ".python-version").write_text("9.9\n", encoding="utf-8")
    (candidate / "pyproject.toml").write_text('[tool.uv]\nrequired-version="==9.9.9"\n')

    assert _errors(root) == []


def test_uv_authority_change_does_not_require_a_docker_projection(
    tmp_path: Path,
) -> None:
    root = _copy_contract(ROOT, tmp_path)
    project = root / "pyproject.toml"
    project_text = project.read_text(encoding="utf-8")
    required_version = tomllib.loads(project_text)["tool"]["uv"]["required-version"]
    assert isinstance(required_version, str) and required_version.startswith("==")
    version_parts = required_version.removeprefix("==").split(".")
    assert len(version_parts) == 3
    major, minor, patch = version_parts
    changed_version = f"=={int(major)}.{int(minor)}.{int(patch) + 1}"
    updated_project_text = project_text.replace(
        f'required-version = "{required_version}"',
        f'required-version = "{changed_version}"',
        1,
    )
    assert updated_project_text != project_text
    project.write_text(updated_project_text, encoding="utf-8")

    assert _errors(root) == []


def test_docker_must_read_uv_authority(tmp_path: Path) -> None:
    root = _copy_contract(ROOT, tmp_path)
    docker = root / ".devcontainer/Dockerfile"
    docker.write_text(
        docker.read_text(encoding="utf-8").replace(
            "python /tmp/uv-build/uv_requirement.py /tmp/uv-build/pyproject.toml",
            "printf uv==0.13.5",
        ),
        encoding="utf-8",
    )

    assert any("Dev Container must read" in error for error in _errors(root))
