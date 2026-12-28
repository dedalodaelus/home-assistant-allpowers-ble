"""Tests for read-only devcontainer doctor output safety."""

from __future__ import annotations

import importlib
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
import pytest
from scripts.repository.ha_upgrade import sync_ha_test_deps as sync

doctor = importlib.import_module("scripts.repository.devcontainer.devcontainer_doctor")
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


def test_doctor_base_mode_does_not_run_optional_credential_checks() -> None:
    """Missing optional logins must not affect base environment readiness."""
    with (
        patch.object(doctor, "_check", return_value=True) as check,
        patch.object(doctor, "_agent_checks") as agent_checks,
    ):
        assert doctor.main([]) == 0

    assert check.call_count == 15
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

    assert len(checks) == 15


def test_doctor_uses_installed_stack_metadata_when_uv_check_passes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The real validator distinguishes healthy and incompatible stacks."""
    venv = tmp_path / ".venvs" / "allpowers-test"
    monkeypatch.setattr(doctor.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(doctor.sys, "executable", str(venv / "bin" / "python"))
    monkeypatch.setattr(doctor.sys, "prefix", str(venv))
    monkeypatch.setattr(doctor.sys, "base_prefix", "/usr/local")
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.setattr(doctor, "_version", lambda _command: "1.2.3")
    monkeypatch.setattr(
        doctor,
        "_run",
        lambda arguments, **_kwargs: _completed(
            arguments,
            stdout="test-branch\n"
            if arguments == ("git", "branch", "--show-current")
            else "",
        ),
    )

    requirements_text = sync.DEFAULT_REQUIREMENTS.read_text(encoding="utf-8")
    lines = requirements_text.splitlines()
    start, end = sync._block_bounds(lines)
    versions = {
        canonicalize_name(requirement.name): next(iter(requirement.specifier)).version
        for requirement in (
            Requirement(raw.strip())
            for raw in lines[start + 1 : end]
            if raw.strip() and not raw.lstrip().startswith("#")
        )
    }
    bleak = canonicalize_name("bleak")

    def distribution(name: str) -> SimpleNamespace:
        return SimpleNamespace(
            version=versions[canonicalize_name(name)],
            metadata={"Requires-Python": ">=3"},
        )

    def missing_legacy_fixture(name: str) -> None:
        if canonicalize_name(name) == canonicalize_name(
            sync.LEGACY_FIXTURE_DISTRIBUTION
        ):
            raise sync.metadata.PackageNotFoundError(name)
        pytest.fail(f"unexpected version lookup for {name}")

    monkeypatch.setattr(sync.metadata, "distribution", distribution)
    monkeypatch.setattr(sync.metadata, "version", missing_legacy_fixture)

    assert doctor.main([]) == 0
    healthy_output = capsys.readouterr().out
    assert "OK dependency health: uv pip check passes" in healthy_output
    assert "OK managed HA test stack" in healthy_output

    versions[bleak] = "99.0"
    assert doctor.main([]) == 1
    incompatible_output = capsys.readouterr().out
    assert "OK dependency health: uv pip check passes" in incompatible_output
    assert "MISSING managed HA test stack" in incompatible_output
    assert "expected bleak==" in incompatible_output
    assert "observed 99.0" in incompatible_output


def test_doctor_entrypoint_reports_missing_stack_checker_dependencies() -> None:
    """The standard-library doctor still reports readiness when site packages are absent."""
    result = subprocess.run(
        [sys.executable, "-S", "-m", "scripts.devcontainer_doctor"],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )

    assert result.returncode == 1
    assert "OK Python: Python 3.14" in result.stdout
    assert "MISSING managed HA test stack" in result.stdout
    assert "rerun Dev Container bootstrap" in result.stdout
    assert "Traceback" not in result.stderr


def test_agent_diagnostics_do_not_print_command_output_or_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Never include raw command output, which may contain secrets, in reports."""
    secret = "ghp_example_sensitive_value"
    monkeypatch.setenv("GH_TOKEN", secret)

    def run(arguments: Sequence[str], *, stdin: str | None = None) -> Any:
        del stdin
        output = secret if arguments == ("git", "branch", "--show-current") else ""
        return doctor.subprocess.CompletedProcess(arguments, 1, output, secret)

    monkeypatch.setattr(doctor, "_run", run)
    doctor._agent_checks()
    output = capsys.readouterr().out

    assert secret not in output


def test_branch_name_is_redacted_if_it_contains_a_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A surprising branch name must not reflect an environment secret."""
    monkeypatch.setenv("GH_TOKEN", "ghp_example_sensitive_value")

    assert (
        doctor._safe_branch_name("codex/ghp_example_sensitive_value\n") == "[redacted]"
    )


def test_version_parser_accepts_codex_cli_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Extract the pinned release version from the standalone Codex CLI."""
    monkeypatch.setattr(
        doctor,
        "_run",
        lambda _arguments: doctor.subprocess.CompletedProcess(
            [], 0, "codex-cli 0.172.0\n", ""
        ),
    )

    assert doctor._version("codex") == "0.172.0"


@pytest.mark.parametrize(
    ("command", "output", "expected"),
    (
        ("jq", "jq-1.6\n", "1.6"),
        ("jq", "jq-1.7.1\n", "1.7.1"),
        ("rg", "ripgrep 13.0.0\n", "13.0.0"),
        ("yq", "yq (https://github.com/mikefarah/yq/) version v4.55.1\n", "4.55.1"),
    ),
)
def test_version_parser_accepts_real_tool_output(
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    output: str,
    expected: str,
) -> None:
    """Extract versions from the exact output formats of supported tools."""
    monkeypatch.setattr(
        doctor,
        "_run",
        lambda _arguments: doctor.subprocess.CompletedProcess([], 0, output, ""),
    )

    assert doctor._version(command) == expected


@pytest.mark.parametrize("output", ("", "jq version unknown\n"))
def test_version_parser_rejects_missing_jq_version(
    monkeypatch: pytest.MonkeyPatch,
    output: str,
) -> None:
    """Do not report jq as present when its output has no usable version."""
    monkeypatch.setattr(
        doctor,
        "_run",
        lambda _arguments: doctor.subprocess.CompletedProcess([], 0, output, ""),
    )

    assert doctor._version("jq") is None


def test_version_parser_rejects_failed_jq_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-zero jq command must remain missing even with version-like output."""
    monkeypatch.setattr(
        doctor,
        "_run",
        lambda _arguments: doctor.subprocess.CompletedProcess([], 1, "jq-1.6\n", ""),
    )

    assert doctor._version("jq") is None


def _completed(
    arguments: Sequence[str], code: int = 0, stdout: str = ""
) -> subprocess.CompletedProcess[str]:
    return doctor.subprocess.CompletedProcess(arguments, code, stdout, "")


def test_base_mode_checks_active_interpreter_inside_managed_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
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
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Audit real Git config chains and resolve only the trusted gh executable."""
    for name in (
        "GIT_ASKPASS",
        "SSH_ASKPASS",
        "VSCODE_GIT_ASKPASS_NODE",
        "VSCODE_GIT_ASKPASS_MAIN",
        "VSCODE_GIT_ASKPASS_EXTRA_ARGS",
    ):
        monkeypatch.delenv(name, raising=False)
    git = doctor.shutil.which("git")
    assert git is not None
    token = "test-token"
    remote_url = "https://github.com/example/project.git"
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"
    home.mkdir()
    bin_dir.mkdir()
    global_config = home / ".gitconfig"
    gh = bin_dir / "gh"
    gh_calls = tmp_path / "gh-calls"
    gh.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "$GH_CALL_LOG"\n'
        'printf "username=gh-test-user\\npassword=%s\\n" "${GH_TOKEN:-}"\n',
        encoding="utf-8",
    )
    gh.chmod(0o755)
    unrelated = bin_dir / "unrelated-helper"
    unrelated_called = tmp_path / "unrelated-helper-called"
    unrelated.write_text(
        "#!/bin/sh\n"
        f"touch {unrelated_called}\n"
        'printf "username=other\\npassword=stored-credential\\n"\n',
        encoding="utf-8",
    )
    unrelated.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(home),
        "GIT_CONFIG_GLOBAL": str(global_config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GH_TOKEN": token,
        "GH_CALL_LOG": str(gh_calls),
        "GIT_TERMINAL_PROMPT": "0",
    }
    subprocess.run((git, "init", "--quiet", str(repo)), check=True, env=env)
    subprocess.run(
        (git, "-C", str(repo), "remote", "add", "origin", remote_url),
        check=True,
        env=env,
    )
    monkeypatch.setattr(
        doctor.shutil, "which", lambda command: str(gh) if command == "gh" else git
    )

    def run_git_config(*arguments: str) -> None:
        subprocess.run((git, *arguments), check=True, env=env)

    def run(arguments: Sequence[str], *, stdin: str | None = None) -> Any:
        return subprocess.run(
            arguments,
            cwd=repo,
            env=env,
            input=stdin,
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        )

    monkeypatch.setattr(doctor, "_run", run)
    github_helper_key = "credential.https://github.com.helper"
    gh_helper = f"!{gh} auth git-credential"
    run_git_config("config", "--global", "--add", github_helper_key, "")
    run_git_config("config", "--global", "--add", github_helper_key, gh_helper)

    # This is the reset + absolute executable form written by gh auth setup-git.
    assert doctor._git_credential_ready(remote_url, token)
    assert gh_calls.read_text(encoding="utf-8").splitlines() == [
        "auth git-credential get"
    ]

    # gh auth setup-git also configures the gist host with the same reset and
    # trusted absolute executable. Keep that real four-entry setup supported.
    gist_helper_key = "credential.https://gist.github.com.helper"
    run_git_config("config", "--global", "--add", gist_helper_key, "")
    run_git_config("config", "--global", "--add", gist_helper_key, gh_helper)
    assert doctor._git_credential_ready(remote_url, token)

    # A configured gist helper is accepted only when it is the same safe pair.
    run_git_config("config", "--global", "--unset-all", gist_helper_key)
    run_git_config("config", "--global", "--add", gist_helper_key, "")
    run_git_config("config", "--global", "--add", gist_helper_key, f"!{unrelated}")
    assert not doctor._git_credential_ready(remote_url, token)
    assert not unrelated_called.exists()
    run_git_config("config", "--global", "--unset-all", gist_helper_key)
    run_git_config("config", "--global", "--add", gist_helper_key, "")
    run_git_config("config", "--global", "--add", gist_helper_key, gh_helper)

    env["GH_TOKEN"] = "different-token"
    assert not doctor._git_credential_ready(remote_url, token)
    env["GH_TOKEN"] = token

    monkeypatch.setenv("GIT_ASKPASS", "/tmp/unexpected-askpass")
    assert not doctor._git_credential_ready(remote_url, token)
    monkeypatch.delenv("GIT_ASKPASS")

    env.pop("GH_TOKEN")
    assert not doctor._git_credential_ready(remote_url, "")
    env["GH_TOKEN"] = token

    # A generic earlier helper is hidden by get-urlmatch and would be invoked
    # by ordinary Git without the empty reset. Reject it without executing it.
    global_config.unlink()
    run_git_config("config", "--global", "--add", "credential.helper", f"!{unrelated}")
    run_git_config(
        "-C", str(repo), "config", "--local", "--add", github_helper_key, gh_helper
    )
    visible = subprocess.run(
        (
            git,
            "-C",
            str(repo),
            "config",
            "--get-urlmatch",
            "credential.helper",
            remote_url,
        ),
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    assert visible.stdout.strip() == gh_helper
    assert not doctor._git_credential_ready(remote_url, token)
    assert not unrelated_called.exists()


def test_allowed_signer_requires_exact_principal_and_public_key(
    tmp_path: Path,
) -> None:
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
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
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
    for name in (
        "GIT_ASKPASS",
        "SSH_ASKPASS",
        "VSCODE_GIT_ASKPASS_NODE",
        "VSCODE_GIT_ASKPASS_MAIN",
        "VSCODE_GIT_ASKPASS_EXTRA_ARGS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        doctor.shutil,
        "which",
        lambda command: "/usr/bin/gh" if command == "gh" else "/usr/bin/git",
    )
    helper = "!/usr/bin/gh auth git-credential"

    def run(arguments: Sequence[str], *, stdin: str | None = None) -> Any:
        if arguments == ("git", "remote", "get-url", "origin"):
            return _completed(
                arguments, stdout="https://github.com/example/project.git\n"
            )
        if arguments == ("git", "branch", "--show-current"):
            return _completed(arguments, stdout="codex/test\n")
        if arguments[:2] == ("gh", "api"):
            return _completed(arguments)
        if "--get-regexp" in arguments:
            key = "credential.https://github.com.helper"
            records = (
                f"global\0file:/tmp/global\0{key}\n\0"
                f"global\0file:/tmp/global\0{key}\n{helper}\0"
            )
            return _completed(arguments, stdout=records)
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
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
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
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An anonymously readable public origin is not authenticated readiness."""
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert _completed(("git", "ls-remote", "origin", "HEAD")).returncode == 0

    def run(arguments: Sequence[str], *, stdin: str | None = None) -> Any:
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
