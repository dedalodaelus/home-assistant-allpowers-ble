"""Capture ownership and cleanup regressions for output scenarios."""

from __future__ import annotations

import builtins
import argparse
import json
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.hil import cli, discovery


class CaptureHA:
    """Simulate a single-capture API and failures at named execution phases."""

    origin = "https://ha.example.test"

    def __init__(
        self,
        fail_phase: str | None = None,
        stop_failure: str | None = None,
        fetch_failure: bool = False,
        ambiguous_output: bool = False,
    ):
        self.fail_phase = fail_phase
        self.stop_failure = stop_failure
        self.fetch_failure = fetch_failure
        self.ambiguous_output = ambiguous_output
        self.state = "off"
        self.active: str | None = None
        self.restoring = False
        self.output_action_attempted = False
        self.restoration_action_attempted = False
        self.capture_number = 0
        self.started_role: dict[str, str] = {}
        self.events: list[tuple[str, str | None]] = []
        self.writes: list[str] = []

    def _phase(self) -> str:
        if self.active is None:
            return "preflight"
        role = self.started_role[self.active]
        attempted = (
            self.restoration_action_attempted
            if role == "restoration"
            else self.output_action_attempted
        )
        return f"{role}_{'observation' if attempted else 'recheck'}"

    def _maybe_fail(self, phase: str) -> None:
        if self.fail_phase in {phase, f"{phase}_interrupt"}:
            if self.fail_phase.endswith("_interrupt"):
                raise KeyboardInterrupt
            raise cli.HAAPIError(f"synthetic failure during {phase}")

    def hil_capabilities(self, _entry_id: str) -> dict[str, Any]:
        phase = self._phase()
        self.events.append((f"capabilities:{phase}", self.active))
        self._maybe_fail(phase)
        return {
            "verified": True,
            "identity_conflicted": False,
            "connected": True,
            "pending_transaction": False,
            "status_fresh": True,
            "settings_fresh": True,
            "session_generation": (
                8
                if (
                    self.fail_phase == "output_recheck_changed"
                    and self.active is not None
                    and self.started_role[self.active] == "output"
                )
                or (
                    self.fail_phase == "restoration_state_changed"
                    and self.active is not None
                    and self.started_role[self.active] == "restoration"
                )
                else 7
            ),
            "capabilities": {"write_output_controls": True},
            "features": {
                "ac_output": {
                    "production_authorized": True,
                    "physical_presence": "present",
                    "candidate_hil_eligible": False,
                    "runtime_ready": True,
                }
            },
        }

    def control_state(self, _key: str, _entity_id: str) -> dict[str, Any]:
        phase = self._phase()
        self.events.append((f"state:{phase}", self.active))
        self._maybe_fail(phase)
        return {"available": True, "state": self.state}

    def call_control(self, _key: str, _entity_id: str, value: str) -> None:
        self.events.append(("write", self.active))
        self.writes.append(value)
        self.state = value
        if self.restoring:
            self.restoration_action_attempted = True
        else:
            self.output_action_attempted = True
        if self.ambiguous_output and not self.restoring and value == "on":
            raise cli.HAAPIError("service acknowledgement lost")

    def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
        command = commands[0]
        command_type = command["type"].rsplit("/", 1)[-1]
        if command_type == "start":
            if self.active is not None:
                self.events.append(("start", self.active))
                raise cli.HAAPIError("busy")
            self.capture_number += 1
            capture_id = f"capture-{self.capture_number}"
            role = "restoration" if self.restoring else "output"
            self.active = capture_id
            self.events.append(("start", capture_id))
            self.started_role[capture_id] = role
            if role == "restoration":
                self.restoration_action_attempted = False
            else:
                self.output_action_attempted = False
            return [{"schema_version": 2, "capture_id": capture_id}]
        capture_id = command["capture_id"]
        self.events.append((command_type, capture_id))
        if command_type == "stop":
            role = self.started_role[capture_id]
            if self.stop_failure == f"{role}_interrupt":
                raise KeyboardInterrupt
            if self.stop_failure == role:
                raise cli.HAAPIError("synthetic stop failure")
            self.active = None
            return [self._trace(capture_id, True)]
        if command_type == "fetch":
            if self.fetch_failure:
                raise cli.HAAPIError("synthetic fetch failure")
            return [self._trace(capture_id, self.active != capture_id)]
        raise AssertionError(f"unexpected websocket command: {command_type}")

    @staticmethod
    def _trace(capture_id: str, complete: bool) -> dict[str, Any]:
        return {
            "schema_version": 2,
            "capture_id": capture_id,
            "events": [],
            "frames": [],
            "complete": complete,
            "observed_route": "local_adapter",
        }


def _run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    fail_phase: str | None = None,
    stop_failure: str | None = None,
    fetch_failure: bool = False,
    answers: tuple[str, ...] = ("1", "3", "1", "3"),
    fail_checkpoint: bool = False,
    fail_checkpoint_persistently: bool = False,
    interrupt_checkpoint: bool = False,
    fail_checkpoint_status: str | None = None,
    interrupt_checkpoint_status: str | None = None,
    fail_restoration_record_checkpoint: bool = False,
    interrupt_restoration_record_checkpoint: bool = False,
    fail_final_result_checkpoint: str | None = None,
    fail_blocked_checkpoint: bool = False,
    ambiguous_output: bool = False,
    fail_restoration_checkpoint: bool = False,
) -> tuple[CaptureHA, int, dict[str, Any]]:
    api = CaptureHA(fail_phase, stop_failure, fetch_failure, ambiguous_output)
    output_dir = tmp_path / "run"
    output_dir.mkdir(mode=0o700)
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
        control_entities={"ac_output": "switch.private_ac"},
    )
    clock = [10_000.0]
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    answers_iter = iter(answers)

    def prompt(message: str) -> str:
        if "traced restoration" in message:
            api.restoring = True
        return next(answers_iter)

    monkeypatch.setattr(builtins, "input", prompt)
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        cli,
        "correlate_transaction",
        lambda trace, **_kw: {"transaction_id": trace["capture_id"]},
    )
    monkeypatch.setattr(
        cli,
        "_save_private_trace",
        lambda trace_dir, _trace: (trace_dir / "trace.json").write_text("{}"),
    )
    real_checkpoint = cli.write_scenario_progress
    failed = False

    def checkpoint(*args: Any, **kwargs: Any) -> None:
        nonlocal failed
        steps = args[-1]
        row = steps[-1]
        if (
            fail_checkpoint_status is not None
            and row.get("cleanup_status") == fail_checkpoint_status
        ):
            raise cli.HAAPIError("synthetic restoration checkpoint failure")
        if (
            interrupt_checkpoint_status is not None
            and row.get("cleanup_status") == interrupt_checkpoint_status
        ):
            raise KeyboardInterrupt
        if (
            fail_restoration_record_checkpoint
            and api.restoration_action_attempted
            and api.active is None
        ):
            if interrupt_restoration_record_checkpoint:
                raise KeyboardInterrupt
            raise cli.HAAPIError("synthetic final restoration checkpoint failure")
        if (
            fail_final_result_checkpoint is not None
            and not failed
            and row.get("step_id") == fail_final_result_checkpoint
            and row.get("outcome") == "pass"
        ):
            failed = True
            raise cli.HAAPIError("synthetic final result checkpoint failure")
        if (
            fail_checkpoint_persistently
            and row.get("service_attempted") is True
            and row.get("cleanup_service_attempted") is not True
        ):
            if interrupt_checkpoint:
                raise KeyboardInterrupt
            raise cli.HAAPIError("synthetic persistent checkpoint failure")
        if (
            fail_checkpoint
            and not failed
            and row.get("service_attempted") is True
            and row.get("cleanup_service_attempted") is not True
        ):
            failed = True
            raise cli.HAAPIError("synthetic checkpoint failure")
        if (
            fail_blocked_checkpoint
            and not failed
            and str(row.get("reason", "")).startswith("live pre-write recheck")
        ):
            failed = True
            raise cli.HAAPIError("synthetic blocked checkpoint failure")
        if (
            fail_restoration_checkpoint
            and not failed
            and api.restoration_action_attempted
        ):
            failed = True
            raise cli.HAAPIError("synthetic restoration checkpoint failure")
        real_checkpoint(*args, **kwargs)

    monkeypatch.setattr(cli, "write_scenario_progress", checkpoint)
    result = cli._execute_output_suite(
        cast(Any, api),
        argparse.Namespace(
            non_interactive=False,
            route="auto",
            scenario_id="output_ac_cycle",
        ),
        device,
        {},
        output_dir,
        "0123456789abcdef",
    )
    checkpoint_path = output_dir / "checkpoint.json"
    recorded = (
        json.loads(checkpoint_path.read_text()) if checkpoint_path.exists() else {}
    )
    return api, result, recorded


@pytest.mark.parametrize(
    ("fail_phase", "expected_reason"),
    [
        ("output_recheck_interrupt", "operation interrupted or evidence incomplete"),
        ("output_recheck", "live pre-write recheck unavailable"),
    ],
)
def test_output_recheck_always_stops_without_writing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fail_phase: str,
    expected_reason: str,
) -> None:
    api, result, checkpoint = _run(
        monkeypatch, tmp_path, fail_phase=fail_phase, answers=("1",)
    )

    assert result == 2
    assert api.writes == []
    assert [event[0] for event in api.events].count("start") == 1
    assert [event[0] for event in api.events].count("stop") == 1
    assert checkpoint["steps"][0]["reason"].startswith(expected_reason)


@pytest.mark.parametrize(
    ("fail_phase", "expected_reason"),
    [
        ("output_recheck", "live pre-write recheck unavailable after authorization"),
        ("output_recheck_changed", "live pre-write recheck failed after authorization"),
    ],
)
def test_blocked_recheck_stop_failure_preserves_reason_without_fetch_or_write(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fail_phase: str,
    expected_reason: str,
) -> None:
    api, result, checkpoint = _run(
        monkeypatch,
        tmp_path,
        fail_phase=fail_phase,
        stop_failure="output",
        fetch_failure=True,
        answers=("1",),
    )

    assert result == 2
    assert api.writes == []
    row = checkpoint["steps"][0]
    assert row["reason"] == expected_reason
    assert row["trace_stop_failed"] is True
    assert [event[0] for event in api.events].count("start") == 1
    assert [event[0] for event in api.events].count("stop") == 1
    assert [event[0] for event in api.events].count("fetch") == 0


@pytest.mark.parametrize(
    ("stop_failure", "fail_blocked_checkpoint"),
    [("output_interrupt", False), (None, True)],
)
def test_blocked_recheck_preserves_reason_when_stop_or_checkpoint_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stop_failure: str | None,
    fail_blocked_checkpoint: bool,
) -> None:
    api, result, checkpoint = _run(
        monkeypatch,
        tmp_path,
        fail_phase="output_recheck",
        stop_failure=stop_failure,
        fail_blocked_checkpoint=fail_blocked_checkpoint,
        answers=("1",),
    )

    assert result == 2
    assert api.writes == []
    row = checkpoint["steps"][0]
    assert row["reason"] == "live pre-write recheck unavailable after authorization"
    assert [event[0] for event in api.events].count("start") == 1
    assert [event[0] for event in api.events].count("stop") == 1
    assert [event[0] for event in api.events].count("fetch") == 0
    if stop_failure == "output_interrupt":
        assert row["trace_stop_failed"] is True
    else:
        assert "trace_stop_failed" not in row


@pytest.mark.parametrize(
    ("failure", "stop_failure"),
    [("output_observation_interrupt", None), (None, None)],
)
def test_output_capture_stops_once_after_observation_or_checkpoint_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure: str | None,
    stop_failure: str | None,
) -> None:
    api, result, checkpoint = _run(
        monkeypatch,
        tmp_path,
        fail_phase=failure,
        stop_failure=stop_failure,
        answers=("1", "1", "1"),
        fail_checkpoint=failure is None,
    )

    assert result == 2
    assert api.writes == ["on", "off"]
    assert [event[0] for event in api.events].count("stop") == 2
    assert [event[0] for event in api.events].count("start") == 2
    assert checkpoint["steps"][-1]["outcome"] == "inconclusive"
    assert checkpoint["steps"][-1]["cleanup_outcome"] == "pass"


@pytest.mark.parametrize(
    ("fail_phase", "stop_failure"),
    [
        ("restoration_recheck_interrupt", None),
        ("restoration_observation_interrupt", None),
        (None, "restoration"),
    ],
)
def test_restoration_capture_always_stops_and_keeps_original_inconclusive(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fail_phase: str | None,
    stop_failure: str | None,
) -> None:
    api, result, checkpoint = _run(
        monkeypatch,
        tmp_path,
        fail_phase=fail_phase,
        stop_failure=stop_failure,
        answers=("1", "1", "1", "1" if stop_failure == "restoration" else "3"),
        ambiguous_output=True,
    )

    assert result == 2
    assert api.writes.count("on") == 1
    cleanup = checkpoint["steps"][-1]
    assert cleanup["outcome"] == "inconclusive"
    assert [event[0] for event in api.events].count("stop") == 2
    if stop_failure:
        assert cleanup["cleanup_trace_stop_failed"] is True
        assert cleanup.get("cleanup_outcome") != "pass"
        assert api.writes.count("off") == 1
    elif fail_phase == "restoration_recheck_interrupt":
        assert api.writes.count("off") == 0
    else:
        assert api.writes.count("off") == 1


def test_restoration_session_change_after_start_blocks_write_and_stops(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api, result, checkpoint = _run(
        monkeypatch,
        tmp_path,
        fail_phase="restoration_state_changed",
        answers=("1", "1", "1", "3"),
        ambiguous_output=True,
    )

    assert result == 2
    assert api.writes == ["on"]
    cleanup = checkpoint["steps"][-1]
    assert cleanup["outcome"] == "inconclusive"
    assert [event[0] for event in api.events].count("stop") == 2


def test_restoration_checkpoint_failure_after_write_still_stops_capture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api, result, checkpoint = _run(
        monkeypatch,
        tmp_path,
        answers=("1", "1", "1", "3"),
        ambiguous_output=True,
        fail_restoration_checkpoint=True,
    )

    assert result == 2
    assert api.writes == ["on", "off"]
    cleanup = checkpoint["steps"][-1]
    assert cleanup["outcome"] == "inconclusive"
    assert [event[0] for event in api.events].count("stop") == 2


def test_failed_normal_stop_records_failure_and_busy_restoration_never_writes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api, result, checkpoint = _run(
        monkeypatch,
        tmp_path,
        stop_failure="output",
        answers=("1", "3", "1"),
    )

    assert result == 2
    assert api.writes == ["on"]
    row = checkpoint["steps"][-1]
    assert row["trace_stop_failed"] is True
    assert row["cleanup_status"] == "restoration_preflight"
    assert [event[0] for event in api.events].count("stop") == 1
    assert [event[0] for event in api.events].count("fetch") == 1
    assert [event[0] for event in api.events].count("start") == 2


@pytest.mark.parametrize("stop_failure", ["output", "output_interrupt"])
def test_observation_interrupt_and_stop_failure_preserve_interrupt_without_fetch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stop_failure: str
) -> None:
    api, result, checkpoint = _run(
        monkeypatch,
        tmp_path,
        fail_phase="output_observation_interrupt",
        stop_failure=stop_failure,
        answers=("1", "1"),
    )

    assert result == 2
    assert api.writes == ["on"]
    row = checkpoint["steps"][-1]
    assert row["trace_stop_failed"] is True
    assert row["reason"].startswith("operation interrupted")
    assert [event[0] for event in api.events].count("stop") == 1
    assert [event[0] for event in api.events].count("fetch") == 0


def test_declined_restoration_does_not_start_capture_or_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api, result, checkpoint = _run(
        monkeypatch,
        tmp_path,
        answers=("1", "1", "2"),
        ambiguous_output=True,
    )

    assert result == 2
    assert api.writes == ["on"]
    assert [event[0] for event in api.events].count("start") == 1
    assert checkpoint["steps"][-1]["cleanup_authorized"] is False


def test_successful_restoration_stays_inconclusive_and_preserves_live_check_order(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api, result, checkpoint = _run(
        monkeypatch,
        tmp_path,
        answers=("1", "3", "1", "1"),
        ambiguous_output=True,
    )

    assert result == 2
    cleanup = checkpoint["steps"][-1]
    assert cleanup["outcome"] == "inconclusive"
    assert cleanup["cleanup_outcome"] == "pass"
    assert api.writes == ["on", "off"]
    assert [event[0] for event in api.events].count("stop") == 2
    restore_start = next(
        index
        for index, event in enumerate(api.events)
        if event == ("start", "capture-2")
    )
    restore_write = next(
        index
        for index, event in enumerate(api.events)
        if event == ("write", "capture-2")
    )
    assert [event[0] for event in api.events[restore_start + 1 : restore_write]] == [
        "capabilities:restoration_recheck",
        "state:restoration_recheck",
    ]
    assert api.events[restore_write + 1][0] == "capabilities:restoration_observation"
    assert cleanup["cleanup_observed_generation"] == cleanup["session_generation"]


def test_success_stops_each_capture_and_restoration_uses_fresh_same_session_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api, result, checkpoint = _run(
        monkeypatch,
        tmp_path,
        answers=("1", "1", "1", "1", "1", "1", "1", "1"),
    )

    assert result == 0
    assert [event[0] for event in api.events].count("start") == 4
    assert [event[0] for event in api.events].count("stop") == 4
    assert api.writes == ["on", "off", "on", "off"]
    assert checkpoint["steps"][-1]["outcome"] == "pass"
