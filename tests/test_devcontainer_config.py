"""Tests for the default credential boundary in the development container."""

import json
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).parents[1]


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

    assert "gh=2.106.0" in dockerfile
    assert "rust-v0.172.0" in dockerfile
    assert (
        "codex_sha256=a2342a8f7f68f088be30620ccfe9cb84162c93a6b56177855961cda3ed6be392"
        in dockerfile
    )
    assert (
        "codex_sha256=0b99526c185a4425fe96a2214fb7b6a6a7f7c1471883b7afbebe97e15e83e79e"
        in dockerfile
    )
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
