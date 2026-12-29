"""Output progress failures must not hide a possibly changed station state."""

from __future__ import annotations

from pathlib import Path
from typing import Any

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
    ("checkpoint_status", "final_record"),
    [
        ("checking_live_state_before_authorization", False),
        ("restoration_authorized", False),
        ("restoration_preflight", False),
        (None, True),
    ],
)
@pytest.mark.parametrize("interrupt", [False, True])
def test_restoration_checkpoints_after_output_attempt_warn_without_restoration_write(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    checkpoint_status: str | None,
    final_record: bool,
    interrupt: bool,
) -> None:
    api, result, _checkpoint = _run(
        monkeypatch,
        tmp_path,
        answers=("1", "3", "1", "1"),
        ambiguous_output=True,
        fail_checkpoint_status=checkpoint_status if not interrupt else None,
        interrupt_checkpoint_status=checkpoint_status if interrupt else None,
        fail_restoration_record_checkpoint=final_record,
        interrupt_restoration_record_checkpoint=final_record and interrupt,
    )

    output = capsys.readouterr().out
    assert result == 2
    if final_record:
        assert api.writes == ["on", "off"]
        assert [event[0] for event in api.events].count("stop") == 2
    else:
        assert api.state == "on"
        assert api.writes == ["on"]
        assert [event[0] for event in api.events].count("stop") == 1
    if interrupt:
        assert "interrupted by the operator" in output
    else:
        expected = (
            "synthetic final restoration checkpoint failure"
            if final_record
            else "synthetic restoration checkpoint failure"
        )
        assert expected in output
    assert "Check the station and restore it manually" in output


def test_final_output_step_checkpoint_failure_is_inconclusive_and_nonzero(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api, result, checkpoint = _run(
        monkeypatch,
        tmp_path,
        answers=("1", "1", "1", "1", "1", "1", "1", "1"),
        fail_final_result_checkpoint="ac_final_restore",
    )

    output = capsys.readouterr().out
    assert result == 2
    assert api.writes == ["on", "off", "on", "off"]
    assert [event[0] for event in api.events].count("stop") == 4
    assert [row["outcome"] for row in checkpoint["steps"]] == [
        "pass",
        "pass",
        "pass",
        "inconclusive",
    ]
    assert checkpoint["steps"][-1]["reason"].startswith("operation interrupted")
    assert "Step inconclusive" in output


def test_on_step_final_checkpoint_failure_marks_inconclusive_and_offers_restoration(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api, result, checkpoint = _run(
        monkeypatch,
        tmp_path,
        answers=("1", "1", "1", "1"),
        fail_final_result_checkpoint="ac_on",
    )

    output = capsys.readouterr().out
    assert result == 2
    assert api.writes == ["on", "off"]
    assert [event[0] for event in api.events].count("start") == 2
    assert [event[0] for event in api.events].count("stop") == 2
    row = checkpoint["steps"][0]
    assert row["outcome"] == "inconclusive"
    assert row["cleanup_outcome"] == "pass"
    assert api.restoring is True
    assert "Step inconclusive" in output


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


def test_prior_step_service_attempt_keeps_later_checkpoint_failure_inconclusive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages: list[str] = []
    monkeypatch.setattr(
        output_completion,
        "present",
        lambda *parts: messages.append(" ".join(map(str, parts))),
    )
    steps: list[dict[str, Any]] = [
        {"step_id": "ac_on", "service_attempted": True, "outcome": "pass"},
        {
            "step_id": "ac_off",
            "outcome": "inconclusive",
            "reason": "final progress checkpoint failed",
        },
    ]

    result = output_completion.finish_interrupted_output_suite(
        HAAPIError("synthetic later checkpoint failure"), steps
    )

    assert result == 2
    assert "synthetic later checkpoint failure" in " ".join(messages)
    assert "Check the station and restore it manually" in " ".join(messages)
