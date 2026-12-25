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


def _community(root: Path, language: str = "de") -> dict[str, Any]:
    payload: dict[str, Any] = {
        "title": "ALLPOWERS-Station",
        "issues": {
            "failed_unload": {"title": "{entry_title} konnte nicht getrennt werden"}
        },
    }
    _write_locale(root, language, payload)
    return payload


@pytest.mark.parametrize("language", ["de", "pt", "pt-BR", "zh-Hans", "uk", "es-419"])
def test_partial_community_locale_is_accepted(
    translation_root: Path, language: str
) -> None:
    _community(translation_root, language)

    assert _validate() == []


def test_community_locale_unknown_key_is_rejected(translation_root: Path) -> None:
    payload = _community(translation_root)
    payload["unexpected"] = "Text"
    _write_locale(translation_root, "de", payload)

    assert _validate() == ["de translation has extra keys: [('unexpected',)]"]


@pytest.mark.parametrize(
    ("nested", "expected_path"),
    [(False, "unexpected"), (True, "issues.unexpected")],
)
def test_community_locale_empty_object_unknown_key_is_rejected(
    translation_root: Path, nested: bool, expected_path: str
) -> None:
    payload = _community(translation_root)
    if nested:
        payload["issues"]["unexpected"] = {}
    else:
        payload["unexpected"] = {}
    _write_locale(translation_root, "de", payload)

    assert _validate() == [
        f"de translation value at {expected_path} must be a non-empty string",
        f"de translation has extra keys: [{tuple(expected_path.split('.'))!r}]",
    ]


def test_community_locale_string_replacing_object_is_rejected(
    translation_root: Path,
) -> None:
    payload = _community(translation_root)
    payload["issues"] = "Probleme"
    _write_locale(translation_root, "de", payload)

    assert _validate() == ["de translation has extra keys: [('issues',)]"]


@pytest.mark.parametrize(
    ("text", "actual"),
    [
        ("{title} konnte nicht getrennt werden", "['title']"),
        ("Konnte nicht getrennt werden", "[]"),
        (
            "{entry_title} {name} konnte nicht getrennt werden",
            "['entry_title', 'name']",
        ),
    ],
)
def test_community_locale_placeholder_change_is_rejected(
    translation_root: Path, text: str, actual: str
) -> None:
    payload = _community(translation_root)
    payload["issues"]["failed_unload"]["title"] = text
    _write_locale(translation_root, "de", payload)

    assert _validate() == [
        "de translation placeholders differ at issues.failed_unload.title: "
        f"expected ['entry_title'], got {actual}"
    ]


@pytest.mark.parametrize("value", ["", 7])
def test_community_locale_empty_or_non_string_leaf_is_rejected(
    translation_root: Path, value: Any
) -> None:
    payload = _community(translation_root)
    payload["title"] = value
    _write_locale(translation_root, "de", payload)

    assert _validate() == ["de translation value at title must be a non-empty string"]


@pytest.mark.parametrize("content", ["{", "[]"])
def test_invalid_community_locale_does_not_hide_reference_errors(
    translation_root: Path, content: str
) -> None:
    (translation_root / "translations" / "de.json").write_text(
        content, encoding="utf-8"
    )
    spanish = _locale(translation_root, "es")
    spanish["unexpected"] = "Texto"
    _write_locale(translation_root, "es", spanish)

    errors = _validate()

    assert errors[0].startswith("translation JSON validation failed: de.json:")
    assert errors[1:] == ["es translation has extra keys: [('unexpected',)]"]


@pytest.mark.parametrize("language", ["pt_BR", "PT", "de-de", "english"])
def test_community_locale_file_name_must_be_language_tag(
    translation_root: Path, language: str
) -> None:
    _community(translation_root, language)

    assert _validate() == [
        f"translation file name is not a language tag: {language}.json"
    ]


def test_missing_spanish_reference_locale_is_rejected(translation_root: Path) -> None:
    (translation_root / "translations" / "es.json").unlink()

    errors = _validate()

    assert len(errors) == 1
    assert errors[0].startswith("translation JSON validation failed: es.json:")
