"""Archive builders and tamper helpers shared by HIL export tests."""

import json
import hashlib
from pathlib import Path
from typing import Any
import zipfile


def _run(path: Path) -> None:
    path.mkdir()
    (path / "environment.json").write_text(
        json.dumps({"schema_version": 1}), encoding="utf-8"
    )
    (path / "session.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": "0123456789abcdef",
                "qualification_status": "inconclusive",
            }
        ),
        encoding="utf-8",
    )


def _rewrite_archive_members(
    archive: Path,
    destination: Path,
    updates: dict[str, bytes],
    manifest_updates: dict[str, Any] | None = None,
) -> None:
    with zipfile.ZipFile(archive) as source:
        contents = {name: source.read(name) for name in source.namelist()}
    contents.update({f"public/{name}": payload for name, payload in updates.items()})
    manifest = json.loads(contents["public/manifest.json"])
    if manifest_updates:
        manifest.update(manifest_updates)
    manifest["files"] = [
        {
            "name": name.removeprefix("public/"),
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
        for name, payload in sorted(contents.items())
        if name != "public/manifest.json"
    ]
    contents["public/manifest.json"] = (
        json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    ).encode()
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as target:
        for name, payload in contents.items():
            target.writestr(name, payload)


def _rewrite_archive_manifest(
    archive: Path, destination: Path, changes: dict[str, Any]
) -> None:
    with zipfile.ZipFile(archive) as source:
        contents = {name: source.read(name) for name in source.namelist()}
    manifest = json.loads(contents["public/manifest.json"])
    manifest.update(changes)
    contents["public/manifest.json"] = (
        json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    ).encode()
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as target:
        for name, payload in contents.items():
            target.writestr(name, payload)
