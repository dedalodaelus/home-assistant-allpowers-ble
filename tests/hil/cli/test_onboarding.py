"""Guided onboarding consent, gating, and recovery contracts."""

from __future__ import annotations

import json
import sys
import builtins
import zipfile
import pytest
from pathlib import Path
from typing import Any, cast
from scripts.hil import api, cli, discovery, storage
from tests.hil.support.cli_fixtures import FakeHA


def test_onboard_rejects_non_interactive_invocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = cli.make_parser().parse_args(["onboard"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(api.HAAPIError, match="interactive terminal"):
        cli.execute(args)


def test_onboard_prompts_for_origin_and_hides_missing_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HA_HIL_URL", raising=False)
    monkeypatch.delenv("HA_HIL_TOKEN", raising=False)
    prompts = iter(["https://ha.example"])
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(prompts))
    hidden_prompts = []

    def hidden_input(prompt: str) -> str:
        hidden_prompts.append(prompt)
        return "secret-token"

    monkeypatch.setattr("scripts.hil.console_interaction.getpass.getpass", hidden_input)
    args = cli.make_parser().parse_args(["onboard"])
    args.onboarding = True
    assert cli._credential(args) == ("https://ha.example", "secret-token")
    assert hidden_prompts == ["Home Assistant long-lived access token: "]


def test_onboard_export_requires_two_explicit_confirmations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output_dir = storage.write_run(tmp_path, "export-run", {}, {})
    monkeypatch.setattr(cli, "assess_run_gate", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(cli, "write_report", lambda _path: tmp_path / "report.md")
    (tmp_path / "report.md").write_text("# Public report\n", encoding="utf-8")
    prompts = iter(["yes", "EXPORT"])
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(prompts))
    calls: list[bool] = []

    def export_archive(_path: Path, *, confirmed: bool) -> Path:
        calls.append(confirmed)
        if not confirmed:
            raise api.HAAPIError("Export requires explicit confirmation")
        return tmp_path / "hil-evidence.zip"

    monkeypatch.setattr(cli, "export_archive", export_archive)
    monkeypatch.setattr("scripts.hil.evidence.verify_public_archive", lambda _path: {})
    monkeypatch.setattr(cli, "_onboard_import_review", lambda *_args, **_kwargs: True)
    assert cli._onboard_export(output_dir, 0) == 0
    assert calls == [False, True]


def test_onboard_export_decline_never_creates_archive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output_dir = storage.write_run(tmp_path, "declined-run", {}, {})
    monkeypatch.setattr(cli, "assess_run_gate", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(cli, "write_report", lambda _path: tmp_path / "report.md")
    (tmp_path / "report.md").write_text("# Public report\n", encoding="utf-8")
    monkeypatch.setattr(builtins, "input", lambda _prompt: "no")
    monkeypatch.setattr(
        cli,
        "export_archive",
        lambda *_args, **_kwargs: pytest.fail("declined export must not be built"),
    )
    assert cli._onboard_export(output_dir, 0) == 2


def test_failed_onboard_gate_never_prompts_or_exports(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output_dir = storage.write_run(
        tmp_path, "failed-run", {"schema_version": 1}, {"schema_version": 1}
    )
    monkeypatch.setattr(
        cli,
        "assess_run_gate",
        lambda *_args, **_kwargs: [
            {
                "step_id": "read_only_probe",
                "outcome": "inconclusive",
                "reason": "fresh status proof is missing",
                "evidence": str(output_dir / "tier-execution.json"),
            }
        ],
    )
    monkeypatch.setattr(
        cli,
        "write_report",
        lambda _path: pytest.fail("failed gate must not build a report"),
    )
    monkeypatch.setattr(
        builtins,
        "input",
        lambda _prompt: pytest.fail("failed gate must not prompt for export"),
    )
    monkeypatch.setattr(
        cli,
        "export_archive",
        lambda *_args, **_kwargs: pytest.fail("failed gate must not export"),
    )

    assert (
        cli._onboard_export(
            output_dir,
            0,
            requested_tier="bronze",
            device="R600",
            route="active_proxy",
            ha_url="https://ha.example:8123",
            output_root=tmp_path,
        )
        == 2
    )
    output = capsys.readouterr().out
    assert "read_only_probe: inconclusive" in output
    assert "No ZIP export prompt" in output
    assert "--device R600" in output
    assert "HA_HIL_TOKEN" not in output


def _onboard_tty(monkeypatch: pytest.MonkeyPatch, responses: list[str]) -> None:
    answers = iter(responses)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(answers))
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")


def test_onboard_bronze_drives_wizard_and_real_public_export(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: Any,
) -> None:
    fake = FakeHA(allpowers_registry)
    fake.scanners = {"bluetooth": 2, "esphome": 1}
    output_root = tmp_path / "onboard-bronze"
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "assess_run_gate", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(
        cli,
        "_onboard_import_review",
        lambda *_args, **kwargs: kwargs.get("repo_root") == output_root,
    )
    monkeypatch.setattr(cli, "_current_feature_branch", lambda _root: "feat/test")
    _onboard_tty(monkeypatch, ["1", "RUN", "yes", "EXPORT"])
    monkeypatch.setattr(cli, "_execute_tier_suite", lambda *_args: 0)
    assert (
        cli.main(
            [
                "onboard",
                "--ha-url",
                "https://example.test",
                "--output-root",
                str(output_root),
            ],
            repo_root=output_root,
        )
        == 0
    )
    (run_root,) = tuple(output_root.iterdir())
    archive = run_root / "hil-evidence.zip"
    assert archive.is_file()
    with zipfile.ZipFile(archive) as exported:
        content = b"".join(exported.read(name) for name in exported.namelist())
    assert b"PRIVATE_TOKEN" not in content
    assert b"secret-entry-1" not in content
    assert b"secret-device-id-012345" not in content
    assert fake.calls[0] == ("get", "/api/config")


def test_onboard_keeps_platinum_explicitly_blocked_before_starting_hil(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(
        cli,
        "_execute_tier_suite",
        lambda *_args: pytest.fail("unsupported tier must not start the HIL runner"),
    )
    _onboard_tty(monkeypatch, ["4"])
    output_root = tmp_path / "onboard-unsupported-tier"

    result = cli.main(
        [
            "onboard",
            "--ha-url",
            "https://example.test",
            "--output-root",
            str(output_root),
        ]
    )
    assert result == 2
    assert not output_root.exists()
    output = capsys.readouterr().out
    assert "Requested tier: Platinum" in output
    assert "cannot verify a scoped, continuous 24-hour soak" in output
    assert "No HIL run was started" in output
    assert not any(call[0] == "service" for call in fake.calls)


@pytest.mark.parametrize(
    ("choice", "tier", "required_steps"),
    [
        (
            "2",
            "silver",
            {
                "ac_output_cycle",
                "dc_output_cycle",
                "light_output_cycle",
                "basic_reconnect",
            },
        ),
        (
            "3",
            "gold",
            {
                "ac_output_cycle",
                "basic_reconnect",
                "eco_mode_reversal",
                "work_mode_reversal",
                "guarded_recovery",
            },
        ),
    ],
)
def test_onboard_dispatches_existing_silver_and_gold_tier_plan(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: Any,
    choice: str,
    tier: str,
    required_steps: set[str],
) -> None:
    fake = FakeHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "assess_run_gate", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(cli, "_onboard_import_review", lambda *_args, **_kwargs: True)
    received: dict[str, Any] = {}
    monkeypatch.setattr(
        cli,
        "_onboard_export",
        lambda _directory, result, **kwargs: (
            received.update({"export_tier": kwargs["requested_tier"]}) or result
        ),
    )
    monkeypatch.setattr(cli, "_current_feature_branch", lambda _root: "feat/test")
    _onboard_tty(monkeypatch, [choice, "RUN"])

    def finish_existing_runner(
        _api: Any,
        _args: Any,
        _device: Any,
        _environment: Any,
        _output_dir: Path,
        _run_id: str,
        plan: dict[str, Any],
        _capabilities: Any,
    ) -> int:
        received["tier"] = plan["requested_tier"]
        received["steps"] = {step["id"] for step in plan["steps"]}
        return 0

    monkeypatch.setattr(cli, "_execute_tier_suite", finish_existing_runner)
    assert (
        cli.main(
            [
                "onboard",
                "--ha-url",
                "https://example.test",
                "--output-root",
                str(tmp_path / tier),
            ]
        )
        == 0
    )
    assert received["tier"] == tier
    assert received["export_tier"] == tier
    assert required_steps <= received["steps"]


def test_onboard_acquisition_does_not_require_clean_topic_branch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(
        cli,
        "_current_feature_branch",
        lambda _root: pytest.fail(
            "acquisition must not require repository eligibility"
        ),
    )
    prompts = []

    def answer(prompt: str) -> str:
        prompts.append(prompt)
        if prompt == "Desired tier: ":
            return "1"
        if prompt == "Type RUN after reviewing the plan to continue: ":
            return "RUN"
        if prompt == "Review and create a privacy-safe evidence ZIP now? [y/N]: ":
            return "yes"
        if (
            prompt
            == "Type EXPORT after reviewing the ZIP contents to create it locally: "
        ):
            return "EXPORT"
        pytest.fail(f"onboarding prompted beyond branch preflight: {prompt}")

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", answer)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    monkeypatch.setattr(cli, "assess_run_gate", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(cli, "_onboard_import_review", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(cli, "_execute_tier_suite", lambda *_args: 0)
    output_root = tmp_path / "onboard-no-branch-gate"

    result = cli.main(
        [
            "onboard",
            "--ha-url",
            "https://example.test",
            "--output-root",
            str(output_root),
        ]
    )

    assert result == 0
    assert "Desired tier: " in prompts
    assert "Type RUN after reviewing the plan to continue: " in prompts
    assert output_root.exists()
    output = capsys.readouterr().out
    assert "Repository import and PR handoff require a clean topic branch" in output
    assert "Before acquisition" in output
    assert "worktree add -b" in output
    assert not any(call[0] == "service" for call in fake.calls)


def test_candidate_control_preflight_does_not_require_production_permission() -> None:
    class CandidateHA:
        def control_state(self, _key: str, _entity: str) -> str:
            raise AssertionError("HIL candidate state must come from the HIL snapshot")

    capabilities = {
        "schema_version": 2,
        "verified": True,
        "identity_conflicted": False,
        "connected": True,
        "status_fresh": True,
        "pending_transaction": False,
        "session_generation": 12,
        "output_states": {
            "ac_output": False,
            "dc_output": None,
            "light_output": None,
        },
        "capabilities": {"write_output_controls": False},
        "features": {
            "ac_output": {
                "physical_presence": "present",
                "candidate_hil_eligible": True,
                "production_authorized": False,
                "runtime_ready": True,
            }
        },
    }
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        control_entities={},
    )

    controls = cli._scenario_controls(cast(Any, CandidateHA()), device, capabilities)
    step = {
        "feature": "ac_output",
        "reasons": ["candidate needs a fresh, single-use backend HIL grant"],
    }
    assert controls["ac_output"]["eligible"] is False
    assert controls["ac_output"]["candidate_eligible"] is True
    assert controls["ac_output"]["state"] == "off"
    assert (
        cli._candidate_step_needs_authorization(
            step, capabilities, controls, "active_proxy"
        )
        is True
    )
    controls["ac_output"]["state"] = None
    controls["ac_output"]["available"] = False
    controls["ac_output"]["candidate_eligible"] = False
    assert (
        cli._candidate_step_needs_authorization(
            step, capabilities, controls, "active_proxy"
        )
        is False
    )

    stale_caps = {**capabilities, "status_fresh": False}
    stale_controls = cli._scenario_controls(
        cast(Any, CandidateHA()), device, stale_caps
    )
    assert stale_controls["ac_output"]["candidate_eligible"] is False


def test_onboard_never_dispatches_a_blocked_reconnect_step(tmp_path: Path) -> None:
    from argparse import Namespace

    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="private-entry",
    )
    output_dir = storage.write_run(tmp_path, "blocked-reconnect", {}, {})

    class NoCallHA:
        def __getattr__(self, name: str) -> Any:
            pytest.fail(f"blocked plan must not call HA method {name}")

    result = cli._execute_tier_suite(
        cast(Any, NoCallHA()),
        Namespace(
            onboarding=True,
            route="auto",
            output_root=tmp_path,
            non_interactive=False,
        ),
        device,
        {},
        output_dir,
        "private-run",
        {
            "requested_tier": "silver",
            "steps": [
                {
                    "id": "basic_reconnect",
                    "action": "manual",
                    "eligibility": "blocked",
                    "reasons": ["connected GATT route has not been verified"],
                }
            ],
        },
        None,
    )
    execution = json.loads((output_dir / "tier-execution.json").read_text())
    assert result == 2
    assert execution["steps"] == [
        {
            "step_id": "basic_reconnect",
            "outcome": "blocked",
            "reason": "connected GATT route has not been verified",
        }
    ]


def test_onboard_multiple_device_cancel_stops_before_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: Any,
) -> None:
    entities, devices, entries = allpowers_registry
    devices.append(
        {
            "id": "second-private-device",
            "config_entry_id": "second-private-entry",
            "identifiers": [["allpowers_ble", "second-private-identifier"]],
            "model": "S500",
            "hw_version": "0.1",
            "sw_version": "1.0",
        }
    )
    entries.append(
        {
            "entry_id": "second-private-entry",
            "domain": "allpowers_ble",
            "state": "loaded",
        }
    )
    fake = FakeHA((entities, devices, entries))
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "_current_feature_branch", lambda _root: "feat/test")
    _onboard_tty(monkeypatch, ["2", "1", "CANCEL"])
    monkeypatch.setattr(
        cli,
        "_execute_tier_suite",
        lambda *_args: pytest.fail("cancelled plan must not start the runner"),
    )
    result = cli.main(
        [
            "onboard",
            "--ha-url",
            "https://example.test",
            "--output-root",
            str(tmp_path / "cancelled"),
        ]
    )
    assert result == 2
    assert not (tmp_path / "cancelled").exists()


def test_nonzero_platinum_run_stops_before_export_and_shows_resume_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir = storage.write_run(
        tmp_path / "runs",
        "platinum-run",
        {"schema_version": 1},
        {
            "schema_version": 1,
            "qualification_status": "inconclusive",
            "run_id": "0123456789abcdef",
        },
    )
    storage.write_scenario_progress(
        run_dir,
        "0123456789abcdef",
        "soak_24h_observation",
        "a" * 64,
        [
            {
                "step_id": "soak_segment",
                "segment": 1,
                "outcome": "inconclusive",
                "trace_count": 0,
                "sample_file_index": 1,
            }
        ],
    )
    _onboard_tty(monkeypatch, ["yes", "EXPORT"])
    command = (
        "python -m scripts.hil run --suite soak-24h --resume "
        f"{run_dir} --ha-url https://example.test"
    )

    assert (
        cli._onboard_export(
            run_dir,
            7,
            requested_tier="platinum",
            resume_command=command,
        )
        == 2
    )
    assert not (run_dir.parent / "hil-evidence.zip").exists()
    output = capsys.readouterr().out
    assert command in output
    assert "No ZIP export prompt" in output
