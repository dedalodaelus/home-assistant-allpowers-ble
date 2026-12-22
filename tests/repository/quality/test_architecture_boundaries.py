"""Fixture-based regression tests for protected import boundaries."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from scripts.repository.quality.check_architecture import Violation, check_architecture

PROJECT_ROOT = Path(__file__).resolve().parents[3]
INTEGRATION = "custom_components/allpowers_ble"


def write_module(root: Path, relative: str, source: str) -> None:
    """Write a protected module and create all of its parent packages."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    current = path.parent
    while current != root:
        (current / "__init__.py").touch(exist_ok=True)
        current = current.parent


def find_violation(
    root: Path,
    *,
    source: str,
    line: int,
    target: str,
    rule: str,
) -> Violation:
    """Require a specific source edge and rule, not just any checker failure."""
    violations = check_architecture(root)
    match = next(
        (
            violation
            for violation in violations
            if violation.source == source
            and violation.line == line
            and violation.target == target
            and violation.rule == rule
        ),
        None,
    )
    assert match is not None, "\n".join(v.format() for v in violations)
    return match


def write_valid_graph(root: Path) -> None:
    """Create real owned modules for legal relative and absolute imports."""
    write_module(
        root,
        f"{INTEGRATION}/protocol/models.py",
        "class SettingsData: ...\nclass State: ...\n",
    )
    write_module(
        root,
        f"{INTEGRATION}/protocol/__init__.py",
        "from . import models\nfrom .models import SettingsData\n",
    )
    write_module(
        root,
        f"{INTEGRATION}/protocol/codec.py",
        "from . import models\n"
        "from custom_components.allpowers_ble.protocol import models as public_models\n",
    )
    write_module(
        root,
        f"{INTEGRATION}/device_client/constants.py",
        "from typing import Final\nVALUE: Final = 1\n",
    )
    write_module(
        root,
        f"{INTEGRATION}/device_client/model_support.py",
        "from .model_profiles import ModelFeature\n",
    )
    write_module(
        root,
        f"{INTEGRATION}/device_client/model_profiles.py",
        "class ModelFeature: ...\n",
    )
    write_module(
        root,
        f"{INTEGRATION}/device_client/models.py",
        "from .. import protocol\n"
        "from ..protocol.models import State\n"
        "from .model_support import ModelFeature\n"
        "class Snapshot: ...\n",
    )
    write_module(
        root,
        f"{INTEGRATION}/device_client/observer.py",
        "from .models import Snapshot\nclass Observer: ...\n",
    )
    write_module(root, f"{INTEGRATION}/device_client/core.py", "class Core: ...\n")
    write_module(root, f"{INTEGRATION}/device_client/gatt.py", "class Gatt: ...\n")
    write_module(
        root,
        f"{INTEGRATION}/device_client/decisions/session.py",
        "class SessionDecision: ...\n",
    )
    write_module(
        root,
        f"{INTEGRATION}/device_client/decisions/identity.py",
        "from . import session\n"
        "from ..model_support import ModelFeature\n"
        "class IdentityDecision: ...\n",
    )
    write_module(
        root,
        f"{INTEGRATION}/hil/core.py",
        "from ..device_client import models, observer\n"
        "from ..protocol import SettingsData\n"
        "class Capture: ...\n",
    )
    write_module(
        root,
        f"{INTEGRATION}/hil/client.py",
        "from custom_components.allpowers_ble.protocol import models\n"
        "from ..device_client.models import Snapshot\n"
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n    from .core import Capture\n",
    )


def test_real_layered_graph_accepts_legal_package_import_forms(
    tmp_path: Path,
) -> None:
    write_valid_graph(tmp_path)
    assert check_architecture(tmp_path) == []


@pytest.mark.parametrize(
    ("relative", "source_text", "target", "rule"),
    [
        (
            f"{INTEGRATION}/device_client/__init__.py",
            "from .gatt import Gatt\n",
            "custom_components.allpowers_ble.device_client.gatt",
            "device_client package initializer may depend only on standard-library, protocol, and device-client value APIs",
        ),
        (
            f"{INTEGRATION}/hil/__init__.py",
            "from ..device_client import gatt\n",
            "custom_components.allpowers_ble.device_client.gatt",
            "HIL package initializer may depend only on standard-library, protocol, reusable HIL, and device-client value APIs",
        ),
    ],
)
def test_device_client_and_hil_package_initializers_enforce_parent_import_safety(
    tmp_path: Path, relative: str, source_text: str, target: str, rule: str
) -> None:
    write_valid_graph(tmp_path)
    # The docstring-only initializers in the otherwise valid graph are allowed.
    assert check_architecture(tmp_path) == []

    write_module(tmp_path, relative, source_text)
    find_violation(
        tmp_path,
        source=relative,
        line=1,
        target=target,
        rule=rule,
    )


def test_model_profiles_stays_below_model_support_and_outside_decisions_and_hil(
    tmp_path: Path,
) -> None:
    write_valid_graph(tmp_path)
    assert check_architecture(tmp_path) == []

    profiles = f"{INTEGRATION}/device_client/model_profiles.py"
    write_module(
        tmp_path,
        profiles,
        "from .gatt import Gatt\nclass ModelFeature: ...\n",
    )
    find_violation(
        tmp_path,
        source=profiles,
        line=1,
        target="custom_components.allpowers_ble.device_client.gatt",
        rule="device-client value modules may depend only on their declared pure value dependencies",
    )

    write_module(tmp_path, profiles, "class ModelFeature: ...\n")
    for relative, source_text in (
        (
            f"{INTEGRATION}/device_client/decisions/identity.py",
            "from ..model_profiles import ModelFeature\n",
        ),
        (
            f"{INTEGRATION}/hil/core.py",
            "from ..device_client.model_profiles import ModelFeature\n",
        ),
    ):
        write_module(tmp_path, relative, source_text)
        find_violation(
            tmp_path,
            source=relative,
            line=1,
            target="custom_components.allpowers_ble.device_client.model_profiles",
            rule=(
                "pure decisions may use only standard-library, protocol, sibling decisions, and model_support modules"
                if "/decisions/" in relative
                else "reusable HIL core/client may depend only on standard-library, protocol, and device-client value/observer APIs"
            ),
        )
        write_module(tmp_path, relative, "class Placeholder: ...\n")


def test_mixed_package_import_preserves_unresolved_alias_dependency(
    tmp_path: Path,
) -> None:
    write_valid_graph(tmp_path)
    write_module(
        tmp_path,
        f"{INTEGRATION}/__init__.py",
        "from .const import DOMAIN\nimport homeassistant.core\n",
    )
    write_module(tmp_path, f"{INTEGRATION}/const.py", 'DOMAIN = "allpowers_ble"\n')

    # The existing child-only import resolves to the allowed protocol package.
    assert check_architecture(tmp_path) == []

    models = f"{INTEGRATION}/device_client/models.py"
    write_module(
        tmp_path,
        models,
        "from .. import protocol, DOMAIN\n"
        "from ..protocol.models import State\n"
        "from .model_support import ModelFeature\n"
        "class Snapshot: ...\n",
    )
    find_violation(
        tmp_path,
        source=models,
        line=1,
        target="custom_components.allpowers_ble",
        rule="device-client value modules may depend only on their declared pure value dependencies",
    )

    write_module(
        tmp_path,
        models,
        "from .. import *\n"
        "from ..protocol.models import State\n"
        "from .model_support import ModelFeature\n"
        "class Snapshot: ...\n",
    )
    find_violation(
        tmp_path,
        source=models,
        line=1,
        target="custom_components.allpowers_ble",
        rule="device-client value modules may depend only on their declared pure value dependencies",
    )


@pytest.mark.parametrize(
    ("relative", "source_text", "target", "rule"),
    [
        (
            f"{INTEGRATION}/protocol/bad.py",
            "import bleak\n",
            "bleak",
            "protocol may import only standard-library modules and its own protocol package",
        ),
        (
            f"{INTEGRATION}/protocol/bad.py",
            "import homeassistant.core\n",
            "homeassistant.core",
            "protocol may import only standard-library modules and its own protocol package",
        ),
        (
            f"{INTEGRATION}/device_client/decisions/bad.py",
            "from .. import core\n",
            "custom_components.allpowers_ble.device_client.core",
            "pure decisions may use only standard-library, protocol, sibling decisions, and model_support modules",
        ),
        (
            f"{INTEGRATION}/device_client/decisions/bad.py",
            "from .. import gatt\n",
            "custom_components.allpowers_ble.device_client.gatt",
            "pure decisions may use only standard-library, protocol, sibling decisions, and model_support modules",
        ),
        (
            f"{INTEGRATION}/device_client/core.py",
            "from ..hil import core\n",
            "custom_components.allpowers_ble.hil.core",
            "device_client must not depend on HIL",
        ),
        (
            f"{INTEGRATION}/hil/core.py",
            "from ..device_client import core\n",
            "custom_components.allpowers_ble.device_client.core",
            "reusable HIL core/client may depend only on standard-library, protocol, and device-client value/observer APIs",
        ),
        (
            f"{INTEGRATION}/hil/client.py",
            "from ..device_client import gatt\n",
            "custom_components.allpowers_ble.device_client.gatt",
            "reusable HIL core/client may depend only on standard-library, protocol, and device-client value/observer APIs",
        ),
    ],
)
def test_forbidden_direct_dependencies_report_exact_edges(
    tmp_path: Path, relative: str, source_text: str, target: str, rule: str
) -> None:
    write_valid_graph(tmp_path)
    write_module(tmp_path, relative, source_text)
    find_violation(
        tmp_path,
        source=relative,
        line=1,
        target=target,
        rule=rule,
    )


def test_import_inside_function_is_checked(tmp_path: Path) -> None:
    write_valid_graph(tmp_path)
    relative = f"{INTEGRATION}/protocol/lazy.py"
    write_module(
        tmp_path,
        relative,
        "def decode() -> None:\n    import custom_components.allpowers_ble.client\n",
    )
    write_module(tmp_path, f"{INTEGRATION}/client.py", "class Adapter: ...\n")
    find_violation(
        tmp_path,
        source=relative,
        line=2,
        target="custom_components.allpowers_ble.client",
        rule="protocol may import only standard-library modules and its own protocol package",
    )


def test_import_inside_conditional_is_checked(tmp_path: Path) -> None:
    write_valid_graph(tmp_path)
    relative = f"{INTEGRATION}/protocol/conditional.py"
    write_module(
        tmp_path,
        relative,
        "if False:\n    from custom_components.allpowers_ble import client\n",
    )
    write_module(tmp_path, f"{INTEGRATION}/client.py", "class Adapter: ...\n")
    find_violation(
        tmp_path,
        source=relative,
        line=2,
        target="custom_components.allpowers_ble.client",
        rule="protocol may import only standard-library modules and its own protocol package",
    )


def test_decision_cannot_reach_gatt_through_model_support(
    tmp_path: Path,
) -> None:
    write_valid_graph(tmp_path)
    decision = f"{INTEGRATION}/device_client/decisions/identity.py"
    support = f"{INTEGRATION}/device_client/model_support.py"
    write_module(tmp_path, support, "from . import gatt\nclass ModelFeature: ...\n")

    find_violation(
        tmp_path,
        source=support,
        line=1,
        target="custom_components.allpowers_ble.device_client.gatt",
        rule="device-client value modules may depend only on their declared pure value dependencies",
    )
    transitive = find_violation(
        tmp_path,
        source=decision,
        line=2,
        target="custom_components.allpowers_ble.device_client.gatt",
        rule=(
            "pure decisions may use only standard-library, protocol, sibling decisions, "
            "and model_support modules through an owned module"
        ),
    )
    assert transitive.chain == (
        "custom_components.allpowers_ble.device_client.decisions.identity",
        "custom_components.allpowers_ble.device_client.model_support",
        "custom_components.allpowers_ble.device_client.gatt",
    )


def test_hil_cannot_reach_gatt_through_allowed_observer_value_path(
    tmp_path: Path,
) -> None:
    write_valid_graph(tmp_path)
    models = f"{INTEGRATION}/device_client/models.py"
    write_module(
        tmp_path,
        models,
        "from . import gatt\n"
        "from .model_support import ModelFeature\n"
        "class Snapshot: ...\n",
    )
    write_module(
        tmp_path,
        f"{INTEGRATION}/hil/core.py",
        "from ..device_client import observer\n"
        "from ..protocol import SettingsData\n"
        "class Capture: ...\n",
    )
    write_module(
        tmp_path,
        f"{INTEGRATION}/hil/client.py",
        "from ..protocol import SettingsData\n",
    )
    transitive = find_violation(
        tmp_path,
        source=f"{INTEGRATION}/hil/core.py",
        line=1,
        target="custom_components.allpowers_ble.device_client.gatt",
        rule=(
            "reusable HIL core/client may depend only on standard-library, protocol, "
            "and device-client value/observer APIs through an owned module"
        ),
    )
    assert transitive.chain == (
        "custom_components.allpowers_ble.hil.core",
        "custom_components.allpowers_ble.device_client.observer",
        "custom_components.allpowers_ble.device_client.models",
        "custom_components.allpowers_ble.device_client.gatt",
    )
    find_violation(
        tmp_path,
        source=models,
        line=1,
        target="custom_components.allpowers_ble.device_client.gatt",
        rule="device-client value modules may depend only on their declared pure value dependencies",
    )


def test_cycle_diagnostic_has_source_path_and_acyclic_fixture_passes(
    tmp_path: Path,
) -> None:
    first = f"{INTEGRATION}/protocol/first.py"
    second = f"{INTEGRATION}/protocol/second.py"
    write_module(tmp_path, first, "from . import second\n")
    write_module(tmp_path, second, "class Second: ...\n")
    assert check_architecture(tmp_path) == []

    write_module(tmp_path, second, "from . import first\n")
    cycles = [
        violation
        for violation in check_architecture(tmp_path)
        if violation.rule == "protected packages must not contain runtime import cycles"
    ]
    assert len(cycles) == 1
    cycle = cycles[0]
    assert cycle.source in {first, second}
    assert cycle.line == 1
    assert cycle.target.startswith("custom_components.allpowers_ble.protocol.")
    assert cycle.chain[0] == cycle.chain[-1]
    assert "first" in cycle.chain[0] and "second" in cycle.chain[1]


def test_legitimate_type_only_owner_references_are_not_runtime_cycles(
    tmp_path: Path,
) -> None:
    write_module(
        tmp_path,
        f"{INTEGRATION}/device_client/core.py",
        "from . import transactions, commands\nclass AllpowersDeviceClient: ...\n",
    )
    write_module(
        tmp_path,
        f"{INTEGRATION}/device_client/transactions.py",
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n    from .core import AllpowersDeviceClient\n",
    )
    write_module(
        tmp_path,
        f"{INTEGRATION}/device_client/commands.py",
        "import typing as t\n"
        "if t.TYPE_CHECKING:\n    from .core import AllpowersDeviceClient\n",
    )
    assert check_architecture(tmp_path) == []


def test_type_only_home_assistant_dependency_is_still_forbidden(
    tmp_path: Path,
) -> None:
    write_module(
        tmp_path,
        f"{INTEGRATION}/device_client/types.py",
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n    from homeassistant.core import HomeAssistant\n",
    )
    find_violation(
        tmp_path,
        source=f"{INTEGRATION}/device_client/types.py",
        line=3,
        target="homeassistant.core",
        rule="device_client external imports are limited to the standard library, Bleak, and bleak-retry-connector",
    )


def run_repository_validator(checkout: Path) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, str(checkout / "scripts" / "validate_repository.py")],
        cwd=checkout,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )


def test_repository_validators_import_independently_in_either_order() -> None:
    modules = (
        "scripts.repository.quality.validate_markdown_contracts",
        "scripts.repository.quality.validate_workflow_contracts",
    )
    for order in (modules, tuple(reversed(modules))):
        program = (
            "import importlib, sys\n"
            f"for name in {order!r}:\n"
            "    importlib.import_module(name)\n"
            "    assert 'scripts.repository.quality.validate_repository' not in sys.modules\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", program],
            cwd=PROJECT_ROOT,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr


def test_repository_validator_detects_and_clears_mutation_in_disposable_checkout(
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

    baseline = run_repository_validator(checkout)
    assert baseline.returncode == 0, baseline.stdout + baseline.stderr

    readme = checkout / "README.md"
    original_readme = readme.read_text(encoding="utf-8")
    missing_target = "docs/issue-517-missing-markdown-target.md"
    readme.write_text(
        original_readme.rstrip("\n")
        + f"\n\n[issue-517 regression]({missing_target})\n",
        encoding="utf-8",
    )

    markdown_violation = run_repository_validator(checkout)
    assert markdown_violation.returncode == 1
    assert (
        "broken local markdown link in README.md: " + missing_target
    ) in markdown_violation.stderr

    readme.write_text(original_readme, encoding="utf-8")
    markdown_restored = run_repository_validator(checkout)
    assert markdown_restored.returncode == 0, (
        markdown_restored.stdout + markdown_restored.stderr
    )

    relative = f"{INTEGRATION}/protocol/models.py"
    source = checkout / relative
    original = source.read_text(encoding="utf-8")
    source.write_text(
        original.rstrip("\n") + "\nimport homeassistant.core\n", encoding="utf-8"
    )
    injected_line = len(original.rstrip("\n").splitlines()) + 1

    injected = run_repository_validator(checkout)
    assert injected.returncode == 1
    assert (
        f"{relative}:{injected_line}: homeassistant.core: "
        "protocol may import only standard-library modules and its own protocol package"
    ) in injected.stderr

    source.write_text(original, encoding="utf-8")
    restored = run_repository_validator(checkout)
    assert restored.returncode == 0, restored.stdout + restored.stderr
