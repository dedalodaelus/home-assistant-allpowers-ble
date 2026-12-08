"""Fixture-based regression tests for protected import boundaries."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts.check_architecture import check_architecture

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def write_module(root: Path, relative: str, source: str) -> None:
    """Write a protected module and create its parent packages."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    current = path.parent
    package_root = root / "custom_components" / "allpowers_ble"
    while current != root and current != package_root:
        init = current / "__init__.py"
        init.touch(exist_ok=True)
        current = current.parent


def messages(root: Path) -> list[str]:
    """Return stable checker diagnostics for a fixture tree."""
    return [violation.format() for violation in check_architecture(root)]


def test_valid_layered_graph_passes(tmp_path: Path) -> None:
    write_module(
        tmp_path,
        "custom_components/allpowers_ble/protocol/models.py",
        "from dataclasses import dataclass\n",
    )
    write_module(
        tmp_path,
        "custom_components/allpowers_ble/device_client/model_support.py",
        "from enum import Enum\n",
    )
    write_module(
        tmp_path,
        "custom_components/allpowers_ble/device_client/decisions/pure.py",
        "from ..model_support import ModelFeature\nfrom ...protocol.models import State\n",
    )
    write_module(
        tmp_path,
        "custom_components/allpowers_ble/hil/core.py",
        "from ..device_client.models import Snapshot\nfrom ..protocol.models import State\n",
    )
    assert messages(tmp_path) == []


@pytest.mark.parametrize(
    ("relative", "source", "imported"),
    [
        (
            "custom_components/allpowers_ble/protocol/bad.py",
            "import homeassistant.core\n",
            "homeassistant.core",
        ),
        (
            "custom_components/allpowers_ble/protocol/bad.py",
            "from .. import client\n",
            "custom_components.allpowers_ble.client",
        ),
        (
            "custom_components/allpowers_ble/device_client/bad.py",
            "from ..hil import core\n",
            "custom_components.allpowers_ble.hil",
        ),
    ],
)
def test_direct_absolute_and_relative_violations_are_actionable(
    tmp_path: Path, relative: str, source: str, imported: str
) -> None:
    write_module(tmp_path, relative, source)
    if "from .. import client" in source:
        write_module(
            tmp_path,
            "custom_components/allpowers_ble/client.py",
            "class Adapter: ...\n",
        )
    diagnostic = "\n".join(messages(tmp_path))
    assert relative in diagnostic
    assert imported in diagnostic
    assert "must" in diagnostic


def test_import_inside_function_is_checked(tmp_path: Path) -> None:
    relative = "custom_components/allpowers_ble/protocol/lazy.py"
    write_module(
        tmp_path,
        relative,
        "def decode() -> None:\n    import custom_components.allpowers_ble.client\n",
    )
    diagnostic = "\n".join(messages(tmp_path))
    assert f"{relative}:2" in diagnostic
    assert "custom_components.allpowers_ble.client" in diagnostic


def test_import_inside_conditional_is_checked(tmp_path: Path) -> None:
    relative = "custom_components/allpowers_ble/protocol/conditional.py"
    write_module(
        tmp_path,
        relative,
        "if False:\n    from custom_components.allpowers_ble import client\n",
    )
    write_module(
        tmp_path,
        "custom_components/allpowers_ble/client.py",
        "class Adapter: ...\n",
    )
    diagnostic = "\n".join(messages(tmp_path))
    assert f"{relative}:2" in diagnostic
    assert "custom_components.allpowers_ble.client" in diagnostic


def test_indirect_forbidden_dependency_reports_chain(tmp_path: Path) -> None:
    write_module(
        tmp_path,
        "custom_components/allpowers_ble/device_client/core.py",
        "from . import helper\n",
    )
    write_module(
        tmp_path,
        "custom_components/allpowers_ble/device_client/helper.py",
        "import homeassistant.core\n",
    )
    diagnostic = "\n".join(messages(tmp_path))
    assert "dependency chain:" in diagnostic
    assert (
        "device_client.core -> custom_components.allpowers_ble.device_client.helper"
        in diagnostic
    )
    assert "homeassistant.core" in diagnostic


def test_runtime_cycle_in_protected_graph_is_rejected(tmp_path: Path) -> None:
    write_module(
        tmp_path,
        "custom_components/allpowers_ble/protocol/first.py",
        "from . import second\n",
    )
    write_module(
        tmp_path,
        "custom_components/allpowers_ble/protocol/second.py",
        "from . import first\n",
    )
    diagnostic = "\n".join(messages(tmp_path))
    assert "runtime import cycles" in diagnostic
    assert "first" in diagnostic and "second" in diagnostic


def test_legitimate_type_only_owner_reference_is_not_a_runtime_cycle(
    tmp_path: Path,
) -> None:
    write_module(
        tmp_path,
        "custom_components/allpowers_ble/device_client/core.py",
        "from . import transactions, commands\nclass AllpowersDeviceClient: ...\n",
    )
    write_module(
        tmp_path,
        "custom_components/allpowers_ble/device_client/transactions.py",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .core import AllpowersDeviceClient\n",
    )
    assert messages(tmp_path) == []


def test_aliased_type_checking_guard_is_treated_as_type_only(
    tmp_path: Path,
) -> None:
    write_module(
        tmp_path,
        "custom_components/allpowers_ble/device_client/core.py",
        "from . import transactions, commands\nclass AllpowersDeviceClient: ...\n",
    )
    write_module(
        tmp_path,
        "custom_components/allpowers_ble/device_client/transactions.py",
        "import typing as t\nif t.TYPE_CHECKING:\n    from .core import AllpowersDeviceClient\n",
    )
    assert messages(tmp_path) == []

    write_module(
        tmp_path,
        "custom_components/allpowers_ble/device_client/commands.py",
        "from typing import TYPE_CHECKING as STATIC\nif STATIC:\n    from .core import AllpowersDeviceClient\n",
    )
    assert messages(tmp_path) == []


def test_type_only_home_assistant_dependency_is_still_forbidden(
    tmp_path: Path,
) -> None:
    write_module(
        tmp_path,
        "custom_components/allpowers_ble/device_client/types.py",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from homeassistant.core import HomeAssistant\n",
    )
    assert "homeassistant.core" in "\n".join(messages(tmp_path))


def test_repository_validator_uses_checker_on_disposable_tree(
    tmp_path: Path,
) -> None:
    checkout = tmp_path / "checkout"
    ignored = shutil.ignore_patterns(
        ".git",
        ".agents",
        ".coverage*",
        ".mypy_cache",
        ".pytest_cache*",
        ".pytest-tmp-*",
        ".ruff_cache",
        ".venv*",
        "__pycache__",
        "dist",
        "htmlcov",
    )
    shutil.copytree(PROJECT_ROOT, checkout, ignore=ignored)
    relative = "custom_components/allpowers_ble/protocol/models.py"
    source = checkout / relative
    with source.open("a", encoding="utf-8") as handle:
        handle.write("\nimport homeassistant.core\n")

    environment = os.environ.copy()
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(
        [sys.executable, str(checkout / "scripts" / "validate_repository.py")],
        cwd=checkout,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"{relative}:" in result.stderr
    assert "homeassistant.core" in result.stderr
