"""Write stable machine-readable and human-readable audit reports."""

from __future__ import annotations

import hashlib
import io
import json
import platform
import re
import tokenize
import tomllib
from collections import Counter
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from scripts.quality_audit.source import IGNORED_DIRECTORIES, source_files
from scripts.repository.quality.check_module_sizes import function_span_inventory

PYLINT_SCOPE_ORDER = (
    "integration/scripts",
    "tests",
    "Duplicate code (cross-scope)",
)


def _tool_versions() -> dict[str, str]:
    versions = {"python": platform.python_version()}
    for package in ("radon", "vulture", "pylint"):
        try:
            versions[package] = version(package)
        except PackageNotFoundError as error:
            raise RuntimeError(
                f"required audit tool is not installed: {package}"
            ) from error
    return versions


def _json(path: Path, content: Any) -> None:
    path.write_text(
        json.dumps(content, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _atomic_text(path: Path, content: str) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _atomic_json(path: Path, content: Any) -> None:
    _atomic_text(path, json.dumps(content, indent=2, sort_keys=True) + "\n")


def _complexity_blocks(data: dict[str, Any]) -> list[dict[str, Any]]:
    blocks = []
    for path, entries in data.items():
        if not isinstance(entries, list):
            continue
        for item in entries:
            if isinstance(item, dict):
                blocks.append({"path": path, **item})
    return blocks


def _mi_summary(data: dict[str, Any]) -> tuple[float | None, list[dict[str, Any]]]:
    rows = [
        {"path": path, **item}
        for path, item in data.items()
        if isinstance(item, dict) and isinstance(item.get("mi"), (int, float))
    ]
    if not rows:
        return None, []
    return round(sum(row["mi"] for row in rows) / len(rows), 2), sorted(
        rows, key=lambda row: (row["mi"], row["path"])
    )


def _scope(path: str) -> str:
    return (
        "tests"
        if path.replace("\\", "/").startswith("tests/")
        else "integration/scripts"
    )


def _pylint_scope(item: dict[str, Any]) -> str:
    if str(item.get("message-id", "")) == "R0801":
        return "Duplicate code (cross-scope)"
    return _scope(str(item.get("path", "")))


def _vulture_impact(message: str) -> str:
    lower = message.lower()
    if "unreachable" in lower:
        return "unreachable code candidate"
    if "function" in lower or "method" in lower or "class" in lower:
        return "unused callable or class candidate"
    if "import" in lower:
        return "unused import candidate"
    return "unused value candidate"


def _pylint_counts(findings: list[dict[str, Any]]) -> dict[str, Counter[str]]:
    counts: dict[str, Counter[str]] = {scope: Counter() for scope in PYLINT_SCOPE_ORDER}
    for item in findings:
        scope = _pylint_scope(item)
        counts[scope][str(item.get("message-id", "unknown"))] += 1
    return counts


def _format_pylint_scope_counts(findings: list[dict[str, Any]]) -> str:
    counts = _pylint_counts(findings)
    return "; ".join(
        f"{scope}: {dict(sorted(counts[scope].items()))}"
        for scope in PYLINT_SCOPE_ORDER
    )


def _difference(
    current: list[dict[str, Any]],
    previous: list[dict[str, Any]],
    fields: tuple[str, ...],
) -> tuple[int, int]:
    def keys(items: list[dict[str, Any]]) -> Counter[tuple[str, ...]]:
        return Counter(
            tuple(str(item.get(field, "")) for field in fields) for item in items
        )

    left = keys(current)
    right = keys(previous)
    added = sum((left - right).values())
    removed = sum((right - left).values())
    return added, removed


def _function_hotspots(root: Path) -> list[dict[str, Any]]:
    inventory = function_span_inventory(root)
    rows: list[dict[str, Any]] = [
        {"path": path, "name": name, "lines": lines, "limit": limit}
        for path, name, lines, limit in inventory
    ]
    rows.sort(key=lambda row: (-row["lines"], row["path"], row["name"]))
    selected = rows[:15]
    known = {(row["path"], row["name"]) for row in selected}
    selected.extend(
        row
        for row in rows
        if row["lines"] >= row["limit"] * 0.8
        and (row["path"], row["name"]) not in known
    )
    return selected


def _cc_by_rank(blocks: list[dict[str, Any]]) -> Counter[str]:
    return Counter(str(item.get("rank", "?")) for item in blocks)


def _format_complexities(blocks: list[dict[str, Any]], limit: int = 20) -> list[str]:
    rows = sorted(
        blocks,
        key=lambda item: (
            -int(item.get("complexity", 0)),
            str(item.get("path", "")),
            int(item.get("lineno", 0)),
        ),
    )[:limit]
    return [
        f"- `{row.get('path')}:{row.get('lineno')}` `{row.get('name')}` — "
        f"{row.get('complexity')} ({row.get('rank')})"
        for row in rows
    ] or ["- None"]


def _format_pylint(findings: list[dict[str, Any]]) -> list[str]:
    grouped: dict[str, list[dict[str, Any]]] = {
        scope: [] for scope in PYLINT_SCOPE_ORDER
    }
    for item in findings:
        grouped[_pylint_scope(item)].append(item)
    for rows in grouped.values():
        rows.sort(
            key=lambda item: (str(item.get("path", "")), int(item.get("line", 0)))
        )

    reserved = {scope: grouped[scope][:10] for scope in PYLINT_SCOPE_ORDER}
    visible = [item for scope in PYLINT_SCOPE_ORDER for item in reserved[scope]]
    remaining_capacity = 30 - len(visible)
    if remaining_capacity:
        remaining = [
            item
            for scope in PYLINT_SCOPE_ORDER
            for item in grouped[scope][len(reserved[scope]) :]
        ]
        visible.extend(remaining[:remaining_capacity])

    lines = [
        f"- `{_pylint_scope(item)}` `{item.get('path')}:{item.get('line')}` "
        f"{item.get('message-id')}: {item.get('message')}"
        for item in visible
    ]
    if len(findings) > len(visible):
        lines.append(
            f"- {len(findings) - len(visible)} additional findings are listed in `candidate-pylint.json`."
        )
    return lines or ["- None"]


def _format_vulture(findings: list[dict[str, Any]]) -> list[str]:
    grouped: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for item in findings:
        key = (int(item["confidence"]), _vulture_impact(str(item["message"])))
        grouped.setdefault(key, []).append(item)
    lines: list[str] = []
    for (confidence, impact), items in sorted(grouped.items(), reverse=True):
        lines.append(f"### {confidence}% confidence — {impact} ({len(items)})")
        lines.extend(
            f"- `{item['path']}:{item['line']}` {item['message']}" for item in items[:8]
        )
        if len(items) > 8:
            lines.append(f"- {len(items) - 8} more; see `candidate-vulture.txt`.")
    return lines or ["- None"]


def _ruff_structural_exceptions(root: Path) -> list[str]:
    config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    lint = config.get("tool", {}).get("ruff", {}).get("lint", {})
    rules = {"C901", "PLR0912", "PLR0915"}
    lines: list[str] = []
    ignored = lint.get("ignore", [])
    if isinstance(ignored, str):
        ignored = [ignored]
    if isinstance(ignored, list):
        lines.extend(
            f"- Global Ruff ignore: `{rule}`." for rule in sorted(rules & set(ignored))
        )
    per_file = lint.get("per-file-ignores", {})
    if isinstance(per_file, dict):
        for pattern, configured in sorted(per_file.items()):
            values = [configured] if isinstance(configured, str) else configured
            if isinstance(values, list):
                matched = sorted(
                    rules.intersection(item for item in values if isinstance(item, str))
                )
                if matched:
                    lines.append(
                        f"- `{pattern}` ignores {', '.join(f'`{rule}`' for rule in matched)}."
                    )
    inline = re.compile(r"#\s*(?:ruff:\s*)?noqa(?::\s*([A-Z0-9, ]+))?", re.IGNORECASE)
    for relative in source_files(root):
        path = root / relative
        source = path.read_text(encoding="utf-8")
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type != tokenize.COMMENT:
                continue
            match = inline.search(token.string)
            if match is None:
                continue
            codes = {
                code.strip().upper() for code in (match.group(1) or "ALL").split(",")
            }
            matched = sorted(rules.intersection(codes))
            if matched or "ALL" in codes:
                named_rules = matched or ["ALL"]
                lines.append(
                    f"- `{relative.as_posix()}:{token.start[0]}` inline noqa for "
                    f"{', '.join(f'`{rule}`' for rule in named_rules)}."
                )
    return lines or [
        "- None found in the candidate's Ruff configuration or owned source."
    ]


def _comparison_lines(
    candidate: dict[str, Any], baseline: dict[str, Any] | None
) -> list[str]:
    if baseline is None:
        return ["No comparison baseline was supplied."]
    cc_now = _complexity_blocks(candidate["radon"]["integration_scripts"])
    cc_old = _complexity_blocks(baseline["radon"]["integration_scripts"])
    v_now, v_old = candidate["vulture"]["findings"], baseline["vulture"]["findings"]
    p_now, p_old = candidate["pylint"]["findings"], baseline["pylint"]["findings"]
    cc_added, cc_removed = _difference(cc_now, cc_old, ("path", "name", "rank"))
    v_added, v_removed = _difference(v_now, v_old, ("path", "message"))
    p_added, p_removed = _difference(p_now, p_old, ("path", "message-id", "message"))
    current_scopes = _pylint_counts(p_now)
    baseline_scopes = _pylint_counts(p_old)
    return [
        f"- Radon C+ blocks: {len(cc_old)} → {len(cc_now)} "
        f"({cc_added} added, {cc_removed} removed by path/name/rank).",
        f"- Vulture candidates: {len(v_old)} → {len(v_now)} "
        f"({v_added} added, {v_removed} removed by path/message).",
        f"- Pylint structural findings: {len(p_old)} → {len(p_now)} "
        f"({p_added} added, {p_removed} removed by path/message).",
        "- Pylint findings by scope: "
        + "; ".join(
            f"{scope} {sum(baseline_scopes[scope].values())} → "
            f"{sum(current_scopes[scope].values())}"
            for scope in PYLINT_SCOPE_ORDER
        )
        + ".",
        "Line movement can affect exact locations; these counts compare stable names and messages.",
    ]


def _write_raw(output: Path, label: str, report: dict[str, Any]) -> None:
    radon = report["radon"]
    _json(
        output / f"{label}-radon-complexity-integration-scripts.json",
        radon["integration_scripts"],
    )
    _json(output / f"{label}-radon-complexity-tests.json", radon["tests"])
    _json(output / f"{label}-radon-maintainability.json", radon["maintainability"])
    (output / f"{label}-vulture.txt").write_text(
        report["vulture"]["raw"], encoding="utf-8"
    )
    (output / f"{label}-pylint.json").write_text(
        report["pylint"]["raw"], encoding="utf-8"
    )


def write_reports(
    output: Path,
    candidate_root: Path,
    candidate_sha: str,
    candidate_tree: str,
    candidate_source_sha256: str,
    candidate_worktree_clean: bool,
    evidence_kind: str,
    candidate: dict[str, Any],
    baseline_sha: str | None,
    baseline_tree: str | None,
    baseline_source_sha256: str | None,
    baseline_worktree_clean: bool | None,
    baseline: dict[str, Any] | None,
    duration: float,
    analysis_policy: dict[str, Any],
) -> None:
    """Write analyzer outputs, metadata, and the release review summary."""
    output.mkdir(parents=True, exist_ok=True)
    audit_path = output / "audit.json"
    audit_path.unlink(missing_ok=True)
    (output / ".audit.json.tmp").unlink(missing_ok=True)
    (output / "summary.md").unlink(missing_ok=True)
    (output / ".summary.md.tmp").unlink(missing_ok=True)
    _write_raw(output, "candidate", candidate)
    if baseline is not None:
        _write_raw(output, "baseline", baseline)
    versions = _tool_versions()
    metadata = {
        "status": "completed",
        "candidate_sha": candidate_sha,
        "candidate_tree": candidate_tree,
        "candidate_source_inventory_sha256": candidate_source_sha256,
        "candidate_worktree_clean": candidate_worktree_clean,
        "analysis_policy": analysis_policy,
        "vulture_config_sha256": hashlib.sha256(
            Path(__file__).with_name("vulture.toml").read_bytes()
        ).hexdigest(),
        "evidence_kind": evidence_kind,
        "baseline_sha": baseline_sha,
        "baseline_tree": baseline_tree,
        "baseline_source_inventory_sha256": baseline_source_sha256,
        "baseline_worktree_clean": baseline_worktree_clean,
        "python_version": versions["python"],
        "analyzer_versions": {
            key: value for key, value in versions.items() if key != "python"
        },
        "source_roots": list(("custom_components/allpowers_ble", "scripts", "tests")),
        "excluded_directories": sorted(IGNORED_DIRECTORIES)
        + [".pytest-tmp-*", ".pytest_cache-*", "symlinked directories and files"],
        "candidate_source_count": candidate["source_count"],
        "baseline_source_count": baseline["source_count"] if baseline else None,
        "duration_seconds": round(duration, 2),
        "analyzer_commands": {
            "candidate": candidate["commands"],
            "baseline": baseline["commands"] if baseline else None,
        },
        "analyzer_exit_codes": {
            "candidate": candidate["exit_codes"],
            "baseline": baseline["exit_codes"] if baseline else None,
        },
        "analyzer_durations_seconds": {
            "candidate": {
                "radon": candidate["radon"]["durations"],
                "vulture": candidate["vulture"]["duration"],
                "pylint": candidate["pylint"]["duration"],
            },
            "baseline": (
                {
                    "radon": baseline["radon"]["durations"],
                    "vulture": baseline["vulture"]["duration"],
                    "pylint": baseline["pylint"]["duration"],
                }
                if baseline
                else None
            ),
        },
        "finding_counts": {
            "candidate": _finding_counts(candidate),
            "baseline": _finding_counts(baseline) if baseline else None,
        },
        "ruff_structural_exceptions": _ruff_structural_exceptions(candidate_root),
        "limitations": [
            "Static analyzer findings require human review; they do not prove runtime reachability or correctness.",
            "Home Assistant dynamic registration, pytest fixtures, callbacks, and CLI entry points can produce false positives.",
            "No BLE behavior or physical-device behavior is evaluated by this audit.",
        ],
    }
    _write_summary(output / "summary.md", metadata, candidate_root, candidate, baseline)
    _atomic_json(audit_path, metadata)


def _finding_counts(report: dict[str, Any]) -> dict[str, Any]:
    cc = _complexity_blocks(report["radon"]["integration_scripts"])
    tests = _complexity_blocks(report["radon"]["tests"])
    return {
        "radon_integration_scripts_c_and_above_blocks": dict(
            sorted(_cc_by_rank(cc).items())
        ),
        "radon_tests_by_rank": dict(sorted(_cc_by_rank(tests).items())),
        "vulture": len(report["vulture"]["findings"]),
        "pylint": dict(
            sorted(
                Counter(
                    str(item.get("message-id", "unknown"))
                    for item in report["pylint"]["findings"]
                ).items()
            )
        ),
    }


def _write_summary(
    output: Path,
    metadata: dict[str, Any],
    candidate_root: Path,
    candidate: dict[str, Any],
    baseline: dict[str, Any] | None,
) -> None:
    cc = _complexity_blocks(candidate["radon"]["integration_scripts"])
    test_cc = _complexity_blocks(candidate["radon"]["tests"])
    mi, mi_rows = _mi_summary(candidate["radon"]["maintainability"])
    pylint = candidate["pylint"]["findings"]
    lines = [
        "# Release quality audit",
        "",
        "## Revision and tools",
        "",
        f"- Audited SHA: `{metadata['candidate_sha']}`.",
        f"- Audited tree: `{metadata['candidate_tree']}`.",
        f"- Owned-source inventory SHA-256: `{metadata['candidate_source_inventory_sha256']}`.",
        f"- Audited checkout clean: `{metadata['candidate_worktree_clean']}`.",
        f"- Evidence kind: `{metadata['evidence_kind']}`.",
        f"- Baseline SHA: `{metadata['baseline_sha'] or 'not supplied'}`.",
        f"- Baseline tree: `{metadata['baseline_tree'] or 'not supplied'}`.",
        f"- Python: {metadata['python_version']}.",
        "- Analyzers: "
        + ", ".join(
            f"{name} {value}" for name, value in metadata["analyzer_versions"].items()
        )
        + ".",
        f"- Source files: {candidate['source_count']} (integration/scripts: "
        f"{sum(1 for path in candidate['source_files'] if not path.startswith('tests/'))}; "
        f"tests: {sum(1 for path in candidate['source_files'] if path.startswith('tests/'))}).",
        "- Exclusions: "
        + ", ".join(f"`{item}`" for item in metadata["excluded_directories"])
        + ".",
        f"- Duration: {metadata['duration_seconds']} seconds.",
        "- Completion marker: `audit.json` with `status: completed`; a missing marker means incomplete.",
        f"- Candidate analyzer exit codes: `{metadata['analyzer_exit_codes']['candidate']}`. "
        "Finding-specific exit codes are accepted only with valid finding output; findings are advisory.",
        f"- Analysis policy: `{json.dumps(metadata['analysis_policy'], sort_keys=True)}`.",
        f"- Vulture policy SHA-256: `{metadata['vulture_config_sha256']}`.",
        "",
        "## Radon complexity and maintainability",
        "",
        "Radon rank bands: A 1–5, B 6–10, C 11–20, D 21–30, E 31–40, F 41+. "
        "Integration/scripts output includes C and above, ordered by complexity; test ranks are advisory. "
        "Counts include top-level classes, functions, and methods; nested closures remain in raw JSON and are not counted as separate blocks.",
        "",
        f"Integration/scripts C-and-above Radon blocks (classes, functions and methods): {len(cc)} "
        f"({dict(sorted(_cc_by_rank(cc).items()))}).",
        *(_format_complexities(cc)),
        "",
        f"Test Radon blocks (advisory): {len(test_cc)} "
        f"({dict(sorted(_cc_by_rank(test_cc).items()))}).",
        *(_format_complexities(test_cc)),
        "",
        f"Mean Radon MI: {mi if mi is not None else 'unavailable'}; "
        "lowest-MI modules are included in the raw report.",
    ]
    if mi_rows:
        lines.extend(
            f"- `{row['path']}`: MI {row['mi']} ({row.get('rank', '?')})."
            for row in mi_rows[:10]
        )
    lines.extend(
        [
            "",
            "## Function span context",
            "",
            "Reuses the approved #475 AST span inventory (200 lines for integration/scripts; 300 for tests); no second size policy is applied.",
        ]
    )
    for row in _function_hotspots(candidate_root):
        lines.append(
            f"- `{row['path']}` `{row['name']}`: {row['lines']}/{row['limit']} lines."
        )
    lines.extend(
        [
            "",
            "## Vulture candidates (60% minimum confidence)",
            "",
            *_format_vulture(candidate["vulture"]["findings"]),
            "",
            "## Pylint structural findings",
            "",
            "Enabled: duplicate-code, unreachable, too-many-branches, too-many-statements. "
            "Branch, statement, and duplicate-line thresholds are explicitly 15, 80, and 4. "
            "Metrics/counting semantics differ from Ruff's mandatory integration/scripts policy.",
            f"Pylint findings by category: {_format_pylint_scope_counts(pylint)}.",
            "Duplicate-code findings are reported separately because Pylint's diagnostic path does not reliably identify the modules containing duplicated code. This category means Pylint analyzed the owned source trees together; it does not assert that every duplicate spans production and tests. Original paths and messages remain below and in the raw JSON.",
            *_format_pylint(pylint),
            "",
            "## Ruff structural exceptions",
            "",
            *metadata["ruff_structural_exceptions"],
            "",
            "## Baseline comparison",
            "",
            *_comparison_lines(candidate, baseline),
            "",
            "## Limitations",
            "",
            *[f"- {item}" for item in metadata["limitations"]],
            "- Configuration and analyzer versions are those recorded in `audit.json`; raw reports are supplied beside this summary.",
            "",
        ]
    )
    _atomic_text(output, "\n".join(lines))
