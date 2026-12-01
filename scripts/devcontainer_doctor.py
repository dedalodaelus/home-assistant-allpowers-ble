"""Read-only readiness checks for the development container."""

from __future__ import annotations

import argparse
import os
import re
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
    match = re.search(
        r"(?<![A-Za-z0-9])v?(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)(?![A-Za-z0-9])",
        result.stdout or "",
    )
    return match.group(1) if result.returncode == 0 and match else None


def _repo_slug() -> str | None:
    result = _run(("git", "remote", "get-url", "origin"))
    if result.returncode:
        return None
    match = re.search(
        r"(?:github\.com[:/])(?P<slug>[^/\s]+/[^/\s]+?)(?:\.git)?$",
        result.stdout.strip(),
    )
    return match.group("slug") if match else None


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
    remote_read_ok = bool(
        remote.returncode == 0
        and remote.stdout.strip().startswith("https://github.com/")
        and _run(("git", "ls-remote", "origin", "HEAD")).returncode == 0
    )
    checks.append(
        _check(
            "Git HTTPS read access",
            remote_read_ok,
            "origin can be read over HTTPS"
            if remote_read_ok
            else "run gh auth setup-git and verify git ls-remote origin HEAD",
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
    signer_contents = (
        allowed_path.read_text(encoding="utf-8")
        if allowed_path and allowed_path.is_file()
        else ""
    )
    signer_ready = bool(
        selected_path.is_file()
        and email.returncode == 0
        and email.stdout.strip()
        and any(
            line.split(maxsplit=1)[0] == email.stdout.strip()
            and selected_path.read_text(encoding="utf-8").strip() in line
            for line in signer_contents.splitlines()
            if line.strip()
        )
    )
    checks.append(
        _check(
            "SSH allowed signers",
            signer_ready,
            "a nonempty local allowed-signers file is configured"
            if signer_ready
            else "configure a local allowed-signers file for git verify-commit",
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
    base.append(
        _check(
            "managed test environment",
            venv == str(Path.home() / ".venvs" / "allpowers-test"),
            "CI virtual environment is active"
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
    agent = _agent_checks() if args.agent else []
    print(
        "Agent credential checks are optional; pass --agent to require them."
        if not args.agent
        else "Agent credential checks are read-only; signing-agent access grants signing capability."
    )
    return 0 if all(base + agent) else 1


if __name__ == "__main__":
    raise SystemExit(main())
