"""Check import boundaries in the reusable protocol, client, and HIL core."""

from __future__ import annotations

import ast
import sys
from dataclasses import dataclass
from importlib.util import resolve_name
from pathlib import Path

PACKAGE = "custom_components.allpowers_ble"
PROTOCOL = f"{PACKAGE}.protocol"
DEVICE_CLIENT = f"{PACKAGE}.device_client"
DECISIONS = f"{DEVICE_CLIENT}.decisions"
HIL = f"{PACKAGE}.hil"
REUSABLE_HIL = {f"{HIL}.core", f"{HIL}.client"}
MODEL_SUPPORT = f"{DEVICE_CLIENT}.model_support"
MODEL_PROFILES = f"{DEVICE_CLIENT}.model_profiles"
VALUE_MODULES = {
    f"{DEVICE_CLIENT}.constants",
    MODEL_SUPPORT,
    MODEL_PROFILES,
    f"{DEVICE_CLIENT}.models",
    f"{DEVICE_CLIENT}.observer",
}
HIL_ALLOWED_DEVICE_CLIENT_MODULES = {
    f"{DEVICE_CLIENT}.constants",
    MODEL_SUPPORT,
    f"{DEVICE_CLIENT}.models",
    f"{DEVICE_CLIENT}.observer",
}
VALUE_MODULE_DEPENDENCIES = {
    f"{DEVICE_CLIENT}.constants": set(),
    MODEL_SUPPORT: {MODEL_PROFILES},
    MODEL_PROFILES: set(),
    f"{DEVICE_CLIENT}.models": {MODEL_SUPPORT, PROTOCOL},
    f"{DEVICE_CLIENT}.observer": {f"{DEVICE_CLIENT}.models"},
}
ALLOWED_CLIENT_EXTERNALS = {"bleak", "bleak_retry_connector"}


@dataclass(frozen=True, slots=True)
class ImportEdge:
    """One import with its source location and runtime/type-only status."""

    source: str
    target: str
    line: int
    type_only: bool


@dataclass(frozen=True, slots=True)
class Violation:
    """An actionable boundary or cycle diagnostic."""

    source: str
    line: int
    target: str
    rule: str
    chain: tuple[str, ...] = ()

    def format(self) -> str:
        """Render a stable diagnostic with a useful dependency path."""
        message = f"{self.source}:{self.line}: {self.target}: {self.rule}"
        if self.chain:
            message += f" (dependency chain: {' -> '.join(self.chain)})"
        return message


class _ImportVisitor(ast.NodeVisitor):
    def __init__(
        self,
        module: str,
        package: str,
        known_modules: set[str],
        known_packages: set[str],
    ) -> None:
        self.module = module
        self.package = package
        self.known_modules = known_modules
        self.known_packages = known_packages
        self.type_only = False
        self.edges: list[ImportEdge] = []
        self.type_checking_names = {"TYPE_CHECKING"}
        self.typing_module_names = {"typing"}

    def _is_type_checking_test(self, test: ast.expr) -> bool:
        return (isinstance(test, ast.Name) and test.id in self.type_checking_names) or (
            isinstance(test, ast.Attribute)
            and test.attr == "TYPE_CHECKING"
            and isinstance(test.value, ast.Name)
            and test.value.id in self.typing_module_names
        )

    def visit_If(self, node: ast.If) -> None:
        if self._is_type_checking_test(node.test):
            previous = self.type_only
            self.type_only = True
            for statement in node.body:
                self.visit(statement)
            self.type_only = previous
            for statement in node.orelse:
                self.visit(statement)
            return
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name == "typing":
                self.typing_module_names.add(alias.asname or "typing")
            self.edges.append(
                ImportEdge(self.module, alias.name, node.lineno, self.type_only)
            )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        try:
            base = (
                resolve_name("." * node.level + (node.module or ""), self.package)
                if node.level
                else (node.module or "")
            )
        except ValueError:
            base = node.module or self.package
        children = [
            f"{base}.{alias.name}"
            for alias in node.names
            if alias.name != "*"
            and base
            and f"{base}.{alias.name}" in self.known_modules
        ]
        has_unresolved_alias = any(
            alias.name == "*"
            or not base
            or f"{base}.{alias.name}" not in self.known_modules
            for alias in node.names
        )
        if base and base != self.module:
            if base not in self.known_packages or has_unresolved_alias:
                self.edges.append(
                    ImportEdge(self.module, base, node.lineno, self.type_only)
                )
        for child in children:
            self.edges.append(
                ImportEdge(self.module, child, node.lineno, self.type_only)
            )
        for alias in node.names:
            if (
                node.level == 0
                and node.module == "typing"
                and alias.name == "TYPE_CHECKING"
            ):
                self.type_checking_names.add(alias.asname or alias.name)
            if alias.name == "*":
                continue
            child = f"{base}.{alias.name}" if base else alias.name
            # A package-level import of a known child is represented by that
            # child edge above, avoiding a synthetic edge back to its package.


def _module_name(path: Path, integration_dir: Path) -> str:
    relative = path.relative_to(integration_dir)
    parts = list(relative.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join((PACKAGE, *parts))


def _owned_source(path: Path) -> bool:
    name = path.as_posix()
    return name.startswith(
        (
            "custom_components/allpowers_ble/protocol/",
            "custom_components/allpowers_ble/device_client/",
            "custom_components/allpowers_ble/hil/__init__.py",
            "custom_components/allpowers_ble/hil/core.py",
            "custom_components/allpowers_ble/hil/client.py",
        )
    )


def _policy(source: str) -> str | None:
    if source == DEVICE_CLIENT:
        return "device_client package initializer may depend only on standard-library, protocol, and device-client value APIs"
    if source == HIL:
        return "HIL package initializer may depend only on standard-library, protocol, reusable HIL, and device-client value APIs"
    if source.startswith(PROTOCOL + ".") or source == PROTOCOL:
        return "protocol may import only standard-library modules and its own protocol package"
    if source.startswith(DECISIONS + ".") or source == DECISIONS:
        return "pure decisions may use only standard-library, protocol, sibling decisions, and model_support modules"
    if source in VALUE_MODULES:
        return "device-client value modules may depend only on their declared pure value dependencies"
    if source.startswith(DEVICE_CLIENT + ".") or source == DEVICE_CLIENT:
        return "device_client must not depend on HA, HIL, or integration-root adapters"
    if source in REUSABLE_HIL:
        return "reusable HIL core/client may depend only on standard-library, protocol, and device-client value/observer APIs"
    return None


def _is_standard_library(module: str) -> bool:
    return module.split(".", 1)[0] in sys.stdlib_module_names


def _under(target: str, package: str) -> bool:
    return target == package or target.startswith(package + ".")


def _pure_domain_import_violation(source: str, target: str) -> str | None:
    if _is_standard_library(target):
        return None
    if _under(target, PROTOCOL):
        return None
    if _under(source, DECISIONS) and _under(target, DECISIONS):
        return None
    if target == MODEL_SUPPORT:
        return None
    return _policy(source)


def _value_module_import_violation(source: str, target: str) -> str | None:
    if _is_standard_library(target):
        return None
    if target in VALUE_MODULE_DEPENDENCIES[source] or (
        source == f"{DEVICE_CLIENT}.models" and _under(target, PROTOCOL)
    ):
        return None
    return _policy(source)


def _client_import_violation(target: str) -> str | None:
    if target == DEVICE_CLIENT or target.startswith(DEVICE_CLIENT + "."):
        return None
    if target == PROTOCOL or target.startswith(PROTOCOL + "."):
        return None
    if target == PACKAGE or target.startswith(PACKAGE + "."):
        if target.startswith(HIL + "."):
            return "device_client must not depend on HIL"
        return "device_client must not depend on integration-root adapters"
    if (
        not _is_standard_library(target)
        and target.split(".", 1)[0] not in ALLOWED_CLIENT_EXTERNALS
    ):
        return "device_client external imports are limited to the standard library, Bleak, and bleak-retry-connector"
    return None


def _hil_import_violation(target: str) -> str | None:
    if _is_standard_library(target) or _under(target, PROTOCOL):
        return None
    if target in REUSABLE_HIL or target in HIL_ALLOWED_DEVICE_CLIENT_MODULES:
        return None
    return "reusable HIL core/client may depend only on standard-library, protocol, and device-client value/observer APIs"


def _forbidden_external(source: str, target: str) -> str | None:
    if source == DEVICE_CLIENT:
        if (
            _is_standard_library(target)
            or _under(target, PROTOCOL)
            or target in HIL_ALLOWED_DEVICE_CLIENT_MODULES
        ):
            return None
        return _policy(source)
    if source == HIL:
        if (
            _is_standard_library(target)
            or _under(target, PROTOCOL)
            or target in REUSABLE_HIL
            or target in HIL_ALLOWED_DEVICE_CLIENT_MODULES
        ):
            return None
        return _policy(source)
    if _under(source, PROTOCOL):
        if _is_standard_library(target) or _under(target, PROTOCOL):
            return None
        return _policy(source)
    if _under(source, DECISIONS):
        return _pure_domain_import_violation(source, target)
    if source in VALUE_MODULES:
        return _value_module_import_violation(source, target)
    if source.startswith(DEVICE_CLIENT + ".") or source == DEVICE_CLIENT:
        return _client_import_violation(target)
    if source in REUSABLE_HIL:
        return _hil_import_violation(target)
    return None


def _runtime_cycle_violations(
    graph: dict[str, set[str]],
    edges: list[ImportEdge],
    source_paths: dict[str, Path],
    root: Path,
) -> list[Violation]:
    """Find runtime cycles in the protected owned-module graph."""
    violations: list[Violation] = []
    line_by_edge = {
        (edge.source, edge.target): edge.line for edge in edges if not edge.type_only
    }
    visiting: list[str] = []
    visited: set[str] = set()
    reported: set[tuple[str, ...]] = set()

    def walk(node: str) -> None:
        if node in visiting:
            cycle = visiting[visiting.index(node) :] + [node]
            normalized = tuple(sorted(set(cycle)))
            if normalized not in reported:
                reported.add(normalized)
                source, target = cycle[-2], cycle[-1]
                violations.append(
                    Violation(
                        str(source_paths[source].relative_to(root)),
                        line_by_edge.get((source, target), 1),
                        target,
                        "protected packages must not contain runtime import cycles",
                        tuple(cycle),
                    )
                )
            return
        if node in visited:
            return
        visiting.append(node)
        for target in sorted(graph.get(node, set())):
            walk(target)
        visiting.pop()
        visited.add(node)

    for node in sorted(graph):
        walk(node)
    return violations


def check_architecture(root: Path) -> list[Violation]:
    """Return dependency-boundary violations under a repository root."""
    integration_dir = root / "custom_components" / "allpowers_ble"
    owned_modules: set[str] = set()
    edges: list[ImportEdge] = []
    source_paths: dict[str, Path] = {}
    python_paths = sorted(integration_dir.rglob("*.py"))
    known_modules = {
        _module_name(candidate, integration_dir) for candidate in python_paths
    }
    known_packages = {
        _module_name(candidate, integration_dir)
        for candidate in python_paths
        if candidate.name == "__init__.py"
    }
    for path in python_paths:
        relative = path.relative_to(root)
        if not _owned_source(relative):
            continue
        module = _module_name(path, integration_dir)
        source_paths[module] = path
        owned_modules.add(module)
        package = module if path.name == "__init__.py" else module.rpartition(".")[0]
        visitor = _ImportVisitor(module, package, known_modules, known_packages)
        visitor.visit(
            ast.parse(path.read_text(encoding="utf-8"), filename=str(relative))
        )
        edges.extend(visitor.edges)

    graph: dict[str, set[str]] = {module: set() for module in owned_modules}
    runtime_edge_lines: dict[tuple[str, str], int] = {}
    violations: list[Violation] = []
    for edge in edges:
        source_path = str(source_paths[edge.source].relative_to(root))
        external_rule = _forbidden_external(edge.source, edge.target)
        if external_rule is not None:
            violations.append(
                Violation(source_path, edge.line, edge.target, external_rule)
            )
        if edge.target in owned_modules and not edge.type_only:
            graph[edge.source].add(edge.target)
            runtime_edge_lines.setdefault((edge.source, edge.target), edge.line)

    # Report transitive paths to disallowed imports, not just the leaf import.
    direct_forbidden: dict[str, list[ImportEdge]] = {}
    for edge in edges:
        policy = _policy(edge.source)
        bad = _forbidden_external(edge.source, edge.target) is not None
        if bad and not edge.type_only:
            direct_forbidden.setdefault(edge.source, []).append(edge)
    for start in sorted(graph):
        stack: list[tuple[str, tuple[str, ...]]] = [(start, (start,))]
        visited_paths: set[str] = set()
        while stack:
            node, chain = stack.pop()
            if node in visited_paths:
                continue
            visited_paths.add(node)
            if node != start and node in direct_forbidden:
                leaf = direct_forbidden[node][0]
                policy = _policy(start)
                if policy is not None:
                    violations.append(
                        Violation(
                            str(source_paths[start].relative_to(root)),
                            runtime_edge_lines.get((start, chain[1]), 1),
                            leaf.target,
                            f"{policy} through an owned module",
                            tuple((*chain, leaf.target)),
                        )
                    )
            for target in sorted(graph.get(node, set()), reverse=True):
                stack.append((target, (*chain, target)))

    violations.extend(_runtime_cycle_violations(graph, edges, source_paths, root))
    return sorted(
        set(violations),
        key=lambda item: (item.source, item.line, item.target, item.rule),
    )


def main() -> int:
    """Run the architecture check against this checkout."""
    root = Path(__file__).resolve().parents[3]
    violations = check_architecture(root)
    if violations:
        print("Architectural dependency check failed:", file=sys.stderr)
        for violation in violations:
            print(f"- {violation.format()}", file=sys.stderr)
        return 1
    print("Architectural dependency check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
