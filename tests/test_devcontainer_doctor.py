"""Tests for read-only devcontainer doctor output safety."""

from __future__ import annotations

import importlib
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import patch

import pytest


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


def _completed(arguments: Sequence[str], code: int = 0, stdout: str = ""):
    return doctor.subprocess.CompletedProcess(arguments, code, stdout, "")


def test_base_mode_checks_active_interpreter_inside_managed_environment(
    monkeypatch, tmp_path, capsys
) -> None:
    """Base readiness reflects the running interpreter, not only VIRTUAL_ENV."""
    venv = tmp_path / ".venvs" / "allpowers-test"
    executable = venv / "bin" / "python"
    executable.parent.mkdir(parents=True)
    executable.touch()
    monkeypatch.setattr(doctor.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(doctor, "_version", lambda _command: "1.2.3")
    monkeypatch.setattr(doctor.os, "getuid", lambda: 1000)
    monkeypatch.setattr(doctor.sys, "executable", str(executable))
    monkeypatch.setattr(doctor.sys, "prefix", str(venv))
    monkeypatch.setattr(doctor.sys, "base_prefix", "/usr/local")
    monkeypatch.setattr(doctor, "_agent_checks", lambda: [])
    monkeypatch.setattr(
        doctor,
        "_run",
        lambda args, **_kwargs: _completed(
            args,
            stdout="codex/test\n"
            if args == ("git", "branch", "--show-current")
            else "",
        ),
    )
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))

    assert doctor.main([]) == 0
    assert (
        "OK managed test environment: active Python is inside"
        in capsys.readouterr().out
    )

    monkeypatch.setattr(doctor.sys, "executable", "/usr/local/bin/python")
    assert doctor.main([]) == 1


def test_git_credential_readiness_requires_effective_gh_helper_and_exact_token(
    monkeypatch,
) -> None:
    """Public remote reads cannot substitute for explicit token resolution."""
    token = "test-token"

    def matching_helper(arguments: Sequence[str], *, stdin: str | None = None):
        del stdin
        if "--get-urlmatch" in arguments:
            return _completed(arguments, stdout="!gh auth git-credential\0")
        if "credential" in arguments and "fill" in arguments:
            return _completed(
                arguments,
                stdout=f"protocol=https\nhost=github.com\nusername=x\npassword={token}\n",
            )
        return _completed(arguments, 1)

    monkeypatch.setattr(doctor, "_run", matching_helper)
    assert doctor._git_credential_ready(
        "https://github.com/dedalodaelus/home-assistant-ble.git", token
    )

    monkeypatch.setattr(
        doctor,
        "_run",
        lambda arguments, **_kwargs: _completed(
            arguments,
            stdout="!credential-manager-core\0"
            if "--get-urlmatch" in arguments
            else f"username=x\npassword={token}\n",
        ),
    )
    assert not doctor._git_credential_ready(
        "https://github.com/dedalodaelus/home-assistant-ble.git", token
    )

    def missing_helper(arguments: Sequence[str], *, stdin: str | None = None):
        del stdin
        return _completed(arguments, 1)

    monkeypatch.setattr(doctor, "_run", missing_helper)
    assert not doctor._git_credential_ready(
        "https://github.com/dedalodaelus/home-assistant-ble.git", token
    )

    def wrong_token(arguments: Sequence[str], *, stdin: str | None = None):
        del stdin
        return _completed(
            arguments,
            stdout="!gh auth git-credential\0"
            if "--get-urlmatch" in arguments
            else "username=x\npassword=another-token\n",
        )

    monkeypatch.setattr(doctor, "_run", wrong_token)
    assert not doctor._git_credential_ready(
        "https://github.com/dedalodaelus/home-assistant-ble.git", token
    )


def test_allowed_signer_requires_exact_principal_and_public_key(tmp_path) -> None:
    """Match exact principal/key fields while ignoring the public-key comment."""
    selected = tmp_path / "selected.pub"
    allowed = tmp_path / "allowed_signers"
    selected.write_text("ssh-ed25519 AAAAselected comment\n", encoding="utf-8")

    allowed.write_text(
        "user@example.com ssh-ed25519 AAAAselected trailing-comment\n",
        encoding="utf-8",
    )
    assert doctor._allowed_signer_matches(selected, allowed, "user@example.com")

    allowed.write_text(
        "user@example.com.invalid ssh-ed25519 AAAAselected\n",
        encoding="utf-8",
    )
    assert not doctor._allowed_signer_matches(selected, allowed, "user@example.com")

    allowed.write_text(
        "user@example.com ssh-ed25519 AAAAwrong comment AAAAselected\n",
        encoding="utf-8",
    )
    assert not doctor._allowed_signer_matches(selected, allowed, "user@example.com")

    allowed.write_bytes(b"\xff\xfe")
    assert not doctor._allowed_signer_matches(selected, allowed, "user@example.com")


def test_agent_checks_pass_with_real_predicates_and_valid_prerequisites(
    monkeypatch, tmp_path, capsys
) -> None:
    """Agent readiness composes the Git, Codex, key, and signer predicates."""
    ssh = tmp_path / ".ssh"
    ssh.mkdir()
    selected = ssh / "allpowers-ble-signing.pub"
    selected.write_text("ssh-ed25519 AAAAselected\n", encoding="utf-8")
    allowed = ssh / "allowed-signers"
    allowed.write_text("user@example.com ssh-ed25519 AAAAselected\n", encoding="utf-8")
    monkeypatch.setattr(doctor.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(Path, "is_socket", lambda _path: True)
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/test-agent.sock")
    monkeypatch.setenv("GH_TOKEN", "test-token")

    def run(arguments: Sequence[str], *, stdin: str | None = None):
        if arguments == ("git", "remote", "get-url", "origin"):
            return _completed(
                arguments, stdout="https://github.com/example/project.git\n"
            )
        if arguments == ("git", "branch", "--show-current"):
            return _completed(arguments, stdout="codex/test\n")
        if arguments[:2] == ("gh", "api"):
            return _completed(arguments)
        if "--get-urlmatch" in arguments:
            return _completed(arguments, stdout="!gh auth git-credential\0")
        if "credential" in arguments and "fill" in arguments:
            return _completed(arguments, stdout="username=x\npassword=test-token\n")
        if "ls-remote" in arguments:
            return _completed(arguments, stdout="HEAD\tsha\n")
        if arguments[-1:] == ("--version",):
            return _completed(arguments, stdout="1.2.3\n")
        if arguments == ("codex", "login", "status"):
            return _completed(arguments)
        if arguments == ("ssh-add", "-L"):
            return _completed(arguments, stdout="ssh-ed25519 AAAAselected test\n")
        if arguments == ("ssh-keygen", "-lf", str(selected)) or arguments == (
            "ssh-keygen",
            "-lf",
            "-",
        ):
            return _completed(arguments, stdout="256 SHA256:matching test (ED25519)\n")
        if arguments == ("git", "config", "--local", "--get", "gpg.format"):
            return _completed(arguments, stdout="ssh\n")
        if arguments == ("git", "config", "--local", "--get", "commit.gpgsign"):
            return _completed(arguments, stdout="true\n")
        if arguments == ("git", "config", "--local", "--get", "user.signingkey"):
            return _completed(arguments, stdout=f"{selected}\n")
        if arguments == (
            "git",
            "config",
            "--local",
            "--get",
            "gpg.ssh.allowedSignersFile",
        ):
            return _completed(arguments, stdout=f"{allowed}\n")
        if arguments == ("git", "config", "--local", "--get", "user.email"):
            return _completed(arguments, stdout="user@example.com\n")
        return _completed(arguments, 1)

    monkeypatch.setattr(doctor, "_run", run)
    assert all(doctor._agent_checks())
    assert "MISSING" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("identities", "expected_agent", "expected_selected"),
    [
        ("", False, False),
        ("ssh-ed25519 AAAAwrongey test\n", True, False),
        (
            "ssh-ed25519 AAAAselected test\nssh-ed25519 AAAAextra test\n",
            False,
            False,
        ),
    ],
)
def test_agent_signing_identity_rejects_missing_wrong_or_multiple_keys(
    monkeypatch,
    tmp_path,
    identities: str,
    expected_agent: bool,
    expected_selected: bool,
) -> None:
    """The selected signing key must be the sole identity in the forwarded agent."""
    ssh = tmp_path / ".ssh"
    ssh.mkdir()
    selected = ssh / "allpowers-ble-signing.pub"
    selected.write_text("ssh-ed25519 AAAAselected\n", encoding="utf-8")
    monkeypatch.setattr(doctor.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(Path, "is_socket", lambda _path: True)
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/test-agent.sock")
    identity_result = _completed(("ssh-add", "-L"), stdout=identities)
    monkeypatch.setattr(
        doctor,
        "_run",
        lambda arguments, **_kwargs: (
            identity_result
            if arguments == ("ssh-add", "-L")
            else _completed(arguments, 1)
        ),
    )

    checks = doctor._agent_checks()
    assert checks[6] is expected_agent
    assert checks[7] is expected_selected


def test_agent_readiness_rejects_public_anonymous_read_without_token_or_gh_helper(
    monkeypatch, capsys
) -> None:
    """An anonymously readable public origin is not authenticated readiness."""
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert _completed(("git", "ls-remote", "origin", "HEAD")).returncode == 0

    def run(arguments: Sequence[str], *, stdin: str | None = None):
        del stdin
        if arguments == ("git", "remote", "get-url", "origin"):
            return _completed(
                arguments, stdout="https://github.com/example/public.git\n"
            )
        if arguments == ("git", "branch", "--show-current"):
            return _completed(arguments, stdout="codex/test\n")
        if arguments[:2] == ("gh", "api"):
            return _completed(arguments, 1)
        if arguments[:3] == ("git", "config", "--null"):
            return _completed(arguments, 1)
        if "--version" in arguments:
            return _completed(arguments, stdout="1.2.3\n")
        if arguments == ("codex", "login", "status"):
            return _completed(arguments, 1)
        return _completed(arguments, 1)

    monkeypatch.setattr(doctor, "_run", run)
    checks = doctor._agent_checks()
    output = capsys.readouterr().out

    assert checks[2] is False
    assert checks[3] is False
    assert "MISSING GitHub read access" in output
    assert "MISSING GitHub HTTPS credential readiness" in output
