"""Repository-wide Pylint policy contracts."""

from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parents[1]
PYLINT_COMMAND = "pylint --errors-only --recursive=y custom_components scripts tests"


def test_pylint_checks_all_owned_python_trees_without_path_exclusions() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    pylint = config["tool"]["pylint"]

    assert pylint["main"].get("ignore-paths", []) == []
    assert PYLINT_COMMAND in (ROOT / ".github/workflows/ci.yml").read_text(
        encoding="utf-8"
    )
    assert "PYTHONPATH: ." in (ROOT / ".github/workflows/ci.yml").read_text(
        encoding="utf-8"
    )
    for path in ("Makefile", "CONTRIBUTING.md", "docs/development.md"):
        content = (ROOT / path).read_text(encoding="utf-8")
        assert f"PYTHONPATH=. {PYLINT_COMMAND}" in content
