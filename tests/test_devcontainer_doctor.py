"""Tests for read-only devcontainer doctor output safety."""

from __future__ import annotations

import importlib
from collections.abc import Sequence
from unittest.mock import patch


doctor = importlib.import_module("scripts.devcontainer_doctor")


def test_doctor_base_mode_does_not_run_optional_credential_checks() -> None:
    """Missing optional logins must not affect base environment readiness."""
    with (
        patch.object(doctor, "_check", return_value=True) as check,
        patch.object(doctor, "_agent_checks") as agent_checks,
    ):
        assert doctor.main([]) == 0

    assert check.call_count == 11
    agent_checks.assert_not_called()


def test_doctor_agent_mode_fails_when_a_credential_prerequisite_is_missing() -> None:
    """Opt-in agent mode must fail closed when any prerequisite is absent."""
    checks: list[bool] = []

    def record_check(_label: str, ok: bool, _detail: str) -> bool:
        checks.append(ok)
        return ok

    with (
        patch.object(doctor, "_check", side_effect=record_check),
        patch.object(doctor, "_agent_checks", return_value=[False]),
        patch.object(doctor.os, "getuid", return_value=1000),
        patch.dict(
            doctor.os.environ, {"VIRTUAL_ENV": "/home/vscode/.venvs/allpowers-test"}
        ),
        patch.object(
            doctor,
            "_run",
            return_value=doctor.subprocess.CompletedProcess([], 0, "", ""),
        ),
    ):
        assert doctor.main(["--agent"]) == 1

    assert len(checks) == 11


def test_agent_diagnostics_do_not_print_command_output_or_token(
    monkeypatch, capsys
) -> None:
    """Never include raw command output, which may contain secrets, in reports."""
    secret = "ghp_example_sensitive_value"
    monkeypatch.setenv("GH_TOKEN", secret)

    def run(arguments: Sequence[str], *, stdin: str | None = None):
        del stdin
        output = secret if arguments == ("git", "branch", "--show-current") else ""
        return doctor.subprocess.CompletedProcess(arguments, 1, output, secret)

    monkeypatch.setattr(doctor, "_run", run)
    doctor._agent_checks()
    output = capsys.readouterr().out

    assert secret not in output


def test_branch_name_is_redacted_if_it_contains_a_secret(monkeypatch) -> None:
    """A surprising branch name must not reflect an environment secret."""
    monkeypatch.setenv("GH_TOKEN", "ghp_example_sensitive_value")

    assert (
        doctor._safe_branch_name("codex/ghp_example_sensitive_value\n") == "[redacted]"
    )


def test_version_parser_accepts_codex_cli_output(monkeypatch) -> None:
    """Extract the pinned release version from the standalone Codex CLI."""
    monkeypatch.setattr(
        doctor,
        "_run",
        lambda _arguments: doctor.subprocess.CompletedProcess(
            [], 0, "codex-cli 0.172.0\n", ""
        ),
    )

    assert doctor._version("codex") == "0.172.0"
