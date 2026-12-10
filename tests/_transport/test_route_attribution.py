"""Connection-time route attribution is strict, private and fail-closed."""

from __future__ import annotations

import asyncio
import builtins
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.allpowers_ble import route_attribution as routes

_ORIGINAL_BACKEND_TYPES = routes._backend_types


class Wrapper:
    """Connected HA wrapper stand-in; a non-wrapper must fail."""

    def __init__(self, backend: Any, scanner: Any, *, connected: bool = True) -> None:
        self.is_connected = connected
        self._backend = backend
        self._connected_scanner = scanner


class Local:
    def __init__(self, adapter: str = "hci0", index: int | None = 0) -> None:
        self.adapter = adapter
        self.adapter_idx = index
        self.source = "advertisement-is-not-proof"


class BlueZ:
    def __init__(
        self,
        path: str = "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF",
        *,
        connected: bool = True,
    ) -> None:
        self.is_connected = connected
        self._device_path = path


class ESPHomeScanner:
    def __init__(self, source: str = "proxy-private-id") -> None:
        self.source = source


class ESPHomeClient:
    def __init__(
        self, scanner: Any, source: str = "proxy-private-id", *, connected: bool = True
    ) -> None:
        self.is_connected = connected
        self._scanner = scanner
        self._source = source


@pytest.fixture(autouse=True)
def fake_ha_backend_types(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        routes,
        "_backend_types",
        lambda: (Wrapper, Local, BlueZ, ESPHomeScanner, ESPHomeClient),
    )


@pytest.mark.parametrize("index", [0, 1])
def test_proven_local_backend_requires_exact_bluez_adapter_path(index: int) -> None:
    adapter = f"hci{index}"
    scanner = Local(adapter, index)
    backend = BlueZ(f"/org/bluez/{adapter}/dev_AA_BB_00_FF")
    observed = routes.connected_route(Wrapper(backend, scanner))
    assert observed == routes.ConnectedRoute(
        "local_adapter", "bluez", "bluez_device_path", adapter_id=adapter
    )
    assert not hasattr(observed, "_backend")
    assert not hasattr(observed, "_scanner")
    assert "AA_BB" not in str(observed)
    with pytest.raises(FrozenInstanceError):
        observed.observed_route = "active_proxy"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("adapter", "index", "path"),
    [
        ("hci0", 1, "/org/bluez/hci0/dev_AA_BB"),
        ("hci0", 0, "/org/bluez/hci1/dev_AA_BB"),
        ("hci", None, "/org/bluez/hci0/dev_AA_BB"),
        ("hciabc", 0, "/org/bluez/hci0/dev_AA_BB"),
        ("hci0", 0, "/org/bluez/hci0/not_a_device"),
        ("hci0", 0, "/org/bluez/hci0/dev_AA_BB\nSECRET"),
    ],
)
def test_wrong_or_forged_bluez_path_is_never_proven(
    adapter: str, index: int | None, path: str
) -> None:
    observed = routes.connected_route(Wrapper(BlueZ(path), Local(adapter, index)))
    assert observed.observed_route == "unverified"
    assert observed.evidence == "bluez_path_mismatch"
    assert observed.adapter_id is None


def test_valid_active_proxy_requires_bound_scanner_and_backend() -> None:
    scanner = ESPHomeScanner()
    observed = routes.connected_route(Wrapper(ESPHomeClient(scanner), scanner))
    assert observed == routes.ConnectedRoute(
        "active_proxy",
        "esphome",
        "esphome_scanner_binding",
        proxy_id="proxy-private-id",
    )


@pytest.mark.parametrize(
    "reason", ["wrong-scanner", "wrong-source", "empty-source", "secret-source"]
)
def test_proxy_identity_spoofing_not_proven(reason: str) -> None:
    scanner = ESPHomeScanner()
    backend = ESPHomeClient(scanner)
    if reason == "wrong-scanner":
        backend._scanner = ESPHomeScanner()
    elif reason == "wrong-source":
        backend._source = "other"
    elif reason == "empty-source":
        scanner.source = ""
        backend._source = ""
    else:
        scanner.source = "proxy\nPRIVATE"
        backend._source = scanner.source
    observed = routes.connected_route(Wrapper(backend, scanner))
    assert observed.observed_route == "unverified"
    assert observed.proxy_id is None


@pytest.mark.parametrize(
    ("wrapped", "expected"),
    [
        (False, "no_ha_wrapper"),
        (True, "not_connected"),
    ],
)
def test_wrapper_and_connected_state_are_not_inferred(
    wrapped: bool, expected: str
) -> None:
    scanner = Local()
    backend = BlueZ()
    client = Wrapper(backend, scanner, connected=False) if wrapped else object()
    assert routes.connected_route(client).evidence == expected


def test_missing_tracking_incomplete_backend_and_mixed_types_are_unknown() -> None:
    scanner = Local()
    for client, reason in (
        (Wrapper(None, scanner), "missing_tracking"),
        (Wrapper(BlueZ(), None), "missing_tracking"),
        (Wrapper(BlueZ(connected=False), scanner), "not_connected"),
        (Wrapper(ESPHomeClient(ESPHomeScanner()), scanner), "local_backend_mismatch"),
        (Wrapper(BlueZ(), ESPHomeScanner()), "esphome_backend_mismatch"),
        (Wrapper(BlueZ(), SimpleNamespace(source="remote")), "unsupported_backend"),
    ):
        evidence = routes.connected_route(client)
        assert evidence.observed_route == "unverified"
        assert evidence.evidence == reason


def test_extractor_handles_faulty_attributes_and_optional_import_failure() -> None:
    scanner = Local()
    backend = BlueZ()
    client = Wrapper(backend, scanner)
    with patch.object(routes, "_backend_types", side_effect=ImportError):
        assert routes.connected_route(client).evidence == "inspection_failed"
    client._connected_scanner = Local("hciXXX", 0)
    assert routes.connected_route(client).evidence == "bluez_path_mismatch"

    class Bad:
        @property
        def is_connected(self) -> bool:
            raise RuntimeError("PRIVATE:DEVICE:MAC")

    assert (
        routes.connected_route(Wrapper(Bad(), scanner)).evidence == "inspection_failed"
    )
    assert "PRIVATE" not in repr(routes.connected_route(Wrapper(Bad(), scanner)))


@pytest.mark.parametrize("missing_proxy", [True, False])
def test_real_import_contract_has_optional_proxy_support(
    monkeypatch: pytest.MonkeyPatch, missing_proxy: bool
) -> None:
    """Cover late backend type imports and a missing optional ESPHome package."""
    from types import SimpleNamespace

    original = _ORIGINAL_BACKEND_TYPES

    imports = {
        "habluetooth.wrappers": SimpleNamespace(HaBleakClientWrapper=Wrapper),
        "habluetooth.scanner_bleak": SimpleNamespace(HaScanner=Local),
        "bleak.backends.bluezdbus.client": SimpleNamespace(BleakClientBlueZDBus=BlueZ),
        "bleak_esphome.backend.client": SimpleNamespace(ESPHomeClient=ESPHomeClient),
        "bleak_esphome.backend.scanner": SimpleNamespace(ESPHomeScanner=ESPHomeScanner),
    }
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name in imports:
            if missing_proxy and name == "bleak_esphome.backend.client":
                raise ImportError("optional proxy missing")
            return imports[name]
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    classes = original()
    assert classes[:3] == (Wrapper, Local, BlueZ)
    assert classes[3:] == (
        (None, None) if missing_proxy else (ESPHomeScanner, ESPHomeClient)
    )


def test_cancelled_backend_property_isolated_without_raw_data() -> None:
    class CancelledBackend:
        @property
        def is_connected(self) -> bool:
            raise asyncio.CancelledError()

    snapshot = routes.connected_route(Wrapper(CancelledBackend(), Local()))
    assert snapshot.observed_route == "unverified"
    assert snapshot.evidence == "inspection_failed"
