"""Reference and community translation tree contracts."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

REFERENCE_LOCALES = ("en", "es")
LOCALE_FILE_PATTERN = re.compile(r"[a-z]{2,3}(?:-(?:[A-Z]{2}|[A-Z][a-z]{3}|\d{3}))?")
PLACEHOLDER_PATTERN = re.compile(r"\{([A-Za-z0-9_]+)\}")
COMMAND_EXCEPTION_KEYS = (
    "confirmation_contradicted",
    "confirmation_disconnected",
    "confirmation_send_failed",
    "confirmation_timeout",
    "command_disconnected",
    "command_stale_state",
    "command_timeout",
    "command_transport",
    "command_unconfirmed",
    "command_unsupported",
)


def leaf_values(value: Any, prefix: tuple[str, ...] = ()) -> dict[tuple[str, ...], Any]:
    """Return JSON leaf values keyed by their translation paths."""
    if isinstance(value, dict) and value:
        leaves: dict[tuple[str, ...], Any] = {}
        for key, child in value.items():
            leaves.update(leaf_values(child, (*prefix, str(key))))
        return leaves
    return {prefix: value}


def validate_translation_tree(integration_dir: Path, errors: list[str]) -> None:
    """Validate strict reference locales and partial community locales."""
    if (integration_dir / "strings.json").exists():
        errors.append(
            "strings.json must not exist; translations/en.json is the English source"
        )
    directory = integration_dir / "translations"
    community = sorted(
        path.stem
        for path in directory.glob("*.json")
        if path.stem not in REFERENCE_LOCALES
    )
    payloads: dict[str, dict[str, Any]] = {}
    for locale in (*REFERENCE_LOCALES, *community):
        if LOCALE_FILE_PATTERN.fullmatch(locale) is None:
            errors.append(f"translation file name is not a language tag: {locale}.json")
            continue
        try:
            payloads[locale] = _load_locale(directory / f"{locale}.json")
        except (OSError, ValueError) as ex:
            errors.append(f"translation JSON validation failed: {locale}.json: {ex}")
    if "en" not in payloads:
        return
    reference = leaf_values(payloads["en"])
    for locale, payload in payloads.items():
        _validate_locale(locale, payload, reference, errors)


def _load_locale(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def _validate_locale(
    label: str,
    payload: dict[str, Any],
    reference: dict[tuple[str, ...], Any],
    errors: list[str],
) -> None:
    """Apply the strict reference or the partial community locale contract."""
    leaves = leaf_values(payload)
    for path, value in leaves.items():
        if not isinstance(value, str) or not value:
            errors.append(
                f"{label} translation value at {'.'.join(path)} "
                "must be a non-empty string"
            )
    if label in REFERENCE_LOCALES:
        _validate_command_exception_messages(payload, label, errors)
    if label == "en":
        return
    missing = sorted(reference.keys() - leaves.keys())
    extra = sorted(leaves.keys() - reference.keys())
    if missing and label in REFERENCE_LOCALES:
        errors.append(f"{label} translation missing keys: {missing}")
    if extra:
        errors.append(f"{label} translation has extra keys: {extra}")
    for path in sorted(reference.keys() & leaves.keys()):
        expected_value, actual_value = reference[path], leaves[path]
        if not isinstance(expected_value, str) or not isinstance(actual_value, str):
            continue
        expected = sorted(set(PLACEHOLDER_PATTERN.findall(expected_value)))
        actual = sorted(set(PLACEHOLDER_PATTERN.findall(actual_value)))
        if expected != actual:
            errors.append(
                f"{label} translation placeholders differ at {'.'.join(path)}: "
                f"expected {expected}, got {actual}"
            )


def _validate_command_exception_messages(
    payload: dict[str, Any], label: str, errors: list[str]
) -> None:
    """Keep every command failure localized with a usable message."""
    exceptions = payload.get("exceptions", {})
    if not isinstance(exceptions, dict):
        errors.append(f"{label} exceptions must be an object")
        return
    for key in COMMAND_EXCEPTION_KEYS:
        item = exceptions.get(key)
        if not isinstance(item, dict) or not item.get("message"):
            errors.append(f"{label} exception {key!r} must have a non-empty message")
