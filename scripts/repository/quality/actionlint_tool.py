"""Install the Actionlint release pinned by the Dev Container Dockerfile."""

from __future__ import annotations

import argparse
import hashlib
import io
import platform
import re
import tarfile
import urllib.request
from pathlib import Path

from scripts.repository.quality.change_runtime import pinned_actionlint_version

ROOT = Path(__file__).resolve().parents[3]


def pinned_actionlint_sha256(root: Path, architecture: str) -> str:
    """Return the Dockerfile checksum for the requested Actionlint architecture."""
    names = {"amd64": "ACTIONLINT_AMD64_SHA256", "arm64": "ACTIONLINT_ARM64_SHA256"}
    try:
        name = names[architecture]
    except KeyError as error:
        raise ValueError(
            f"unsupported Actionlint architecture: {architecture}"
        ) from error
    dockerfile = (root / ".devcontainer/Dockerfile").read_text(encoding="utf-8")
    values = re.findall(rf"^ARG {name}=([0-9a-f]{{64}})$", dockerfile, re.MULTILINE)
    if len(values) != 1:
        raise ValueError(f"Dockerfile must declare {name} exactly once")
    return values[0]


def install_actionlint(output_dir: Path, *, root: Path = ROOT) -> Path:
    """Download, verify, and install the pinned Actionlint executable."""
    machine_arch = platform.machine().lower()
    architecture = {
        "x86_64": "amd64",
        "amd64": "amd64",
        "aarch64": "arm64",
        "arm64": "arm64",
    }.get(machine_arch)
    if architecture is None:
        raise ValueError(f"unsupported host architecture: {machine_arch}")
    version = pinned_actionlint_version(root)
    checksum = pinned_actionlint_sha256(root, architecture)
    archive_name = f"actionlint_{version}_linux_{architecture}.tar.gz"
    url = f"https://github.com/rhysd/actionlint/releases/download/v{version}/{archive_name}"
    with urllib.request.urlopen(url, timeout=60) as response:
        archive = response.read()
    if hashlib.sha256(archive).hexdigest() != checksum:
        raise ValueError(
            "downloaded Actionlint archive SHA-256 does not match Dockerfile"
        )
    output_dir.mkdir(parents=True, exist_ok=True)
    executable = output_dir / "actionlint"
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as bundle:
        member = bundle.getmember("actionlint")
        if not member.isfile():
            raise ValueError("Actionlint archive member is not a regular file")
        source = bundle.extractfile(member)
        if source is None:
            raise ValueError("Actionlint archive has no executable payload")
        executable.write_bytes(source.read())
    executable.chmod(0o755)
    return executable


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    executable = install_actionlint(args.output_dir)
    print(f"Installed Actionlint at {executable}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
