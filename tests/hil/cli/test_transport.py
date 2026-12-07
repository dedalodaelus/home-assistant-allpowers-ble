"""HIL CLI HTTP and WebSocket transport security contracts."""

from __future__ import annotations
import json
import sys
from typing import Any, Literal, cast
from types import ModuleType
from urllib.error import HTTPError
import pytest
from scripts.hil import api, cli


def test_url_validation_rejects_plaintext_remote_and_embedded_secrets() -> None:
    assert (
        api.normalize_url("https://example.test:8123/") == "https://example.test:8123"
    )
    assert api.normalize_url("http://127.0.0.1:8123") == "http://127.0.0.1:8123"
    for value in (
        "http://10.0.0.4:8123",
        "https://user:password@example.test",
        "https://example.test/api",
        "https://example.test?token=hidden",
        "https://example.test#secret",
        "ftp://example.test",
        "https://example.test:bad",
    ):
        with pytest.raises(api.HAAPIError):
            api.normalize_url(value)
    assert (
        api.normalize_url("http://10.0.0.4:8123", allow_insecure_http=True)
        == "http://10.0.0.4:8123"
    )
    assert api.normalize_url("HTTPS://example.test:8123/") == (
        "https://example.test:8123"
    )
    assert api.normalize_url("HtTpS://example.test:8123") == (
        "https://example.test:8123"
    )


def test_https_remains_enforced_no_disable_tls_switch() -> None:
    parser = cli.make_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["doctor", "--no-verify-tls"])
    assert "--token" not in parser.format_help()


def test_bounded_rest_handles_redirect_http_error_and_invalid_json(
    monkeypatch: Any,
) -> None:
    client = api.HAClient("https://example.test", "SECRET_TOKEN")

    class FakeOpener:
        def open(self: Any, req: Any, timeout: Any) -> Any:
            assert req.get_header("Authorization") == "Bearer SECRET_TOKEN"
            raise HTTPError(req.full_url, 302, "Location: secret", cast(Any, {}), None)

    monkeypatch.setattr(api.request, "build_opener", lambda *args: FakeOpener())
    with pytest.raises(api.HAAPIError, match="HTTP 302") as exc:
        client.config()
    assert "SECRET_TOKEN" not in str(exc.value)
    assert "example.test" not in str(exc.value)
    with pytest.raises(api.HAAPIError):
        api._load_json(b"not-json", "REST")
    with pytest.raises(api.HAAPIError):
        api._json_object([], "REST")


def test_websocket_auth_and_command_protocol_never_echo_sensitive_error(
    monkeypatch: Any,
) -> None:
    sent = []

    class FakeWS:
        def __init__(self: Any, replies: Any) -> None:
            self.replies = iter(replies)

        def __enter__(self: Any) -> Any:
            return self

        def __exit__(self: Any, *args: Any) -> Literal[False]:
            return False

        def recv(self: Any, timeout: Any) -> Any:
            return json.dumps(next(self.replies))

        def send(self: Any, message: Any) -> Any:
            sent.append(json.loads(message))

    replies = [
        {"type": "auth_required"},
        {"type": "auth_ok"},
        {"id": 1, "type": "result", "success": True, "result": [1, 2]},
    ]
    # Tests must not depend on optional HIL requirements being installed in CI.
    websocket_package = ModuleType("websockets")
    websocket_package.__path__ = []
    exceptions_module = ModuleType("websockets.exceptions")
    cast(Any, exceptions_module).WebSocketException = type(
        "WebSocketException", (Exception,), {}
    )
    sync_package = ModuleType("websockets.sync")
    sync_package.__path__ = []
    client_module = ModuleType("websockets.sync.client")
    cast(Any, client_module).connect = lambda url, **kwargs: FakeWS(replies)
    for name, module in (
        ("websockets", websocket_package),
        ("websockets.exceptions", exceptions_module),
        ("websockets.sync", sync_package),
        ("websockets.sync.client", client_module),
    ):
        monkeypatch.setitem(sys.modules, name, module)
    ha = api.HAClient("https://example.test", "PRIVATE_TOKEN")
    assert ha.websocket([{"type": "config/device_registry/list"}]) == [[1, 2]]
    assert sent[0] == {"type": "auth", "access_token": "PRIVATE_TOKEN"}
    assert sent[1]["type"] == "config/device_registry/list"

    denied = [
        {"type": "auth_required"},
        {"type": "auth_invalid", "message": "PRIVATE_TOKEN"},
    ]
    cast(Any, client_module).connect = lambda url, **kwargs: FakeWS(denied)
    with pytest.raises(api.HAAPIError, match="authentication failed") as exc:
        ha.websocket([{"type": "manifest/get"}])
    assert "PRIVATE_TOKEN" not in str(exc.value)


@pytest.mark.parametrize(
    ("outcome", "confirmed"),
    [("confirmed", True), ("unchanged", False), ("inconclusive", False)],
)
def test_experimental_write_sequence_reuses_one_authenticated_socket(
    monkeypatch: Any, outcome: Any, confirmed: Any
) -> None:
    sent = []
    opened = []
    receive_timeouts = []

    class PersistentWS:
        def __init__(self: Any) -> None:
            self.replies = iter(
                [
                    {"type": "auth_required"},
                    {"type": "auth_ok"},
                    {
                        "id": 1,
                        "type": "result",
                        "success": True,
                        "result": {"schema_version": 1, "token": "opaque-token"},
                    },
                    {
                        "id": 2,
                        "type": "result",
                        "success": True,
                        "result": {
                            "schema_version": 1,
                            "outcome": outcome,
                            "confirmed": confirmed,
                        },
                    },
                    {
                        "id": 3,
                        "type": "result",
                        "success": False,
                        "error": {"code": "invalid_grant"},
                    },
                ]
            )

        def recv(self: Any, timeout: Any) -> Any:
            receive_timeouts.append(timeout)
            return json.dumps(next(self.replies))

        def send(self: Any, message: Any) -> Any:
            sent.append(json.loads(message))

        def close(self: Any) -> None:
            pass

    def connect(url: Any, **kwargs: Any) -> Any:
        opened.append((url, kwargs))
        return PersistentWS()

    websocket_package = ModuleType("websockets")
    websocket_package.__path__ = []
    sync_package = ModuleType("websockets.sync")
    sync_package.__path__ = []
    client_module = ModuleType("websockets.sync.client")
    cast(Any, client_module).connect = connect
    monkeypatch.setitem(sys.modules, "websockets", websocket_package)
    monkeypatch.setitem(sys.modules, "websockets.sync", sync_package)
    monkeypatch.setitem(sys.modules, "websockets.sync.client", client_module)
    ha = api.HAClient("https://example.test", "PRIVATE_TOKEN")
    with ha.websocket_session() as session:
        result = session.experimental_output(
            "entry-a",
            "dc_output",
            True,
            authorization_confirmed=True,
            execution_confirmed=True,
        )
    assert result == {
        "schema_version": 1,
        "outcome": outcome,
        "confirmed": confirmed,
    }
    assert len(opened) == 1
    assert [command["id"] for command in sent[1:]] == [1, 2, 3]
    assert [command["type"] for command in sent[1:]] == [
        "allpowers_ble/hil/write/authorize",
        "allpowers_ble/hil/write/execute",
        "allpowers_ble/hil/write/revoke",
    ]
    assert sent[0] == {"type": "auth", "access_token": "PRIVATE_TOKEN"}
    assert receive_timeouts[3] >= 327.0


def test_persistent_websocket_normalizes_transport_exception(monkeypatch: Any) -> None:
    websocket_package = ModuleType("websockets")
    websocket_package.__path__ = []
    exceptions_module = ModuleType("websockets.exceptions")
    websocket_error = type("WebSocketException", (Exception,), {})
    cast(Any, exceptions_module).WebSocketException = websocket_error
    monkeypatch.setitem(sys.modules, "websockets", websocket_package)
    monkeypatch.setitem(sys.modules, "websockets.exceptions", exceptions_module)

    class BrokenSocket:
        def send(self: Any, _message: Any) -> Any:
            pass

        def recv(self: Any, *, timeout: Any) -> Any:
            raise websocket_error("synthetic transport failure")

    session = api.AuthenticatedWebSocketSession(
        api.HAClient("https://example.test", "PRIVATE_TOKEN")
    )
    session._socket = BrokenSocket()
    with pytest.raises(api.HAAPIError, match="WebSocket request failed"):
        session.command({"type": "allpowers_ble/hil/write/execute"})


@pytest.mark.parametrize(
    ("wire_code", "expected_code"),
    [
        ("not_found", "not_found"),
        ("expired", "expired"),
        ("private/topology", "unsupported_or_denied"),
    ],
)
def test_websocket_error_code_is_structured_and_sanitized(
    wire_code: Any, expected_code: Any
) -> None:
    class ErrorSocket:
        def send(self: Any, _message: Any) -> Any:
            pass

        def recv(self: Any, *, timeout: Any) -> Any:
            del timeout
            return json.dumps(
                {
                    "type": "result",
                    "id": 1,
                    "success": False,
                    "error": {
                        "code": wire_code,
                        "message": "PRIVATE ADDRESS AND TOKEN",
                    },
                }
            )

    session = api.AuthenticatedWebSocketSession(
        api.HAClient("https://example.test", "PRIVATE_TOKEN")
    )
    session._socket = ErrorSocket()
    with pytest.raises(api.HAAPIError) as error:
        session.command({"type": "allpowers_ble/hil/probe/fetch"})
    assert error.value.code == expected_code
    assert str(error.value) == (
        f"Home Assistant WebSocket command rejected ({expected_code})"
    )
    assert "PRIVATE ADDRESS" not in str(error.value)
    assert "PRIVATE_TOKEN" not in str(error.value)


@pytest.mark.parametrize("schema_version", [2, None])
def test_authorize_response_schema_mismatch_never_executes(
    monkeypatch: Any, schema_version: Any
) -> None:
    sent = []

    class PersistentWS:
        def __init__(self: Any) -> None:
            self.replies = iter(
                [
                    {"type": "auth_required"},
                    {"type": "auth_ok"},
                    {
                        "id": 1,
                        "type": "result",
                        "success": True,
                        "result": {
                            "schema_version": schema_version,
                            "token": "opaque-token",
                        },
                    },
                    {
                        "id": 2,
                        "type": "result",
                        "success": True,
                        "result": {"revoked": True},
                    },
                ]
            )

        def recv(self: Any, timeout: Any) -> Any:
            del timeout
            return json.dumps(next(self.replies))

        def send(self: Any, message: Any) -> Any:
            sent.append(json.loads(message))

        def close(self: Any) -> None:
            pass

    websocket_package = ModuleType("websockets")
    websocket_package.__path__ = []
    sync_package = ModuleType("websockets.sync")
    sync_package.__path__ = []
    client_module = ModuleType("websockets.sync.client")
    cast(Any, client_module).connect = lambda *_args, **_kwargs: PersistentWS()
    monkeypatch.setitem(sys.modules, "websockets", websocket_package)
    monkeypatch.setitem(sys.modules, "websockets.sync", sync_package)
    monkeypatch.setitem(sys.modules, "websockets.sync.client", client_module)

    ha = api.HAClient("https://example.test", "PRIVATE_TOKEN")
    with ha.websocket_session() as session:
        with pytest.raises(api.HAAPIError, match="invalid HIL grant"):
            session.experimental_output(
                "entry-a",
                "dc_output",
                True,
                authorization_confirmed=True,
                execution_confirmed=True,
            )
    assert [command["type"] for command in sent[1:]] == [
        "allpowers_ble/hil/write/authorize",
        "allpowers_ble/hil/write/revoke",
    ]


def test_mixed_case_https_never_downgrades_websocket(monkeypatch: Any) -> None:
    """Regression: validated HTTPS origins must never send a token over ws://."""
    attempted_urls = []

    class FakeWS:
        def __init__(self: Any) -> None:
            self.replies = iter([{"type": "auth_required"}, {"type": "auth_ok"}])

        def __enter__(self: Any) -> Any:
            return self

        def __exit__(self: Any, *args: Any) -> Literal[False]:
            return False

        def recv(self: Any, timeout: Any) -> Any:
            return json.dumps(next(self.replies))

        def send(self: Any, message: Any) -> Any:
            assert json.loads(message)["access_token"] == "SECRET_TOKEN"

    websocket_package = ModuleType("websockets")
    websocket_package.__path__ = []
    exceptions_module = ModuleType("websockets.exceptions")
    cast(Any, exceptions_module).WebSocketException = type(
        "WebSocketException", (Exception,), {}
    )
    sync_package = ModuleType("websockets.sync")
    sync_package.__path__ = []
    client_module = ModuleType("websockets.sync.client")

    def fake_connect(url: Any, **kwargs: Any) -> Any:
        attempted_urls.append(url)
        return FakeWS()

    cast(Any, client_module).connect = fake_connect
    for name, module in (
        ("websockets", websocket_package),
        ("websockets.exceptions", exceptions_module),
        ("websockets.sync", sync_package),
        ("websockets.sync.client", client_module),
    ):
        monkeypatch.setitem(sys.modules, name, module)

    for origin in (
        "HTTPS://example.test:8123",
        "HtTpS://example.test:8123",
        "https://example.test:8123",
    ):
        ha = api.HAClient(origin, "SECRET_TOKEN")
        assert ha.websocket([]) == []
        assert attempted_urls[-1] == "wss://example.test:8123/api/websocket"
    ha = api.HAClient("http://127.0.0.1:8123", "SECRET_TOKEN")
    assert ha.websocket([]) == []
    assert attempted_urls[-1] == "ws://127.0.0.1:8123/api/websocket"


def test_no_ambient_http_proxy_can_receive_loopback_bearer(monkeypatch: Any) -> None:
    """Use urllib's actual proxy dispatch with an in-memory HTTP transport.

    HA's unit-test harness forbids real sockets. If the client regresses to
    the default ProxyHandler, urllib will deliver this dummy bearer token to
    the fake proxy host instead of the intended loopback host.
    """
    seen = []

    class FakeResponse:
        code = 200
        status = 200
        msg = "OK"

        def __enter__(self: Any) -> Any:
            return self

        def __exit__(self: Any, *args: Any) -> Literal[False]:
            return False

        def read(self: Any, _limit: Any) -> Any:
            return b'{"version":"2026.10.4"}'

        def info(self: Any) -> Any:
            return {}

    class MemoryHTTPHandler(api.request.HTTPHandler):
        def http_open(self: Any, req: Any) -> Any:
            seen.append((req.host, req.get_header("Authorization")))
            return FakeResponse()

    original_build_opener = api.request.build_opener

    def build_with_memory_transport(*handlers: Any) -> Any:
        return original_build_opener(*handlers, MemoryHTTPHandler())

    monkeypatch.setattr(api.request, "build_opener", build_with_memory_transport)
    for name in ("http_proxy", "HTTP_PROXY", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://untrusted.proxy.invalid:8080")
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.setenv(name, "")

    client = api.HAClient("http://127.0.0.1:8123", "DUMMY_TEST_TOKEN")
    assert client.config()["version"] == "2026.10.4"
    assert seen == [("127.0.0.1:8123", "Bearer DUMMY_TEST_TOKEN")]


def test_rest_disables_proxy_handler_even_under_https(monkeypatch: Any) -> None:
    """Verify the default urllib proxy handler is replaced, not just bypassed."""
    observed_handlers: list[Any] = []

    class FakeOpener:
        def open(self: Any, req: Any, timeout: Any) -> Any:
            del timeout
            raise HTTPError(req.full_url, 503, "fake", cast(Any, {}), None)

    def spy(*handlers: Any) -> Any:
        observed_handlers.extend(handlers)
        return FakeOpener()

    monkeypatch.setattr(api.request, "build_opener", spy)
    client = api.HAClient("https://example.test", "DUMMY_TEST_TOKEN")
    with pytest.raises(api.HAAPIError, match="HTTP 503"):
        client.config()
    assert any(
        isinstance(handler, api.request.ProxyHandler)
        and getattr(handler, "proxies", None) == {}
        for handler in observed_handlers
    )
    assert any(
        isinstance(handler, api._NoRedirectHandler) for handler in observed_handlers
    )
