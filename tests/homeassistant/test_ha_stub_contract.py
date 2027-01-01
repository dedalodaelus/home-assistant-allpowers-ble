"""Keep fast Home Assistant stubs aligned with the installed HA API."""

from __future__ import annotations

import annotationlib
import datetime as dt
import importlib
import inspect
from enum import Enum
from types import ModuleType
from typing import Any

import pytest

from tests.ha_stubs import install
from tests._support.ha_action_stubs import install as install_action_stubs

pytestmark = pytest.mark.homeassistant

Symbol = tuple[str, str]

UNCOMPARED: dict[Symbol, str] = {
    (
        "homeassistant.config_entries",
        "ConfigFlowResult",
    ): "typing alias, no runtime shape",
    (
        "homeassistant.helpers.entity_platform",
        "AddConfigEntryEntitiesCallback",
    ): "typing alias",
    ("homeassistant.util.json", "JsonObjectType"): "typing alias",
    ("homeassistant.util.unit_system", "METRIC_SYSTEM"): "opaque sentinel object",
}
STUB_ONLY_MEMBERS: dict[Symbol, dict[str, str]] = {
    ("homeassistant.config_entries", "OptionsFlow"): {
        "async_set_unique_id": "minimal flow helper inherited by the local test double",
        "async_update_and_abort": "minimal flow helper inherited by the local test double",
    },
}


def _stub_symbols() -> list[tuple[Symbol, object]]:
    modules: dict[str, ModuleType] = {}
    install(modules)
    install_action_stubs(modules)
    return sorted(
        (
            ((mod, name), value)
            for mod, module in modules.items()
            if mod == "homeassistant" or mod.startswith("homeassistant.")
            for name, value in vars(module).items()
            if not name.startswith("__") and not isinstance(value, ModuleType)
        ),
        key=lambda item: item[0],
    )


STUB_SYMBOLS = _stub_symbols()


def _public_names(cls: type) -> set[str]:
    names = {name for name in dir(cls) if not name.startswith("_")}
    for klass in cls.__mro__:
        annotations = annotationlib.get_annotations(
            klass, format=annotationlib.Format.FORWARDREF
        )
        names.update(name for name in annotations if not name.startswith("_"))
    if issubclass(cls, dict):
        names.difference_update(name for name in dir(dict) if not name.startswith("_"))
    return names


def _assert_params_accepted(
    stub: Any, real: Any, label: str, *, check_shape: bool = False
) -> None:
    """Every named stub parameter must be accepted by real HA."""
    try:
        stub_sig, real_sig = (
            inspect.signature(x, annotation_format=annotationlib.Format.FORWARDREF)
            for x in (stub, real)
        )
    except TypeError, ValueError:
        return
    if any(p.kind is p.VAR_KEYWORD for p in real_sig.parameters.values()):
        return
    for parameter in stub_sig.parameters.values():
        if parameter.kind not in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            assert parameter.name in real_sig.parameters, (
                f"{label}: {parameter.name!r} not in real {real_sig}"
            )
            if check_shape:
                real_parameter = real_sig.parameters[parameter.name]
                assert parameter.kind is real_parameter.kind, label
                if real_parameter.default is inspect.Parameter.empty:
                    assert parameter.default is inspect.Parameter.empty, label


@pytest.mark.parametrize(
    ("symbol", "stub"),
    STUB_SYMBOLS,
    ids=[f"{module}.{name}" for (module, name), _ in STUB_SYMBOLS],
)
def test_stub_symbol_matches_real_home_assistant(symbol: Symbol, stub: object) -> None:
    module, name = symbol
    real_module = importlib.import_module(module)
    assert hasattr(real_module, name), f"real HA is missing {module}.{name}"
    real = getattr(real_module, name)
    if symbol in UNCOMPARED:
        return

    if isinstance(stub, type) and issubclass(stub, Enum):
        assert isinstance(real, type) and issubclass(real, Enum)
        for member in stub:
            assert real[member.name].value == member.value
    elif isinstance(stub, type):
        assert isinstance(real, type), f"{module}.{name} is not a class in real HA"
        if issubclass(stub, dict):
            assert hasattr(real, "__getitem__") and hasattr(real, "keys")
        extra_names = (
            _public_names(stub)
            - _public_names(real)
            - STUB_ONLY_MEMBERS.get(symbol, {}).keys()
        )
        assert not extra_names, f"{module}.{name} has stub-only names: {extra_names}"
        _assert_params_accepted(stub, real, f"{module}.{name} constructor")
        for klass in stub.__mro__:
            if klass.__module__ != "tests.ha_stubs":
                continue
            for member_name, member in vars(klass).items():
                if getattr(stub, member_name, None) is not member:
                    continue
                real_member = inspect.getattr_static(real, member_name, None)
                if member_name.startswith("_") or not callable(member):
                    continue
                if callable(real_member):
                    label = f"{module}.{name}.{member_name}"
                    _assert_params_accepted(
                        member,
                        real_member,
                        label,
                        check_shape=(
                            symbol == ("homeassistant.config_entries", "ConfigFlow")
                            and member_name == "async_create_entry"
                        ),
                    )
                    assert inspect.iscoroutinefunction(
                        member
                    ) == inspect.iscoroutinefunction(real_member), label
    elif callable(stub):
        assert callable(real), f"{module}.{name} is not callable in real HA"
        _assert_params_accepted(stub, real, f"{module}.{name}")
        assert inspect.iscoroutinefunction(stub) == inspect.iscoroutinefunction(real)
    elif isinstance(stub, (str, int, float, bool, bytes, type(None), dt.tzinfo)):
        assert real == stub
    else:
        pytest.fail(
            f"no contract rule for {module}.{name} ({type(stub).__name__}); "
            "add a rule or a justified UNCOMPARED entry"
        )


def test_device_info_stub_is_mapping_only() -> None:
    modules: dict[str, ModuleType] = {}
    install(modules)
    stub = vars(modules["homeassistant.helpers.device_registry"])["DeviceInfo"]
    info = stub(identifiers={("d", "a")}, name="x", model="R600")
    assert isinstance(info, dict)
    with pytest.raises(AttributeError):
        info.hw_version = "1"  # type: ignore[attr-defined]

    from homeassistant.helpers.device_registry import DeviceInfo as RealDeviceInfo

    assert RealDeviceInfo(identifiers={("d", "a")}, name="x", model="R600") == info


def test_contract_exemptions_name_existing_stub_symbols() -> None:
    symbols = {symbol for symbol, _ in STUB_SYMBOLS}
    assert set(UNCOMPARED) <= symbols
    assert set(STUB_ONLY_MEMBERS) <= symbols
    stubs = dict(STUB_SYMBOLS)
    for symbol, members in STUB_ONLY_MEMBERS.items():
        assert isinstance(stubs[symbol], type)
        for member in members:
            assert hasattr(stubs[symbol], member)
