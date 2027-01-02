"""Exercise manifest SemVer validation through repository JSON contracts."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from scripts.repository.quality import validate_repository
from tests.repository.version_cases import INVALID_SEMVER, VALID_SEMVER

SOURCE_INTEGRATION = (
    Path(__file__).resolve().parents[3] / "custom_components" / "allpowers_ble"
)


@pytest.fixture
def integration_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "integration"
    shutil.copytree(SOURCE_INTEGRATION, root)
    monkeypatch.setattr(validate_repository, "INTEGRATION_DIR", root)
    return root


def _validate(root: Path) -> list[str]:
    errors: list[str] = []
    validate_repository.validate_json_contracts(errors)
    return errors


@pytest.mark.parametrize("version", VALID_SEMVER)
def test_repository_accepts_semver_versions(
    integration_root: Path, version: str
) -> None:
    path = integration_root / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["version"] = version
    path.write_text(json.dumps(manifest), encoding="utf-8")

    assert _validate(integration_root) == []


@pytest.mark.parametrize("version", INVALID_SEMVER)
def test_repository_rejects_non_semver_versions(
    integration_root: Path, version: str
) -> None:
    path = integration_root / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["version"] = version
    path.write_text(json.dumps(manifest), encoding="utf-8")

    assert _validate(integration_root) == [
        f"manifest version is not SemVer: {version!r}"
    ]
