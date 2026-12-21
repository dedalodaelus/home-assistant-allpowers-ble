"""Behavioral tests for the supported translation tree contract."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.repository.quality import validate_repository

SOURCE_INTEGRATION = (
    Path(__file__).resolve().parents[3] / "custom_components" / "allpowers_ble"
)


@pytest.fixture
def translation_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Copy the supported locale trees into an isolated validator root."""
    root = tmp_path / "integration"
    translations = root / "translations"
    translations.mkdir(parents=True)
    for locale in ("en", "es"):
        (translations / f"{locale}.json").write_bytes(
            (SOURCE_INTEGRATION / "translations" / f"{locale}.json").read_bytes()
        )
    monkeypatch.setattr(validate_repository, "INTEGRATION_DIR", root)
    return root


def _locale(root: Path, language: str) -> dict[str, Any]:
    path = root / "translations" / f"{language}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _write_locale(root: Path, language: str, payload: Any) -> None:
    path = root / "translations" / f"{language}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _validate() -> list[str]:
    errors: list[str] = []
    validate_repository.validate_translations(errors)
    return errors


def test_real_translation_trees_satisfy_contract(translation_root: Path) -> None:
    assert _validate() == []


def test_missing_spanish_key_is_rejected(translation_root: Path) -> None:
    spanish = _locale(translation_root, "es")
    del spanish["issues"]["failed_unload"]["title"]
    _write_locale(translation_root, "es", spanish)

    assert _validate() == [
        "es translation missing keys: [('issues', 'failed_unload', 'title')]"
    ]


def test_extra_spanish_key_is_rejected(translation_root: Path) -> None:
    spanish = _locale(translation_root, "es")
    spanish["unexpected"] = "Texto"
    _write_locale(translation_root, "es", spanish)

    assert _validate() == ["es translation has extra keys: [('unexpected',)]"]


def test_placeholder_name_mismatch_is_rejected(translation_root: Path) -> None:
    spanish = _locale(translation_root, "es")
    spanish["issues"]["failed_unload"]["title"] = "No se pudo cerrar {title}"
    _write_locale(translation_root, "es", spanish)

    assert _validate() == [
        "es translation placeholders differ at issues.failed_unload.title: "
        "expected ['entry_title'], got ['title']"
    ]


@pytest.mark.parametrize("value", [7, ["texto"]])
def test_non_string_translation_leaf_is_rejected(
    translation_root: Path, value: Any
) -> None:
    spanish = _locale(translation_root, "es")
    spanish["title"] = value
    _write_locale(translation_root, "es", spanish)

    assert _validate() == ["es translation value at title must be a non-empty string"]


def test_invalid_translation_json_is_rejected(translation_root: Path) -> None:
    (translation_root / "translations" / "es.json").write_text("{", encoding="utf-8")

    assert _validate()[0].startswith("translation JSON validation failed:")


def test_duplicate_english_file_is_rejected(translation_root: Path) -> None:
    (translation_root / "strings.json").write_text("{}", encoding="utf-8")

    assert _validate() == [
        "strings.json must not exist; translations/en.json is the English source"
    ]


def test_different_translated_text_with_same_placeholders_is_allowed(
    translation_root: Path,
) -> None:
    spanish = _locale(translation_root, "es")
    spanish["issues"]["failed_unload"]["title"] = (
        "La estación {entry_title} no se pudo desconectar"
    )
    _write_locale(translation_root, "es", spanish)

    assert _validate() == []


def test_translations_only_cli_accepts_repository_tree() -> None:
    assert validate_repository.main(["--translations-only"]) == 0
