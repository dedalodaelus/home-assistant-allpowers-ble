"""Output progress failures must not hide a possibly changed station state."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.hil import output_completion
from scripts.hil.api import HAAPIError
from tests.hil.cli.test_output_capture_cleanup import _run


@pytest.mark.parametrize("ambiguous_output", [False, True])
def test_persistent_progress_failure_after_write_warns_without_more_commands(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    ambiguous_output: bool,
) -> None:
    api, result, _checkpoint = _run(
        monkeypatch,
        tmp_path,
        answers=("1",),
        ambiguous_output=ambiguous_output,
        fail_checkpoint_persistently=True,
    )

    output = capsys.readouterr().out
    assert result == 2
    assert api.state == "on"
    assert api.writes == ["on"]
    assert [event[0] for event in api.events].count("stop") == 1
    assert "progress could not be saved" in output
    assert "Check the station and restore it manually" in output
    assert "HIL preflight" not in output


def test_interrupted_progress_failure_after_write_warns_and_returns_two(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api, result, _checkpoint = _run(
        monkeypatch,
        tmp_path,
        answers=("1",),
        fail_checkpoint_persistently=True,
        interrupt_checkpoint=True,
    )

    output = capsys.readouterr().out
    assert result == 2
    assert api.state == "on"
    assert api.writes == ["on"]
    assert "interrupted by the operator" in output
    assert "Check the station and restore it manually" in output


@pytest.mark.parametrize(
    "checkpoint_status",
    [
        "checking_live_state_before_authorization",
        "restoration_authorized",
        "restoration_preflight",
    ],
)
def test_restoration_checkpoints_after_output_attempt_warn_without_restoration_write(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    checkpoint_status: str,
) -> None:
    api, result, _checkpoint = _run(
        monkeypatch,
        tmp_path,
        answers=("1", "3", "1", "1"),
        ambiguous_output=True,
        fail_checkpoint_status=checkpoint_status,
    )

    output = capsys.readouterr().out
    assert result == 2
    assert api.state == "on"
    assert api.writes == ["on"]
    assert "synthetic restoration checkpoint failure" in output
    assert "Check the station and restore it manually" in output


def test_final_restoration_checkpoint_failure_warns_after_capture_stops(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api, result, _checkpoint = _run(
        monkeypatch,
        tmp_path,
        answers=("1", "3", "1", "1"),
        ambiguous_output=True,
        fail_restoration_record_checkpoint=True,
    )

    output = capsys.readouterr().out
    assert result == 2
    assert api.writes == ["on", "off"]
    assert [event[0] for event in api.events].count("stop") == 2
    assert "synthetic final restoration checkpoint failure" in output
    assert "Check the station and restore it manually" in output


def test_one_shot_progress_failure_still_allows_separate_restoration(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    api, result, checkpoint = _run(
        monkeypatch,
        tmp_path,
        answers=("1", "1", "1"),
        fail_checkpoint=True,
    )

    assert result == 2
    assert api.writes == ["on", "off"]
    assert checkpoint["steps"][-1]["cleanup_outcome"] == "pass"


def test_oserror_path_is_not_shown_in_interruption_notice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages: list[str] = []
    monkeypatch.setattr(
        output_completion,
        "present",
        lambda *parts: messages.append(" ".join(map(str, parts))),
    )

    result = output_completion.finish_interrupted_output_suite(
        OSError("disk failure at /private/operator/home/run.json"),
        [{"service_attempted": True, "reason": "trace evidence incomplete"}],
    )

    assert result == 2
    assert "disk failure" not in " ".join(messages)
    assert "/private/operator/home/run.json" not in " ".join(messages)
    assert "local output evidence could not be saved" in " ".join(messages)
    assert "trace evidence incomplete" in " ".join(messages)


def test_failure_before_any_service_attempt_is_reraised() -> None:
    failure = HAAPIError("synthetic preflight checkpoint failure")

    with pytest.raises(HAAPIError) as raised:
        output_completion.finish_interrupted_output_suite(
            failure, [{"outcome": "not_applicable"}]
        )

    assert raised.value is failure
