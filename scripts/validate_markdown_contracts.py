"""Repository validation contracts for documentation and workflow policy."""

from __future__ import annotations

# These functions run after validate_repository.main() disables bytecode writes.
# ruff: noqa: F403, F405
from scripts.validate_repository import *


def validate_markdown_links_and_headings(errors: list[str]) -> None:
    """Validate required documentation headings and local links/fragments."""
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
        for match in MARKDOWN_LINK.finditer(source_text):
            target = match.group(1).strip()
            if (
                not target
                or target.startswith(("http://", "https://", "mailto:"))
                or target.startswith("<")
            ):
                continue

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

            if fragment:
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
        cells = [cell.strip() for cell in raw_row.strip("|").split("|")]
        if len(cells) != len(QUALITY_TABLE_COLUMNS):
            errors.append(
                "docs/quality.md readiness row has wrong column count: "
                f"row {row_number}"
            )
            continue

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
                "docs/quality.md readiness rows must include evidence links: "
                f"{criterion!r}"
            )
        if status not in QUALITY_ALLOWED_STATUSES:
            errors.append(
                "docs/quality.md readiness status must be one of "
                f"{sorted(QUALITY_ALLOWED_STATUSES)}; got {status!r} in {criterion!r}"
            )
        if status == "Blocked":
            if (
                QUALITY_ISSUE_REFERENCE.search(blocking) is None
                and "](" not in blocking
            ):
                errors.append(
                    "blocked readiness rows must reference an issue or evidence: "
                    f"{criterion!r}"
                )
        elif blocking not in {"", "-", "None", "Not applicable by scope"}:
            if (
                QUALITY_ISSUE_REFERENCE.search(blocking) is None
                and "](" not in blocking
            ):
                errors.append(
                    "non-blocked readiness rows may only use issue/evidence references "
                    "or explicit empty values: "
                    f"{criterion!r}"
                )
