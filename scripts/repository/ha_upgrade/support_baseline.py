"""Manage the selected Home Assistant support baseline declarations."""

from __future__ import annotations

import json
import re
from pathlib import Path
from collections.abc import Mapping

from scripts.repository.ha_upgrade.version import is_ha_version

README_EN = "README.md"
README_ES = "README.es.md"
DEVELOPMENT_DOC = "docs/development.md"
USER_GUIDE_EN = "docs/user-guide.md"
USER_GUIDE_ES = "docs/user-guide.es.md"
COMPATIBILITY_DOC = "docs/compatibility.md"
HACS_CONFIG = "hacs.json"
CANDIDATE_REQUIREMENTS = "requirements/ha-candidate/requirements.txt"

SUPPORT_PATHS = (
    CANDIDATE_REQUIREMENTS,
    HACS_CONFIG,
    README_EN,
    README_ES,
    DEVELOPMENT_DOC,
    USER_GUIDE_EN,
    USER_GUIDE_ES,
    COMPATIBILITY_DOC,
)
UPGRADE_PATHS = ("requirements_test.txt", *SUPPORT_PATHS)

_DOC_START = (
    "<!-- BEGIN SELECTED HA BASELINE (managed by scripts/sync_ha_test_deps.py) -->"
)
_DOC_END = "<!-- END SELECTED HA BASELINE -->"
_GUIDE_START = (
    "<!-- BEGIN HA SUPPORT BASELINE (managed by scripts/sync_ha_test_deps.py) -->"
)
_GUIDE_END = "<!-- END HA SUPPORT BASELINE -->"
_COMPATIBILITY_START = (
    "<!-- BEGIN HA VERSION POLICY (managed by scripts/sync_ha_test_deps.py) -->"
)
_COMPATIBILITY_END = "<!-- END HA VERSION POLICY -->"
_BADGE_START = (
    "<!-- BEGIN HA BASELINE BADGE (managed by scripts/sync_ha_test_deps.py) -->"
)
_BADGE_END = "<!-- END HA BASELINE BADGE -->"
_README_START = (
    "<!-- BEGIN HA SUPPORT POLICY (managed by scripts/sync_ha_test_deps.py) -->"
)
_README_END = "<!-- END HA SUPPORT POLICY -->"
_CANDIDATE_HEADER = (
    "# Advisory only; requirements_test.txt remains the selected HA baseline."
)
_HACS_FIELD_RE = re.compile(r'("homeassistant"\s*:\s*")[^"\r\n]*(")')


class SupportBaselineError(ValueError):
    """Raised when a managed support declaration is malformed or ambiguous."""


def _version(value: str) -> str:
    if not isinstance(value, str) or not is_ha_version(value):
        raise SupportBaselineError(f"invalid Home Assistant version {value!r}")
    return value


def has_managed_support_schema(texts: Mapping[str, str]) -> bool:
    """Return whether any selected support file contains a schema marker."""
    markers = (
        _DOC_START,
        _DOC_END,
        _GUIDE_START,
        _GUIDE_END,
        _COMPATIBILITY_START,
        _COMPATIBILITY_END,
        _BADGE_START,
        _BADGE_END,
        _README_START,
        _README_END,
    )
    return any(marker in text for text in texts.values() for marker in markers)


def _replace_block(text: str, start_marker: str, end_marker: str, body: str) -> str:
    lines = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == start_marker]
    ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == end_marker]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise SupportBaselineError(
            f"document must contain exactly one ordered {start_marker!r} block"
        )
    start, end = starts[0], ends[0]
    prefix = "".join(lines[:start])
    suffix = "".join(lines[end + 1 :])
    managed = f"{start_marker}\n{body.rstrip()}\n{end_marker}\n"
    if suffix and not suffix.startswith("\n") and not managed.endswith("\n\n"):
        managed += "\n"
    return prefix + managed + suffix


def _badge(version: str, *, spanish: bool) -> str:
    label = "Base de Home Assistant" if spanish else "Home Assistant baseline"
    return (
        f"[![{label}](https://img.shields.io/badge/"
        f"Home%20Assistant-{version}-41BDF5.svg)]"
        "(https://www.home-assistant.io/)"
    )


def _readme_policy(version: str, *, spanish: bool) -> str:
    if spanish:
        return (
            f"- Home Assistant **{version}** es la versión exacta probada y la base "
            "de soporte declarada. Las versiones posteriores podrían funcionar, "
            "pero no se declaran probadas; las anteriores quedan fuera del soporte "
            "declarado.\n"
            f"- El mínimo de HACS (**{version}**) es un requisito de instalación, "
            "no una garantía de compatibilidad con todas las versiones posteriores."
        )
    return (
        f"- Home Assistant **{version}** is the exact tested release and declared "
        "support baseline. Later releases may work but are not claimed as tested;\n"
        "  older releases are outside declared support.\n"
        f"- The HACS minimum (**{version}**) is an installation floor, not a "
        "compatibility guarantee for every later release."
    )


def _development_baseline(version: str) -> str:
    return (
        f"The selected baseline is Home Assistant `{version}` with\n"
        f"`pytest-homeassistant[bluetooth]=={version}`. This exact HA release is the\n"
        "project's officially tested and supported version. Later releases may work but\n"
        "are not claimed as tested; older releases are outside declared support. The\n"
        "HACS minimum is an installation floor, not a compatibility guarantee for later\n"
        "releases.\n\n"
        f"[HA {version} fixture documentation]"
        f"(https://github.com/home-assistant/core/blob/{version}/packages/"
        "pytest-homeassistant/README.md)"
    )


def _guide_policy(version: str, *, spanish: bool) -> str:
    if spanish:
        return (
            f"- Base de soporte del proyecto: Home Assistant **{version}** es la versión "
            "exacta probada. Las versiones posteriores podrían funcionar, pero no se "
            "declaran probadas; las anteriores quedan fuera del soporte declarado.\n"
            f"- El mínimo de HACS (**{version}**) es un requisito de instalación, "
            "no una garantía de compatibilidad con versiones posteriores."
        )
    return (
        f"- Project support baseline: Home Assistant **{version}** is the exact tested "
        "release. Later releases may work but are not claimed as tested; older "
        "releases are outside declared support.\n"
        f"- The HACS minimum (**{version}**) is an installation floor, not a "
        "compatibility guarantee for later releases."
    )


def _compatibility_policy(version: str) -> str:
    return (
        "The project's selected test and support baseline is Home Assistant Core\n"
        f"**{version}**, recorded in [`hacs.json`](../hacs.json) and\n"
        "[`requirements_test.txt`](../requirements_test.txt). This exact release is\n"
        "the officially tested version; later releases may work but are not claimed\n"
        "as tested, and earlier releases are outside declared support. The HACS\n"
        "minimum is an installation floor, not a compatibility guarantee for every\n"
        "later release."
    )


def _hacs_text(text: str, version: str) -> str:
    try:
        value = json.loads(text)
    except json.JSONDecodeError as err:
        raise SupportBaselineError(f"hacs.json is invalid JSON: {err}") from err
    if not isinstance(value, dict) or not isinstance(value.get("homeassistant"), str):
        raise SupportBaselineError(
            "hacs.json must define a string homeassistant minimum"
        )
    try:
        _version(value["homeassistant"])
    except SupportBaselineError as err:
        raise SupportBaselineError(
            "hacs.json has an invalid homeassistant minimum"
        ) from err
    matches = list(_HACS_FIELD_RE.finditer(text))
    if len(matches) != 1:
        raise SupportBaselineError(
            "hacs.json must contain one unambiguous homeassistant field"
        )
    return _HACS_FIELD_RE.sub(
        lambda match: f"{match.group(1)}{version}{match.group(2)}", text
    )


def _candidate_text(text: str, version: str) -> str:
    lines = text.splitlines()
    if (
        len(lines) != 2
        or lines[0] != _CANDIDATE_HEADER
        or not lines[1].startswith("homeassistant==")
        or not is_ha_version(lines[1].removeprefix("homeassistant=="))
    ):
        raise SupportBaselineError(
            f"{CANDIDATE_REQUIREMENTS} must contain only its advisory header and one exact HA pin"
        )
    return f"{_CANDIDATE_HEADER}\nhomeassistant=={version}\n"


def synchronize_support_texts(texts: Mapping[str, str], version: str) -> dict[str, str]:
    """Render managed documents in memory, rejecting malformed source first."""
    selected = _version(version)
    missing = sorted(set(SUPPORT_PATHS) - texts.keys())
    if missing:
        raise SupportBaselineError(f"missing managed support files: {missing}")
    updated = {path: texts[path] for path in SUPPORT_PATHS}
    updated[CANDIDATE_REQUIREMENTS] = _candidate_text(
        texts[CANDIDATE_REQUIREMENTS], selected
    )
    updated[HACS_CONFIG] = _hacs_text(texts[HACS_CONFIG], selected)
    for path, spanish in ((README_EN, False), (README_ES, True)):
        content = _replace_block(
            texts[path], _BADGE_START, _BADGE_END, _badge(selected, spanish=spanish)
        )
        updated[path] = _replace_block(
            content,
            _README_START,
            _README_END,
            _readme_policy(selected, spanish=spanish),
        )
    updated[DEVELOPMENT_DOC] = _replace_block(
        texts[DEVELOPMENT_DOC],
        _DOC_START,
        _DOC_END,
        _development_baseline(selected),
    )
    for path, spanish in ((USER_GUIDE_EN, False), (USER_GUIDE_ES, True)):
        updated[path] = _replace_block(
            texts[path],
            _GUIDE_START,
            _GUIDE_END,
            _guide_policy(selected, spanish=spanish),
        )
    updated[COMPATIBILITY_DOC] = _replace_block(
        texts[COMPATIBILITY_DOC],
        _COMPATIBILITY_START,
        _COMPATIBILITY_END,
        _compatibility_policy(selected),
    )
    return updated


def validate_support_texts(texts: Mapping[str, str], version: str) -> list[str]:
    """Return drift errors without modifying input text."""
    try:
        expected = synchronize_support_texts(texts, version)
    except SupportBaselineError as err:
        return [str(err)]
    return [
        f"{path} is not synchronized with HA {version}"
        for path in SUPPORT_PATHS
        if texts[path] != expected[path]
    ]


def read_support_texts(root: Path) -> dict[str, str]:
    """Read all declarations that the coordinated upgrade is allowed to change."""
    return {path: (root / path).read_text(encoding="utf-8") for path in SUPPORT_PATHS}
