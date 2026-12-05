"""Read-only Bluetooth scanner inventory contracts."""

from __future__ import annotations
import json
import sys
from types import ModuleType
import pytest
from scripts.hil import api, cli
from tests.hil.support.cli_fixtures import FakeHA, make_args


def test_degraded_run_is_still_recorded_with_preflight_result(
    monkeypatch, tmp_path, allpowers_registry
):
    fake = FakeHA(allpowers_registry)
    fake.state_overrides["binary_sensor.my_name_connected"] = "off"
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "DUMMY_TEST_TOKEN")
    args = make_args(
        "run",
        "--ha-url",
        "https://example.test",
        "--non-interactive",
        "--output-root",
        str(tmp_path),
    )
    assert cli.execute(args) == 0
    path = next(tmp_path.iterdir()) / "private" / "session.json"
    session = json.loads(path.read_text())
    assert session["preflight"]["overall"] == "incomplete"
    assert session["preflight"]["checks"]["connected"] == "incomplete"
    assert session["qualification_status"] == "inconclusive"
    assert session["route"]["observed"]["value"] is None


def test_bluetooth_scanner_subscription_collects_only_aggregate_counts(monkeypatch):
    """HA 2026.10.4 sends a WS result followed by a scanner add event."""
    sent = []
    replies = [
        {"type": "auth_required"},
        {"type": "auth_ok"},
        {"id": 1, "type": "result", "success": True, "result": None},
        {
            "id": 1,
            "type": "event",
            "event": {
                "add": [
                    {
                        "source": "AA:BB:CC:DD:EE:FF",
                        "name": "Home secret adapter",
                        "adapter": "hci0",
                        "connectable": False,
                        "scanner_type": "uart",
                    },
                    {
                        "source": "AB:12:23:34:45:56",
                        "name": "Private ESPHome name",
                        "adapter": "secret-proxy",
                        "connectable": True,
                        "scanner_type": "remote",
                    },
                ]
            },
        },
    ]

    class FakeWS:
        def __init__(self):
            self.answers = iter(replies)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def recv(self, timeout):
            del timeout
            return json.dumps(next(self.answers))

        def send(self, value):
            sent.append(json.loads(value))

    websocket_module = ModuleType("websockets")
    websocket_module.__path__ = []
    exception_module = ModuleType("websockets.exceptions")
    exception_module.WebSocketException = type("WebSocketException", (Exception,), {})
    sync_module = ModuleType("websockets.sync")
    sync_module.__path__ = []
    sync_client = ModuleType("websockets.sync.client")
    sync_client.connect = lambda *args, **kwargs: FakeWS()
    for name, module in (
        ("websockets", websocket_module),
        ("websockets.exceptions", exception_module),
        ("websockets.sync", sync_module),
        ("websockets.sync.client", sync_client),
    ):
        monkeypatch.setitem(sys.modules, name, module)
    result = api.HAClient(
        "https://example.test", "DUMMY_TEST_TOKEN"
    ).scanner_candidates()
    assert result == {
        "total_scanners": 2,
        "connectable_scanners": 1,
        "remote_scanners": 1,
        "connectable_remote_scanners": 1,
    }
    assert sent[-1] == {"id": 1, "type": "bluetooth/subscribe_scanner_details"}
    text = json.dumps(result)
    assert "AA:BB" not in text
    assert "secret-proxy" not in text
    assert "Private ESPHome" not in text


def test_bluetooth_scanner_denied_or_no_data_remains_unknown(monkeypatch):
    client = api.HAClient("https://example.test", "DUMMY_TEST_TOKEN")

    def denied(*args, **kwargs):
        raise api.HAAPIError("Home Assistant WebSocket command rejected (unauthorized)")

    monkeypatch.setattr(client, "websocket", denied)
    assert client.scanner_candidates() is None
    monkeypatch.setattr(client, "websocket", lambda *args, **kwargs: [None])
    assert client.scanner_candidates() is None
    monkeypatch.setattr(
        client, "websocket", lambda *args, **kwargs: [{"add": [{"name": "private"}]}]
    )
    assert client.scanner_candidates() is None


def test_scanner_inventory_environment_is_privacy_safe(
    monkeypatch, allpowers_registry, tmp_path
):
    fake = FakeHA(allpowers_registry)
    fake.scanners = {
        "total_scanners": 2,
        "connectable_scanners": 1,
        "remote_scanners": 1,
        "connectable_remote_scanners": 1,
    }
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "DUMMY_TEST_TOKEN")
    assert (
        cli.execute(
            make_args(
                "run",
                "--ha-url",
                "https://example.test",
                "--non-interactive",
                "--output-root",
                str(tmp_path),
            )
        )
        == 0
    )
    env = json.loads(
        (next(tmp_path.iterdir()) / "private" / "environment.json").read_text()
    )
    scanners = env["home_assistant"]["bluetooth_scanner_candidates"]
    assert scanners["value"] == fake.scanners
    assert scanners["source"] == "ha_ws_bluetooth_subscribe_scanner_details_admin"
    assert env["home_assistant"]["esphome_active_proxy"]["value"] is None
    assert env["integration"]["qualification_allowed"] is False


def test_scanner_subscription_no_event_is_bounded_and_unknown(monkeypatch):
    """No scanners can produce a subscription ack without an initial event."""
    replies = iter(
        [
            {"type": "auth_required"},
            {"type": "auth_ok"},
            {"id": 1, "type": "result", "success": True, "result": None},
        ]
    )

    class FakeWS:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def recv(self, timeout):
            try:
                return json.dumps(next(replies))
            except StopIteration as ex:
                assert timeout <= 1.5
                raise TimeoutError("no scanner event") from ex

        def send(self, message):
            pass

    websocket_package = ModuleType("websockets")
    websocket_package.__path__ = []
    exception_module = ModuleType("websockets.exceptions")
    exception_module.WebSocketException = type("WebSocketException", (Exception,), {})
    sync_module = ModuleType("websockets.sync")
    sync_module.__path__ = []
    sync_client = ModuleType("websockets.sync.client")
    sync_client.connect = lambda url, **kwargs: FakeWS()
    for name, module in (
        ("websockets", websocket_package),
        ("websockets.exceptions", exception_module),
        ("websockets.sync", sync_module),
        ("websockets.sync.client", sync_client),
    ):
        monkeypatch.setitem(sys.modules, name, module)
    ha = api.HAClient("https://example.test", "DUMMY_TEST_TOKEN")
    assert ha.scanner_candidates() is None


def test_scanner_snapshot_rejects_non_scanner_subscriptions():
    ha = api.HAClient("https://example.test", "DUMMY_TEST_TOKEN")
    with pytest.raises(api.HAAPIError, match="Unsupported scanner"):
        ha.websocket([{"type": "call_service"}], scanner_snapshot=True)
