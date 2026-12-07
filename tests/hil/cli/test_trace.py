"""Private trace command lifecycle and privacy contracts."""

from __future__ import annotations
import json
from pathlib import Path
from typing import Any
import pytest
from scripts.hil import cli
from tests.hil.support.cli_fixtures import FakeHA, RegistryData
from tests.hil.support.cli_trace_fixtures import TraceHA


@pytest.mark.parametrize("lose_reply", [False, True])
def test_trace_cli_private_jsonl_agrees_with_manifest_and_recovers_lost_stop(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
    lose_reply: bool,
) -> None:
    fake = TraceHA(allpowers_registry)
    fake.lose_stop_reply = lose_reply
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    output = tmp_path / "results"
    rc = cli.main(
        [
            "trace",
            "--ha-url",
            "https://example.test",
            "--non-interactive",
            "--scenario-id",
            "outputs-rejected",
            "--duration",
            "1",
            "--route",
            "active_proxy",
            "--output-root",
            str(output),
        ]
    )
    assert rc == 0
    (run_root,) = list(output.iterdir())
    directory = run_root / "private"
    assert (directory.stat().st_mode & 0o777) == 0o700
    assert {p.name for p in directory.iterdir()} == {
        "environment.json",
        "session.json",
        "events.jsonl",
        "frames.jsonl",
        "trace.json",
    }
    assert all((p.stat().st_mode & 0o777) == 0o600 for p in directory.iterdir())
    meta = json.loads((directory / "trace.json").read_text())
    events = [
        json.loads(s) for s in (directory / "events.jsonl").read_text().splitlines()
    ]
    frames = [
        json.loads(s) for s in (directory / "frames.jsonl").read_text().splitlines()
    ]
    session = json.loads((directory / "session.json").read_text())
    assert meta["run_id"] == session["run_id"] == events[0]["run_id"]
    assert meta["scenario_id"] == events[0]["scenario_id"] == "outputs-rejected"
    assert meta["event_count"] == len(events) == 1
    assert meta["frame_count"] == len(frames) == 1
    assert meta["closed"] and meta["complete"]
    assert not meta["qualification_allowed"]
    assert session["qualification_status"] == "inconclusive"
    assert frames[0]["command_type"] == "status_request"
    assert any(call == ("ws", "allpowers_ble/hil/stop") for call in fake.calls)
    assert lose_reply == any(
        call == ("ws", "allpowers_ble/hil/fetch") for call in fake.calls
    )


@pytest.mark.parametrize(
    ("mode", "exit_code"),
    [
        ("tamper", 2),
        ("no_frames", 2),
        ("interrupt", 2),
    ],
)
def test_trace_cli_never_qualifies_missing_or_interrupted_evidence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
    mode: str,
    exit_code: int,
) -> None:
    fake = TraceHA(allpowers_registry)
    fake.tamper = mode == "tamper"
    fake.no_frames = mode == "no_frames"
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")

    def sleep_once(_duration: float) -> None:
        if mode == "interrupt":
            raise KeyboardInterrupt

    monkeypatch.setattr(cli, "sleep", sleep_once)
    output = tmp_path / "results"
    assert (
        cli.main(
            [
                "trace",
                "--ha-url",
                "https://example.test",
                "--non-interactive",
                "--duration",
                "1",
                "--output-root",
                str(output),
            ]
        )
        == exit_code
    )
    (run_root,) = list(output.iterdir())
    directory = run_root / "private"
    session = json.loads((directory / "session.json").read_text())
    assert session["qualification_status"] == "inconclusive"
    assert fake.closed
    if mode in ("tamper", "interrupt"):
        assert not (directory / "trace.json").exists()


@pytest.mark.parametrize("scenario,duration", [("not safe!", "1"), ("ok", "31")])
def test_trace_cli_rejects_bad_scenario_and_oversized_run_before_capture(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
    scenario: str,
    duration: str,
) -> None:
    fake = TraceHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    root = tmp_path / "no-results"
    assert (
        cli.main(
            [
                "trace",
                "--ha-url",
                "https://example.test",
                "--non-interactive",
                "--duration",
                duration,
                "--scenario-id",
                scenario,
                "--output-root",
                str(root),
            ]
        )
        == 2
    )
    assert not root.exists()
    assert all("allpowers_ble/hil/start" not in c for c in fake.calls)


def test_runtime_stopped_trace_returns_two_even_when_it_has_valid_frames(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
) -> None:
    fake = TraceHA(allpowers_registry)
    fake.runtime_stopped = True
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    root = tmp_path / "results"
    assert (
        cli.main(
            [
                "trace",
                "--ha-url",
                "https://example.test",
                "--duration",
                "1",
                "--non-interactive",
                "--output-root",
                str(root),
            ]
        )
        == 2
    )
    (run_root,) = list(root.iterdir())
    directory = run_root / "private"
    trace = json.loads((directory / "trace.json").read_text())
    assert trace["frame_count"] == 1
    assert trace["termination_reason"] == "runtime_stopped"
    assert trace["complete"] is False
    assert trace["qualification_allowed"] is False
    assert (
        json.loads((directory / "session.json").read_text())["qualification_status"]
        == "inconclusive"
    )


@pytest.mark.parametrize(
    "mode",
    [
        "missing_schema",
        "negative_drop",
        "bad_hex",
        "odd_hex",
        "orphan_frame",
        "duplicate_seq",
        "out_of_order",
        "row_scenario",
        "bad_timestamp",
        "nonutc_timestamp",
        "missing_timing",
        "bad_generation",
        "bad_direction",
        "bad_opcode",
        "bad_validation",
        "bad_event",
        "bad_count",
        "contradictory_complete",
        "not_private",
        "wrong_route",
        "invalid_frames",
        "frame_generation_mismatch",
        "frame_time_mismatch",
        "frame_utc_mismatch",
        "frame_transaction_mismatch",
        "frame_transaction_missing",
        "elapsed_backwards",
        "matching_with_drops_but_mismatched",
    ],
)
def test_trace_cli_fails_closed_on_malformed_v1_evidence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
    mode: str,
) -> None:
    fake = TraceHA(allpowers_registry)
    fake.bad_result = mode
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    root = tmp_path / "results"
    assert (
        cli.main(
            [
                "trace",
                "--ha-url",
                "https://example.test",
                "--duration",
                "1",
                "--non-interactive",
                "--output-root",
                str(root),
            ]
        )
        == 2
    )
    (run_root,) = list(root.iterdir())
    directory = run_root / "private"
    assert (directory / "environment.json").exists()
    assert (directory / "session.json").exists()
    assert not (directory / "events.jsonl").exists()
    assert not (directory / "frames.jsonl").exists()
    assert not (directory / "trace.json").exists()


@pytest.mark.parametrize(
    ("mode", "expected_return"),
    [("equal_elapsed", 0), ("orphan_with_drops", 2)],
)
def test_trace_cli_accepts_equal_timestamps_and_explains_dropped_orphan(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
    mode: str,
    expected_return: int,
) -> None:
    fake = TraceHA(allpowers_registry)
    fake.bad_result = mode
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    root = tmp_path / "results"
    assert (
        cli.main(
            [
                "trace",
                "--ha-url",
                "https://example.test",
                "--duration",
                "1",
                "--non-interactive",
                "--output-root",
                str(root),
            ]
        )
        == expected_return
    )
    (run_root,) = list(root.iterdir())
    directory = run_root / "private"
    metadata = json.loads((directory / "trace.json").read_text())
    events = [
        json.loads(value)
        for value in (directory / "events.jsonl").read_text().splitlines()
    ]
    frames = [
        json.loads(value)
        for value in (directory / "frames.jsonl").read_text().splitlines()
    ]
    assert metadata["qualification_allowed"] is False
    assert events[0]["elapsed_ms"] == 1.0
    if mode == "equal_elapsed":
        assert events[1]["elapsed_ms"] == events[0]["elapsed_ms"]
        assert metadata["complete"] is True
    else:
        assert metadata["dropped_events"] == 1
        assert metadata["complete"] is False
        assert frames[0]["seq"] not in {row["seq"] for row in events}


def test_private_trace_second_file_open_failure_erases_all_partial_bytes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from pathlib import Path

    fake = TraceHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    actual_open = cli.os.open

    def fail_second_private_file(
        path: str | Path, flags: int, mode: int = 0o777
    ) -> int:
        if Path(path).name == "frames.jsonl":
            raise OSError("PRIVATE path/unsafe-space")
        return actual_open(path, flags, mode)

    monkeypatch.setattr(cli.os, "open", fail_second_private_file)
    root = tmp_path / "results"
    assert (
        cli.main(
            [
                "trace",
                "--ha-url",
                "https://example.test",
                "--duration",
                "1",
                "--non-interactive",
                "--output-root",
                str(root),
            ]
        )
        == 2
    )
    (run_root,) = list(root.iterdir())
    directory = run_root / "private"
    assert sorted(p.name for p in directory.iterdir()) == [
        "environment.json",
        "session.json",
    ]
    assert (
        json.loads((directory / "session.json").read_text())["qualification_status"]
        == "inconclusive"
    )
    log = capsys.readouterr()
    assert "PRIVATE path" not in log.err
    assert "Private HIL trace could not be saved" in log.err


def test_private_trace_manifest_write_failure_scrubs_created_jsonl(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
) -> None:
    fake = TraceHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    actual_dump = cli.json.dump

    def fail_manifest(data: Any, stream: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(data, dict) and data.get("capture_id") == "private-capture":
            stream.write("PRIVATE_PARTIAL")
            raise OSError("full disk")
        return actual_dump(data, stream, *args, **kwargs)

    monkeypatch.setattr(cli.json, "dump", fail_manifest)
    root = tmp_path / "results"
    assert (
        cli.main(
            [
                "trace",
                "--ha-url",
                "https://example.test",
                "--duration",
                "1",
                "--non-interactive",
                "--output-root",
                str(root),
            ]
        )
        == 2
    )
    (run_root,) = list(root.iterdir())
    directory = run_root / "private"
    assert not (directory / "trace.json").exists()
    assert not (directory / "events.jsonl").exists()
    assert not (directory / "frames.jsonl").exists()
    assert (directory / "session.json").exists()


def test_trace_cli_with_observer_loss_fails_with_valid_gatt_frame(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
) -> None:
    """Recorded GATT bytes cannot make a failed observer capture successful."""
    fake = TraceHA(allpowers_registry)
    fake.bad_result = "observer_loss"
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    root = tmp_path / "results"
    assert (
        cli.main(
            [
                "trace",
                "--ha-url",
                "https://example.test",
                "--non-interactive",
                "--duration",
                "1",
                "--output-root",
                str(root),
            ]
        )
        == 2
    )
    (run_root,) = list(root.iterdir())
    directory = run_root / "private"
    trace = json.loads((directory / "trace.json").read_text())
    assert trace["frame_count"] == 1
    assert trace["dropped_events"] == 1
    assert trace["complete"] is False
    assert trace["qualification_allowed"] is False


@pytest.mark.parametrize("command", ("doctor", "run", "trace"))
def test_cli_route_text_distinguishes_preflight_and_connected_trace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    allpowers_registry: RegistryData,
    command: str,
) -> None:
    """Requested route is never proof; trace prints the actual v2 route."""
    fake: Any
    if command == "trace":
        from tests.hil.cli.test_route_v2 import V2TraceHA

        fake = V2TraceHA(allpowers_registry)
    else:
        fake = FakeHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    output_root = tmp_path / command
    args = [
        command,
        "--ha-url",
        "https://example.test",
        "--non-interactive",
        "--route",
        "local_adapter",
        "--output-root",
        str(output_root),
    ]
    if command == "trace":
        args.extend(["--duration", "1"])
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    assert (
        "Bluetooth route: not verified by preflight; "
        "use 'trace' for connected-backend attribution"
    ) in output
    assert "no route instrumentation yet" not in output
    if command == "trace":
        assert "Observed connection route: active_proxy" in output
        (run_root,) = list(output_root.iterdir())
        directory = run_root / "private"
        trace = json.loads((directory / "trace.json").read_text())
        session = json.loads((directory / "session.json").read_text())
        assert trace["schema_version"] == 2
        assert trace["requested_route"] == "local_adapter"
        assert session["route"]["requested"] == "local_adapter"
        assert trace["observed_route"] == "active_proxy"
        assert trace["qualification_allowed"] is False
    else:
        assert "Observed connection route:" not in output
