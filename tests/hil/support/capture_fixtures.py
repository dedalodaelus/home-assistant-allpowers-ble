"""Capture observers and helper builders shared by HIL capture tests."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from custom_components.allpowers_ble.hil_client import HilClientTracer
from custom_components.allpowers_ble.hil_trace import Capture


class _CaptureClient:
    """Synchronous observer mock for WebSocket lifecycle tests."""

    def __init__(self, generation):
        self._active_session_generation = generation
        self.observer = None

    def attach_observer(self, observer):
        self.observer = observer

    def detach_observer(self, observer):
        if self.observer is observer:
            self.observer = None

    def finalize_observer(self, observer):
        assert self.observer is observer


def _current_observer(client):
    """Inspect a test double or the private production observer slot."""
    if isinstance(client, _CaptureClient):
        return client.observer
    slot = client._observer
    return slot.target if slot is not None else None


def _capture_of(client):
    """Test-only capture accessor; no production getter is required."""
    observer = _current_observer(client)
    return observer.capture if observer is not None else None


def _attach_capture(client, capture):
    observer = HilClientTracer(capture)
    client.attach_observer(observer)
    return observer


def _for_capture(client, capture):
    observer = _current_observer(client)
    return (
        observer
        if observer is not None and observer.capture is capture
        else HilClientTracer(capture)
    )


def _detach_capture(client, capture):
    client.detach_observer(_for_capture(client, capture))


def _finalize_capture(client, capture):
    client.finalize_observer(_for_capture(client, capture))


def new_capture():
    return Capture("entry", "user", "abc12345", "status", "active_proxy")


def _temporary_integration(root: Path) -> Path:
    package = root / "custom_components" / "allpowers_ble"
    package.mkdir(parents=True)
    (package / "manifest.json").write_text('{"version":"0.3.0"}')
    (package / "__init__.py").write_text("DOMAIN = 'allpowers_ble'\n")
    return package


def _api_case():
    connection = MagicMock()
    connection.user.id = "user"
    connection.user.is_admin = True
    client = _CaptureClient(3)
    entry = SimpleNamespace(
        entry_id="entry",
        domain="allpowers_ble",
        runtime_data=SimpleNamespace(client=client),
    )
    hass = MagicMock()
    hass.data = {}
    hass.config_entries.async_get_entry.return_value = entry
    return hass, connection, client
