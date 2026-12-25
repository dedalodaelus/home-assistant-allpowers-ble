"""Repository validation contracts for documentation and workflow policy."""

from __future__ import annotations

import re
import argparse
import subprocess
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

from scripts.repository.quality.change_paths import DOCUMENTATION_ASSET_SUFFIXES

ROOT = Path(__file__).resolve().parents[3]
REQUIRED_MARKDOWN_HEADINGS = {
    "README.md": {
        "## Features",
        "## Compatibility",
        "## Requirements & installation",
        "## Safety & limitations",
        "## Documentation & support",
    },
    "README.es.md": {
        "## Funciones",
        "## Compatibilidad",
        "## Requisitos e instalación",
        "## Seguridad y limitaciones",
        "## Documentación y soporte",
    },
    "docs/user-guide.md": {
        "## Compatibility",
        "## BLE trust boundary",
        "## Entities",
        "## Safety model",
        "## Runtime options",
        "## Reconfigure entry data",
        "## Home Assistant Repairs",
    },
    "docs/user-guide.es.md": {
        "## Compatibilidad",
        "## Límite de confianza BLE",
        "## Entidades",
        "## Seguridad de las escrituras",
        "## Opciones",
        "## Reconfiguración de la entrada",
        "## Repairs de Home Assistant",
    },
}
MARKDOWN_LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
LINK_TITLE = re.compile(r"""^(\S+)\s+["'].*$""", re.DOTALL)
HTML_IMAGE = re.compile(r"""<img\b(?:"[^"]*"|'[^']*'|[^'">])*>""", re.IGNORECASE)
EXTERNAL_PREFIXES = ("http://", "https://", "mailto:", "data:", "//")
MARKDOWN_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
QUALITY_CONTRACT_HEADING = "## 1.0 readiness contract"
QUALITY_CADENCE_HEADING = "## Stable release review cadence"
QUALITY_TABLE_COLUMNS = (
    "Criterion",
    "How it is measured",
    "Evidence",
    "Status",
    "Blocking issues",
)
QUALITY_ALLOWED_STATUSES = {"Done", "Blocked", "N/A"}
QUALITY_ISSUE_REFERENCE = re.compile(
    r"(?:#\d+|https://github\.com/[^/\s]+/[^/\s]+/issues/\d+)"
)


def normalize_markdown_anchor(value: str) -> str:
    """Approximate GitHub markdown anchor generation for local checks."""
    normalized = value.strip().lower()
    normalized = re.sub(r"[\\`*_~\[\]().,!?:;\"']", "", normalized)
    normalized = re.sub(r"\s+", "-", normalized)
    return normalized


def heading_set(markdown: str) -> set[str]:
    """Collect normalized heading anchors from markdown content."""
    anchors: set[str] = set()
    for line in markdown.splitlines():
        match = MARKDOWN_HEADING.match(line)
        if match is None:
            continue
        anchors.add(normalize_markdown_anchor(match.group(2)))
    return anchors


class _ImageSourceParser(HTMLParser):
    """Collect src values from HTML image tags."""

    def __init__(self) -> None:
        super().__init__()
        self.sources: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "img":
            self.sources.extend(
                value for name, value in attrs if name == "src" and value
            )


def local_references(markdown: str) -> Iterator[str]:
    """Yield local targets of links, images, and HTML image tags."""
    targets = [match.group(1).strip() for match in MARKDOWN_LINK.finditer(markdown)]
    targets = [
        target[1:].partition(">")[0]
        if target.startswith("<")
        else LINK_TITLE.sub(r"\1", target)
        for target in targets
    ]
    parser = _ImageSourceParser()
    for tag in HTML_IMAGE.finditer(markdown):
        parser.feed(tag.group())
    targets.extend(source.strip() for source in parser.sources)
    for target in targets:
        if target and not target.lower().startswith(EXTERNAL_PREFIXES):
            yield target


def split_link_target(target: str) -> tuple[str, str]:
    """Split a local target into its decoded file path and optional fragment."""
    link_path, _, fragment = target.partition("#")
    return unquote(link_path.partition("?")[0]), fragment


def _validate_required_headings(errors: list[str]) -> None:
    for relative, required_headings in REQUIRED_MARKDOWN_HEADINGS.items():
        path = ROOT / relative
        if not path.is_file():
            errors.append(f"missing required README file: {relative}")
            continue
        try:
            markdown = path.read_text(encoding="utf-8")
        except OSError as ex:
            errors.append(f"failed reading markdown file {relative}: {ex}")
            continue
        lines = set(markdown.splitlines())
        for heading in sorted(required_headings):
            if heading not in lines:
                errors.append(f"{relative} missing required heading: {heading}")


def validate_markdown_links_and_headings(errors: list[str]) -> None:
    """Validate required documentation headings and local links/fragments."""
    _validate_required_headings(errors)

    checked_files: dict[Path, set[str]] = {}
    markdown_files = [ROOT / relative for relative in REQUIRED_MARKDOWN_HEADINGS]

    for source in markdown_files:
        if not source.is_file():
            continue
        try:
            source_text = source.read_text(encoding="utf-8")
        except OSError as ex:
            errors.append(
                f"failed reading markdown file {source.relative_to(ROOT)}: {ex}"
            )
            continue

        source_anchors = heading_set(source_text)
        for target in local_references(source_text):
            link_path, fragment = split_link_target(target)
            if link_path.startswith("#"):
                fragment = link_path[1:] + (f"-{fragment}" if fragment else "")
                link_path = ""

            resolved = (
                source if not link_path else (source.parent / link_path).resolve()
            )
            if not resolved.is_file():
                errors.append(
                    f"broken local markdown link in {source.relative_to(ROOT)}: {target}"
                )
                continue

            if fragment and resolved.suffix.lower() not in DOCUMENTATION_ASSET_SUFFIXES:
                if resolved not in checked_files:
                    try:
                        checked_files[resolved] = heading_set(
                            resolved.read_text(encoding="utf-8")
                        )
                    except OSError as ex:
                        errors.append(
                            f"failed reading markdown target {resolved.relative_to(ROOT)}: {ex}"
                        )
                        continue
                normalized_fragment = normalize_markdown_anchor(fragment)
                anchors = (
                    source_anchors if resolved == source else checked_files[resolved]
                )
                if normalized_fragment not in anchors:
                    errors.append(
                        "broken markdown fragment in "
                        f"{source.relative_to(ROOT)}: {target}"
                    )


def validate_changed_markdown(
    paths: list[str],
    removed_paths: list[str] | None = None,
    asset_paths: list[str] | None = None,
) -> list[str]:
    """Check changed document links and repository-wide incoming references.

    Assets are only targets of incoming references; their content is never read.
    """
    errors: list[str] = []
    for relative in paths:
        path = (ROOT / relative).resolve()
        try:
            path.relative_to(ROOT)
            markdown = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError) as ex:
            errors.append(f"cannot read changed Markdown {relative}: {ex}")
            continue
        anchors = heading_set(markdown)
        for heading in REQUIRED_MARKDOWN_HEADINGS.get(relative, set()):
            if heading not in set(markdown.splitlines()):
                errors.append(f"{relative} missing required heading: {heading}")
        for target in local_references(markdown):
            link_path, fragment = split_link_target(target)
            if link_path.startswith("#"):
                fragment = link_path[1:] + (f"-{fragment}" if fragment else "")
                link_path = ""
            resolved = path if not link_path else (path.parent / link_path).resolve()
            if not resolved.is_file():
                errors.append(f"broken local markdown link in {relative}: {target}")
                continue
            if fragment and resolved.suffix.lower() not in DOCUMENTATION_ASSET_SUFFIXES:
                try:
                    linked = (
                        anchors
                        if resolved == path
                        else heading_set(resolved.read_text(encoding="utf-8"))
                    )
                except (OSError, UnicodeDecodeError) as ex:
                    errors.append(f"failed reading Markdown target {target}: {ex}")
                    continue
                if normalize_markdown_anchor(fragment) not in linked:
                    errors.append(f"broken markdown fragment in {relative}: {target}")
    validate_markdown_links_and_headings(errors)
    _validate_incoming_changed_markdown_links(
        [*paths, *(asset_paths or []), *(removed_paths or [])], errors
    )
    return errors


def _validate_incoming_changed_markdown_links(
    paths: list[str], errors: list[str]
) -> None:
    """Check known local docs links that point into changed documents."""
    changed_targets = {(ROOT / relative).resolve(): relative for relative in paths}
    result = subprocess.run(
        ("git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"),
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode:
        sources = (
            source
            for source in ROOT.rglob("*.md")
            if ".git" not in source.relative_to(ROOT).parts
        )
    else:
        sources = (
            ROOT / Path(raw.decode("utf-8", errors="surrogateescape"))
            for raw in result.stdout.split(b"\0")
            if raw and raw.endswith(b".md")
        )
    for source in sources:
        if not source.is_file():
            continue
        try:
            source.resolve().relative_to(ROOT.resolve())
        except ValueError:
            continue
        if source.resolve() in changed_targets:
            continue
        try:
            source_text = source.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            errors.append(
                f"failed reading Markdown source {source.relative_to(ROOT)}: {error}"
            )
            continue
        for target in local_references(source_text):
            link_path, fragment = split_link_target(target)
            if link_path.startswith("#"):
                continue
            resolved = (
                (source.parent / link_path).resolve() if link_path else source.resolve()
            )
            changed_relative = changed_targets.get(resolved)
            if changed_relative is None:
                continue
            if not resolved.is_file():
                errors.append(
                    f"broken incoming markdown link in {source.relative_to(ROOT)}: {target}"
                )
                continue
            if fragment and resolved.suffix.lower() not in DOCUMENTATION_ASSET_SUFFIXES:
                try:
                    anchors = heading_set(resolved.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError) as error:
                    errors.append(f"failed reading Markdown target {target}: {error}")
                    continue
                if normalize_markdown_anchor(fragment) not in anchors:
                    errors.append(
                        "broken incoming markdown fragment in "
                        f"{source.relative_to(ROOT)}: {target}"
                    )


def main(arguments: list[str] | None = None) -> int:
    """Validate links in changed Markdown files without network crawling."""
    global ROOT
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--readiness", action="store_true")
    scope.add_argument("--files", nargs="*", default=[])
    parser.add_argument("--removed-files", nargs="*", default=[])
    parser.add_argument("--asset-files", nargs="*", default=[])
    parser.add_argument("--root", type=Path, default=ROOT)
    options = parser.parse_args(arguments)
    ROOT = options.root.resolve()
    if options.readiness:
        errors: list[str] = []
        validate_quality_readiness_contract(errors)
        for error in errors:
            print(error)
        return int(bool(errors))
    errors = validate_changed_markdown(
        options.files, options.removed_files, options.asset_files
    )
    if errors:
        print("Markdown validation failed:")
        for error in errors:
            print(f"- {error}")
        return 1
    changed_count = len(options.files) + len(options.asset_files)
    print(f"Markdown validation passed for {changed_count} changed file(s)")
    return 0


def _validate_quality_row(row_number: int, raw_row: str, errors: list[str]) -> None:
    cells = [cell.strip() for cell in raw_row.strip("|").split("|")]
    if len(cells) != len(QUALITY_TABLE_COLUMNS):
        errors.append(
            f"docs/quality.md readiness row has wrong column count: row {row_number}"
        )
        return
    row = dict(zip(QUALITY_TABLE_COLUMNS, cells, strict=True))
    criterion = row["Criterion"]
    measure = row["How it is measured"]
    evidence = row["Evidence"]
    status = row["Status"]
    blocking = row["Blocking issues"]
    if not criterion.startswith("IQS-"):
        errors.append(
            "docs/quality.md readiness rows must use IQS-* criterion ids: "
            f"{criterion!r}"
        )
    if not measure or measure == "-":
        errors.append(
            "docs/quality.md readiness rows must define a measurable check: "
            f"{criterion!r}"
        )
    if "](" not in evidence:
        errors.append(
            f"docs/quality.md readiness rows must include evidence links: {criterion!r}"
        )
    if status not in QUALITY_ALLOWED_STATUSES:
        errors.append(
            "docs/quality.md readiness status must be one of "
            f"{sorted(QUALITY_ALLOWED_STATUSES)}; got {status!r} in {criterion!r}"
        )
    if status == "Blocked":
        if QUALITY_ISSUE_REFERENCE.search(blocking) is None and "](" not in blocking:
            errors.append(
                "blocked readiness rows must reference an issue or evidence: "
                f"{criterion!r}"
            )
    elif blocking not in {"", "-", "None", "Not applicable by scope"} and (
        QUALITY_ISSUE_REFERENCE.search(blocking) is None and "](" not in blocking
    ):
        errors.append(
            "non-blocked readiness rows may only use issue/evidence references "
            "or explicit empty values: "
            f"{criterion!r}"
        )


def validate_quality_readiness_contract(errors: list[str]) -> None:
    """Validate measurable quality readiness criteria and blocker references."""
    path = ROOT / "docs" / "quality.md"
    try:
        markdown = path.read_text(encoding="utf-8")
    except OSError as ex:
        errors.append(f"failed reading docs/quality.md: {ex}")
        return

    if QUALITY_CONTRACT_HEADING not in markdown:
        errors.append(
            "docs/quality.md must define a '## 1.0 readiness contract' section"
        )
        return
    if QUALITY_CADENCE_HEADING not in markdown:
        errors.append(
            "docs/quality.md must define a '## Stable release review cadence' section"
        )

    lines = markdown.splitlines()
    heading_index = lines.index(QUALITY_CONTRACT_HEADING)
    table_lines: list[str] = []
    for line in lines[heading_index + 1 :]:
        if line.startswith("## "):
            break
        if line.startswith("|"):
            table_lines.append(line)

    if len(table_lines) < 3:
        errors.append("docs/quality.md readiness contract must include a table")
        return

    header = [cell.strip() for cell in table_lines[0].strip("|").split("|")]
    if tuple(header) != QUALITY_TABLE_COLUMNS:
        errors.append(
            "docs/quality.md readiness table columns must be exactly: "
            + ", ".join(QUALITY_TABLE_COLUMNS)
        )
        return

    for row_number, raw_row in enumerate(table_lines[2:], start=1):
        _validate_quality_row(row_number, raw_row, errors)


if __name__ == "__main__":
    raise SystemExit(main())
