"""Contracts for documentation assets and the references that point to them."""

from __future__ import annotations

import os
import subprocess
import sys
from itertools import takewhile
from pathlib import Path

import pytest

from scripts.repository.quality import validate_changes as changes
from scripts.repository.quality import validate_markdown_contracts as markdown

PROJECT_ROOT = Path(__file__).resolve().parents[3]
TARGET = "assets/home-assistant/experimental-ac-dc-options.png"
ASSET = f"docs/{TARGET}"
GUIDE = "docs/guide.md"
UNDECODABLE_IMAGE = b"\x89PNG\r\n\x1a\n\xff"
REFERENCES = (
    pytest.param(f"![Options form]({TARGET})", id="alt-text"),
    pytest.param(f"![]({TARGET})", id="empty-alt-text"),
    pytest.param(f'<img src="{TARGET}">', id="html-img"),
)


def _git(root: Path, *args: str) -> None:
    result = subprocess.run(
        ("git", *args),
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
        env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
    )
    assert result.returncode == 0, result.stderr


def _commit(root: Path) -> None:
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", "fixture")


def _publish_base(root: Path) -> None:
    _commit(root)
    _git(root, "update-ref", "refs/remotes/origin/devel", "HEAD")


def _write_asset(root: Path, relative: str, content: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _arguments(plan: changes.Plan, flag: str) -> tuple[str, ...]:
    command = next(check.command for check in plan.checks if check.name == "markdown")
    values = command[command.index(flag) + 1 :]
    return tuple(takewhile(lambda value: not value.startswith("--"), values))


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a Git repository with valid documents and a real Markdown check."""
    repository = tmp_path / "repo"
    repository.mkdir()
    _git(repository, "init", "--quiet")
    _git(repository, "config", "user.name", "Asset Test")
    _git(repository, "config", "user.email", "asset-test@example.invalid")
    for relative, headings in markdown.REQUIRED_MARKDOWN_HEADINGS.items():
        path = repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(sorted(headings)) + "\n", encoding="utf-8")
    (repository / GUIDE).write_text("# Guide\n", encoding="utf-8")
    _publish_base(repository)
    monkeypatch.setattr(changes, "ROOT", repository)
    monkeypatch.setattr(markdown, "ROOT", repository)
    monkeypatch.setenv("PYTHONPATH", str(PROJECT_ROOT))
    monkeypatch.setitem(
        changes.CHECKS,
        "pre-commit-changed",
        changes.Check("pre-commit-changed", (sys.executable, "-c", "pass"), "no-op"),
    )
    return repository


@pytest.mark.parametrize("operation", ("add", "modify"))
@pytest.mark.parametrize("relative", (ASSET, "docs/assets/DIAGRAM.PNG"))
def test_existing_asset_selects_only_documentation_checks(
    root: Path, operation: str, relative: str
) -> None:
    if operation == "modify":
        _write_asset(root, relative, b"previous image")
        _publish_base(root)
    _write_asset(root, relative, UNDECODABLE_IMAGE)
    _commit(root)

    plan = changes.make_plan(cwd=root)

    assert plan.paths == (relative,)
    assert plan.profiles == ("DOCS",)
    assert {check.name for check in plan.checks} == {"pre-commit-changed", "markdown"}
    assert _arguments(plan, "--asset-files") == (relative,)
    assert _arguments(plan, "--files") == ()
    assert _arguments(plan, "--removed-files") == ()
    assert changes.run_plan(plan) == 0


@pytest.mark.parametrize("operation", ("delete", "rename"))
@pytest.mark.parametrize("reference", REFERENCES)
def test_removing_referenced_asset_fails_and_recovers(
    root: Path,
    capfd: pytest.CaptureFixture[str],
    operation: str,
    reference: str,
) -> None:
    asset = _write_asset(root, ASSET, UNDECODABLE_IMAGE)
    guide = root / GUIDE
    guide.write_text(f"# Guide\n\n{reference}\n", encoding="utf-8")
    _publish_base(root)
    repaired = "# Guide\n"
    if operation == "delete":
        asset.unlink()
    else:
        asset.rename(asset.with_name("renamed.png"))
        repaired += "\n" + reference.replace(asset.name, "renamed.png") + "\n"
    _commit(root)

    plan = changes.make_plan(cwd=root)

    assert plan.profiles == ("DOCS",)
    assert _arguments(plan, "--removed-files") == (ASSET,)
    assert changes.run_plan(plan) == 1
    assert (
        f"broken incoming markdown link in {GUIDE}: {TARGET}" in capfd.readouterr().out
    )

    guide.write_text(repaired, encoding="utf-8")
    _commit(root)
    recovered = changes.make_plan(cwd=root)
    assert recovered.profiles == ("DOCS",)
    assert changes.run_plan(recovered) == 0


def test_deleting_unreferenced_asset_passes_without_full(root: Path) -> None:
    asset = _write_asset(root, ASSET, UNDECODABLE_IMAGE)
    _publish_base(root)
    asset.unlink()
    _commit(root)

    plan = changes.make_plan(cwd=root)

    assert plan.profiles == ("DOCS",)
    assert {check.name for check in plan.checks} == {"markdown"}
    assert changes.run_plan(plan) == 0


@pytest.mark.parametrize("reference", REFERENCES)
def test_changed_document_rejects_missing_image_and_recovers(
    root: Path, reference: str
) -> None:
    (root / GUIDE).write_text(f"# Guide\n\n{reference}\n", encoding="utf-8")

    assert markdown.validate_changed_markdown([GUIDE]) == [
        f"broken local markdown link in {GUIDE}: {TARGET}"
    ]

    _write_asset(root, ASSET, UNDECODABLE_IMAGE)
    assert markdown.validate_changed_markdown([GUIDE]) == []


def test_asset_content_is_never_parsed_as_markdown(root: Path) -> None:
    relative = "docs/assets/icon.svg"
    _write_asset(root, relative, b"<svg><text>[missing](missing.md)</text></svg>")
    (root / GUIDE).write_text("![Icon](assets/icon.svg#view)\n", encoding="utf-8")

    assert markdown.validate_changed_markdown([], [], [relative]) == []
    assert markdown.validate_changed_markdown([GUIDE]) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    (
        ('![Alt](image.png "Title")', ["image.png"]),
        ("![Alt](<my image.png>)", ["my image.png"]),
        ("[![](image.png)](https://example.invalid)", ["image.png"]),
        ("[![thumb](https://e.invalid/t.png)](assets/x.png)", ["assets/x.png"]),
        ("![a [b] c](assets/x.png)", ["assets/x.png"]),
        ("<IMG alt='a > b' SRC=\"image.png\" />", ["image.png"]),
        ("<img\n  width=3\n  src=image.png>", ["image.png"]),
        ('<img data-src="other.png" alt="src=no.png" src="image.png">', ["image.png"]),
        ('<img src="https://example.invalid/image.png">', []),
        ('<img src="data:image/png;base64,AA==">', []),
        ('<img alt="no source">', []),
    ),
)
def test_local_reference_forms(text: str, expected: list[str]) -> None:
    assert list(markdown.local_references(text)) == expected


def test_reference_path_ignores_query_and_decodes_escapes() -> None:
    assert markdown.split_link_target("my%20image.png?raw=true#view") == (
        "my image.png",
        "view",
    )
