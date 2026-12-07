"""CLI integration contract for private, HA-owned config-flow probe evidence."""

from __future__ import annotations

import json
from os import PathLike
from pathlib import Path
from types import ModuleType
import sys
from typing import Literal, NotRequired, TypedDict

import pytest

from custom_components.allpowers_ble.hil.probe import ProbeCapture
from custom_components.allpowers_ble.protocol import encode_status_request
from custom_components.allpowers_ble.route_attribution import ConnectedRoute
from scripts.hil import cli
from scripts.hil.api import HAAPIError, HAClient
from scripts.hil.environment import build_environment
from tests.hil.support.cli_fixtures import APIObject, FakeHA, RegistryData


class ProbeCandidate(TypedDict):
    token: str
    label: str


class ProbeFlow(TypedDict):
    flow_id: str
    candidates: list[ProbeCandidate]
    source: NotRequired[str]
    step: NotRequired[str]


class ProbeHA(FakeHA):
    """Authenticated WS fake exposing one form, without making a BLE connection."""

    def __init__(self, registry: RegistryData) -> None:
        super().__init__(registry)
        self.flows: list[ProbeFlow | None] = [
            {
                "flow_id": "flow-a",
                "source": "user",
                "step": "user",
                "candidates": [{"token": "opaque-A", "label": "Candidate 1"}],
            }
        ]
        self.capture: ProbeCapture | None = None
        self.outcome = "success"
        self.tamper: str | None = None
        self.pending = 0
        self.selected: tuple[str, str] | None = None
        self.fetch_error_code: str | None = None
        self.stop_error_code: str | None = None

    def websocket(self, commands: list[APIObject]) -> list[APIObject]:
        typ = commands[0]["type"]
        self.calls.append(("ws", typ))
        if typ == "allpowers_ble/hil/probe/list":
            return [{"flows": self.flows}]
        if typ == "allpowers_ble/hil/probe/arm":
            msg = commands[0]
            self.selected = (msg["flow_id"], msg["candidate_token"])
            self.capture = ProbeCapture(
                msg["flow_id"],
                "AA:BB:CC:DD:EE:FF",
                msg["candidate_token"],
                "admin",
                msg["run_id"],
                msg["scenario_id"],
                msg["requested_route"],
            )
            return [
                {
                    "capture_id": self.capture.capture_id,
                    "schema_version": 2,
                    "ttl_seconds": 120,
                }
            ]
        if typ == "allpowers_ble/hil/probe/stop":
            if self.stop_error_code is not None:
                raise HAAPIError(
                    f"Home Assistant WebSocket command rejected "
                    f"({self.stop_error_code})",
                    code=self.stop_error_code,
                )
            assert self.capture is not None
            self.capture.finish("interrupted", reason="requested_stop")
            return [self.capture.snapshot()]
        if typ != "allpowers_ble/hil/probe/fetch":
            raise AssertionError(typ)
        if self.fetch_error_code is not None:
            raise HAAPIError(
                f"Home Assistant WebSocket command rejected ({self.fetch_error_code})",
                code=self.fetch_error_code,
            )
        if self.pending:
            self.pending -= 1
            assert self.capture is not None
            return [self.capture.snapshot()]
        capture = self.capture
        assert capture is not None
        if not capture.closed:
            capture.record("probe_started", session_generation=1)
            capture.record("connect_attempt", session_generation=1)
            capture.observe_route(
                1,
                ConnectedRoute(
                    "active_proxy",
                    "esphome",
                    "esphome_scanner_binding",
                    proxy_id="PRIVATE-PROXY-ID",
                ),
            )
            capture.record(
                "write_attempt",
                session_generation=1,
                frame=encode_status_request(),
                direction="tx",
                transaction_id=None,
            )
            capture.record("write_ok", session_generation=1)
            capture.record(
                "notification_received",
                session_generation=1,
                frame=b"\xaa\x65",
                direction="rx",
            )
            capture.record("notification_decoded", session_generation=1)
            capture.record("probe_status_received", session_generation=1)
            capture.finish(self.outcome, reason="safe_reason")
        snapshot = capture.snapshot()
        if self.tamper == "summary":
            snapshot["observed_route"] = "local_adapter"
        elif self.tamper == "scope":
            snapshot["capture_scope"] = "runtime_entry"
        elif self.tamper == "flow":
            snapshot["flow_id"] = "flow-foreign"
        elif self.tamper == "complete":
            snapshot["capture_complete"] = False
        return [snapshot]


def run_probe(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake: ProbeHA,
    *args: str,
    non_interactive: bool = True,
) -> int:
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    command = [
        "probe-trace",
        "--ha-url",
        "https://example.test",
        "--output-root",
        str(tmp_path / "captures"),
        *args,
    ]
    if non_interactive:
        command.append("--non-interactive")
    return cli.main(command)


def test_probe_cli_succeeds_with_real_v2_private_route_and_no_fake_gatt(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    allpowers_registry: RegistryData,
) -> None:
    fake = ProbeHA(allpowers_registry)
    code = run_probe(monkeypatch, tmp_path, fake, "--route", "local_adapter")
    assert code == 0
    output = capsys.readouterr().out
    assert "Probe outcome: success" in output
    assert "Observed connection route: active_proxy" in output
    assert "Physical HIL qualification: not permitted" in output
    assert fake.selected == ("flow-a", "opaque-A")
    assert [c for c in fake.calls if c[1] == "allpowers_ble/hil/probe/arm"]
    assert not any("flow/configure" in call[1] for call in fake.calls)
    (run_root,) = list((tmp_path / "captures").iterdir())
    directory = run_root / "private"
    assert (directory.stat().st_mode & 0o777) == 0o700
    assert all((path.stat().st_mode & 0o777) == 0o600 for path in directory.iterdir())
    names = {path.name for path in directory.iterdir()}
    assert names == {
        "environment.json",
        "session.json",
        "events.jsonl",
        "frames.jsonl",
        "trace.json",
    }
    metadata = json.loads((directory / "trace.json").read_text())
    assert metadata["capture_scope"] == "config_probe"
    assert metadata["capture_complete"] is True
    assert metadata["probe_outcome"] == "success"
    assert metadata["observed_route"] == "active_proxy"
    assert metadata["requested_route"] == "local_adapter"
    assert metadata["qualification_allowed"] is False
    assert "PRIVATE-PROXY-ID" in (directory / "trace.json").read_text()
    for name in ("environment.json", "session.json", "events.jsonl", "frames.jsonl"):
        assert "PRIVATE-PROXY-ID" not in (directory / name).read_text()
        assert "AA:BB:CC" not in (directory / name).read_text()
        assert "opaque-A" not in (directory / name).read_text()


@pytest.mark.parametrize("outcome", ["failure", "cancelled", "skipped", "interrupted"])
def test_probe_cli_failed_or_skipped_outcome_is_saved_but_never_passes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
    outcome: str,
) -> None:
    fake = ProbeHA(allpowers_registry)
    fake.outcome = outcome
    assert run_probe(monkeypatch, tmp_path, fake) == 2
    (run_root,) = list((tmp_path / "captures").iterdir())
    directory = run_root / "private"
    metadata = json.loads((directory / "trace.json").read_text())
    assert metadata["probe_outcome"] == outcome
    assert metadata["capture_complete"] is (outcome in ("failure", "cancelled"))
    assert metadata["qualification_allowed"] is False


@pytest.mark.parametrize("tamper", ["summary", "scope", "flow", "complete"])
def test_probe_cli_rejects_tampered_private_evidence_before_raw_disk(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
    tamper: str,
) -> None:
    fake = ProbeHA(allpowers_registry)
    fake.tamper = tamper
    assert run_probe(monkeypatch, tmp_path, fake) == 2
    (run_root,) = list((tmp_path / "captures").iterdir())
    directory = run_root / "private"
    assert (directory / "environment.json").exists()
    assert not (directory / "events.jsonl").exists()
    assert not (directory / "trace.json").exists()


def test_probe_cli_polls_only_bounded_private_fetch_without_configuring(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
) -> None:
    fake = ProbeHA(allpowers_registry)
    fake.pending = 2
    assert run_probe(monkeypatch, tmp_path, fake) == 0
    assert fake.calls.count(("ws", "allpowers_ble/hil/probe/fetch")) == 3
    assert not any("flow/configure" in typ for _, typ in fake.calls)


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        ("empty", 2),
        ("bad_response", 2),
        ("ambiguous", 2),
        ("missing", 2),
    ],
)
def test_probe_cli_refuses_unknown_and_ambiguous_selection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
    changed: str,
    expected: int,
) -> None:
    fake = ProbeHA(allpowers_registry)
    if changed == "empty":
        fake.flows = []
    elif changed == "bad_response":
        fake.flows = [None]
    elif changed == "ambiguous":
        assert fake.flows[0] is not None
        fake.flows[0]["candidates"].append(
            {"token": "opaque-B", "label": "Candidate 2"}
        )
    elif changed == "missing":
        assert fake.flows[0] is not None
        fake.flows[0]["candidates"] = []
    assert run_probe(monkeypatch, tmp_path, fake) == expected
    assert not any(call[1] == "allpowers_ble/hil/probe/arm" for call in fake.calls)


def test_probe_cli_explicit_opaque_or_ordinal_selection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
) -> None:
    fake = ProbeHA(allpowers_registry)
    assert fake.flows[0] is not None
    fake.flows[0]["candidates"].append({"token": "opaque-B", "label": "Candidate 2"})
    assert (
        run_probe(
            monkeypatch, tmp_path, fake, "--flow-id", "flow-a", "--candidate", "2"
        )
        == 0
    )
    assert fake.selected == ("flow-a", "opaque-B")


def test_probe_cli_rejects_flow_ordinal_selector_before_arm(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
) -> None:
    fake = ProbeHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    with pytest.raises(SystemExit):
        cli.main(
            [
                "probe-trace",
                "--ha-url",
                "https://example.test",
                "--non-interactive",
                "--flow",
                "2",
                "--candidate",
                "1",
                "--output-root",
                str(tmp_path / "captures"),
            ]
        )
    assert not any(call[1] == "allpowers_ble/hil/probe/arm" for call in fake.calls)


def test_probe_cli_rejects_unscoped_numeric_candidate_across_flows(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    allpowers_registry: RegistryData,
) -> None:
    fake = ProbeHA(allpowers_registry)
    fake.flows.append(
        {
            "flow_id": "PRIVATE-FLOW-B",
            "source": "bluetooth",
            "step": "confirm",
            "candidates": [{"token": "PRIVATE-TOKEN-B", "label": "Candidate 1"}],
        }
    )
    assert run_probe(monkeypatch, tmp_path, fake, "--candidate", "1") == 2
    output = capsys.readouterr()
    assert "ambiguous across flows" in output.err
    assert not any(call[1] == "allpowers_ble/hil/probe/arm" for call in fake.calls)
    assert "PRIVATE-FLOW-B" not in output.out + output.err
    assert "PRIVATE-TOKEN-B" not in output.out + output.err


def test_probe_cli_interactive_choice_does_not_show_internal_identifiers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    allpowers_registry: RegistryData,
) -> None:
    fake = ProbeHA(allpowers_registry)
    fake.flows.append(
        {
            "flow_id": "PRIVATE-FLOW-B",
            "source": "bluetooth",
            "step": "confirm",
            "candidates": [{"token": "PRIVATE-TOKEN-B", "label": "Candidate 1"}],
        }
    )
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setattr("builtins.input", lambda *_: "2")
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    code = run_probe(
        monkeypatch,
        tmp_path,
        fake,
        non_interactive=False,
    )
    assert code == 0
    output = capsys.readouterr()
    assert "[1] Flow 1 — user/user — Candidate 1" in output.out
    assert "[2] Flow 2 — bluetooth/confirm — Candidate 1" in output.out
    assert "source/step metadata does not identify a device" in output.out
    assert fake.selected == ("PRIVATE-FLOW-B", "PRIVATE-TOKEN-B")
    for private_value in (
        "opaque-A",
        "PRIVATE-TOKEN-B",
        "PRIVATE-FLOW-B",
        "AA:BB:CC",
        "PRIVATE-PROXY-ID",
        "PRIVATE_TOKEN",
    ):
        assert private_value not in output.out + output.err


def test_probe_cli_sanitizes_untrusted_flow_metadata_before_display(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    args = cli.make_parser().parse_args(
        ["probe-trace", "--ha-url", "https://example.test"]
    )
    monkeypatch.setattr("builtins.input", lambda *_: "1")
    selected = cli._select_probe(
        {
            "flows": [
                {
                    "flow_id": "PRIVATE-FLOW-ID",
                    "source": "PRIVATE-TOPOLOGY-SOURCE",
                    "step": "PRIVATE-TOPOLOGY-STEP",
                    "candidates": [
                        {"token": "PRIVATE-CANDIDATE-TOKEN", "label": "Candidate 1"},
                        {"token": "PRIVATE-CANDIDATE-TOKEN-2", "label": "Candidate 2"},
                    ],
                }
            ]
        },
        args,
    )
    assert selected == ("PRIVATE-FLOW-ID", "PRIVATE-CANDIDATE-TOKEN")
    output = capsys.readouterr()
    assert "other/unknown" in output.out
    for private_value in (
        "PRIVATE-FLOW-ID",
        "PRIVATE-TOPOLOGY-SOURCE",
        "PRIVATE-TOPOLOGY-STEP",
        "PRIVATE-CANDIDATE-TOKEN",
    ):
        assert private_value not in output.out + output.err


@pytest.mark.parametrize("error_code", ["not_found", "expired"])
def test_probe_cli_missing_or_expired_fetch_is_actionable_without_trace_artifacts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    allpowers_registry: RegistryData,
    error_code: str,
) -> None:
    fake = ProbeHA(allpowers_registry)
    fake.fetch_error_code = error_code
    assert run_probe(monkeypatch, tmp_path, fake) == 2
    output = capsys.readouterr()
    assert "capture is missing or expired" in output.err
    assert "reopen only the intended home assistant form" in output.err.lower()
    assert f"({error_code})" not in output.err
    assert "PRIVATE_TOKEN" not in output.out + output.err
    (run_root,) = list((tmp_path / "captures").iterdir())
    directory = run_root / "private"
    assert (directory / "environment.json").exists()
    session = json.loads((directory / "session.json").read_text())
    assert session["qualification_status"] == "inconclusive"
    assert "opaque-A" not in (directory / "session.json").read_text()
    assert not (directory / "trace.json").exists()
    assert not (directory / "events.jsonl").exists()
    assert not (directory / "frames.jsonl").exists()


@pytest.mark.parametrize("error_code", ["not_found", "expired"])
def test_probe_cli_missing_or_expired_final_stop_is_actionable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    allpowers_registry: RegistryData,
    error_code: str,
) -> None:
    fake = ProbeHA(allpowers_registry)
    fake.pending = 200
    fake.stop_error_code = error_code
    assert run_probe(monkeypatch, tmp_path, fake) == 2
    output = capsys.readouterr()
    assert "capture is missing or expired" in output.err
    assert "reopen only the intended home assistant form" in output.err.lower()


def test_probe_cli_keeps_unrelated_websocket_errors_distinct(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    allpowers_registry: RegistryData,
) -> None:
    fake = ProbeHA(allpowers_registry)
    fake.fetch_error_code = "unauthorized"
    assert run_probe(monkeypatch, tmp_path, fake) == 2
    error = capsys.readouterr().err
    assert "Home Assistant WebSocket command rejected (unauthorized)" in error
    assert "capture is missing or expired" not in error


@pytest.mark.parametrize(
    ("failure_stage", "error_code"),
    [
        ("fetch", "not_found"),
        ("fetch", "expired"),
        ("fetch", "unauthorized"),
        ("stop", "expired"),
    ],
)
def test_real_ha_websocket_error_reaches_probe_cli_diagnostic(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    failure_stage: str,
    error_code: str,
) -> None:
    sent_commands: list[APIObject] = []

    class FakeWebSocket:
        def __init__(self) -> None:
            self.authenticated = False
            self.reply: APIObject | None = None

        def __enter__(self) -> FakeWebSocket:
            return self

        def __exit__(self, *_args: object) -> Literal[False]:
            return False

        def send(self, message: str) -> None:
            command = json.loads(message)
            if command.get("type") == "auth":
                self.authenticated = True
                return
            sent_commands.append(command)
            typ = command["type"]
            if typ == "allpowers_ble/hil/probe/list":
                result = {
                    "flows": [
                        {
                            "flow_id": "PRIVATE-FLOW-ID",
                            "source": "user",
                            "step": "user",
                            "candidates": [
                                {
                                    "token": "PRIVATE-CANDIDATE-TOKEN",
                                    "label": "Candidate 1",
                                }
                            ],
                        }
                    ]
                }
                self.reply = {
                    "type": "result",
                    "id": command["id"],
                    "success": True,
                    "result": result,
                }
            elif typ == "allpowers_ble/hil/probe/arm":
                self.reply = {
                    "type": "result",
                    "id": command["id"],
                    "success": True,
                    "result": {
                        "capture_id": "PRIVATE-CAPTURE-ID",
                        "schema_version": 2,
                        "ttl_seconds": 0,
                    },
                }
            elif typ == "allpowers_ble/hil/probe/fetch":
                if failure_stage == "fetch":
                    self.reply = {
                        "type": "result",
                        "id": command["id"],
                        "success": False,
                        "error": {
                            "code": error_code,
                            "message": "PRIVATE ADDRESS AND TOKEN",
                        },
                    }
                else:
                    self.reply = {
                        "type": "result",
                        "id": command["id"],
                        "success": True,
                        "result": {"closed": False},
                    }
            elif typ == "allpowers_ble/hil/probe/stop":
                self.reply = {
                    "type": "result",
                    "id": command["id"],
                    "success": False,
                    "error": {
                        "code": error_code,
                        "message": "PRIVATE ADDRESS AND TOKEN",
                    },
                }
            else:
                raise AssertionError(typ)

        def recv(self, *, timeout: float) -> str:
            del timeout
            if not self.authenticated:
                return json.dumps({"type": "auth_required"})
            if self.reply is None:
                return json.dumps({"type": "auth_ok"})
            result = self.reply
            self.reply = None
            return json.dumps(result)

    websocket_package = ModuleType("websockets")
    websocket_package.__dict__["__path__"] = []
    exceptions_module = ModuleType("websockets.exceptions")
    exceptions_module.__dict__["WebSocketException"] = type(
        "WebSocketException", (Exception,), {}
    )
    sync_package = ModuleType("websockets.sync")
    sync_package.__dict__["__path__"] = []
    client_module = ModuleType("websockets.sync.client")
    client_module.__dict__["connect"] = lambda *_args, **_kwargs: FakeWebSocket()
    for name, module in (
        ("websockets", websocket_package),
        ("websockets.exceptions", exceptions_module),
        ("websockets.sync", sync_package),
        ("websockets.sync.client", client_module),
    ):
        monkeypatch.setitem(sys.modules, name, module)

    environment = build_environment({"version": "2026.11.3"}, {"version": "0.3.0"})
    client = HAClient("https://example.test", "PRIVATE_TOKEN")
    monkeypatch.setattr(
        cli,
        "execute",
        lambda args: cli._execute_probe_trace(client, args, environment),
    )
    monkeypatch.setattr(cli, "sleep", lambda _: None)

    code = cli.main(
        [
            "probe-trace",
            "--ha-url",
            "https://example.test",
            "--non-interactive",
            "--flow-id",
            "PRIVATE-FLOW-ID",
            "--candidate",
            "PRIVATE-CANDIDATE-TOKEN",
            "--output-root",
            str(tmp_path / "captures"),
        ]
    )
    assert code == 2
    commands = [command["type"] for command in sent_commands]
    assert "allpowers_ble/hil/probe/arm" in commands
    assert "allpowers_ble/hil/probe/fetch" in commands
    if failure_stage == "stop":
        assert "allpowers_ble/hil/probe/stop" in commands
    output = capsys.readouterr()
    if error_code in ("not_found", "expired"):
        assert "capture is missing or expired" in output.err
        assert "reopen only the intended home assistant form" in output.err.lower()
    else:
        assert "command rejected (unauthorized)" in output.err
        assert "capture is missing or expired" not in output.err
    for private_value in (
        "PRIVATE-FLOW-ID",
        "PRIVATE-CANDIDATE-TOKEN",
        "PRIVATE-CAPTURE-ID",
        "PRIVATE ADDRESS",
        "PRIVATE_TOKEN",
    ):
        assert private_value not in output.out + output.err
    (run_root,) = list((tmp_path / "captures").iterdir())
    directory = run_root / "private"
    assert (directory / "session.json").exists()
    assert not (directory / "trace.json").exists()
    assert not (directory / "events.jsonl").exists()
    assert not (directory / "frames.jsonl").exists()


def test_probe_cli_noninteractive_ttl_timeout_stops_without_ble_requests(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
) -> None:
    fake = ProbeHA(allpowers_registry)
    fake.pending = 200
    assert run_probe(monkeypatch, tmp_path, fake) == 2
    assert ("ws", "allpowers_ble/hil/probe/stop") in fake.calls
    assert fake.capture is not None
    assert fake.capture.probe_outcome == "interrupted"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("probe_outcome", "unknown"),
        ("probe_state", "armed"),
        ("flow_id", ""),
        ("capture_complete", False),
        ("termination_reason", "runtime_stopped"),
        ("schema_version", 1),
    ],
)
def test_probe_cli_schema_validation_denies_false_qualification(
    field: str, value: object
) -> None:
    capture = ProbeCapture(
        "flow-a",
        "AA:BB:CC:DD:EE:FF",
        "token",
        "admin",
        "run12345",
        "scenario",
        "auto",
    )
    capture.record("probe_started", session_generation=1)
    capture.finish("success")
    result = capture.snapshot()
    result[field] = value
    with pytest.raises(HAAPIError):
        cli._validate_trace_result(
            result,
            run_id="run12345",
            scenario_id="scenario",
            capture_id=capture.capture_id,
            requested_route="auto",
            expected_version=2,
            expected_scope="config_probe",
        )


def test_probe_cli_rejects_candidate_address_used_as_opaque_token() -> None:
    params = cli.make_parser().parse_args(
        [
            "probe-trace",
            "--ha-url",
            "https://example.test",
            "--non-interactive",
            "--candidate",
            "AA:BB:CC:DD:EE:FF",
        ]
    )
    with pytest.raises(HAAPIError):
        cli._select_probe(
            {
                "flows": [
                    {
                        "flow_id": "flow-a",
                        "candidates": [{"token": "opaque-A", "label": "Candidate 1"}],
                    }
                ]
            },
            params,
        )


def test_probe_cli_private_save_failure_scrubs_only_trace_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
) -> None:
    fake = ProbeHA(allpowers_registry)
    original_open = cli.os.open
    calls = 0

    def fail_second_jsonl(
        path: str | bytes | PathLike[str] | PathLike[bytes],
        flags: int,
        mode: int = 0o777,
    ) -> int:
        nonlocal calls
        if str(path).endswith(".jsonl"):
            calls += 1
            if calls == 2:
                raise OSError("PRIVATE PATH ERROR")
        return original_open(path, flags, mode)

    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setattr(cli.os, "open", fail_second_jsonl)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    assert (
        cli.main(
            [
                "probe-trace",
                "--ha-url",
                "https://example.test",
                "--non-interactive",
                "--output-root",
                str(tmp_path / "private"),
            ]
        )
        == 2
    )
    (run_root,) = list((tmp_path / "private").iterdir())
    directory = run_root / "private"
    assert not (directory / "events.jsonl").exists()
    assert not (directory / "frames.jsonl").exists()
    assert not (directory / "trace.json").exists()
    assert (directory / "session.json").exists()
