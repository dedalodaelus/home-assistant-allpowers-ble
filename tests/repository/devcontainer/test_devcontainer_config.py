"""Tests for the default credential boundary in the development container."""

import json
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).parents[3]


def test_devcontainer_keeps_codex_state_in_a_unique_volume() -> None:
    """Prevent separate full clones from sharing agent login state."""
    config = json.loads(
        (REPOSITORY_ROOT / ".devcontainer" / "devcontainer.json").read_text(
            encoding="utf-8"
        )
    )

    assert config["remoteUser"] == "vscode"
    assert config["containerUser"] == "vscode"
    assert config["updateRemoteUserUID"] is True
    assert config["mounts"] == [
        "source=${localWorkspaceFolderBasename}-${devcontainerId}-codex,"
        "target=/home/vscode/.codex,type=volume"
    ]
    assert all("ssh" not in mount.lower() for mount in config["mounts"])


def test_default_image_has_agent_tools_but_no_credentials_or_socket() -> None:
    """Install tools without baking in a login or host credential mount."""
    dockerfile = (REPOSITORY_ROOT / ".devcontainer" / "Dockerfile").read_text(
        encoding="utf-8"
    )
    config_text = (REPOSITORY_ROOT / ".devcontainer" / "devcontainer.json").read_text(
        encoding="utf-8"
    )

    assert dockerfile.count("ARG PYTHON_BASE_IMAGE_TAG=") == 1
    assert dockerfile.count("ARG PYTHON_BASE_IMAGE_SHA256=") == 1
    assert (
        "FROM ${PYTHON_BASE_IMAGE_TAG}@sha256:${PYTHON_BASE_IMAGE_SHA256}" in dockerfile
    )
    assert dockerfile.count("ARG GITHUB_CLI_VERSION=") == 1
    assert dockerfile.count("ARG GITHUB_CLI_AMD64_SHA256=") == 1
    assert dockerfile.count("ARG GITHUB_CLI_ARM64_SHA256=") == 1
    assert 'amd64) gh_sha256="${GITHUB_CLI_AMD64_SHA256}" ;;' in dockerfile
    assert 'arm64) gh_sha256="${GITHUB_CLI_ARM64_SHA256}" ;;' in dockerfile
    assert 'gh_archive="gh_${GITHUB_CLI_VERSION}_linux_${TARGETARCH}.deb"' in dockerfile
    assert (
        "https://github.com/cli/cli/releases/download/v${GITHUB_CLI_VERSION}/${gh_archive}"
        in dockerfile
    )
    gh_verify = 'echo "${gh_sha256}  /tmp/${gh_archive}" | sha256sum --check --status;'
    gh_install = 'apt-get install --no-install-recommends -y "/tmp/${gh_archive}"'
    assert gh_verify in dockerfile
    assert gh_install in dockerfile
    assert dockerfile.index(gh_verify) < dockerfile.index(gh_install)
    assert "GITHUB_CLI_KEYRING" not in dockerfile
    assert "githubcli-archive-keyring" not in dockerfile
    assert "https://cli.github.com/packages" not in dockerfile
    assert dockerfile.count("ARG UV_VERSION=") == 1
    assert '"uv==${UV_VERSION}"' in dockerfile
    assert dockerfile.count("ARG CODEX_VERSION=") == 1
    assert "releases/download/rust-v${CODEX_VERSION}/" in dockerfile
    assert dockerfile.count("ARG ACTIONLINT_VERSION=") == 1
    assert dockerfile.count("ARG ACTIONLINT_AMD64_SHA256=") == 1
    assert dockerfile.count("ARG ACTIONLINT_ARM64_SHA256=") == 1
    assert 'actionlint_sha256="${ACTIONLINT_AMD64_SHA256}"' in dockerfile
    assert 'actionlint_sha256="${ACTIONLINT_ARM64_SHA256}"' in dockerfile
    assert "actionlint_${ACTIONLINT_VERSION}_linux_${TARGETARCH}.tar.gz" in dockerfile
    assert (
        "releases/download/v${ACTIONLINT_VERSION}/${actionlint_archive}" in dockerfile
    )
    assert dockerfile.count("ARG CODEX_AMD64_SHA256=") == 1
    assert dockerfile.count("ARG CODEX_ARM64_SHA256=") == 1
    assert 'codex_sha256="${CODEX_AMD64_SHA256}"' in dockerfile
    assert 'codex_sha256="${CODEX_ARM64_SHA256}"' in dockerfile
    assert "openssh-client \\" in dockerfile
    assert "node:" not in dockerfile
    assert "npm install" not in dockerfile
    assert "SSH_AUTH_SOCK" not in dockerfile + config_text
    assert ".ssh" not in config_text
    assert "GH_TOKEN" not in dockerfile + config_text
    assert "OPENAI_API_KEY" not in dockerfile + config_text


def test_doctor_shell_entrypoint_only_delegates_to_python() -> None:
    """Keep repository-owned diagnostic logic in Python."""
    wrapper = (REPOSITORY_ROOT / "scripts" / "devcontainer-doctor.sh").read_text(
        encoding="utf-8"
    )

    assert 'exec python -m scripts.devcontainer_doctor "$@"' in wrapper
