"""Smoke tests for historical repository-tool command entry points."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from subprocess import CompletedProcess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def run_command(
    command: list[str], *, env: dict[str, str] | None = None
) -> CompletedProcess[str]:
    """Run a public command entry point without invoking it through Python."""
    process_env = os.environ.copy()
    process_env["PYTHONDONTWRITEBYTECODE"] = "1"
    if env:
        process_env.update(env)
    return subprocess.run(
        command,
        cwd=ROOT,
        env=process_env,
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize(
    ("script", "expected_output"),
    [
        ("build_release.py", "Build a deterministic HACS zip"),
        ("validate_repository.py", "Validate repository, HACS, translation"),
    ],
)
def test_executable_launchers_preserve_help(script: str, expected_output: str) -> None:
    """Executable launchers retain direct shell invocation and argparse help."""
    result = run_command([str(ROOT / "scripts" / script), "--help"])

    assert result.returncode == 0
    assert expected_output in result.stdout


def test_executable_version_launcher_accepts_manifest_version() -> None:
    """The executable version checker accepts the integration's current tag."""
    version = json.loads(
        (ROOT / "custom_components" / "allpowers_ble" / "manifest.json").read_text(
            encoding="utf-8"
        )
    )["version"]

    result = run_command([str(ROOT / "scripts" / "check_version.py"), version])

    assert result.returncode == 0
    assert result.stdout.strip() == f"version={version}"


def test_executable_version_launcher_rejects_mismatched_version() -> None:
    """The executable version checker reports a mismatched release tag."""
    version = json.loads(
        (ROOT / "custom_components" / "allpowers_ble" / "manifest.json").read_text(
            encoding="utf-8"
        )
    )["version"]
    mismatched_version = "0.0.0" if version != "0.0.0" else "0.0.1"

    result = run_command(
        [str(ROOT / "scripts" / "check_version.py"), mismatched_version]
    )

    assert result.returncode == 1
    assert f"does not match manifest version {version!r}" in result.stderr


def test_nested_release_scripts_run_directly_from_repository_root(
    tmp_path: Path,
) -> None:
    """Nested release scripts can import shared tooling when run as files."""
    version = json.loads(
        (ROOT / "custom_components" / "allpowers_ble" / "manifest.json").read_text(
            encoding="utf-8"
        )
    )["version"]
    archive = tmp_path / "allpowers_ble.zip"
    archive.write_bytes(b"entrypoint smoke test")
    for script, args in (
        ("check_version.py", [version]),
        (
            "validate_release_metadata.py",
            ["--tag", version, "--zip-path", str(archive)],
        ),
    ):
        result = run_command(
            [
                sys.executable,
                str(ROOT / "scripts/repository/release" / script),
                *args,
            ]
        )
        assert result.returncode == 0, result.stderr


def test_pr_body_module_launcher_forwards_success_and_failure(tmp_path: Path) -> None:
    data_path = tmp_path / "facts.json"
    output_path = tmp_path / "pr.md"
    facts = {
        "title": "docs: exercise PR body launcher",
        "issue": "#602",
        "summary": "Verify the public module launcher.",
        "safety_impact": "No protocol code changed.",
        "validation": "Ran the compatibility entrypoint test.",
        "hardware_results": "No physical hardware test was needed.",
    }
    data_path.write_text(json.dumps(facts), encoding="utf-8")

    result = run_command(
        [
            sys.executable,
            "-m",
            "scripts.generate_pr_body",
            "--data",
            str(data_path),
            "--output",
            str(output_path),
        ]
    )

    assert result.returncode == 0
    assert "PR body written to:" in result.stdout
    rendered = output_path.read_text(encoding="utf-8")
    assert "Verify the public module launcher." in rendered
    assert "pr-body:" not in rendered

    failure = run_command(
        [
            sys.executable,
            "-m",
            "scripts.generate_pr_body",
            "--data",
            str(tmp_path / "missing.json"),
            "--output",
            str(output_path),
        ]
    )

    assert failure.returncode == 2
    assert "Unable to generate PR body:" in failure.stderr


def test_historical_promotion_module_stops_on_missing_template(tmp_path: Path) -> None:
    """The old module path dispatches and fails before any remote operation."""
    missing_template = tmp_path / "missing-promotion-template.md"
    result = run_command(
        [sys.executable, "-m", "scripts.promote_devel"],
        env={"PROMOTION_TEMPLATE": str(missing_template)},
    )

    assert result.returncode == 1
    assert "Promotion preflight failed:" in result.stderr
    assert str(missing_template) in result.stderr


def test_historical_sync_module_rejects_invalid_repository_context() -> None:
    """The old module path validates context before fetching refs or using APIs."""
    result = run_command(
        [sys.executable, "-m", "scripts.sync_main_to_devel"],
        env={"GITHUB_REPOSITORY": "invalid"},
    )

    assert result.returncode == 1
    assert "Sync failed: GITHUB_REPOSITORY must be owner/repository." in result.stderr
