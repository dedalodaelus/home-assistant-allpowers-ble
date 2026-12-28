"""Read-only readiness checks for the development container."""

from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path


def _run(
    arguments: Sequence[str], *, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a bounded diagnostic command without echoing its output."""
    try:
        return subprocess.run(
            arguments,
            input=stdin,
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(arguments, 127, "", type(error).__name__)


def _check(label: str, ok: bool, detail: str) -> bool:
    print(f"{'OK' if ok else 'MISSING'} {label}: {detail}")
    return ok


def _version(command: str) -> str | None:
    """Return only a semantic version, never arbitrary command output."""
    result = _run((command, "--version"))
    if result.returncode != 0:
        return None
    if command == "jq":
        match = re.search(
            r"(?<![A-Za-z0-9])jq-(\d+\.\d+(?:\.\d+)?(?:[-+][0-9A-Za-z.-]+)?)(?![A-Za-z0-9])",
            result.stdout or "",
        )
    else:
        match = re.search(
            r"(?<![A-Za-z0-9])v?(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)(?![A-Za-z0-9])",
            result.stdout or "",
        )
    return match.group(1) if match else None


def _repo_slug() -> str | None:
    result = _run(("git", "remote", "get-url", "origin"))
    if result.returncode:
        return None
    match = re.search(
        r"(?:github\.com[:/])(?P<slug>[^/\s]+/[^/\s]+?)(?:\.git)?$",
        result.stdout.strip(),
    )
    return match.group("slug") if match else None


def _gh_credential_helper() -> str | None:
    """Return the credential helper command for this installed gh executable."""
    executable = shutil.which("gh")
    if not executable:
        return None
    return f"!{shlex.quote(executable)} auth git-credential"


def _configured_credential_helpers() -> list[tuple[str, str]] | None:
    """Read every effective helper entry without invoking any configured helper."""
    result = _run(
        (
            "git",
            "config",
            "--null",
            "--show-origin",
            "--show-scope",
            "--get-regexp",
            r"^credential(\..*)?\.helper$",
        )
    )
    if result.returncode:
        return None
    records = result.stdout.split("\0")
    if records[-1] != "":
        return None
    records.pop()
    if len(records) % 3:
        return None
    helpers: list[tuple[str, str]] = []
    for index in range(0, len(records), 3):
        _scope, _origin, key_and_value = records[index : index + 3]
        key, separator, value = key_and_value.partition("\n")
        if not separator:
            return None
        helpers.append((key.lower(), value))
    return helpers


def _git_credential_ready(remote_url: str, token: str) -> bool:
    """Require one clean, reset GitHub helper chain to resolve the supplied token."""
    helper = _gh_credential_helper()
    if not remote_url.startswith("https://github.com/") or not token or not helper:
        return False
    if any(
        os.environ.get(name)
        for name in (
            "GIT_ASKPASS",
            "SSH_ASKPASS",
            "VSCODE_GIT_ASKPASS_NODE",
            "VSCODE_GIT_ASKPASS_MAIN",
            "VSCODE_GIT_ASKPASS_EXTRA_ARGS",
        )
    ):
        return False
    askpass = _run(("git", "config", "--null", "--get", "core.askpass"))
    if askpass.returncode == 0 and askpass.stdout.strip("\0\n"):
        return False
    if askpass.returncode not in (0, 1):
        return False

    helpers = _configured_credential_helpers()
    github_key = "credential.https://github.com.helper"
    gist_key = "credential.https://gist.github.com.helper"
    github_helpers = [(github_key, ""), (github_key, helper)]
    gist_helpers = [(gist_key, ""), (gist_key, helper)]
    if helpers not in (github_helpers, github_helpers + gist_helpers):
        return False

    # Resolve using only the verified absolute gh helper. The config audit above
    # rejects cumulative helpers, URL-specific overrides, and missing resets.
    credential = _run(
        (
            "git",
            "-c",
            "credential.helper=",
            "-c",
            f"credential.helper={helper}",
            "-c",
            "credential.interactive=never",
            "-c",
            "core.askpass=",
            "credential",
            "fill",
        ),
        stdin="protocol=https\nhost=github.com\n\n",
    )
    fields = dict(
        line.split("=", 1) for line in credential.stdout.splitlines() if "=" in line
    )
    return (
        credential.returncode == 0
        and fields.get("password") == token
        and bool(fields.get("username"))
    )


def _allowed_signer_matches(
    selected_path: Path, allowed_path: Path | None, email: str
) -> bool:
    """Match one exact principal and public-key tuple in the documented format."""
    if not allowed_path or not email:
        return False
    try:
        selected_lines = selected_path.read_text(encoding="utf-8").splitlines()
        allowed_lines = allowed_path.read_text(encoding="utf-8").splitlines()
    except OSError, UnicodeError:
        return False
    selected_lines = [line for line in selected_lines if line.strip()]
    selected_fields = selected_lines[0].split() if len(selected_lines) == 1 else []
    if len(selected_fields) < 2 or selected_fields[0] != "ssh-ed25519":
        return False
    selected_key = selected_fields[:2]
    for line in allowed_lines:
        fields = line.split()
        # CONTRIBUTING.md documents `principal key-type base64`; reject options
        # and malformed lines rather than searching for a key substring.
        if (
            len(fields) >= 3
            and email in fields[0].split(",")
            and fields[1:3] == selected_key
        ):
            return True
    return False


def _safe_branch_name(output: str) -> str:
    """Return a Git branch label unless it contains a secret environment value."""
    branch_name = output.strip()
    if not branch_name or not re.fullmatch(r"[A-Za-z0-9._/-]+", branch_name):
        return "unavailable"
    for name, value in os.environ.items():
        if re.search(r"TOKEN|KEY|SECRET|PASSWORD|CREDENTIAL", name, re.IGNORECASE):
            if value and value in branch_name:
                return "[redacted]"
    return branch_name


def _agent_checks() -> list[bool]:
    checks: list[bool] = []
    remote = _run(("git", "remote", "get-url", "origin"))
    checks.append(
        _check(
            "HTTPS origin",
            remote.returncode == 0
            and remote.stdout.strip().startswith("https://github.com/"),
            "origin uses GitHub HTTPS"
            if remote.returncode == 0
            else "origin is unavailable",
        )
    )
    branch = _run(("git", "branch", "--show-current"))
    branch_name = _safe_branch_name(branch.stdout)
    checks.append(
        _check(
            "feature branch",
            branch.returncode == 0
            and branch_name not in ("unavailable", "[redacted]", "main", "devel"),
            f"{branch_name} is not main or devel"
            if branch_name not in ("unavailable", "[redacted]", "main", "devel")
            else "create a feature branch",
        )
    )

    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    slug = _repo_slug()
    gh_ok = bool(
        token
        and slug
        and _run(("gh", "api", f"repos/{slug}"), stdin=None).returncode == 0
    )
    # gh uses GH_TOKEN from the environment; never display its value.
    checks.append(
        _check(
            "GitHub read access",
            gh_ok,
            "token and repository API access are available"
            if gh_ok
            else "set a short-lived GH_TOKEN and verify repository access",
        )
    )
    git_credential_ok = bool(
        remote.returncode == 0
        and token
        and remote.stdout.strip().startswith("https://github.com/")
        and _git_credential_ready(remote.stdout.strip(), token)
    )
    remote_read_ok = bool(
        remote.returncode == 0
        and remote.stdout.strip().startswith("https://github.com/")
        and git_credential_ok
        and _run(
            (
                "git",
                "-c",
                "credential.helper=",
                "-c",
                f"credential.helper={_gh_credential_helper()}",
                "-c",
                "credential.interactive=never",
                "-c",
                "core.askpass=",
                "ls-remote",
                "origin",
                "HEAD",
            )
        ).returncode
        == 0
    )
    checks.append(
        _check(
            "GitHub HTTPS credential readiness",
            remote_read_ok,
            "gh resolves the supplied token and origin is readable over HTTPS"
            if remote_read_ok
            else "run gh auth setup-git; ensure its GitHub helper resolves GH_TOKEN",
        )
    )
    gh_version = _version("gh")
    checks.append(
        _check(
            "GitHub CLI",
            gh_version is not None,
            f"version {gh_version}" if gh_version else "install gh",
        )
    )

    codex_version = _version("codex")
    codex_logged_in = _run(("codex", "login", "status")).returncode == 0
    checks.append(
        _check(
            "Codex login",
            codex_version is not None and codex_logged_in,
            f"version {codex_version}; login is active"
            if codex_version and codex_logged_in
            else "run codex login (device auth may require workspace enablement)",
        )
    )

    socket_path = os.environ.get("SSH_AUTH_SOCK", "")
    socket_ok = bool(socket_path and Path(socket_path).is_socket())
    identities = _run(("ssh-add", "-L")) if socket_ok else None
    identity_lines = [
        line
        for line in (identities.stdout.splitlines() if identities else [])
        if line.strip() and not line.lstrip().startswith("#")
    ]
    key_lines = [line for line in identity_lines if line.startswith("ssh-ed25519 ")]
    checks.append(
        _check(
            "forwarded signing key",
            socket_ok
            and identities is not None
            and identities.returncode == 0
            and len(identity_lines) == 1
            and len(key_lines) == 1,
            "exactly one Ed25519 key is available"
            if len(identity_lines) == 1
            and len(key_lines) == 1
            and identities
            and identities.returncode == 0
            else "mount only the dedicated signing agent and load exactly one Ed25519 key",
        )
    )
    selected_path = Path.home() / ".ssh" / "allpowers-ble-signing.pub"
    selected = (
        _run(("ssh-keygen", "-lf", str(selected_path)))
        if selected_path.is_file()
        else None
    )
    selected_fingerprint = (
        selected.stdout.split()[1]
        if selected and selected.returncode == 0 and len(selected.stdout.split()) > 1
        else None
    )
    agent_fingerprint = None
    if (
        len(identity_lines) == 1
        and len(key_lines) == 1
        and identities
        and identities.returncode == 0
    ):
        fingerprint = _run(("ssh-keygen", "-lf", "-"), stdin=key_lines[0] + "\n")
        if fingerprint.returncode == 0 and len(fingerprint.stdout.split()) > 1:
            agent_fingerprint = fingerprint.stdout.split()[1]
    checks.append(
        _check(
            "selected signing identity",
            bool(selected_fingerprint and selected_fingerprint == agent_fingerprint),
            f"configured key matches forwarded {selected_fingerprint}"
            if selected_fingerprint and selected_fingerprint == agent_fingerprint
            else "install the intended public key at ~/.ssh/allpowers-ble-signing.pub",
        )
    )
    git_signing = (
        _run(("git", "config", "--local", "--get", "gpg.format")).stdout.strip()
        == "ssh"
        and _run(("git", "config", "--local", "--get", "commit.gpgsign")).stdout.strip()
        == "true"
        and _run(
            ("git", "config", "--local", "--get", "user.signingkey")
        ).stdout.strip()
        == str(selected_path)
    )
    checks.append(
        _check(
            "Git signing configuration",
            git_signing,
            "clone-local SSH signing is enabled"
            if git_signing
            else "configure gpg.format, user.signingkey, and commit.gpgsign for this clone",
        )
    )
    allowed = _run(("git", "config", "--local", "--get", "gpg.ssh.allowedSignersFile"))
    allowed_path = (
        Path(allowed.stdout.strip()).expanduser() if allowed.returncode == 0 else None
    )
    email = _run(("git", "config", "--local", "--get", "user.email"))
    signer_ready = _allowed_signer_matches(
        selected_path,
        allowed_path,
        email.stdout.strip() if email.returncode == 0 else "",
    )
    checks.append(
        _check(
            "SSH allowed signers",
            signer_ready,
            "the exact principal and selected Ed25519 public key are authorized"
            if signer_ready
            else "configure an exact principal/key entry in a readable allowed-signers file",
        )
    )
    return checks


def main(argv: Sequence[str] | None = None) -> int:
    """Report base or opt-in agent readiness without changing state."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--agent",
        action="store_true",
        help="require optional GitHub, Codex, and signing credentials",
    )
    args = parser.parse_args(argv)

    base: list[bool] = []
    base.append(_check("non-root user", os.getuid() != 0, f"uid {os.getuid()}"))
    base.append(
        _check(
            "Python",
            sys.version_info[:2] == (3, 14),
            f"Python {sys.version_info.major}.{sys.version_info.minor}",
        )
    )
    venv = os.environ.get("VIRTUAL_ENV", "")
    expected_venv = Path.home() / ".venvs" / "allpowers-test"
    try:
        active_python = Path(sys.executable).absolute()
        python_in_venv = active_python.is_relative_to(expected_venv.absolute())
    except OSError:
        python_in_venv = False
    base.append(
        _check(
            "managed test environment",
            venv == str(expected_venv)
            and python_in_venv
            and sys.prefix != sys.base_prefix,
            "active Python is inside the CI virtual environment"
            if venv
            else "run the container bootstrap",
        )
    )
    git_version = _version("git")
    base.append(
        _check(
            "Git",
            git_version is not None,
            f"version {git_version}" if git_version else "install Git",
        )
    )
    uv_version = _version("uv")
    base.append(
        _check(
            "uv",
            uv_version is not None,
            f"version {uv_version}" if uv_version else "install uv",
        )
    )
    gh_version = _version("gh")
    base.append(
        _check(
            "GitHub CLI",
            gh_version is not None,
            f"version {gh_version}" if gh_version else "install gh",
        )
    )
    codex_version = _version("codex")
    base.append(
        _check(
            "Codex CLI",
            codex_version is not None,
            f"version {codex_version}" if codex_version else "install Codex CLI",
        )
    )
    rg_version = _version("rg")
    base.append(
        _check(
            "ripgrep",
            rg_version is not None,
            f"version {rg_version}" if rg_version else "install ripgrep",
        )
    )
    jq_version = _version("jq")
    base.append(
        _check(
            "jq",
            jq_version is not None,
            f"version {jq_version}" if jq_version else "install jq",
        )
    )
    yq_version = _version("yq")
    base.append(
        _check(
            "yq",
            yq_version is not None,
            f"version {yq_version}" if yq_version else "install yq",
        )
    )
    branch = _run(("git", "branch", "--show-current"))
    branch_name = _safe_branch_name(branch.stdout)
    base.append(
        _check(
            "Git branch",
            branch.returncode == 0 and branch_name not in ("unavailable", "[redacted]"),
            branch_name
            if branch.returncode == 0
            and branch_name not in ("unavailable", "[redacted]")
            else "not in a Git clone",
        )
    )
    _check(
        "Optional GH_TOKEN",
        True,
        "present (not validated)" if os.environ.get("GH_TOKEN") else "absent",
    )
    _check(
        "Optional SSH agent socket",
        True,
        "present (not used by base mode)"
        if os.environ.get("SSH_AUTH_SOCK")
        else "absent",
    )
    base.append(
        _check(
            "dependency health",
            _run(("uv", "pip", "check")).returncode == 0,
            "uv pip check passes",
        )
    )
    try:
        from scripts.repository.ha_upgrade.sync_ha_test_deps import (
            DEFAULT_REQUIREMENTS,
            validate_installed_stack,
        )

        selected_ha = validate_installed_stack(
            DEFAULT_REQUIREMENTS.read_text(encoding="utf-8")
        )
        stack_ok = True
        stack_detail = f"all managed requirements for HA {selected_ha} are installed"
    except (ImportError, OSError, ValueError) as error:
        stack_ok = False
        stack_detail = (
            "stack checker dependencies unavailable; rerun Dev Container bootstrap"
            if isinstance(error, ImportError)
            else str(error)
        )
    base.append(_check("managed HA test stack", stack_ok, stack_detail))
    agent = _agent_checks() if args.agent else []
    print(
        "Agent credential checks are optional; pass --agent to require them."
        if not args.agent
        else "Agent credential checks are read-only; signing-agent access grants signing capability."
    )
    return 0 if all(base + agent) else 1


if __name__ == "__main__":
    raise SystemExit(main())
