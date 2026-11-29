"""Offline contract and security tests for the standalone HIL preflight CLI."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
import subprocess
import builtins
import shlex
from types import ModuleType
from urllib.error import HTTPError
import zipfile

import pytest

from scripts.hil import api, cli, discovery, environment, storage


def _rewrite_public_json_member(archive_path, destination, member_name, mutate):
    """Rewrite one public JSON member and reseal the ordinary manifest hashes."""
    with zipfile.ZipFile(archive_path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    public_name = f"public/{member_name}"
    value = json.loads(members[public_name])
    mutate(value)
    members[public_name] = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()
    manifest = json.loads(members["public/manifest.json"])
    for entry in manifest["files"]:
        if entry["name"] == member_name:
            entry["size"] = len(members[public_name])
            entry["sha256"] = hashlib.sha256(members[public_name]).hexdigest()
            break
    else:
        raise AssertionError(f"Missing manifest entry for {member_name}")
    members["public/manifest.json"] = (
        json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    ).encode()
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, contents in members.items():
            archive.writestr(name, contents)
    return destination


def test_onboard_parser_declares_interactive_command():
    args = cli.make_parser().parse_args(["onboard", "--ha-url", "https://ha.example"])
    assert args.command == "onboard"
    assert args.ha_url == "https://ha.example"
    assert not hasattr(args, "token")


def test_review_parser_accepts_archive_for_post_review_handoff(tmp_path):
    archive = tmp_path / "hil-evidence.zip"
    args = cli.make_parser().parse_args(
        [
            "review",
            "--run-id",
            "archive-" + "a" * 64,
            "--interactive",
            "--archive",
            str(archive),
        ]
    )
    assert args.archive == archive


@pytest.mark.parametrize(("review_result", "expected_result"), [(0, 0), (2, 2)])
def test_review_resume_hands_off_only_after_applied_review(
    monkeypatch, tmp_path, review_result, expected_result
):
    from scripts.hil import review_wizard
    from scripts.hil import importer

    archive = tmp_path / "existing.zip"
    matrix = tmp_path / "qualification_matrix.json"
    monkeypatch.setattr(cli, "_matrix_repo_root", lambda _path: tmp_path)
    monkeypatch.setattr(cli, "_review_evidence_paths", lambda *_args: ["evidence"])
    monkeypatch.setattr(cli, "_review_checkout_safe", lambda *_args: True)
    matrix.write_text(
        json.dumps(
            {
                "revisions": [
                    {
                        "runs": [
                            {
                                "run_id": "archive-" + "a" * 64,
                                "archive_sha256": "digest",
                                "content_sha256": "content",
                            }
                        ]
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(importer, "_load_archive", lambda *_args: ({}, {}, "digest"))
    monkeypatch.setattr(
        importer, "_canonical_content_sha256", lambda _members: "content"
    )
    monkeypatch.setattr(
        review_wizard,
        "interactive_review",
        lambda *_args, **_kwargs: review_result,
    )
    handoffs = []
    monkeypatch.setattr(
        cli,
        "_onboard_import_review",
        lambda *args, **kwargs: handoffs.append((args, kwargs)) or True,
    )
    args = cli.make_parser().parse_args(
        [
            "review",
            "--matrix",
            str(matrix),
            "--run-id",
            "archive-" + "a" * 64,
            "--interactive",
            "--archive",
            str(archive),
        ]
    )

    assert cli.execute(args) == expected_result
    if review_result == 0:
        assert len(handoffs) == 1
        assert handoffs[0][0][:3] == (
            archive,
            tmp_path / "hil-results" / "pr-handoff" / args.run_id,
            "bronze",
        )
        assert handoffs[0][1]["review_completed"] is True
        assert handoffs[0][1]["reviewed_run_id"] == args.run_id
    else:
        assert handoffs == []


def test_ordered_offline_resume_only_attaches_handoff_to_final_tier(tmp_path, capsys):
    archive = tmp_path / "archive.zip"
    matrix = tmp_path / "custom matrix.json"
    cli._print_offline_review_resume(
        matrix,
        "archive-" + "a" * 64,
        requested_tier="silver",
        pending_tier="bronze",
        archive_path=archive,
    )
    commands = [
        shlex.split(line.strip())
        for line in capsys.readouterr().out.splitlines()
        if line.strip().startswith("python -m scripts.hil review")
    ]
    assert len(commands) == 2
    assert "--archive" not in commands[0]
    assert commands[1][commands[1].index("--tier") + 1] == "silver"
    assert commands[1][commands[1].index("--archive") + 1] == str(archive.resolve())


@pytest.mark.parametrize(
    ("feature", "final_restore"),
    [
        ("ac_output", "yes"),
        ("dc_output", "yes"),
        ("light_output", "yes"),
        ("light_output", "no"),
    ],
)
def test_standard_tier_step_artifact_binds_output_actions(
    tmp_path, feature, final_restore
):
    parent = tmp_path / "parent" / "private"
    child = tmp_path / "tier_0123456789abcdef" / "private"
    parent.mkdir(parents=True)
    rows = []
    for step_id, target, pre, post in (
        ("ac_on", "on", "off", "on"),
        ("ac_off", "off", "on", "off"),
        ("ac_on_second", "on", "off", "on"),
        ("ac_final_off", "off", "on", "off"),
    ):
        trace_name = f"traces/{step_id}"
        trace_dir = child / trace_name
        trace_dir.mkdir(parents=True)
        transaction_id = f"{step_id}-transaction"
        (trace_dir / "trace.json").write_text(
            json.dumps(
                {
                    "complete": True,
                    "dropped_events": 0,
                    "dropped_frames": 0,
                    "observed_route": "local_adapter",
                }
            )
        )
        events = [
            {
                "seq": seq,
                "event": event,
                "transaction_id": transaction_id,
                "transaction_kind": "output",
                "session_generation": 7,
                "observed_route": "local_adapter",
                **(
                    {"reason": "matching_validated_telemetry"}
                    if event == "transaction_confirmed"
                    else {}
                ),
            }
            for seq, event in (
                (1, "write_attempt"),
                (2, "transaction_submitted"),
                (3, "transaction_confirmed"),
            )
        ]
        frames = [
            {
                "seq": 1,
                "event": "write_attempt",
                "direction": "tx",
                "command_type": "output_control",
                "frame_validation": "validated_tx",
                "session_generation": 7,
                "transaction_id": transaction_id,
            }
        ]
        for filename, trace_rows in (
            ("events.jsonl", events),
            ("frames.jsonl", frames),
        ):
            (trace_dir / filename).write_text(
                "".join(json.dumps(item) + "\n" for item in trace_rows)
            )
        rows.append(
            {
                "target": "light" if feature == "light_output" else feature,
                "outcome": "pass",
                "trace": trace_name,
                "session_generation": 7,
                "route": "local_adapter",
                "transaction": {
                    "transaction_id": transaction_id,
                    "write_seq": 1,
                    "submitted_seq": 2,
                    "confirmed_seq": 3,
                    "session_generation": 7,
                    "kind": "output",
                    "command_type": "output_control",
                },
                "pre_state": pre,
                "expected": target,
                "post_state": post,
                "physical_outcome": (
                    final_restore if step_id == "ac_final_off" else "yes"
                ),
            }
        )
    result = cli._reviewable_tier_step_artifact(
        parent_private=parent,
        child_private=child,
        step_id=f"{feature}_cycle",
        feature=feature,
        checkpoint_rows=rows,
    )
    assert result is not None
    assert result["outcome"] == ("pass" if final_restore == "yes" else "inconclusive")
    assert result["initial_state"] == "off"
    assert result["target_state"] == "on"
    assert result["restored_state"] == "off"
    assert [action["outcome"] for action in result["actions"]] == ["confirmed"] * 4
    assert [
        (cycle["initial_state"], cycle["target_state"])
        for cycle in result["output_cycles"]
    ] == [("off", "on"), ("on", "off")]
    assert result["final_restore_action_index"] == 3
    assert all(
        action["trace_evidence"][0]["path"].startswith("../../tier_")
        for action in result["actions"]
    )
    if feature == "light_output":
        from scripts.hil.onboard import _valid_tier_step_acquisition

        artifact_path = parent / "tier-light_output_cycle.json"
        artifact_path.write_text(json.dumps(result), encoding="utf-8")
        references = [
            {
                "path": artifact_path.name,
                "sha256": hashlib.sha256(artifact_path.read_bytes()).hexdigest(),
            }
        ]
        assert _valid_tier_step_acquisition(
            parent, "light_output_cycle", references
        ) is (final_restore == "yes")
        if final_restore == "yes":
            from scripts.hil.onboard import assess_run_gate

            plan_device = {
                "model": "R600",
                "hardware_revision": "0.3",
                "firmware_revision": "0.2",
                "build_provenance": {"build_match": "verified"},
            }
            plan_steps = [
                {
                    "id": "read_only_probe",
                    "feature": "telemetry",
                    "action": "read_only",
                    "eligibility": "eligible",
                    "required_evidence": ["fresh telemetry", "physical plausibility"],
                },
                {
                    "id": "physical_plausibility_observation",
                    "feature": "telemetry",
                    "action": "manual",
                    "eligibility": "eligible",
                    "required_evidence": [
                        "separate operator observation",
                        "fresh telemetry context",
                    ],
                },
                *[
                    {
                        "id": f"{name}_cycle",
                        "feature": name,
                        "action": "write",
                        "eligibility": (
                            "pending_authorization"
                            if name == "light_output"
                            else "blocked"
                        ),
                        "required_evidence": [],
                    }
                    for name in ("ac_output", "dc_output", "light_output")
                ],
                {
                    "id": "basic_reconnect",
                    "feature": "telemetry",
                    "action": "manual",
                    "eligibility": "blocked",
                    "required_evidence": [],
                },
                {
                    "id": "minimum_output_requirement",
                    "feature": "output",
                    "action": "requirement",
                    "eligibility": "blocked",
                    "required_evidence": [],
                },
            ]
            scope = {
                "model": {"value": "R600", "verified": True},
                "hardware_version": {"value": "0.3", "verified": True},
                "firmware_version": {"value": "0.2", "verified": True},
            }
            (parent / "session.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "run_id": "light-gate-run",
                        "device": scope,
                        "route": {"requested": "auto"},
                        "integration_build": {"build_match": "verified"},
                        "test_plan": {
                            "requested_tier": "silver",
                            "device": plan_device,
                            "steps": plan_steps,
                        },
                    }
                ),
                encoding="utf-8",
            )
            (parent / "environment.json").write_text(
                json.dumps({"integration": {"build_match": "verified"}}),
                encoding="utf-8",
            )
            (parent / "tier-execution.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "run_id": "light-gate-run",
                        "requested_tier": "silver",
                        "execution_tier": "silver",
                        "device": {
                            "model": "R600",
                            "hardware_revision": "0.3",
                            "firmware_revision": "0.2",
                        },
                        "requested_route": "auto",
                        "verified_routes": ["local_adapter"],
                        "steps": [
                            {
                                "step_id": "light_output_cycle",
                                "outcome": "pass",
                                "observed_routes": ["local_adapter"],
                                "state_safe_to_continue": True,
                                "machine_evidence": references,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            blockers = assess_run_gate(parent, run_result=0, requested_tier="silver")
            assert not any(item["step_id"] == "light_output_cycle" for item in blockers)


@pytest.mark.parametrize("feature", ["ac_output", "light_output"])
def test_standard_tier_step_artifact_rejects_missing_restoration_trace(
    tmp_path, feature
):
    parent = tmp_path / "parent" / "private"
    child = tmp_path / "tier_0123456789abcdef" / "private"
    parent.mkdir(parents=True)
    rows = []
    for step_id, expected, pre, post in (
        ("ac_on", "on", "off", "on"),
        ("ac_off", "off", "on", "off"),
        ("ac_on_second", "on", "off", "on"),
        ("ac_final_off", "off", "on", "off"),
    ):
        trace_name = f"traces/{step_id}"
        trace_dir = child / trace_name
        trace_dir.mkdir(parents=True)
        transaction_id = f"{step_id}-transaction"
        (trace_dir / "trace.json").write_text(
            json.dumps(
                {
                    "complete": True,
                    "dropped_events": 0,
                    "dropped_frames": 0,
                    "observed_route": "local_adapter",
                }
            ),
            encoding="utf-8",
        )
        events = [
            {
                "seq": seq,
                "event": event,
                "transaction_id": transaction_id,
                "transaction_kind": "output",
                "session_generation": 7,
                "observed_route": "local_adapter",
                **(
                    {"reason": "matching_validated_telemetry"}
                    if event == "transaction_confirmed"
                    else {}
                ),
            }
            for seq, event in (
                (1, "write_attempt"),
                (2, "transaction_submitted"),
                (3, "transaction_confirmed"),
            )
        ]
        frames = [
            {
                "seq": 1,
                "event": "write_attempt",
                "direction": "tx",
                "command_type": "output_control",
                "frame_validation": "validated_tx",
                "session_generation": 7,
                "transaction_id": transaction_id,
            }
        ]
        (trace_dir / "events.jsonl").write_text(
            "".join(json.dumps(item) + "\n" for item in events), encoding="utf-8"
        )
        (trace_dir / "frames.jsonl").write_text(
            "".join(json.dumps(item) + "\n" for item in frames), encoding="utf-8"
        )
        rows.append(
            {
                "target": "light" if feature == "light_output" else feature,
                "outcome": "pass",
                "trace": trace_name,
                "session_generation": 7,
                "route": "local_adapter",
                "transaction": {
                    "transaction_id": transaction_id,
                    "write_seq": 1,
                    "submitted_seq": 2,
                    "confirmed_seq": 3,
                    "session_generation": 7,
                    "kind": "output",
                    "command_type": "output_control",
                },
                "pre_state": pre,
                "expected": expected,
                "post_state": post,
                "physical_outcome": "yes",
            }
        )
    (child / rows[-1]["trace"] / "events.jsonl").unlink()
    result = cli._reviewable_tier_step_artifact(
        parent_private=parent,
        child_private=child,
        step_id=f"{feature}_cycle",
        feature=feature,
        checkpoint_rows=rows,
    )
    assert result is None
    assert all(
        (child / row["trace"] / filename).is_file()
        for row in rows[:-1]
        for filename in ("trace.json", "events.jsonl", "frames.jsonl")
    )
    assert not (child / rows[-1]["trace"] / "events.jsonl").exists()

    from scripts.hil.onboard import _valid_tier_step_acquisition

    assert not _valid_tier_step_acquisition(parent, f"{feature}_cycle", [])


def test_onboard_rejects_non_interactive_invocation(monkeypatch):
    args = cli.make_parser().parse_args(["onboard"])
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    with pytest.raises(api.HAAPIError, match="interactive terminal"):
        cli.execute(args)


def test_onboard_prompts_for_origin_and_hides_missing_token(monkeypatch):
    monkeypatch.delenv("HA_HIL_URL", raising=False)
    monkeypatch.delenv("HA_HIL_TOKEN", raising=False)
    prompts = iter(["https://ha.example"])
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(prompts))
    hidden_prompts = []

    def hidden_input(prompt):
        hidden_prompts.append(prompt)
        return "secret-token"

    monkeypatch.setattr(cli.getpass, "getpass", hidden_input)
    args = cli.make_parser().parse_args(["onboard"])
    args.onboarding = True
    assert cli._credential(args) == ("https://ha.example", "secret-token")
    assert hidden_prompts == ["Home Assistant long-lived access token: "]


def test_onboard_export_requires_two_explicit_confirmations(monkeypatch, tmp_path):
    output_dir = storage.write_run(tmp_path, "export-run", {}, {})
    monkeypatch.setattr(cli, "assess_run_gate", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(cli, "write_report", lambda _path: tmp_path / "report.md")
    (tmp_path / "report.md").write_text("# Public report\n", encoding="utf-8")
    prompts = iter(["yes", "EXPORT"])
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(prompts))
    calls = []

    def export_archive(_path, *, confirmed):
        calls.append(confirmed)
        if not confirmed:
            raise api.HAAPIError("Export requires explicit confirmation")
        return tmp_path / "hil-evidence.zip"

    monkeypatch.setattr(cli, "export_archive", export_archive)
    monkeypatch.setattr("scripts.hil.evidence.verify_public_archive", lambda _path: {})
    monkeypatch.setattr(cli, "_onboard_import_review", lambda *_args: True)
    assert cli._onboard_export(output_dir, 0) == 0
    assert calls == [False, True]


def test_onboard_export_decline_never_creates_archive(monkeypatch, tmp_path):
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


def test_failed_onboard_gate_never_prompts_or_exports(monkeypatch, tmp_path, capsys):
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


def _onboard_tty(monkeypatch, responses):
    answers = iter(responses)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(answers))
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")


def test_onboard_bronze_drives_wizard_and_real_public_export(
    monkeypatch, tmp_path, allpowers_registry
):
    fake = FakeHA(allpowers_registry)
    fake.scanners = {"bluetooth": 2, "esphome": 1}
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "assess_run_gate", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(cli, "_onboard_import_review", lambda *_args: True)
    monkeypatch.setattr(cli, "_current_feature_branch", lambda _root: "feat/test")
    _onboard_tty(monkeypatch, ["1", "RUN", "yes", "EXPORT"])
    output_root = tmp_path / "onboard-bronze"

    def finish_existing_runner(
        _api, _args, _device, _environment, _output_dir, _run_id, _plan, _capabilities
    ):
        return 0

    monkeypatch.setattr(cli, "_execute_tier_suite", finish_existing_runner)
    assert (
        cli.main(
            [
                "onboard",
                "--ha-url",
                "https://example.test",
                "--output-root",
                str(output_root),
            ]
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
    monkeypatch, tmp_path, allpowers_registry, capsys
):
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
    monkeypatch, tmp_path, allpowers_registry, choice, tier, required_steps
):
    fake = FakeHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "assess_run_gate", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(cli, "_onboard_import_review", lambda *_args: True)
    monkeypatch.setattr(
        cli,
        "_onboard_export",
        lambda _directory, result, **kwargs: (
            received.update({"export_tier": kwargs["requested_tier"]}) or result
        ),
    )
    monkeypatch.setattr(cli, "_current_feature_branch", lambda _root: "feat/test")
    _onboard_tty(monkeypatch, [choice, "RUN"])
    received = {}

    def finish_existing_runner(
        _api, _args, _device, _environment, _output_dir, _run_id, plan, _capabilities
    ):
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
    monkeypatch, tmp_path, allpowers_registry, capsys
):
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

    def answer(prompt):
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

    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", answer)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    monkeypatch.setattr(cli, "assess_run_gate", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(cli, "_onboard_import_review", lambda *_args: True)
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


@pytest.mark.parametrize(
    ("branch", "dirty_path", "expected"),
    [
        ("devel", None, None),
        ("main", None, None),
        ("feat/test", None, "feat/test"),
        ("feat/test", "unrelated.txt", None),
        ("feat/test", "tests/hil/qualification_matrix.json", None),
    ],
)
def test_import_branch_eligibility_uses_real_git_state(
    tmp_path, branch, dirty_path, expected
):
    repo = tmp_path / "checkout"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", branch, str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
        check=True,
    )
    tracked = repo / "tracked.txt"
    tracked.write_text("clean\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "tracked.txt"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "test: initialize checkout"],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    if dirty_path is not None:
        changed = repo / dirty_path
        changed.parent.mkdir(parents=True, exist_ok=True)
        changed.write_text("uncommitted evidence change\n", encoding="utf-8")

    assert cli._current_feature_branch(repo) == expected


def test_unsafe_onboard_import_prints_offline_resume_without_writing(
    monkeypatch, tmp_path, capsys
):
    from scripts.hil import importer

    repo = tmp_path / "checkout"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "devel", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
        check=True,
    )
    (repo / "tracked.txt").write_text("clean\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "tracked.txt"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "test: initialize checkout"],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    archive = tmp_path / "private results" / "hil-evidence.zip"
    archive.parent.mkdir()
    archive.write_bytes(b"public archive")
    original_archive = archive.read_bytes()
    matrix = repo / "tests/hil/qualification_matrix.json"
    proposal = {"run_id": "archive-" + "a" * 64}
    monkeypatch.setattr(importer, "_build_proposal", lambda *_args, **_kwargs: proposal)
    monkeypatch.setattr(importer, "_print_preview", lambda _proposal: None)
    monkeypatch.setattr(
        importer,
        "_apply_proposal",
        lambda _proposal: pytest.fail("unsafe checkout must not receive import writes"),
    )
    monkeypatch.setattr(builtins, "input", lambda _prompt: "yes")

    assert not cli._onboard_import_review(
        archive,
        tmp_path / "run",
        "silver",
        repo_root=repo,
        matrix_path=matrix,
    )

    output = capsys.readouterr().out
    assert "The evidence ZIP is preserved" in output
    assert "worktree add -b feat/hil-evidence-aaaaaaaa" in output
    assert "python -m scripts.hil import" in output
    assert "--dry-run" in output and "--apply" in output
    assert "--run-id archive-" + "a" * 64 in output
    assert "--tier silver" in output
    assert archive.read_bytes() == original_archive


def test_standalone_import_apply_requires_safe_topic_branch(
    monkeypatch, tmp_path, capsys
):
    from scripts.hil import importer

    archive = tmp_path / "evidence.zip"
    archive.write_bytes(b"public archive")
    proposal = {"run_id": "archive-" + "b" * 64}
    monkeypatch.setattr(importer, "_build_proposal", lambda *_args, **_kwargs: proposal)
    monkeypatch.setattr(importer, "_print_preview", lambda _proposal: None)
    monkeypatch.setattr(
        importer,
        "_apply_proposal",
        lambda _proposal: pytest.fail("unsafe checkout must not receive import writes"),
    )
    monkeypatch.setattr(cli, "_current_feature_branch", lambda _root: None)

    assert cli.main(["import", str(archive), "--apply"]) == 2

    output = capsys.readouterr().out
    assert "Cannot apply import safely from this checkout" in output
    assert "worktree add -b feat/hil-evidence-bbbbbbbb" in output
    assert "--dry-run" in output and "--apply" in output
    assert archive.exists()


def test_standalone_review_apply_requires_safe_topic_branch(monkeypatch, capsys):
    from scripts.hil import review

    monkeypatch.setattr(cli, "_review_evidence_paths", lambda *_args: ["evidence.json"])
    monkeypatch.setattr(cli, "_review_checkout_safe", lambda *_args: False)
    monkeypatch.setattr(
        review,
        "review_imported_run",
        lambda *_args, **_kwargs: pytest.fail("unsafe checkout must not apply review"),
    )

    assert (
        cli.main(
            [
                "review",
                "--run-id",
                "archive-" + "c" * 64,
                "--review-file",
                "review.json",
                "--apply",
            ]
        )
        == 2
    )
    assert "Cannot apply review safely from this checkout" in capsys.readouterr().out


def test_review_checkout_allows_only_scoped_hil_changes(tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "devel", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
        check=True,
    )
    matrix = repo / "tests/hil/qualification_matrix.json"
    evidence = repo / "tests/hil/fixtures/r600/runs/archive-a/report.md"
    unrelated = repo / "notes.txt"
    for path in (matrix, evidence, unrelated):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "test: initialize review checkout"],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    subprocess.run(["git", "-C", str(repo), "switch", "-c", "feat/review"], check=True)

    assert cli._review_checkout_safe(
        repo, matrix, ["tests/hil/fixtures/r600/runs/archive-a/report.md"]
    )
    subprocess.run(["git", "-C", str(repo), "switch", "devel"], check=True)
    assert not cli._review_checkout_safe(
        repo, matrix, ["tests/hil/fixtures/r600/runs/archive-a/report.md"]
    )
    subprocess.run(["git", "-C", str(repo), "switch", "feat/review"], check=True)
    unrelated.write_text("unrelated edit\n", encoding="utf-8")
    assert not cli._review_checkout_safe(
        repo, matrix, ["tests/hil/fixtures/r600/runs/archive-a/report.md"]
    )
    unrelated.write_text("base\n", encoding="utf-8")
    matrix.write_text("reviewed matrix\n", encoding="utf-8")
    evidence.write_text("verified evidence\n", encoding="utf-8")
    assert cli._review_checkout_safe(
        repo, matrix, ["tests/hil/fixtures/r600/runs/archive-a/report.md"]
    )


def test_review_checkout_only_allows_target_run_evidence(tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "devel", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
        check=True,
    )
    matrix_path = repo / "tests/hil/qualification_matrix.json"
    target_run = "archive-" + "a" * 64
    older_run = "archive-" + "b" * 64
    target_evidence = "tests/hil/fixtures/r600-hw03/runs/" + target_run + "/report.md"
    target_claim = "tests/hil/fixtures/r600-hw03/runs/" + target_run + "/claim.json"
    older_evidence = "tests/hil/fixtures/r600-hw03/runs/" + older_run + "/report.md"
    matrix_path.parent.mkdir(parents=True)
    matrix = {
        "schema_version": 3,
        "revisions": [
            {
                "id": "r600-hw03",
                "runs": [
                    {
                        "run_id": older_run,
                        "evidence": [older_evidence],
                    },
                    {
                        "run_id": target_run,
                        "evidence": [target_evidence],
                        "bronze_evidence": {"identity": {"evidence": [target_claim]}},
                    },
                ],
            }
        ],
    }
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
    for relative in (target_evidence, target_claim, older_evidence):
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "test: initialize review checkout"],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    subprocess.run(["git", "-C", str(repo), "switch", "-c", "feat/review"], check=True)

    allowed = cli._review_evidence_paths(matrix_path, target_run)
    assert allowed == [target_evidence, target_claim]
    (repo / target_evidence).write_text("target evidence changed\n", encoding="utf-8")
    matrix_path.write_text(json.dumps(matrix) + "\n", encoding="utf-8")
    assert cli._review_checkout_safe(repo, matrix_path, allowed)

    (repo / target_evidence).write_text("base\n", encoding="utf-8")
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
    (repo / older_evidence).write_text("older evidence changed\n", encoding="utf-8")
    assert not cli._review_checkout_safe(repo, matrix_path, allowed)

    matrix["revisions"][0]["runs"][1]["evidence"] = ["operator-notes.txt"]
    matrix_path.write_text(json.dumps(matrix), encoding="utf-8")
    assert cli._review_evidence_paths(matrix_path, target_run) is None


def test_review_checkout_rejects_staged_rename_from_unrelated_path(tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "devel", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
        check=True,
    )
    matrix = repo / "tests/hil/qualification_matrix.json"
    matrix.parent.mkdir(parents=True)
    matrix.write_text("{}\n", encoding="utf-8")
    target_relative = "tests/hil/fixtures/r600/runs/a/report.md"
    unrelated_source = repo / f"ab/{target_relative}"
    unrelated_source.parent.mkdir(parents=True)
    unrelated_source.write_text("unrelated tracked content\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "test: initialize rename checkout"],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    subprocess.run(["git", "-C", str(repo), "switch", "-c", "feat/review"], check=True)
    (repo / target_relative).parent.mkdir(parents=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "mv",
            str(unrelated_source),
            str(repo / target_relative),
        ],
        check=True,
    )
    rename_status = subprocess.run(
        ["git", "-C", str(repo), "diff", "--cached", "--name-status"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert rename_status.startswith("R")

    assert not cli._review_checkout_safe(repo, matrix, [target_relative])


def test_candidate_control_preflight_does_not_require_production_permission():
    class CandidateHA:
        def control_state(self, _key, _entity):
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

    controls = cli._scenario_controls(CandidateHA(), device, capabilities)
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
    stale_controls = cli._scenario_controls(CandidateHA(), device, stale_caps)
    assert stale_controls["ac_output"]["candidate_eligible"] is False


def test_onboard_never_dispatches_a_blocked_reconnect_step(tmp_path):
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
        def __getattr__(self, name):
            pytest.fail(f"blocked plan must not call HA method {name}")

    result = cli._execute_tier_suite(
        NoCallHA(),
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
    monkeypatch, tmp_path, allpowers_registry
):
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
    monkeypatch, tmp_path, capsys
):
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


@pytest.fixture
def allpowers_registry():
    """Realistic 2026.10 registry data; IDs stay in memory."""
    devices = [
        {
            "id": "secret-device-id-012345",
            "config_entry_id": "secret-entry-1",
            "identifiers": [["allpowers_ble", "AA:BB:CC:DD:EE:FF"]],
            "connections": [["bluetooth", "AA:BB:CC:DD:EE:FF"]],
            "model": "R600",
            "name": "My very private power station",
            "hw_version": "0.3",
            "sw_version": "0.2",
        },
        {
            "id": "foreign-device-id",
            "config_entry_id": "some-other-entry",
            "identifiers": [["esphome", "abc"]],
            "model": "R600",
        },
    ]
    entities = [
        {
            "device_id": "secret-device-id-012345",
            "platform": "allpowers_ble",
            "entity_id": "sensor.my_name_battery",
            "unique_id": "AA:BB:CC:DD:EE:FF_battery",
            "disabled_by": None,
        },
        {
            "device_id": "secret-device-id-012345",
            "platform": "allpowers_ble",
            "entity_id": "sensor.my_name_hardware_version",
            "unique_id": "AA:BB:CC:DD:EE:FF_hardware_version",
            "disabled_by": None,
        },
        {
            "device_id": "secret-device-id-012345",
            "platform": "allpowers_ble",
            "entity_id": "sensor.my_name_firmware_version",
            "unique_id": "AA:BB:CC:DD:EE:FF_firmware_version",
            "disabled_by": None,
        },
        {
            "device_id": "secret-device-id-012345",
            "platform": "allpowers_ble",
            "entity_id": "binary_sensor.my_name_connected",
            "unique_id": "AA:BB:CC:DD:EE:FF_connected",
            "disabled_by": None,
        },
        {
            "device_id": "secret-device-id-012345",
            "platform": "allpowers_ble",
            "entity_id": "binary_sensor.my_name_telemetry_available",
            "unique_id": "AA:BB:CC:DD:EE:FF_telemetry_available",
            "disabled_by": None,
        },
        {
            "device_id": "foreign-device-id",
            "platform": "esphome",
            "entity_id": "sensor.foreign_battery",
            "unique_id": "abc_battery",
        },
    ]
    entries = [
        {"entry_id": "secret-entry-1", "domain": "allpowers_ble", "state": "loaded"}
    ]
    return entities, devices, entries


class FakeHA:
    def __init__(self, data):
        self.entities, self.devices, self.entries = data
        self.calls = []
        self.state_overrides = {}
        self.scanners = None

    def scanner_candidates(self):
        self.calls.append(("ws", "bluetooth_scanner_candidates"))
        return self.scanners

    def config(self):
        self.calls.append(("get", "/api/config"))
        return {
            "version": "2026.10.4",
            "latitude": 39.4699,
            "longitude": -0.3763,
            "location_name": "My House",
            "time_zone": "Europe/Madrid",
        }

    def discovery(self):
        self.calls.append(("ws", "registry"))
        return self.entities, self.devices, {"version": "0.3.0"}, self.entries

    def hil_capabilities(self, entry_id):
        self.calls.append(("ws", "hil_capabilities", entry_id))
        return {
            "schema_version": 1,
            "model": "R600",
            "profile": "r600-hw-0.3",
            "classification": "verified",
            "verified": True,
            "identity_conflicted": False,
            "hardware_revision": "0.3",
            "raw_hardware_revision": 3,
            "firmware_revision": "0.2",
            "raw_firmware_revision": 2,
            "capabilities": {
                "read_telemetry": True,
                "write_output_controls": True,
                "write_settings_controls": True,
                "write_settings_keepalive": True,
                "car_charger_enabled": False,
            },
            "connected": True,
            "status_fresh": True,
            "settings_fresh": True,
            "session_generation": 3,
            "pending_transaction": False,
        }

    def control_state(self, key, entity_id):
        self.calls.append(("control", key, entity_id))
        return {"available": True, "state": "off", "options": []}

    def entity_state(self, entity_id):
        self.calls.append(("get", entity_id))
        if entity_id in self.state_overrides:
            return {"state": self.state_overrides[entity_id]}
        if entity_id.endswith("_connected"):
            return {"state": "on"}
        if entity_id.endswith("_telemetry_available"):
            return {"state": "on"}
        if entity_id.endswith("_battery"):
            return {"state": "76", "attributes": {"secret": "10.0.0.100"}}
        if entity_id.endswith("_hardware_version"):
            return {"state": "0.3"}
        if entity_id.endswith("_firmware_version"):
            return {"state": "0.2"}
        return None


def make_args(*argv):
    return cli.make_parser().parse_args(list(argv))


def test_url_validation_rejects_plaintext_remote_and_embedded_secrets():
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


def test_https_remains_enforced_no_disable_tls_switch():
    parser = cli.make_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["doctor", "--no-verify-tls"])
    assert "--token" not in parser.format_help()


def test_registry_selects_by_integration_owner_not_vendor_name(allpowers_registry):
    entities, devices, entries = allpowers_registry
    choices = discovery.find_devices(entities, devices, entries)
    assert len(choices) == 1
    assert choices[0].model == "R600"
    assert choices[0].hardware == "0.3"
    assert choices[0].state_entities["battery"] == "sensor.my_name_battery"
    assert discovery.choose_device(choices, None, non_interactive=True) is choices[0]


def test_guided_read_only_run_saves_allowlisted_runtime_capabilities(
    monkeypatch, tmp_path, allpowers_registry
):
    """Explicit suite reads current metadata but never persists HA identifiers."""
    fake = FakeHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    output_root = tmp_path / "scenario"

    assert (
        cli.main(
            [
                "run",
                "--suite",
                "read-only",
                "--ha-url",
                "https://example.test",
                "--output-root",
                str(output_root),
            ]
        )
        == 0
    )

    (run_dir,) = tuple(output_root.iterdir())
    report = json.loads((run_dir / "private" / "session.json").read_text())
    assert report["runtime_capabilities"]["profile"] == "r600-hw-0.3"
    assert report["controls"]["car_charger"]["eligible"] is False
    assert "secret-entry-1" not in json.dumps(report)
    assert "AA:BB:CC:DD:EE:FF" not in json.dumps(report)
    assert ("ws", "hil_capabilities", "secret-entry-1") in fake.calls

    from scripts.hil.evidence import export_archive, verify_public_archive

    assert cli.main(["report", str(run_dir)]) == 0
    archive = export_archive(run_dir, confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        public = {name: exported.read(name) for name in exported.namelist()}
        session = json.loads(public["public/session.json"])
        report_text = public["public/report.md"].decode()
    combined = b"".join(public.values())
    assert session["data"]["mode"] == "read_only_preflight"
    assert session["data"]["route"]["requested"] == "auto"
    assert session["data"]["preflight"]["checks"] == {
        "connected": "ready",
        "entry_loaded": "ready",
        "telemetry_fresh": "ready",
    }
    assert session["data"]["telemetry"]["battery"] == {
        "value": 76,
        "verified": True,
    }
    assert (
        session["data"]["runtime_capabilities"]["capabilities"]["read_telemetry"]
        is True
    )
    assert "battery `76`" in report_text
    assert "connected `ready`" in report_text
    assert "Requested route: `auto`" in report_text
    assert b"secret-device-id-012345" not in combined
    assert b"secret-entry-1" not in combined
    assert b"10.0.0.100" not in combined
    assert b"PRIVATE_TOKEN" not in combined
    assert verify_public_archive(archive)["qualification_status"] == "inconclusive"


def test_tier_plan_is_persisted_and_privacy_safe_on_export(
    monkeypatch, tmp_path, allpowers_registry
):
    fake = FakeHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "read_only_sample", lambda *_args: {"sample": "fresh"})
    monkeypatch.setattr(
        cli, "_has_verified_telemetry", lambda sample: sample == {"sample": "fresh"}
    )
    monkeypatch.setattr(builtins, "input", lambda _prompt: "1")
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    output_root = tmp_path / "guided-tier"

    assert (
        cli.main(
            [
                "run",
                "--tier",
                "bronze",
                "--route",
                "active_proxy",
                "--ha-url",
                "https://example.test",
                "--output-root",
                str(output_root),
            ]
        )
        == 2
    )

    (run_dir,) = tuple(output_root.iterdir())
    private_session = json.loads((run_dir / "private" / "session.json").read_text())
    assert private_session["test_plan"]["requested_tier"] == "bronze"
    assert private_session["test_plan"]["attained_tier"] is None
    tier_execution = json.loads(
        (run_dir / "private" / "tier-execution.json").read_text()
    )
    assert tier_execution["device"] == {
        "model": "R600",
        "hardware_version": "0.3",
        "firmware_version": "0.2",
    }
    assert tier_execution["requested_route"] == "active_proxy"
    assert tier_execution["verified_routes"] == []
    assert (
        tier_execution["build_provenance"]
        == private_session["test_plan"]["device"]["build_provenance"]
    )

    from scripts.hil.evidence import export_archive, verify_public_archive

    archive = export_archive(run_dir, confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        public = {name: exported.read(name) for name in exported.namelist()}
    session = json.loads(public["public/session.json"])
    bronze_evidence = json.loads(public["public/tier-bronze-read-only.json"])
    combined = b"".join(public.values())
    tier_plan = session["data"]["test_plan"]
    assert tier_plan["requested_tier"] == "bronze"
    assert tier_plan["attained_tier"] is None
    assert tier_plan["device"]["verified_route"] is None
    assert bronze_evidence["protocol_probe"] == "inconclusive"
    assert bronze_evidence["qualification_status"] == "inconclusive"
    assert session["data"]["route"]["requested"] == "active_proxy"
    assert b"secret-device-id-012345" not in combined
    assert b"secret-entry-1" not in combined
    assert b"PRIVATE_TOKEN" not in combined
    assert verify_public_archive(archive)["qualification_status"] == "inconclusive"


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_notification_marker",
        "unchanged_notification_count",
        "different_session",
        "unmatched_response_sequence",
        "mismatched_measurement",
        "outside_recency_window",
        "response_outside_capture_window",
        "missing_status_measurement",
    ],
)
def test_bronze_stale_rest_samples_need_bound_status_freshness(mutation):
    from scripts.hil.evidence import _bronze_samples_fresh

    samples = [
        {
            "sampled_at_utc": "2026-11-19T20:00:00+00:00",
            "telemetry": {
                "battery": {
                    "value": 50,
                    "verified": True,
                    "source": "ha_rest_entity_state",
                    "sample_age_seconds": 815,
                },
                "telemetry_available": {"value": "on", "verified": True},
            },
        },
        {
            "sampled_at_utc": "2026-11-19T20:00:02+00:00",
            "telemetry": {
                "battery": {
                    "value": 50,
                    "verified": True,
                    "source": "ha_rest_entity_state",
                    "sample_age_seconds": 816,
                },
                "telemetry_available": {"value": "on", "verified": True},
            },
        },
    ]
    proof = {
        "capture_id": "capture-0001",
        "session_generation": 4,
        "status_notification_count_before": 7,
        "status_notification_count_after": 8,
        "decoded_response_seq": 12,
        "decoded_response_at_utc": "2026-11-19T20:00:01+00:00",
        "capture_started_seq": 3,
        "capture_stopped_seq": 13,
        "status_measurement": {
            "battery": 50,
            "input_power": 100,
            "output_power": 25,
            "remaining_time": 90,
        },
    }
    event = {
        "capture_id": "capture-0001",
        "event": "status_data_decoded",
        "session_generation": 4,
        "seq": 12,
        "utc": "2026-11-19T20:00:01+00:00",
        "status_measurement": proof["status_measurement"],
    }
    assert _bronze_samples_fresh(samples, status_evidence=proof, status_event=event)

    samples = json.loads(json.dumps(samples))
    proof = json.loads(json.dumps(proof))
    event = json.loads(json.dumps(event))
    if mutation == "missing_notification_marker":
        proof = None
    elif mutation == "unchanged_notification_count":
        proof["status_notification_count_after"] = proof[
            "status_notification_count_before"
        ]
    elif mutation == "different_session":
        event["session_generation"] += 1
    elif mutation == "unmatched_response_sequence":
        event["seq"] += 1
    elif mutation == "mismatched_measurement":
        samples[1]["telemetry"]["battery"]["value"] = 49
    elif mutation == "outside_recency_window":
        samples[1]["sampled_at_utc"] = "2026-11-19T20:01:01+00:00"
    elif mutation == "response_outside_capture_window":
        proof["capture_started_seq"] = proof["decoded_response_seq"]
    elif mutation == "missing_status_measurement":
        event.pop("status_measurement")
        proof.pop("status_measurement")
    assert not _bronze_samples_fresh(samples, status_evidence=proof, status_event=event)


@pytest.mark.parametrize("clock_offset_seconds", [-90, 90])
def test_bronze_freshness_uses_capture_order_across_host_clock_offsets(
    clock_offset_seconds,
):
    from datetime import UTC, datetime, timedelta

    from scripts.hil.evidence import _bronze_samples_fresh

    samples = [
        {
            "sampled_at_utc": "2026-11-19T20:00:00+00:00",
            "telemetry": {
                "battery": {
                    "value": 50,
                    "verified": True,
                    "source": "ha_rest_entity_state",
                    "sample_age_seconds": 815,
                },
                "telemetry_available": {"value": "on", "verified": True},
            },
        },
        {
            "sampled_at_utc": "2026-11-19T20:00:02+00:00",
            "telemetry": {
                "battery": {
                    "value": 50,
                    "verified": True,
                    "source": "ha_rest_entity_state",
                    "sample_age_seconds": 816,
                },
                "telemetry_available": {"value": "on", "verified": True},
            },
        },
    ]
    event_time = (
        datetime(2026, 11, 19, 20, 0, 1, tzinfo=UTC)
        + timedelta(seconds=clock_offset_seconds)
    ).isoformat()
    proof = {
        "capture_id": "capture-0001",
        "session_generation": 4,
        "status_notification_count_before": 7,
        "status_notification_count_after": 8,
        "decoded_response_seq": 12,
        "decoded_response_at_utc": event_time,
        "capture_started_seq": 3,
        "capture_stopped_seq": 13,
        "status_measurement": {
            "battery": 50,
            "input_power": 100,
            "output_power": 25,
            "remaining_time": 90,
        },
    }
    event = {
        "capture_id": "capture-0001",
        "event": "status_data_decoded",
        "session_generation": 4,
        "seq": 12,
        "utc": event_time,
        "status_measurement": proof["status_measurement"],
    }
    assert _bronze_samples_fresh(samples, status_evidence=proof, status_event=event)


@pytest.mark.parametrize(
    (
        "packet_types",
        "write_completion",
        "notification_mode",
        "rest_sample_age",
        "expected_probe",
        "expected_public_event",
    ),
    [
        (
            ["SettingsData"],
            "write_ok",
            "synthetic",
            2,
            "inconclusive",
            "notification_decoded",
        ),
        ([], "write_ok", "synthetic", 2, "inconclusive", "notification_decoded"),
        ([], "write_ok", "no_response", 815, "inconclusive", None),
        ([], "write_ok", "refresh_rejected", 2, "inconclusive", None),
        ([], "write_ok", "refresh_unavailable", 2, "inconclusive", None),
        (
            ["StatusData"],
            "write_ok",
            "during_write",
            2,
            "pass",
            "status_data_decoded",
        ),
        (
            ["StatusData"],
            "missing",
            "synthetic",
            2,
            "inconclusive",
            "status_data_decoded",
        ),
        (
            ["StatusData"],
            "write_error",
            "synthetic",
            2,
            "inconclusive",
            "status_data_decoded",
        ),
        (
            ["StatusData"],
            "write_ok",
            "delayed_after_write",
            2,
            "pass",
            "status_data_decoded",
        ),
        (
            ["StatusData"],
            "write_ok",
            "during_write",
            815,
            "pass",
            "status_data_decoded",
        ),
    ],
)
def test_bronze_protocol_probe_requires_status_data_through_public_export(
    monkeypatch,
    tmp_path,
    notification_builder,
    packet_types,
    write_completion,
    notification_mode,
    rest_sample_age,
    expected_probe,
    expected_public_event,
):
    from argparse import Namespace
    from datetime import UTC, datetime

    from custom_components.allpowers_ble.hil_trace import Capture
    from custom_components.allpowers_ble.hil_client import HilClientTracer
    from custom_components.allpowers_ble.route_attribution import ConnectedRoute
    from scripts.hil.evidence import export_archive, verify_public_archive
    from tests.ha_stubs import FakeCharacteristic
    from tests.test_client_logic import _connected_client

    run_id = "0123456789abcdef"
    status_request = bytes.fromhex("a565b1000106010000000000")
    sample = {
        "battery": {
            "value": 50,
            "verified": True,
            "source": "ha_rest_entity_state",
            "sample_age_seconds": rest_sample_age,
        },
        "telemetry_available": {
            "value": "on",
            "verified": True,
            "source": "ha_rest_entity_state",
        },
    }
    real_status_client, fake_ble = _connected_client()
    real_status_client._active_session_generation = 3
    real_status_client._session_hardware_revision = ("0.3", 3)
    real_write = fake_ble.write_gatt_char
    use_production_client = (
        packet_types == ["StatusData"] and write_completion == "write_ok"
    )
    elapsed_sleep = [0.0]

    def advance_sleep(seconds):
        elapsed_sleep[0] += seconds

    def deliver_status_notification():
        packet = notification_builder(0x01, bytes((0x11, 50, 0, 100, 0, 25, 0, 90)))
        real_status_client._notification_handler(
            FakeCharacteristic(), bytearray(packet)
        )

    class BronzeProbeHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.capture = None
            self.observer = None
            self.notification_delivered = False
            self.fetch_count = 0
            self.refresh_service_calls = []
            self.synthetic_status_count = 0

        def hil_capabilities(self, _entry_id):
            count = (
                real_status_client.session_status_notification_count
                if use_production_client
                else self.synthetic_status_count
            )
            return {
                "connected": True,
                "status_fresh": count is not None and count > 0,
                "session_generation": 3,
                "status_notification_count": count,
            }

        def websocket(self, commands):
            command = commands[0]
            if command["type"].endswith("/start"):
                self.capture = Capture(
                    "private-entry",
                    "private-user",
                    run_id,
                    "read_only_snapshot",
                    "active_proxy",
                )
                self.capture.observe_route(
                    3,
                    ConnectedRoute(
                        "active_proxy",
                        "esphome",
                        "esphome_scanner_binding",
                        proxy_id="private-proxy-id",
                    ),
                )
                if use_production_client:
                    self.capture.record("capture_started", session_generation=3)
                    self.observer = HilClientTracer(self.capture)
                    real_status_client.attach_observer(self.observer)
                else:
                    self.capture.record("capture_started", session_generation=3)
                return [
                    {
                        "schema_version": 2,
                        "capture_id": self.capture.capture_id,
                        "ttl_seconds": 120,
                    }
                ]
            if command["type"].endswith("/fetch"):
                self.fetch_count += 1
                if (
                    use_production_client
                    and notification_mode == "delayed_after_write"
                    and not self.notification_delivered
                    and elapsed_sleep[0] >= 1.5
                ):
                    deliver_status_notification()
                    self.notification_delivered = True
                return [self.capture.snapshot()]
            assert command["type"].endswith("/stop")
            if self.observer is not None:
                real_status_client.detach_observer(self.observer)
            self.capture.record("capture_stopped", session_generation=3)
            self.capture.stop()
            return [self.capture.snapshot()]

        def request_read_only_refresh(self, button):
            assert button.entity_id == "button.r600_actualizar_estado"
            refresh_client = api.HAClient("http://127.0.0.1:8123", "token")
            refresh_client.websocket = lambda commands: (
                self.refresh_service_calls.extend(commands) or [{"context": {}}]
            )
            refresh_client.request_read_only_refresh(button)
            if notification_mode == "refresh_rejected":
                raise api.HAAPIError("safe internal failure")
            if use_production_client:

                async def write_and_notify(characteristic, frame, *, response):
                    await real_write(characteristic, frame, response=response)
                    assert frame == status_request
                    if notification_mode == "during_write":
                        deliver_status_notification()
                        self.notification_delivered = True

                fake_ble.write_gatt_char = write_and_notify
                asyncio.run(real_status_client.async_request_status())
                return
            self.capture.record(
                "write_attempt",
                session_generation=3,
                frame=status_request,
                direction="tx",
                transaction_id="bronze-tx-1",
            )
            if write_completion == "write_ok":
                self.capture.record(
                    "write_ok",
                    session_generation=3,
                    transaction_id="bronze-tx-1",
                )
            elif write_completion == "write_error":
                self.capture.record(
                    "write_error",
                    session_generation=3,
                    transaction_id="bronze-tx-1",
                    error_type="FakeTransportError",
                    reason_category="transport_failure",
                )
            if notification_mode == "no_response":
                return
            self.capture.record(
                "notification_received",
                session_generation=3,
                frame=b"\xaa\x55",
                direction="rx",
            )
            self.capture.record(
                "notification_decoded",
                session_generation=3,
                decoded_packets=len(packet_types),
                decoded_packet_types=packet_types,
                characteristic_uuid="0000fff1-0000-1000-8000-00805f9b34fb",
                inferred_model_profile="r600",
                session_hardware_revision="0.3",
                discarded_frames=0,
                discarded_bytes=0,
                **(
                    {
                        "status_measurement": {
                            "battery": 50,
                            "input_power": 100,
                            "output_power": 25,
                            "remaining_time": 90,
                        }
                    }
                    if "StatusData" in packet_types
                    else {}
                ),
            )
            if "StatusData" in packet_types:
                self.synthetic_status_count += 1

    api_fake = BronzeProbeHA()
    (device,) = discovery.find_devices(
        [
            {
                "device_id": "private-device-id",
                "platform": "allpowers_ble",
                "entity_id": "button.r600_actualizar_estado",
                "unique_id": "registry_refresh",
                "config_entry_id": "private-entry",
                "disabled_by": None,
            }
        ],
        [
            {
                "id": "private-device-id",
                "config_entry_id": "private-entry",
                "identifiers": [["allpowers_ble", "private-registry-id"]],
                "model": "R600",
                "hw_version": "0.3",
                "sw_version": "0.2",
            }
        ],
        [
            {
                "entry_id": "private-entry",
                "domain": "allpowers_ble",
                "state": "loaded",
            }
        ],
    )
    if notification_mode == "refresh_unavailable":
        device.refresh_button = None
    environment_data = {
        "schema_version": 1,
        "home_assistant": {},
        "runner_host": {},
        "integration": {"build_match": "verified"},
    }
    plan = {
        "requested_tier": "bronze",
        "steps": [
            {
                "id": "read_only_probe",
                "feature": "telemetry",
                "action": "read_only",
                "eligibility": "eligible",
                "required_evidence": ["fresh telemetry", "physical plausibility"],
            },
            {
                "id": "physical_plausibility_observation",
                "feature": "telemetry",
                "action": "manual",
                "eligibility": "eligible",
                "required_evidence": [
                    "separate operator observation",
                    "fresh telemetry context",
                ],
            },
        ],
        "device": {
            "model": "R600",
            "hardware_revision": "0.3",
            "firmware_revision": "0.2",
            "build_provenance": {"build_match": "verified"},
        },
    }
    session = {
        "schema_version": 1,
        "run_id": run_id,
        "qualification_status": "inconclusive",
        "mode": "read_only_preflight",
        "scenario_id": "read_only_snapshot",
        "started_at": datetime.now(UTC).isoformat(),
        "route": {"requested": "active_proxy"},
        "integration_build": {"build_match": "verified"},
        "test_plan": plan,
        "device": {
            "model": {"value": "R600", "verified": True},
            "hardware_version": {"value": "0.3", "verified": True},
            "firmware_version": {"value": "0.2", "verified": True},
        },
    }
    run_dir = storage.write_run(
        tmp_path / "bronze-runs", "runner", environment_data, session
    )

    sample_times = []

    def read_sample(*_args):
        sample_times.append(elapsed_sleep[0])
        return sample

    monkeypatch.setattr(cli, "read_only_sample", read_sample)
    monkeypatch.setattr(cli, "_has_verified_telemetry", lambda _sample: True)
    monkeypatch.setattr(cli, "sleep", advance_sleep)
    monkeypatch.setattr("builtins.input", lambda _prompt: "1")

    result = cli._execute_tier_suite(
        api_fake,
        Namespace(route="active_proxy", non_interactive=False),
        device,
        environment_data,
        run_dir,
        run_id,
        plan,
        None,
    )

    assert result == (0 if expected_probe == "pass" else 2)
    private_bronze = json.loads((run_dir / "tier-bronze-read-only.json").read_text())
    assert private_bronze["protocol_probe"]["outcome"] == expected_probe
    if notification_mode == "refresh_unavailable":
        assert api_fake.refresh_service_calls == []
        category = "refresh_unavailable"
    else:
        assert api_fake.refresh_service_calls == [
            {
                "type": "call_service",
                "domain": "button",
                "service": "press",
                "target": {"entity_id": "button.r600_actualizar_estado"},
            }
        ]
        category = "refresh_failed"
    if notification_mode in {"refresh_rejected", "refresh_unavailable"}:
        assert private_bronze["protocol_probe"] == {
            "outcome": "inconclusive",
            "stage": "refresh",
            "reason": category,
        }
        execution = json.loads((run_dir / "tier-execution.json").read_text())
        assert "Refresh status button" in execution["steps"][0]["reason"]
        assert execution["steps"][0]["failure_category"] == category
        from scripts.hil.onboard import assess_run_gate

        blockers = assess_run_gate(
            run_dir,
            run_result=result,
            requested_tier="bronze",
            status_exchange=cli._bronze_status_exchange,
        )
        assert any(blocker["outcome"] == category for blocker in blockers)
    if use_production_client and expected_probe == "pass":
        from scripts.hil.onboard import assess_run_gate

        assert (
            private_bronze["protocol_probe"]["capture_id"]
            == api_fake.capture.capture_id
        )
        status_exchange = cli._bronze_status_exchange
        assert (
            assess_run_gate(
                run_dir,
                run_result=result,
                requested_tier="bronze",
                status_exchange=status_exchange,
            )
            == []
        )

        # Keep the bronze artifact digest valid so this isolates the capture
        # correlation check rather than failing artifact-integrity validation.
        private_bronze["protocol_probe"]["capture_id"] = "cross-capture-id"
        bronze_path = run_dir / "tier-bronze-read-only.json"
        bronze_path.write_text(json.dumps(private_bronze), encoding="utf-8")
        execution_path = run_dir / "tier-execution.json"
        execution = json.loads(execution_path.read_text(encoding="utf-8"))
        digest = hashlib.sha256(bronze_path.read_bytes()).hexdigest()
        for row in execution["steps"]:
            for reference in row.get("machine_evidence", []):
                if reference.get("path") == bronze_path.name:
                    reference["sha256"] = digest
        execution_path.write_text(json.dumps(execution), encoding="utf-8")
        blockers = assess_run_gate(
            run_dir,
            run_result=result,
            requested_tier="bronze",
            status_exchange=status_exchange,
        )
        assert any(
            blocker["outcome"] == "incomplete_protocol_proof" for blocker in blockers
        )
    if rest_sample_age > 60 and expected_probe != "pass":
        from scripts.hil.onboard import assess_run_gate

        blockers = assess_run_gate(
            run_dir,
            run_result=result,
            requested_tier="bronze",
            status_exchange=cli._bronze_status_exchange,
        )
        assert any(
            blocker["outcome"] == "missing_new_status_notification"
            for blocker in blockers
        )
    archive = export_archive(run_dir.parent, confirmed=True)
    _, public, _ = verify_public_archive(archive, include_contents=True)
    public_bronze = json.loads(public["tier-bronze-read-only.json"])
    public_events = [
        json.loads(line) for line in public.get("events.jsonl", "").splitlines()
    ]
    decoded = next(
        (
            row
            for row in public_events
            if row["event"] in {"status_data_decoded", "notification_decoded"}
        ),
        None,
    )
    assert public_bronze["protocol_probe"] == (
        "verified" if expected_probe == "pass" else "inconclusive"
    )
    if rest_sample_age > 60 and expected_probe == "pass":
        assert public_bronze["fresh_verified_samples"] is True
        assert (
            public_bronze["status_freshness"]["status_notification_count_after"]
            > (public_bronze["status_freshness"]["status_notification_count_before"])
        )
        assert decoded["status_measurement"]["battery"] == 50
        cross_session_archive = _rewrite_public_json_member(
            archive,
            tmp_path / "cross-session-bronze.zip",
            "tier-bronze-read-only.json",
            lambda bronze: bronze["status_freshness"].__setitem__(
                "session_generation",
                bronze["status_freshness"]["session_generation"] + 1,
            ),
        )
        with pytest.raises(api.HAAPIError, match="freshness is not capture-bound"):
            verify_public_archive(cross_session_archive)
        forged_claim_archive = _rewrite_public_json_member(
            archive,
            tmp_path / "forged-bronze-freshness.zip",
            "tier-bronze-read-only.json",
            lambda bronze: bronze.__setitem__("fresh_verified_samples", False),
        )
        with pytest.raises(api.HAAPIError, match="claim does not match"):
            verify_public_archive(forged_claim_archive)
    if expected_public_event is None:
        assert decoded is None
    else:
        assert decoded is not None
        assert decoded["event"] == expected_public_event
        assert "decoded_packet_types" not in decoded
    if use_production_client:
        private_events = [
            json.loads(line)
            for line in (run_dir / "traces/bronze_read_only/events.jsonl")
            .read_text()
            .splitlines()
        ]
        lifecycle = [
            row["event"]
            for row in private_events
            if row["event"]
            in {
                "write_attempt",
                "notification_received",
                "notification_decoded",
                "write_ok",
            }
        ]
        assert lifecycle == (
            [
                "write_attempt",
                "notification_received",
                "notification_decoded",
                "write_ok",
            ]
            if notification_mode == "during_write"
            else [
                "write_attempt",
                "write_ok",
                "notification_received",
                "notification_decoded",
            ]
        )
        if notification_mode == "delayed_after_write":
            assert elapsed_sleep[0] >= 1.5
            assert sample_times[1] >= 1.5
        write_attempt = next(
            row for row in private_events if row["event"] == "write_attempt"
        )
        write_ok = next(row for row in private_events if row["event"] == "write_ok")
        assert write_attempt["transaction_id"]
        assert write_ok["transaction_id"] == write_attempt["transaction_id"]
    if notification_mode == "no_response":
        assert api_fake.fetch_count <= 25
        assert elapsed_sleep[0] <= 12.0


@pytest.mark.parametrize("include_trace", [True, False])
def test_gold_executor_dispatches_existing_suites_and_reuses_recovery_evidence(
    monkeypatch, tmp_path, include_trace
):
    from argparse import Namespace

    from scripts.hil import outputs, recovery, settings
    from scripts.hil.api import ReadOnlyRefreshButton
    from scripts.hil.guided import build_tier_plan

    class FakeHA:
        origin = "https://example.test"

        def hil_capabilities(self, _entry_id):
            return capabilities

        def request_read_only_refresh(self, _button):
            return None

        def websocket(self, commands):
            command = commands[0]
            kind = command["type"]
            if kind.endswith("/start"):
                return [
                    {
                        "schema_version": 2,
                        "capture_id": "bronze-capture",
                        "ttl_seconds": 5,
                    }
                ]
            if kind == "call_service":
                return [{"context": {"id": "safe-context"}}]
            trace = {
                "capture_id": "bronze-capture",
                "events": [
                    {
                        "seq": 2,
                        "event": "write_ok",
                        "transaction_id": "status-tx",
                        "session_generation": 7,
                    },
                    {
                        "seq": 3,
                        "event": "notification_decoded",
                        "decoded_packet_types": ["StatusData"],
                        "session_generation": 7,
                    },
                ],
                "frames": [
                    {
                        "seq": 1,
                        "direction": "tx",
                        "command_type": "status_request",
                        "frame_validation": "validated_tx",
                        "transaction_id": "status-tx",
                        "session_generation": 7,
                        "hex": "a56500b10101000000",
                    }
                ],
                "complete": True,
                "dropped_events": 0,
                "dropped_frames": 0,
                "observed_route": "local_adapter",
            }
            if kind.endswith("/fetch"):
                return [trace]
            return [trace]

    api = FakeHA()
    device = discovery.Device(
        device_id="fake-device",
        model="R600",
        hardware="0.3",
        firmware="1.0",
        state_entities={},
        entry_state="loaded",
        control_entities={
            "ac_output": "switch.ac",
            "dc_output": "switch.dc",
            "light": "switch.light",
            "eco_mode": "switch.eco",
            "work_mode": "select.mode",
            "eco_timeout": "select.timeout",
            "car_charger": "switch.car",
        },
        config_entry_id="fake-entry",
        refresh_button=ReadOnlyRefreshButton(
            entity_id="button.private_refresh",
            unique_id="private_refresh",
            platform="allpowers_ble",
            device_id="fake-device",
            config_entry_id="fake-entry",
        ),
    )
    capabilities = {
        "model": "R600",
        "hardware_revision": "0.3",
        "firmware_revision": "1.0",
        "capabilities": {
            "read_telemetry": True,
            "write_output_controls": True,
            "write_settings_controls": True,
            "write_settings_keepalive": True,
            "car_charger_enabled": False,
        },
        "features": {
            "telemetry": {
                "physical_presence": "present",
                "production_authorized": False,
                "candidate_hil_eligible": False,
                "runtime_ready": True,
            },
            **{
                key: {
                    "physical_presence": "present",
                    "production_authorized": True,
                }
                for key in (
                    "ac_output",
                    "dc_output",
                    "light_output",
                    "eco_mode",
                    "work_mode",
                    "eco_timeout",
                    "car_charger",
                )
            },
        },
    }
    controls = {
        key: {"available": True, "eligible": True, "state": "off"}
        for key in (
            "ac_output",
            "dc_output",
            "light",
            "eco_mode",
            "work_mode",
            "eco_timeout",
            "car_charger",
        )
    }
    monkeypatch.setattr(cli, "_scenario_controls", lambda *_args: controls)
    plan = build_tier_plan(
        "gold", capabilities, controls, observed_route="local_adapter"
    )
    calls = []

    def fake_output(_api, args, _device, _environment, out, _run_id, _services):
        calls.append((args.suite, args.scenario_id))
        (out / "checkpoint.json").write_text(
            json.dumps({"steps": [{"outcome": "pass"}]}), encoding="utf-8"
        )
        if include_trace:
            (out / "trace.json").write_text("{}", encoding="utf-8")
        return 0

    def fake_settings(_api, args, _device, out, _run_id, _services):
        calls.append((args.suite, args.scenario_id))
        (out / "checkpoint.json").write_text(
            json.dumps({"steps": [{"outcome": "pass"}]}), encoding="utf-8"
        )
        if include_trace:
            (out / "trace.json").write_text("{}", encoding="utf-8")
        return 0

    def fake_recovery(_api, args, _device, out, _run_id, _services, _resume):
        calls.append((args.suite, args.scenario_id))
        (out / "checkpoint.json").write_text(
            json.dumps(
                {
                    "steps": [
                        {"step_id": "baseline", "outcome": "pass"},
                        {
                            "step_id": "operator_action",
                            "outcome": "pass",
                            "action": "route interruption and restoration",
                            "operator_confirmed": True,
                            "disconnect_observed": True,
                            "observed_connected": False,
                            "restoration_confirmed": True,
                        },
                        {
                            "step_id": "recovered_session",
                            "outcome": "pass",
                            "session_generation_before": 1,
                            "session_generation_after": 2,
                            "disconnect_observed": True,
                            "connected": True,
                            "status_fresh": True,
                            "fresh_status_telemetry": True,
                            "route_verified": True,
                            "trace_complete": True,
                            "physical_outcome": "yes",
                            "route": "local_adapter",
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        if include_trace:
            (out / "trace.json").write_text(
                json.dumps(
                    {
                        "complete": True,
                        "observed_route": "local_adapter",
                    }
                ),
                encoding="utf-8",
            )
        assert args.guided_reconnect_required is True
        return 0

    monkeypatch.setattr(outputs, "_execute_output_suite", fake_output)
    monkeypatch.setattr(settings, "_execute_settings_suite", fake_settings)
    monkeypatch.setattr(recovery, "_execute_recovery_suite", fake_recovery)
    from dataclasses import replace

    base_services = cli._suite_services()
    monkeypatch.setattr(
        cli,
        "_suite_services",
        lambda: replace(
            base_services,
            read_only_sample=lambda *_args: {
                "telemetry_available": {"verified": True, "value": "on"},
                "battery": {
                    "verified": True,
                    "value": 50,
                    "source": "ha_rest_entity_state",
                    "sample_age_seconds": 2,
                },
            },
            validate_trace_result=lambda *_args, **_kwargs: None,
            save_private_trace=lambda path, trace: (
                path.mkdir(parents=True, exist_ok=True),
                (path / "trace.json").write_text(json.dumps(trace)),
                (path / "events.jsonl").write_text(
                    "".join(json.dumps(row) + "\n" for row in trace["events"])
                ),
                (path / "frames.jsonl").write_text(
                    "".join(json.dumps(row) + "\n" for row in trace["frames"])
                ),
            ),
            prompt=lambda question: "RUN" if "Type RUN" in question else "1",
        ),
    )
    args = Namespace(route="local_adapter", output_root=tmp_path, non_interactive=False)
    root = storage.write_run(tmp_path, "tier-parent", {}, {})

    assert cli._execute_tier_suite(
        api, args, device, {}, root, "parent-run", plan, capabilities
    ) == (0 if include_trace else 2)
    assert calls.count(("recovery", None)) == (1 if include_trace else 0)
    assert ("outputs", "output_ac_cycle") in calls
    assert (("settings", "settings_eco_mode") in calls) is include_trace
    child_runs = list(tmp_path.glob("tier_*/private/session.json"))
    assert child_runs
    for session_path in child_runs:
        child_session = json.loads(session_path.read_text())
        assert re.fullmatch(r"[a-f0-9]{16}", child_session["run_id"])
        assert session_path.parent.parent.name == f"tier_{child_session['run_id']}"
    execution = json.loads((root / "tier-execution.json").read_text())
    assert execution["review_state"] == "pending"
    scenario_steps = [
        step
        for step in execution["steps"]
        if step.get("scenario_id") in {"output_ac_cycle", "settings_eco_mode"}
    ]
    assert all((step["outcome"] == "pass") is include_trace for step in scenario_steps)
    assert all(
        step["machine_evidence"]
        for step in execution["steps"]
        if step["outcome"] == "pass"
    )
    for step in execution["steps"]:
        for artifact in step.get("machine_evidence", []):
            path = (root / artifact["path"]).resolve()
            assert path.is_file()
            assert hashlib.sha256(path.read_bytes()).hexdigest() == artifact["sha256"]


def test_tier_executor_stops_after_unrestored_candidate_mutation(monkeypatch, tmp_path):
    from argparse import Namespace

    from scripts.hil.discovery import Device
    from scripts.hil.storage import write_run

    calls = []

    def uncertain(*args, **kwargs):
        calls.append(args[5])
        return {
            "step_id": args[5],
            "outcome": "inconclusive",
            "state_safe_to_continue": False,
            "reason": "restoration was not authorized; manual inspection required",
        }

    monkeypatch.setattr(cli, "_execute_experimental_output_step", uncertain)
    root = write_run(tmp_path, "stop-after-uncertain", {}, {})
    device = Device(
        device_id="fake-device",
        model="R600",
        hardware=None,
        firmware=None,
        state_entities={},
        entry_state="loaded",
        config_entry_id="fake-entry",
        control_entities={},
    )
    capabilities = {
        "features": {
            name: {
                "physical_presence": "present",
                "candidate_hil_eligible": True,
                "production_authorized": False,
            }
            for name in ("dc_output", "ac_output")
        }
    }
    plan = {
        "requested_tier": "gold",
        "steps": [{"id": "dc_output_cycle"}, {"id": "ac_output_cycle"}],
    }

    assert (
        cli._execute_tier_suite(
            object(),
            Namespace(route="auto", output_root=tmp_path, non_interactive=False),
            device,
            {},
            root,
            "parent-run",
            plan,
            capabilities,
        )
        == 2
    )

    execution = json.loads((root / "tier-execution.json").read_text())
    assert calls == ["dc_output_cycle"]
    assert [step["outcome"] for step in execution["steps"]] == [
        "inconclusive",
        "blocked",
    ]
    assert "not attempted" in execution["steps"][1]["reason"]


def test_tier_executor_skips_absent_and_blocks_unknown_without_ble_write(
    tmp_path,
):
    from argparse import Namespace

    from scripts.hil.discovery import Device
    from scripts.hil.storage import write_run

    class FakeHA:
        def __init__(self):
            self.commands = []

        def websocket(self, commands):
            self.commands.extend(commands)
            raise AssertionError("ineligible controls must not start a GATT trace")

    api = FakeHA()
    device = Device(
        device_id="fake-device",
        model="R1500 LITE",
        hardware="0.1",
        firmware="1.0",
        state_entities={},
        entry_state="loaded",
        config_entry_id="fake-entry",
        control_entities={"light": "switch.light", "ac_output": "switch.ac"},
    )
    root = write_run(tmp_path, "profile-eligibility", {}, {})
    capabilities = {
        "features": {
            "light_output": {"physical_presence": "absent"},
            "ac_output": {"physical_presence": "unknown"},
        }
    }

    result = cli._execute_tier_suite(
        api,
        Namespace(route="auto", output_root=tmp_path, non_interactive=False),
        device,
        {},
        root,
        "parent-run",
        {
            "requested_tier": "silver",
            "steps": [{"id": "light_output_cycle"}, {"id": "ac_output_cycle"}],
        },
        capabilities,
    )

    execution = json.loads((root / "tier-execution.json").read_text())
    assert result == 2
    assert [step["outcome"] for step in execution["steps"]] == [
        "not_applicable",
        "blocked",
    ]
    assert "substantiates physical absence" in execution["steps"][0]["reason"]
    assert (
        "no valid production-authorized inventory preflight"
        in execution["steps"][1]["reason"]
    )
    assert api.commands == []


def test_tier_executor_reaches_production_runner_from_r600_inventory_preflight(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from argparse import Namespace

    from custom_components.allpowers_ble.model_support import (
        ModelFeature,
        identify_model,
        model_feature_capability,
    )
    from scripts.hil.discovery import Device
    from scripts.hil.guided import build_tier_plan
    from scripts.hil.storage import write_run

    support = identify_model("R600", hardware_version="0.3", raw_hardware_version=0x03)
    capabilities = {
        "model": support.model,
        "profile": support.profile,
        "hardware_revision": "0.3",
        "firmware_revision": "1.0",
        "verified": support.verified,
        "identity_conflicted": False,
        "features": {
            feature.value: {
                "physical_presence": model_feature_capability(
                    support, feature
                ).physical_presence.value,
                "production_authorized": model_feature_capability(
                    support, feature
                ).production_authorized,
                "candidate_hil_eligible": model_feature_capability(
                    support, feature
                ).hil_candidate_eligible,
                "runtime_ready": True,
            }
            for feature in ModelFeature
        },
    }
    controls = {"ac_output": {"available": True, "eligible": True, "state": "off"}}
    inventory = cli._collect_physical_inventory_preflight(
        capabilities, controls, prompt=lambda _message: "PRESENT"
    )
    plan = build_tier_plan(
        "silver",
        capabilities,
        controls,
        observed_route="local_adapter",
        inventory_preflight=inventory,
    )
    plan["steps"] = [step for step in plan["steps"] if step["id"] == "ac_output_cycle"]
    root = write_run(tmp_path, "inventory-preflight", {}, {})
    device = Device(
        device_id="fake-device",
        model="R600",
        hardware="0.3",
        firmware="1.0",
        state_entities={},
        entry_state="loaded",
        config_entry_id="fake-entry",
        control_entities={"ac_output": "switch.ac_output"},
    )
    runner_calls: list[str] = []

    def production_runner(
        _api, _args, _device, _environment, output_dir, run_id, _services
    ):
        runner_calls.append(run_id)
        trace = output_dir / "action" / "trace.json"
        trace.parent.mkdir(parents=True)
        trace.write_text(
            json.dumps(
                {
                    "complete": True,
                    "dropped_events": 0,
                    "dropped_frames": 0,
                    "observed_route": "local_adapter",
                }
            )
        )
        (output_dir / "checkpoint.json").write_text(
            json.dumps(
                {
                    "steps": [
                        {
                            "step_id": "ac_output_cycle",
                            "outcome": "pass",
                            "trace": "action",
                            "physical_outcome": "yes",
                        }
                    ]
                }
            )
        )
        return 0

    monkeypatch.setattr("scripts.hil.outputs._execute_output_suite", production_runner)
    result = cli._execute_tier_suite(
        object(),
        Namespace(route="auto", output_root=tmp_path, non_interactive=False),
        device,
        {},
        root,
        "parent-run",
        plan,
        capabilities,
    )
    execution = json.loads((root / "tier-execution.json").read_text())
    assert result == 0
    assert len(runner_calls) == 1
    assert execution["steps"][0]["outcome"] == "pass"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("all", True),
        ("action_disconnect", False),
        ("action_disconnect", None),
        ("recovered_disconnect", False),
        ("recovered_disconnect", None),
        ("observed_connected", True),
        ("observed_connected", None),
        ("restoration_confirmed", False),
        ("restoration_confirmed", None),
    ],
)
def test_parent_basic_reconnect_requires_complete_interruption_evidence(
    monkeypatch, tmp_path, field, value
):
    from argparse import Namespace

    from scripts.hil import recovery
    from scripts.hil.discovery import Device
    from scripts.hil.storage import write_run

    class FakeHA:
        origin = "https://example.test"

    def recovery_observation(
        _api, args, _device, output_dir, _run_id, _services, _resume
    ):
        assert args.guided_reconnect_required is True
        action = {
            "step_id": "operator_action",
            "outcome": "pass",
            "action": "route interruption and restoration",
            "operator_confirmed": True,
            "disconnect_observed": True,
            "observed_connected": False,
            "restoration_confirmed": True,
        }
        recovered = {
            "step_id": "recovered_session",
            "outcome": "pass",
            "session_generation_before": 7,
            "session_generation_after": 8,
            "disconnect_observed": True,
            "connected": True,
            "status_fresh": True,
            "fresh_status_telemetry": True,
            "route_verified": True,
            "trace_complete": True,
            "physical_outcome": "yes",
            "route": "local_adapter",
        }
        if field == "action_disconnect":
            if value is None:
                action.pop("disconnect_observed")
            else:
                action["disconnect_observed"] = value
        elif field == "recovered_disconnect":
            if value is None:
                recovered.pop("disconnect_observed")
            else:
                recovered["disconnect_observed"] = value
        elif field in {"observed_connected", "restoration_confirmed"}:
            if value is None:
                action.pop(field)
            else:
                action[field] = value
        (output_dir / "checkpoint.json").write_text(
            json.dumps(
                {
                    "steps": [
                        {"step_id": "baseline", "outcome": "pass"},
                        action,
                        recovered,
                    ]
                }
            ),
            encoding="utf-8",
        )
        (output_dir / "trace.json").write_text(
            json.dumps({"complete": True, "observed_route": "local_adapter"}),
            encoding="utf-8",
        )
        return 0

    monkeypatch.setattr(recovery, "_execute_recovery_suite", recovery_observation)
    device = Device(
        device_id="fake-device",
        model="R600",
        hardware="0.3",
        firmware="1.0",
        state_entities={},
        entry_state="loaded",
        config_entry_id="fake-entry",
        control_entities={},
    )
    parent = write_run(tmp_path, "guided-reconnect-parent", {}, {})
    result = cli._execute_tier_suite(
        FakeHA(),
        Namespace(route="local_adapter", output_root=tmp_path, non_interactive=False),
        device,
        {},
        parent,
        "0123456789abcdef",
        {"requested_tier": "silver", "steps": [{"id": "basic_reconnect"}]},
        {"features": {}},
    )

    execution = json.loads((parent / "tier-execution.json").read_text())
    step = execution["steps"][0]
    if field == "all":
        assert result == 0
        assert step["outcome"] == "pass"
    else:
        assert result == 2
        assert step["outcome"] == "inconclusive"
        assert "mandatory reconnect requires" in step["reason"]
        assert "observed disconnect" in step["reason"]


def test_noninteractive_tier_read_only_failure_records_inconclusive_without_writes(
    monkeypatch, tmp_path
):
    from argparse import Namespace
    from types import SimpleNamespace

    from scripts.hil import outputs
    from scripts.hil.discovery import Device
    from scripts.hil.storage import write_run

    def fake_output(_api, _args, _device, _environment, out, _run_id, _services):
        (out / "checkpoint.json").write_text(
            json.dumps(
                {
                    "steps": [
                        {
                            "outcome": "inconclusive",
                            "reason": "no interactive authorization was given",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        (out / "trace.json").write_text("{}", encoding="utf-8")
        return 2

    monkeypatch.setattr(outputs, "_execute_output_suite", fake_output)
    base_services = cli._suite_services()
    monkeypatch.setattr(cli, "_suite_services", lambda: base_services)
    root = write_run(tmp_path, "noninteractive-tier", {}, {})
    device = Device(
        device_id="fake-device",
        model="R600",
        hardware=None,
        firmware=None,
        state_entities={},
        entry_state="loaded",
        config_entry_id="fake-entry",
        control_entities={},
    )
    plan = {
        "requested_tier": "silver",
        "steps": [{"id": "read_only_probe"}, {"id": "dc_output_cycle"}],
    }
    capabilities = {
        "features": {
            "dc_output": {
                "physical_presence": "present",
                "production_authorized": True,
            }
        }
    }

    result = cli._execute_tier_suite(
        SimpleNamespace(origin="https://example.test"),
        Namespace(route="local_adapter", output_root=tmp_path, non_interactive=True),
        device,
        {},
        root,
        "parent-run",
        plan,
        capabilities,
    )

    assert result == 2
    execution = json.loads((root / "tier-execution.json").read_text())
    assert execution["steps"][0]["outcome"] == "inconclusive"
    assert execution["steps"][1]["outcome"] == "inconclusive"
    assert "no interactive authorization" in execution["steps"][1]["reason"]
    assert not list(tmp_path.rglob("frames.jsonl"))


@pytest.mark.parametrize(
    ("answers", "expected", "writes", "failure_mode"),
    [
        (["1", "1", "1", "1", "1"], "pass", [True, False], None),
        (["2"], "skipped", [], None),
        (["1", "2"], "skipped", [], None),
        (["1", "1"], "inconclusive", [], "grant_denied"),
        (["1", "1"], "inconclusive", [True], "disconnect"),
        (["1", "1", "1", "1"], "inconclusive", [True, False], "restore_ambiguous"),
        (["1", "1", "1", "2"], "inconclusive", [True], None),
    ],
)
def test_candidate_tier_step_uses_two_grants_and_separate_restore_consent(
    monkeypatch, tmp_path, answers, expected, writes, failure_mode
):
    from argparse import Namespace
    from contextlib import contextmanager
    from dataclasses import replace

    device = discovery.Device(
        device_id="synthetic-device",
        model="S500",
        hardware="1",
        firmware="1",
        state_entities={},
        entry_state="loaded",
        control_entities={},
        config_entry_id="synthetic-entry",
    )

    class FakeHA:
        origin = "https://example.test"
        state = "off"
        writes = []
        connected = True

        def hil_capabilities(self, _entry):
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": self.connected,
                "status_fresh": True,
                "pending_transaction": False,
                "session_generation": 9,
                "schema_version": 2,
                "output_states": {
                    "ac_output": None,
                    "dc_output": self.state == "on",
                    "light_output": None,
                },
                "features": {
                    "dc_output": {
                        "physical_presence": "present",
                        "candidate_hil_eligible": True,
                        "production_authorized": False,
                        "runtime_ready": True,
                    }
                },
            }

        def websocket(self, commands):
            command = commands[0]
            if command["type"].endswith("/start"):
                return [{"schema_version": 2, "capture_id": "capture-change"}]
            return [
                {
                    "schema_version": 2,
                    "run_id": "0123456789abcdef",
                    "scenario_id": "output_dc_cycle",
                    "capture_id": command["capture_id"],
                    "requested_route": "auto",
                    "observed_route": "local_adapter",
                    "complete": True,
                    "events": [],
                    "frames": [],
                }
            ]

        @contextmanager
        def websocket_session(self):
            yield self

        def experimental_output(
            self,
            _entry,
            _feature,
            target,
            *,
            authorization_confirmed,
            execution_confirmed,
        ):
            if failure_mode == "grant_denied":
                raise api.HAAPIError("synthetic expired grant")
            assert authorization_confirmed is True
            assert execution_confirmed is True
            self.writes.append(target)
            if failure_mode == "disconnect":
                self.connected = False
            elif failure_mode != "restore_ambiguous" or target:
                self.state = "on" if target else "off"
            if failure_mode == "restore_ambiguous" and not target:
                return {
                    "outcome": "inconclusive",
                    "confirmed": False,
                    "route": "local_adapter",
                    "session_generation": 9,
                }
            return {
                "outcome": "confirmed",
                "confirmed": True,
                "route": "local_adapter",
                "session_generation": 9,
            }

    fake = FakeHA()
    prompt_answers = iter(answers)
    services = replace(
        cli._suite_services(),
        prompt=lambda _question: next(prompt_answers),
        validate_trace_result=lambda *_args, **_kwargs: None,
        correlate_transaction=lambda *_args, **_kwargs: {
            "session_generation": 9,
            "kind": "output",
        },
    )
    result = cli._execute_experimental_output_step(
        fake,
        Namespace(route="auto", non_interactive=False),
        device,
        tmp_path,
        "synthetic-run",
        "dc_output_cycle",
        "dc_output",
        services,
    )
    assert result["outcome"] == expected
    assert fake.writes == writes
    if writes:
        evidence = json.loads((tmp_path / "tier-dc_output_cycle.json").read_text())
        if expected == "pass":
            assert len(evidence["actions"]) == 2
            assert all(action["confirmed"] for action in evidence["actions"])
            assert evidence["physical_change_outcome"] == "correct"
            assert evidence["physical_restore_outcome"] == "correct"
        else:
            assert evidence["outcome"] == "inconclusive"
            assert "physical_outcome" not in evidence


@pytest.mark.parametrize(
    ("answers", "expected_writes", "expected_outcome"),
    [
        (["1", "1", "1", "1", "1"], [True, False], "pass"),
        (["2"], [], "skipped"),
    ],
)
def test_onboard_dispatches_candidate_through_separate_grant_consents(
    monkeypatch, tmp_path, answers, expected_writes, expected_outcome
):
    """Exercise tier dispatch through the candidate HIL executor with Fake HA."""
    from argparse import Namespace
    from contextlib import contextmanager
    from dataclasses import replace

    device = discovery.Device(
        device_id="synthetic-device",
        model="S500",
        hardware="1",
        firmware="1",
        state_entities={},
        entry_state="loaded",
        control_entities={},
        config_entry_id="synthetic-entry",
    )

    class FakeHA:
        origin = "https://example.test"

        def __init__(self):
            self.state = "off"
            self.writes = []

        def hil_capabilities(self, _entry):
            features = {
                name: {
                    "physical_presence": "unknown",
                    "candidate_hil_eligible": False,
                    "production_authorized": False,
                    "runtime_ready": True,
                }
                for name in (
                    "ac_output",
                    "dc_output",
                    "light_output",
                    "eco_mode",
                    "work_mode",
                    "eco_timeout",
                    "car_charger",
                    "telemetry",
                )
            }
            features["dc_output"].update(
                physical_presence="present", candidate_hil_eligible=True
            )
            return {
                "schema_version": 2,
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "pending_transaction": False,
                "session_generation": 9,
                "output_states": {
                    "ac_output": None,
                    "dc_output": self.state == "on",
                    "light_output": None,
                },
                "features": features,
            }

        def websocket(self, commands):
            command = commands[0]
            if command["type"].endswith("/start"):
                self.capture_id = "capture-guided"
                return [{"schema_version": 2, "capture_id": self.capture_id}]
            return [
                {
                    "schema_version": 2,
                    "run_id": "parent-run",
                    "scenario_id": "output_dc_cycle",
                    "capture_id": command["capture_id"],
                    "requested_route": "auto",
                    "observed_route": "local_adapter",
                    "complete": True,
                    "events": [],
                    "frames": [],
                }
            ]

        @contextmanager
        def websocket_session(self):
            yield self

        def experimental_output(
            self,
            _entry,
            _feature,
            target,
            *,
            authorization_confirmed,
            execution_confirmed,
        ):
            assert authorization_confirmed is True
            assert execution_confirmed is True
            self.writes.append(target)
            self.state = "on" if target else "off"
            return {
                "outcome": "confirmed",
                "confirmed": True,
                "route": "local_adapter",
                "session_generation": 9,
            }

    fake = FakeHA()
    prompt_answers = iter(answers)
    base_services = cli._suite_services()
    monkeypatch.setattr(
        cli,
        "_suite_services",
        lambda: replace(
            base_services,
            prompt=lambda _question: next(prompt_answers),
            validate_trace_result=lambda *_args, **_kwargs: None,
            correlate_transaction=lambda *_args, **_kwargs: {
                "session_generation": 9,
                "kind": "output",
            },
        ),
    )
    root = storage.write_run(tmp_path, "guided-parent", {}, {})
    result = cli._execute_tier_suite(
        fake,
        Namespace(
            route="auto",
            output_root=tmp_path,
            non_interactive=False,
            onboarding=True,
        ),
        device,
        {},
        root,
        "parent-run",
        {
            "requested_tier": "silver",
            "steps": [
                {
                    "id": "dc_output_cycle",
                    "action": "write",
                    "eligibility": "pending_authorization",
                    "reasons": [
                        "candidate needs a fresh, single-use backend HIL grant"
                    ],
                }
            ],
        },
        {
            "schema_version": 2,
            "features": {
                "dc_output": {
                    "physical_presence": "present",
                    "candidate_hil_eligible": True,
                    "production_authorized": False,
                    "runtime_ready": True,
                }
            },
        },
    )
    assert result == (0 if expected_outcome == "pass" else 2)
    assert fake.writes == expected_writes
    execution = json.loads((root / "tier-execution.json").read_text())
    assert execution["review_state"] == "pending"
    assert execution["steps"][0]["outcome"] == expected_outcome
    if expected_outcome == "skipped":
        return
    artifact = root / execution["steps"][0]["machine_evidence"][0]["path"]
    evidence = json.loads(artifact.read_text())
    assert evidence["outcome"] == "pass"
    assert [action["route"] for action in evidence["actions"]] == [
        "local_adapter",
        "local_adapter",
    ]
    for action in evidence["actions"]:
        assert action["trace_complete"] is True
        for trace_artifact in action["trace_evidence"]:
            trace_path = root / trace_artifact["path"]
            assert (
                hashlib.sha256(trace_path.read_bytes()).hexdigest()
                == trace_artifact["sha256"]
            )
    if expected_outcome == "pass":
        # Feed the real Fake HA/GATT-produced action back through the production
        # pre-export gate. This candidate acquisition has only the two consented
        # transitions, so Silver must reject it as an incomplete four-action
        # output cycle despite the child runner's successful step result.
        from scripts.hil.onboard import assess_run_gate

        feature = {"physical_presence": "unknown"}
        plan_steps = [
            {
                "id": "read_only_probe",
                "feature": "telemetry",
                "action": "read_only",
                "eligibility": "eligible",
                "required_evidence": ["fresh telemetry", "physical plausibility"],
            },
            {
                "id": "physical_plausibility_observation",
                "feature": "telemetry",
                "action": "manual",
                "eligibility": "eligible",
                "required_evidence": [
                    "separate operator observation",
                    "fresh telemetry context",
                ],
            },
            *[
                {
                    "id": f"{name}_cycle",
                    "feature": name,
                    "action": "write",
                    "eligibility": (
                        "pending_authorization" if name == "dc_output" else "blocked"
                    ),
                    "required_evidence": [],
                }
                for name in ("ac_output", "dc_output", "light_output")
            ],
            {
                "id": "basic_reconnect",
                "feature": "telemetry",
                "action": "manual",
                "eligibility": "blocked",
                "required_evidence": [],
            },
            {
                "id": "minimum_output_requirement",
                "feature": "output",
                "action": "requirement",
                "eligibility": "blocked",
                "required_evidence": [],
            },
        ]
        plan_device = {
            "model": "S500",
            "hardware_revision": "1",
            "firmware_revision": "1",
            "build_provenance": {"build_match": "verified"},
        }
        session = {
            "schema_version": 1,
            "run_id": "parent-run",
            "device": {
                "model": {"value": "S500", "verified": True},
                "hardware_version": {"value": "1", "verified": True},
                "firmware_version": {"value": "1", "verified": True},
            },
            "route": {"requested": "auto"},
            "integration_build": {"build_match": "verified"},
            "runtime_capabilities": {"features": {"dc_output": feature}},
            "test_plan": {
                "requested_tier": "silver",
                "device": plan_device,
                "steps": plan_steps,
            },
        }
        (root / "session.json").write_text(json.dumps(session), encoding="utf-8")
        (root / "environment.json").write_text(
            json.dumps({"integration": {"build_match": "verified"}}),
            encoding="utf-8",
        )
        blockers = assess_run_gate(
            root,
            run_result=0,
            requested_tier="silver",
        )
        assert any(
            item["step_id"] == "dc_output_cycle"
            and item["outcome"] == "incomplete_or_unsafe_restoration"
            for item in blockers
        )


def test_discovery_without_optional_config_entries(allpowers_registry):
    entities, devices, _ = allpowers_registry
    choices = discovery.find_devices(entities, devices, None)
    assert [device.model for device in choices] == ["R600"]


def test_discovery_ignores_registry_entries_with_contradictory_ownership(
    allpowers_registry,
):
    entities, devices, _ = allpowers_registry
    wrong_entry = [{"entry_id": "foreign-entry", "domain": "allpowers_ble"}]
    assert discovery.find_devices(entities, devices, wrong_entry) == []


def test_discovery_ignores_disabled_ambiguous_and_spoofed_entities(allpowers_registry):
    entities, devices, entries = allpowers_registry
    entities = list(entities)
    entities.append(
        {
            "platform": "allpowers_ble",
            "device_id": "secret-device-id-012345",
            "entity_id": "sensor.duplicate_battery",
            "unique_id": "another_battery",
            "disabled_by": None,
        }
    )
    entities.append(
        {
            "platform": "allpowers_ble",
            "device_id": "secret-device-id-012345",
            "entity_id": "sensor.disabled_input_power",
            "unique_id": "another_input_power",
            "disabled_by": "integration",
        }
    )
    choices = discovery.find_devices(entities, devices, entries)
    assert "battery" not in choices[0].state_entities
    assert "input_power" not in choices[0].state_entities


def test_unknown_models_and_firmware_never_reveal_device_supplied_strings():
    assert discovery.safe_model("R600 AA:BB:CC:DD:EE:FF") == "unknown"
    assert discovery.safe_version("0.2 secret-name") is None
    assert discovery.safe_model("S300") == "S300"
    assert discovery.safe_version("0.2") == "0.2"
    assert discovery.safe_version("0xF1") == "0xF1"
    assert discovery.safe_version("0x03") == "0x03"
    assert discovery.safe_version("0Xf1") == "0xF1"
    assert discovery.safe_version("0xF1 secret") is None
    assert discovery.safe_version("0xAABBCCDD") is None
    assert discovery.safe_version("0x") is None
    assert discovery.safe_version("0xGG") is None


def test_multiple_device_selection_requires_index_in_noninteractive_mode():
    choices = [
        discovery.Device("secret-id-1", "R600", "0.3", None, {}),
        discovery.Device("secret-id-2", "R600", "0.3", None, {}),
    ]
    with pytest.raises(api.HAAPIError, match="Multiple devices"):
        discovery.choose_device(choices, None, non_interactive=True)
    with pytest.raises(api.HAAPIError, match="ambiguous"):
        discovery.choose_device(choices, "R600", non_interactive=True)
    assert discovery.choose_device(choices, "2", non_interactive=True) is choices[1]
    with pytest.raises(api.HAAPIError):
        discovery.choose_device([], "1", non_interactive=True)


def test_compatibility_version_is_explicit():
    environment.check_ha_version("2026.10.4")
    with pytest.raises(api.HAAPIError, match="Unsupported"):
        environment.check_ha_version("2026.7.4")
    with pytest.raises(api.HAAPIError, match="verify"):
        environment.check_ha_version(None)
    with pytest.raises(api.HAAPIError, match="Unsupported"):
        environment.check_ha_version("untrusted")


def test_public_environment_allowlists_ha_config_and_labels():
    payload = environment.build_environment(
        {
            "version": "2026.10.4",
            "location_name": "private home",
            "longitude": -0.3763,
            "latitude": 39.4699,
            "time_zone": "private-zone",
            "installation_type": "Home Assistant Container",
        },
        {"version": "0.3.0", "secret": "AA:BB:CC:DD:EE:FF"},
    )
    public = json.dumps(payload)
    assert "private" not in public
    assert "39.4699" not in public
    assert "AA:BB" not in public
    assert (
        payload["home_assistant"]["installation_type"]["value"]
        == "Home Assistant Container"
    )
    assert payload["integration"]["qualification_allowed"] is False
    assert payload["home_assistant"]["host"]["bluez_version"]["value"] is None
    assert "runner_host" in payload


def test_manifest_version_mismatch_does_not_claim_fingerprint_proof(monkeypatch):
    monkeypatch.setattr(environment, "local_manifest_version", lambda: "0.3.0")
    monkeypatch.setattr(
        environment, "local_commit", lambda: environment.unknown("test")
    )
    mismatch = environment.integration_build({"version": "1.2.0"})
    assert mismatch["build_match"] == "unverified"
    assert mismatch["qualification_allowed"] is False
    same_version = environment.integration_build({"version": "0.3.0"})
    assert same_version["build_match"] == "unverified"
    assert same_version["qualification_allowed"] is False
    assert environment.integration_build(None)["installed_commit"]["value"] is None


def test_integration_fingerprint_is_deterministic_and_ignores_generated_files(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(environment, "ROOT", tmp_path)
    package = tmp_path / "custom_components" / "allpowers_ble"
    package.mkdir(parents=True)
    (package / "manifest.json").write_text('{"version":"0.3.0"}')
    (package / "module.py").write_text("VALUE = 1")
    first = environment.local_integration_fingerprint()
    (package / "__pycache__").mkdir()
    (package / "__pycache__" / "module.cpython.pyc").write_bytes(b"generated")
    assert environment.local_integration_fingerprint() == first
    (package / "module.py").write_text("VALUE = 2")
    assert environment.local_integration_fingerprint() != first


def test_fingerprint_match_requires_clean_checkout_and_commit(monkeypatch):
    fingerprint = "a" * 64
    monkeypatch.setattr(
        environment, "_local_integration_snapshot", lambda: (fingerprint, [])
    )
    monkeypatch.setattr(environment, "_checkout_clean", lambda paths: True)
    monkeypatch.setattr(environment, "local_manifest_version", lambda: "0.3.0")
    monkeypatch.setattr(
        environment,
        "local_commit",
        lambda: environment.observed("b" * 40, "runner_git_checkout"),
    )
    verified = environment.integration_build({"version": "0.3.0"}, fingerprint)
    assert verified["build_match"] == "verified"
    assert verified["installed_commit"]["value"] == "b" * 40
    assert (
        environment.integration_build({"version": "0.3.0"}, "c" * 64)["build_match"]
        == "mismatch"
    )
    monkeypatch.setattr(environment, "_checkout_clean", lambda paths: False)
    dirty = environment.integration_build({"version": "0.3.0"}, fingerprint)
    assert dirty["build_match"] == "unverified"
    assert dirty["installed_commit"]["value"] is None
    assert "dirty" in dirty["verification_reason"]
    monkeypatch.setattr(environment, "_checkout_clean", lambda paths: True)
    monkeypatch.setattr(
        environment, "local_commit", lambda: environment.unknown("git unavailable")
    )
    missing_sha = environment.integration_build({"version": "0.3.0"}, fingerprint)
    assert missing_sha["build_match"] == "unverified"
    assert missing_sha["installed_commit"]["value"] is None
    assert (
        missing_sha["verification_reason"]
        == "checkout Git commit unavailable or invalid"
    )


def test_fingerprint_api_fails_closed_for_unsupported_or_invalid_response(monkeypatch):
    client = api.HAClient("https://example.test", "token")
    monkeypatch.setattr(
        client,
        "websocket",
        lambda commands: [{"schema_version": 1, "fingerprint": "a" * 64}],
    )
    assert client.integration_build_fingerprint() == "a" * 64
    monkeypatch.setattr(
        client,
        "websocket",
        lambda commands: [{"schema_version": 1, "fingerprint": "not-a-digest"}],
    )
    assert client.integration_build_fingerprint() is None
    monkeypatch.setattr(
        client,
        "websocket",
        lambda commands: [
            {"schema_version": 1, "fingerprint": "a" * 64, "path": "/config"}
        ],
    )
    assert client.integration_build_fingerprint() is None

    def unsupported(commands):
        raise api.HAAPIError("unsupported")

    monkeypatch.setattr(client, "websocket", unsupported)
    assert client.integration_build_fingerprint() is None


def test_checkout_clean_requires_exact_tracked_integration_subtree(
    monkeypatch, tmp_path
):
    root = tmp_path / "repo"
    package = root / "custom_components" / "allpowers_ble"
    package.mkdir(parents=True)
    module = package / "module.py"
    manifest = package / "manifest.json"
    module.write_text("VALUE = 1\n")
    manifest.write_text('{"version":"0.3.0"}')
    (root / ".gitignore").write_text("custom_components/allpowers_ble/*.ignored\n")
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Tester",
            "-c",
            "user.email=test@example.test",
            "add",
            ".",
        ],
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Tester",
            "-c",
            "user.email=test@example.test",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    monkeypatch.setattr(environment, "ROOT", root)
    files = [module, manifest]
    assert environment._checkout_clean(files) is True

    extra = package / "untracked.py"
    extra.write_text("EXTRA = True\n")
    assert environment._checkout_clean([*files, extra]) is False
    extra.unlink()

    ignored = package / "generated.ignored"
    ignored.write_text("LOADABLE = True\n")
    assert environment._checkout_clean([*files, ignored]) is False
    ignored.unlink()

    module.write_text("VALUE = 2\n")
    assert environment._checkout_clean(files) is False
    module.write_text("VALUE = 1\n")
    manifest.unlink()
    assert environment._checkout_clean([module]) is False


def test_read_only_snapshot_excludes_rest_attributes_and_arbitrary_states(
    allpowers_registry,
):
    fake = FakeHA(allpowers_registry)
    chosen = discovery.find_devices(*allpowers_registry)[0]
    sample = environment.read_only_sample(fake, chosen)
    assert sample["battery"]["value"] == 76
    assert sample["firmware_version"]["value"] == "0.2"
    assert "secret" not in json.dumps(sample)
    assert sample["output_power"]["value"] is None
    assert environment.safe_state_value("battery", "my secret") is None
    assert environment.safe_state_value("connected", "another") is None


def test_doctor_performs_read_only_checks_and_writes_nothing(
    monkeypatch, capsys, tmp_path, allpowers_registry
):
    fake = FakeHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "SECRET_BEARER_TOKEN")
    args = make_args(
        "doctor",
        "--ha-url",
        "https://example.test",
        "--non-interactive",
        "--output-root",
        str(tmp_path / "no-results"),
    )
    assert cli.execute(args) == 0
    captured = capsys.readouterr().out
    assert "ALLPOWERS devices: 1" in captured
    assert "SECRET_BEARER_TOKEN" not in captured
    assert "secret-device-id" not in captured
    assert not (tmp_path / "no-results").exists()
    assert all(call[0] in {"get", "ws"} for call in fake.calls)


def test_doctor_prints_verified_installed_commit(
    monkeypatch, capsys, allpowers_registry
):
    fingerprint = "a" * 64
    commit = "b" * 40
    fake = FakeHA(allpowers_registry)
    fake.integration_build_fingerprint = lambda: fingerprint
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(
        environment, "_local_integration_snapshot", lambda: (fingerprint, [])
    )
    monkeypatch.setattr(environment, "_checkout_clean", lambda paths: True)
    monkeypatch.setattr(
        environment,
        "local_commit",
        lambda: environment.observed(commit, "runner_git_checkout"),
    )
    monkeypatch.setenv("HA_HIL_TOKEN", "test-token")

    assert (
        cli.main(["doctor", "--ha-url", "https://example.test", "--non-interactive"])
        == 0
    )
    output = capsys.readouterr().out
    assert "Installed integration build: verified" in output
    assert f"Installed integration commit: {commit}" in output


def test_run_writes_private_allowlisted_json_without_identifiers(
    monkeypatch, tmp_path, capsys, allpowers_registry
):
    fake = FakeHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "MY_PRIVATE_TOKEN")
    args = make_args(
        "run",
        "--ha-url",
        "https://my-secret-host.local:8123",
        "--device",
        "1",
        "--route",
        "active_proxy",
        "--non-interactive",
        "--output-root",
        str(tmp_path / "results"),
    )
    assert cli.execute(args) == 0
    dirs = list((tmp_path / "results").iterdir())
    assert len(dirs) == 1
    assert {p.name for p in dirs[0].iterdir()} == {"private", "public"}
    private = dirs[0] / "private"
    public_files = {p.name for p in private.iterdir()}
    assert public_files == {"session.json", "environment.json"}
    data = json.loads((private / "session.json").read_text())
    content = " ".join(p.read_text() for p in private.iterdir())
    for secret in (
        "MY_PRIVATE_TOKEN",
        "my-secret-host",
        "AA:BB:CC:DD:EE:FF",
        "secret-entry-1",
        "secret-device-id",
        "sensor.my_name",
        "39.4699",
        "10.0.0.100",
        "My very private",
    ):
        assert secret not in content
    assert data["route"]["requested"] == "active_proxy"
    assert data["route"]["observed"]["value"] is None
    assert data["qualification_status"] == "inconclusive"
    assert data["integration_build"]["qualification_allowed"] is False
    assert data["device"]["integration_entry_state"]["value"] == "loaded"
    assert "secret-entry-1" not in content
    assert re.fullmatch(r"[a-f0-9]{16}", data["run_id"])
    assert "MY_PRIVATE_TOKEN" not in capsys.readouterr().out
    assert (dirs[0].stat().st_mode & 0o077) == 0
    for file in dirs[0].iterdir():
        assert (file.stat().st_mode & 0o077) == 0


def test_run_no_device_and_noninteractive_missing_token_fail_safely(
    monkeypatch, capsys, allpowers_registry
):
    fake = FakeHA(([], [], []))
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "SECRET_VALUE")
    assert (
        cli.main(["doctor", "--ha-url", "https://example.test", "--non-interactive"])
        == 2
    )
    assert (
        cli.main(["run", "--ha-url", "https://example.test", "--non-interactive"]) == 2
    )
    assert "SECRET_VALUE" not in capsys.readouterr().err
    monkeypatch.delenv("HA_HIL_TOKEN")
    assert (
        cli.main(["doctor", "--ha-url", "https://example.test", "--non-interactive"])
        == 2
    )


def test_output_symlink_rejected(tmp_path):
    destination = tmp_path / "real"
    destination.mkdir()
    link = tmp_path / "link"
    link.symlink_to(destination, target_is_directory=True)
    with pytest.raises(api.HAAPIError, match="symlink"):
        storage.write_run(link, "2026_test", {}, {})


def test_bounded_rest_handles_redirect_http_error_and_invalid_json(monkeypatch):
    client = api.HAClient("https://example.test", "SECRET_TOKEN")

    class FakeOpener:
        def open(self, req, timeout):
            assert req.get_header("Authorization") == "Bearer SECRET_TOKEN"
            raise HTTPError(req.full_url, 302, "Location: secret", {}, None)

    monkeypatch.setattr(api.request, "build_opener", lambda *args: FakeOpener())
    with pytest.raises(api.HAAPIError, match="HTTP 302") as exc:
        client.config()
    assert "SECRET_TOKEN" not in str(exc.value)
    assert "example.test" not in str(exc.value)
    with pytest.raises(api.HAAPIError):
        api._load_json(b"not-json", "REST")
    with pytest.raises(api.HAAPIError):
        api._json_object([], "REST")


def test_websocket_auth_and_command_protocol_never_echo_sensitive_error(monkeypatch):
    sent = []

    class FakeWS:
        def __init__(self, replies):
            self.replies = iter(replies)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def recv(self, timeout):
            return json.dumps(next(self.replies))

        def send(self, message):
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
    exceptions_module.WebSocketException = type("WebSocketException", (Exception,), {})
    sync_package = ModuleType("websockets.sync")
    sync_package.__path__ = []
    client_module = ModuleType("websockets.sync.client")
    client_module.connect = lambda url, **kwargs: FakeWS(replies)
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
    client_module.connect = lambda url, **kwargs: FakeWS(denied)
    with pytest.raises(api.HAAPIError, match="authentication failed") as exc:
        ha.websocket([{"type": "manifest/get"}])
    assert "PRIVATE_TOKEN" not in str(exc.value)


@pytest.mark.parametrize(
    ("outcome", "confirmed"),
    [("confirmed", True), ("unchanged", False), ("inconclusive", False)],
)
def test_experimental_write_sequence_reuses_one_authenticated_socket(
    monkeypatch, outcome, confirmed
):
    sent = []
    opened = []
    receive_timeouts = []

    class PersistentWS:
        def __init__(self):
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

        def recv(self, timeout):
            receive_timeouts.append(timeout)
            return json.dumps(next(self.replies))

        def send(self, message):
            sent.append(json.loads(message))

        def close(self):
            pass

    def connect(url, **kwargs):
        opened.append((url, kwargs))
        return PersistentWS()

    websocket_package = ModuleType("websockets")
    websocket_package.__path__ = []
    sync_package = ModuleType("websockets.sync")
    sync_package.__path__ = []
    client_module = ModuleType("websockets.sync.client")
    client_module.connect = connect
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


def test_persistent_websocket_normalizes_transport_exception(monkeypatch):
    websocket_package = ModuleType("websockets")
    websocket_package.__path__ = []
    exceptions_module = ModuleType("websockets.exceptions")
    websocket_error = type("WebSocketException", (Exception,), {})
    exceptions_module.WebSocketException = websocket_error
    monkeypatch.setitem(sys.modules, "websockets", websocket_package)
    monkeypatch.setitem(sys.modules, "websockets.exceptions", exceptions_module)

    class BrokenSocket:
        def send(self, _message):
            pass

        def recv(self, *, timeout):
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
def test_websocket_error_code_is_structured_and_sanitized(wire_code, expected_code):
    class ErrorSocket:
        def send(self, _message):
            pass

        def recv(self, *, timeout):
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
def test_authorize_response_schema_mismatch_never_executes(monkeypatch, schema_version):
    sent = []

    class PersistentWS:
        def __init__(self):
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

        def recv(self, timeout):
            del timeout
            return json.dumps(next(self.replies))

        def send(self, message):
            sent.append(json.loads(message))

        def close(self):
            pass

    websocket_package = ModuleType("websockets")
    websocket_package.__path__ = []
    sync_package = ModuleType("websockets.sync")
    sync_package.__path__ = []
    client_module = ModuleType("websockets.sync.client")
    client_module.connect = lambda *_args, **_kwargs: PersistentWS()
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


def test_mixed_case_https_never_downgrades_websocket(monkeypatch):
    """Regression: validated HTTPS origins must never send a token over ws://."""
    attempted_urls = []

    class FakeWS:
        def __init__(self):
            self.replies = iter([{"type": "auth_required"}, {"type": "auth_ok"}])

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def recv(self, timeout):
            return json.dumps(next(self.replies))

        def send(self, message):
            assert json.loads(message)["access_token"] == "SECRET_TOKEN"

    websocket_package = ModuleType("websockets")
    websocket_package.__path__ = []
    exceptions_module = ModuleType("websockets.exceptions")
    exceptions_module.WebSocketException = type("WebSocketException", (Exception,), {})
    sync_package = ModuleType("websockets.sync")
    sync_package.__path__ = []
    client_module = ModuleType("websockets.sync.client")

    def fake_connect(url, **kwargs):
        attempted_urls.append(url)
        return FakeWS()

    client_module.connect = fake_connect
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


@pytest.mark.parametrize(
    ("state", "expected_exit"),
    [
        ("loaded", 0),
        ("not_loaded", 2),
        ("setup_error", 2),
        ("setup_retry", 2),
        ("migration_error", 2),
        ("setup_in_progress", 2),
        ("unload_in_progress", 2),
        ("future_unknown_state", 2),
        (None, 2),
    ],
)
def test_doctor_reports_actual_config_entry_readiness(
    monkeypatch, capsys, allpowers_registry, state, expected_exit
):
    """A stale device-registry row cannot qualify as a running integration."""
    fake = FakeHA(allpowers_registry)
    fake.entries[0]["state"] = state
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "SECRET_VALUE")
    assert (
        cli.main(["doctor", "--ha-url", "https://example.test", "--non-interactive"])
        == expected_exit
    )
    output = capsys.readouterr().out
    if state in discovery.CONFIG_ENTRY_STATES:
        assert state in output
    else:
        assert "unverified" in output
    assert "SECRET_VALUE" not in output
    assert "secret-entry-1" not in output
    if expected_exit:
        assert "Preflight inconclusive or incomplete" in output
    else:
        assert "Preflight ready" in output


def test_doctor_missing_entry_permissions_remains_unknown_but_run_is_available(
    monkeypatch, tmp_path, capsys, allpowers_registry
):
    """Missing optional entry data must not block a read-only snapshot."""
    entities, devices, _ = allpowers_registry
    fake = FakeHA((entities, devices, None))
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "SECRET_VALUE")
    args = ["--ha-url", "https://example.test", "--non-interactive"]
    assert cli.main(["doctor", *args]) == 2
    assert cli.main(["run", *args, "--output-root", str(tmp_path)]) == 0
    sessions = list(tmp_path.glob("*/private/session.json"))
    assert len(sessions) == 1
    state = json.loads(sessions[0].read_text())["device"]["integration_entry_state"]
    assert state["value"] is None
    assert state["verified"] is False
    assert "SECRET_VALUE" not in capsys.readouterr().out


def test_doctor_detects_disabled_entries(monkeypatch, capsys, allpowers_registry):
    fake = FakeHA(allpowers_registry)
    fake.entries[0]["disabled_by"] = "user"
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "SECRET_VALUE")
    assert cli.main(["doctor", "--ha-url", "https://example.test"]) == 2
    output = capsys.readouterr().out
    assert "integration disabled" in output
    assert "SECRET_VALUE" not in output


def test_hex_firmware_in_registry_and_telemetry_is_preserved(allpowers_registry):
    entities, devices, entries = allpowers_registry
    devices[0]["sw_version"] = "0xF1"
    devices[0]["hw_version"] = "0x03"
    selected = discovery.find_devices(entities, devices, entries)[0]
    assert selected.firmware == "0xF1"
    assert selected.hardware == "0x03"
    assert environment.safe_state_value("firmware_version", "0xF1") == "0xF1"
    assert environment.safe_state_value("hardware_version", "0x03") == "0x03"


def test_ws_unauthorized_manifest_keeps_device_registry(monkeypatch):
    ha = api.HAClient("https://example.test", "SECRET")

    def mock_websocket(commands):
        if commands[0]["type"] == "config/entity_registry/list":
            return [[], []]
        raise api.HAAPIError("Home Assistant WebSocket command rejected (unauthorized)")

    monkeypatch.setattr(ha, "websocket", mock_websocket)
    assert ha.discovery() == ([], [], None, None)


def test_json_storage_excludes_internal_ids_when_public_types_are_used(
    tmp_path, allpowers_registry
):
    device = discovery.find_devices(*allpowers_registry)[0]
    env = environment.build_environment({"version": "2026.10.4"}, {"version": "0.3.0"})
    session = environment.build_session(
        run_id="0123456789abcdef",
        requested_route="auto",
        device=device,
        environment=env,
        sample={},
    )
    folder = storage.write_run(tmp_path, "safe", env, session)
    saved = (folder / "session.json").read_text()
    assert "secret-device-id" not in saved
    assert "AA:BB" not in saved
    assert session["route"]["qualification_allowed"] is False


def test_checkpoint_round_trip_is_versioned_private_and_run_bound(tmp_path):
    run_id = "0123456789abcdef"
    folder = storage.write_run(
        tmp_path, "resume-safe", {"ok": True}, {"run_id": run_id}
    )
    fingerprint = "a" * 64
    steps = [{"step_id": "baseline", "outcome": "pass"}]
    storage.write_scenario_progress(
        folder, run_id, "recovery_reconnect", fingerprint, steps
    )

    loaded_dir, checkpoint = storage.load_scenario_checkpoint(folder)

    assert loaded_dir == folder
    assert checkpoint["schema_version"] == 2
    assert checkpoint["scenario_id"] == "recovery_reconnect"
    assert checkpoint["device_fingerprint"] == fingerprint
    assert checkpoint["steps"] == steps
    assert (folder / "checkpoint.json").stat().st_mode & 0o077 == 0


def test_checkpoint_loader_rejects_symlinked_checkpoint(tmp_path):
    run_id = "0123456789abcdef"
    folder = storage.write_run(tmp_path, "resume-link", {}, {"run_id": run_id})
    storage.write_scenario_progress(folder, run_id, "recovery_reconnect", "b" * 64, [])
    saved = folder / "checkpoint.saved"
    (folder / "checkpoint.json").rename(saved)
    (folder / "checkpoint.json").symlink_to(saved.name)

    with pytest.raises(api.HAAPIError, match="private regular files"):
        storage.load_scenario_checkpoint(folder)


def test_checkpoint_loader_rejects_legacy_schema(tmp_path):
    run_id = "0123456789abcdef"
    folder = storage.write_run(tmp_path, "resume-old", {}, {"run_id": run_id})
    storage.write_scenario_progress(folder, run_id, "recovery_reconnect", "c" * 64, [])
    payload = json.loads((folder / "checkpoint.json").read_text())
    payload["schema_version"] = 1
    encoded = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    (folder / "checkpoint.json").write_text(encoded)
    (folder / "scenarios.json").write_text(encoded)

    with pytest.raises(api.HAAPIError, match="schema or run identity"):
        storage.load_scenario_checkpoint(folder)


def test_output_suite_checkpoint_cannot_be_resumed():
    args = cli.make_parser().parse_args(
        ["run", "--suite", "outputs", "--resume", "/tmp/not-read"]
    )

    with pytest.raises(api.HAAPIError, match="scenario cannot be resumed"):
        cli.execute(args)


@pytest.mark.parametrize(
    ("suite", "scenario_id", "requested_action"),
    [
        ("outputs", "output_dc_cycle", "switch"),
        ("outputs", "output_light_cycle", "switch"),
        ("outputs", "output_car_charger_cycle", "switch"),
        ("settings", "settings_eco_mode", "switch"),
        ("settings", "settings_work_mode", "select"),
        ("settings", "settings_eco_timeout", "select"),
    ],
)
def test_scenario_selection_is_a_side_effect_free_dry_run(
    suite, scenario_id, requested_action, capsys
):
    args = cli.make_parser().parse_args(
        ["run", "--suite", suite, "--scenario-id", scenario_id, "--dry-run"]
    )

    assert cli.execute(args) == 0
    output = capsys.readouterr().out
    assert f"{scenario_id} [{suite}]" in output
    assert "ac_on [outputs]" not in output
    assert f"requested actions: {requested_action}" in output


@pytest.mark.parametrize(
    "failure_mode",
    [
        "safe",
        "pending",
        "ambiguous",
        "race_after_cleanup_trace",
        "pending_after_restore",
        "feature_denied_before_restore",
        "feature_denied_at_restore_write",
    ],
)
@pytest.mark.parametrize(
    ("scenario_id", "control_key"),
    [
        ("output_ac_cycle", "ac_output"),
        ("output_car_charger_cycle", "car_charger"),
        ("output_dc_cycle", "dc_output"),
        ("output_light_cycle", "light"),
    ],
)
def test_output_scenario_restoration_requires_fresh_safe_state(
    monkeypatch, tmp_path, failure_mode, scenario_id, control_key
):
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    class RestoreHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.state = "off"
            self.starts = 0
            self.capability_calls = 0
            self.actions = []
            self.pending = False
            self.off_attempts = 0

        def hil_capabilities(self, entry_id):
            self.capability_calls += 1
            result = {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": self.pending,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 7,
                "capabilities": {
                    "write_output_controls": True,
                    "write_settings_controls": True,
                    "car_charger_enabled": True,
                },
            }
            if failure_mode in {
                "feature_denied_before_restore",
                "feature_denied_at_restore_write",
            }:
                denied_call = (
                    5 if failure_mode == "feature_denied_before_restore" else 6
                )
                result.update(
                    {
                        "schema_version": 2,
                        "features": {
                            "light_output" if control_key == "light" else control_key: {
                                "production_authorized": self.capability_calls
                                < denied_call,
                                "physical_presence": "present",
                                "candidate_hil_eligible": False,
                                "runtime_ready": True,
                            }
                        },
                    }
                )
            return result

        def control_state(self, key, entity_id):
            return {"available": True, "state": self.state}

        def call_control(self, key, entity_id, value):
            self.actions.append(value)
            if value == "off":
                self.off_attempts += 1
                if (
                    failure_mode
                    in {
                        "ambiguous",
                        "race_after_cleanup_trace",
                        "pending_after_restore",
                    }
                    and self.off_attempts == 1
                ):
                    raise cli.HAAPIError("service acknowledgement lost")
            self.state = value
            if value == "off" and failure_mode == "pending_after_restore":
                self.pending = True

        def websocket(self, commands):
            command = commands[0]
            if command["type"].endswith("/start"):
                self.starts += 1
                if self.starts == 3 and failure_mode == "race_after_cleanup_trace":
                    self.state = "off"
                if self.starts == 2 and failure_mode not in {
                    "ambiguous",
                    "race_after_cleanup_trace",
                    "pending_after_restore",
                }:
                    self.pending = failure_mode == "pending"
                    raise cli.HAAPIError("trace unavailable")
                return [
                    {
                        "schema_version": 2,
                        "capture_id": f"capture-{self.starts}",
                    }
                ]
            return [
                {
                    "schema_version": 2,
                    "capture_id": command["capture_id"],
                    "events": [],
                    "frames": [],
                    "complete": True,
                    "observed_route": "local_adapter",
                }
            ]

    api_fake = RestoreHA()
    output_dir = tmp_path / "restore-run"
    output_dir.mkdir(mode=0o700)
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={control_key: f"switch.private_{control_key}"},
        config_entry_id="entry-safe",
    )
    inputs = iter(
        ("1", "1", "1", "3", "1", "1")
        if failure_mode
        in {"ambiguous", "race_after_cleanup_trace", "pending_after_restore"}
        else ("1", "1", "1", "1")
    )
    clock = [10_000.0]
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    monkeypatch.setattr(cli, "input", lambda _prompt: next(inputs), raising=False)
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        cli,
        "correlate_transaction",
        lambda trace, **kwargs: {"transaction_id": trace["capture_id"]},
    )

    def save_trace(trace_dir, trace):
        (trace_dir / "trace.json").write_text(json.dumps(trace))

    monkeypatch.setattr(cli, "_save_private_trace", save_trace)
    result = cli._execute_output_suite(
        api_fake,
        SimpleNamespace(non_interactive=False, route="auto", scenario_id=scenario_id),
        device,
        {},
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    cleanup = checkpoint["steps"][-1]
    assert result == 2
    if failure_mode == "safe":
        assert cleanup.get("service_attempted") is not True
        assert cleanup["cleanup_attempted"] is True
        assert api_fake.actions == ["on", "off"]
        assert cleanup["cleanup_service_attempted"] is True
        assert cleanup["cleanup_outcome"] == "pass"
        assert cleanup["cleanup_post_state"] == "off"
        assert cleanup["cleanup_trace"] == f"traces/{control_key}_cleanup"
        assert "pre-write trace setup failure" in cleanup["cleanup_reason"]
    elif failure_mode == "pending":
        assert cleanup.get("service_attempted") is not True
        assert cleanup["cleanup_attempted"] is True
        assert api_fake.actions == ["on"]
        assert cleanup.get("cleanup_service_attempted") is not True
        assert cleanup["cleanup_reason"].startswith("fresh same-session")
    elif failure_mode == "ambiguous":
        assert api_fake.actions == ["on", "off", "off"]
        assert cleanup["service_attempted"] is True
        assert cleanup["cleanup_authorized"] is True
        assert cleanup["cleanup_service_attempted"] is True
        assert cleanup["cleanup_outcome"] == "pass"
        assert cleanup["cleanup_post_state"] == "off"
        assert cleanup["outcome"] == "inconclusive"
        assert "after ambiguous write" in cleanup["cleanup_reason"]
    elif failure_mode == "pending_after_restore":
        assert api_fake.actions == ["on", "off", "off"]
        assert cleanup["cleanup_service_attempted"] is True
        assert cleanup["cleanup_post_state"] == "off"
        assert cleanup["cleanup_outcome"] == "inconclusive"
        assert cleanup["cleanup_status"] == "restoration_inconclusive"
    elif failure_mode in {
        "feature_denied_before_restore",
        "feature_denied_at_restore_write",
    }:
        assert api_fake.actions == ["on"]
        assert cleanup.get("cleanup_service_attempted") is not True
        assert cleanup["outcome"] == "inconclusive"
        if failure_mode == "feature_denied_at_restore_write":
            assert cleanup["cleanup_status"] == "restoration_blocked_at_write_boundary"
    else:
        assert api_fake.actions == ["on", "off"]
        assert cleanup["service_attempted"] is True
        assert cleanup["cleanup_authorized"] is True
        assert cleanup.get("cleanup_service_attempted") is not True
        assert cleanup["cleanup_status"] == "restoration_blocked_at_write_boundary"
        assert "after the restoration trace was armed" in cleanup["cleanup_reason"]


def test_car_charger_output_scenario_requires_integration_opt_in(tmp_path):
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    class DisabledCarChargerHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.actions = []
            self.trace_starts = 0

        def hil_capabilities(self, entry_id):
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 3,
                "capabilities": {
                    "write_output_controls": True,
                    "write_settings_controls": True,
                    "car_charger_enabled": False,
                },
            }

        def control_state(self, key, entity_id):
            return {"available": True, "state": "off"}

        def call_control(self, key, entity_id, value):
            self.actions.append((key, value))

        def websocket(self, commands):
            if commands[0]["type"].endswith("/start"):
                self.trace_starts += 1
            raise AssertionError("a disabled car charger must not start a trace")

    output_dir = tmp_path / "car-disabled"
    output_dir.mkdir(mode=0o700)
    api_fake = DisabledCarChargerHA()
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={"car_charger": "switch.private_car_charger"},
        config_entry_id="entry-safe",
    )

    result = cli._execute_output_suite(
        api_fake,
        SimpleNamespace(
            non_interactive=False,
            route="auto",
            scenario_id="output_car_charger_cycle",
        ),
        device,
        {},
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    assert result == 2
    assert api_fake.actions == []
    assert api_fake.trace_starts == 0
    assert checkpoint["steps"][0]["reason"] == (
        "live capability or expected pre-state check failed"
    )


@pytest.mark.parametrize(
    ("scenario_id", "control_key", "initial", "options"),
    [
        ("settings_eco_mode", "eco_mode", "off", ["off", "on"]),
        ("settings_eco_mode", "eco_mode", "on", ["off", "on"]),
        (
            "settings_work_mode",
            "work_mode",
            "mute",
            ["mute", "standard", "fast"],
        ),
        (
            "settings_work_mode",
            "work_mode",
            "fast",
            ["mute", "standard", "fast"],
        ),
        (
            "settings_eco_timeout",
            "eco_timeout",
            "six_hours",
            ["one_hour", "two_hours", "four_hours", "six_hours"],
        ),
    ],
)
def test_settings_scenarios_restore_original_option_with_fresh_evidence(
    monkeypatch, tmp_path, scenario_id, control_key, initial, options
):
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    class SettingsHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.state = initial
            self.actions = []
            self.capture = 0

        def hil_capabilities(self, entry_id):
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 9,
                "capabilities": {"write_settings_controls": True},
            }

        def control_state(self, key, entity_id):
            del key, entity_id
            return (
                api.HAClient.control_state(
                    self, control_key, f"switch.private_{control_key}"
                )
                if control_key == "eco_mode"
                else api.HAClient.control_state(
                    self, control_key, f"select.private_{control_key}"
                )
            )

        def entity_state(self, entity_id):
            del entity_id
            attributes = {"options": options} if control_key != "eco_mode" else {}
            return {"state": self.state, "attributes": attributes}

        def call_control(self, key, entity_id, value):
            self.actions.append((key, value))
            self.state = value

        def websocket(self, commands):
            command = commands[0]
            if command["type"].endswith("/start"):
                self.capture += 1
                return [{"schema_version": 2, "capture_id": f"settings-{self.capture}"}]
            return [
                {
                    "schema_version": 2,
                    "capture_id": command["capture_id"],
                    "events": [],
                    "frames": [],
                    "complete": True,
                    "observed_route": "local_adapter",
                }
            ]

    api_fake = SettingsHA()
    output_dir = tmp_path / scenario_id
    output_dir.mkdir(mode=0o700)
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={control_key: f"select.private_{control_key}"},
        config_entry_id="entry-safe",
    )
    inputs = iter(("1", "1", "1", "1"))
    monkeypatch.setattr(cli, "input", lambda _prompt: next(inputs), raising=False)
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        cli,
        "correlate_transaction",
        lambda trace, **kwargs: {"transaction_id": trace["capture_id"]},
    )

    def save_trace(trace_dir, trace):
        (trace_dir / "trace.json").write_text(json.dumps(trace))

    monkeypatch.setattr(cli, "_save_private_trace", save_trace)
    result = cli._execute_settings_suite(
        api_fake,
        SimpleNamespace(non_interactive=False, route="auto", scenario_id=scenario_id),
        device,
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    assert result == 0
    first_target = (
        "off"
        if control_key == "eco_mode" and initial == "on"
        else "on"
        if control_key == "eco_mode"
        else "standard"
        if control_key == "work_mode"
        else "two_hours"
    )
    assert api_fake.actions == [(control_key, first_target), (control_key, initial)]
    preflight = checkpoint["steps"][0]
    assert preflight["step_id"] == "settings_preflight"
    assert preflight["current_value"] == initial
    assert preflight["first_transition"] == first_target
    assert preflight["restoration_value"] == initial
    assert [step["outcome"] for step in checkpoint["steps"][-2:]] == ["pass", "pass"]
    assert api_fake.state == initial


@pytest.mark.parametrize(
    ("scenario_id", "control_key", "value", "options"),
    [
        ("settings_work_mode", "work_mode", "standard", ["mute", "standard", "fast"]),
        (
            "settings_eco_timeout",
            "eco_timeout",
            "two_hours",
            ["one_hour", "two_hours", "four_hours"],
        ),
    ],
)
def test_settings_preflight_skips_matching_select_without_inventing_alternative(
    monkeypatch, tmp_path, capsys, scenario_id, control_key, value, options
):
    from dataclasses import replace
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    services_factory = cli._suite_services
    monkeypatch.setattr(
        cli,
        "_suite_services",
        lambda: replace(
            services_factory(),
            prompt=lambda _message: (_ for _ in ()).throw(AssertionError("prompted")),
        ),
    )

    class MatchingSettingsHA:
        origin = "https://ha.example.test"

        def hil_capabilities(self, _entry_id):
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 9,
                "capabilities": {"write_settings_controls": True},
            }

        def control_state(self, _key, _entity_id):
            return {"available": True, "state": value, "options": options}

        def call_control(self, *_args):
            raise AssertionError("matching setting must not be written")

    output_dir = tmp_path / scenario_id
    output_dir.mkdir(mode=0o700)
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={control_key: f"select.private_{control_key}"},
        config_entry_id="entry-safe",
    )
    result = cli._execute_settings_suite(
        MatchingSettingsHA(),
        SimpleNamespace(non_interactive=False, route="auto", scenario_id=scenario_id),
        device,
        output_dir,
        "0123456789abcdef",
    )
    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    preflight = checkpoint["steps"][0]
    assert result == 2
    assert preflight["outcome"] == "skipped"
    assert preflight["current_value"] == value
    assert preflight["first_transition"] is None
    assert "no safe alternative is declared" in preflight["reason"]
    assert preflight["restoration_value"] == value
    assert "no safe alternative" in capsys.readouterr().out


def test_settings_preflight_records_declined_authorization_without_write(
    monkeypatch, tmp_path
):
    from dataclasses import replace
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    services_factory = cli._suite_services
    monkeypatch.setattr(
        cli,
        "_suite_services",
        lambda: replace(services_factory(), prompt=lambda _message: "no"),
    )

    class DeclinedSettingsHA:
        origin = "https://ha.example.test"
        actions = []

        def hil_capabilities(self, _entry_id):
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 9,
                "capabilities": {"write_settings_controls": True},
            }

        def control_state(self, _key, _entity_id):
            return {"available": True, "state": "off", "options": ["off", "on"]}

        def call_control(self, *args):
            self.actions.append(args)

    output_dir = tmp_path / "declined"
    output_dir.mkdir(mode=0o700)
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={"eco_mode": "switch.private_eco_mode"},
        config_entry_id="entry-safe",
    )
    api_fake = DeclinedSettingsHA()
    result = cli._execute_settings_suite(
        api_fake,
        SimpleNamespace(
            non_interactive=False, route="auto", scenario_id="settings_eco_mode"
        ),
        device,
        output_dir,
        "0123456789abcdef",
    )
    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    preflight = checkpoint["steps"][0]
    assert result == 2
    assert api_fake.actions == []
    assert preflight["authorization"] == "declined"
    assert "no write attempted" in preflight["reason"]


@pytest.mark.parametrize(
    ("cleanup_state", "trace_unavailable"),
    [
        ("safe", False),
        ("unchanged", False),
        ("pending", False),
        ("pending_after_restore", False),
        ("generation", False),
        ("race_after_cleanup_trace", False),
        ("safe", True),
        ("feature_denied", False),
    ],
)
def test_ambiguous_settings_write_restores_only_with_fresh_idle_same_session(
    monkeypatch, tmp_path, cleanup_state, trace_unavailable
):
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    class AmbiguousSettingsHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.state = "off"
            self.actions = []
            self.pending = False
            self.generation = 9
            self.captures = 0
            self.capability_calls = 0

        def hil_capabilities(self, entry_id):
            self.capability_calls += 1
            result = {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": self.pending,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": self.generation,
                "capabilities": {"write_settings_controls": True},
            }
            if cleanup_state == "feature_denied":
                result.update(
                    {
                        "schema_version": 2,
                        "features": {
                            "eco_mode": {
                                "production_authorized": self.capability_calls < 5,
                                "physical_presence": "present",
                                "candidate_hil_eligible": False,
                                "runtime_ready": True,
                            }
                        },
                    }
                )
            return result

        def control_state(self, key, entity_id):
            del key, entity_id
            return {
                "available": self.state in {"off", "on"},
                "state": self.state if self.state in {"off", "on"} else None,
                "options": ["off", "on"],
            }

        def call_control(self, key, entity_id, value):
            self.actions.append((key, value))
            if value == "on":
                if cleanup_state == "unchanged":
                    raise cli.HAAPIError("service acknowledgement lost")
                self.state = "on"
                if cleanup_state == "pending":
                    self.pending = True
                elif cleanup_state == "generation":
                    self.generation += 1
                raise cli.HAAPIError("service acknowledgement lost")
            self.state = value
            if value == "off" and cleanup_state == "pending_after_restore":
                self.pending = True

        def websocket(self, commands):
            command = commands[0]
            if command["type"].endswith("/start"):
                self.captures += 1
                if self.captures == 2 and cleanup_state == "race_after_cleanup_trace":
                    self.state = "off"
                return [
                    {"schema_version": 2, "capture_id": f"ambiguous-{self.captures}"}
                ]
            if trace_unavailable:
                raise cli.HAAPIError("capture could not be finalized")
            return [
                {
                    "schema_version": 2,
                    "capture_id": command["capture_id"],
                    "events": [],
                    "frames": [],
                    "complete": True,
                    "observed_route": "local_adapter",
                }
            ]

    api_fake = AmbiguousSettingsHA()
    output_dir = tmp_path / f"{cleanup_state}-{trace_unavailable}"
    output_dir.mkdir(mode=0o700)
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={"eco_mode": "switch.private_eco_mode"},
        config_entry_id="entry-safe",
    )
    answers = iter(("1", "1", "1") if trace_unavailable else ("1", "3", "1", "1"))
    clock = [10_000.0]
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    monkeypatch.setattr(cli, "input", lambda _prompt: next(answers), raising=False)
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        cli,
        "correlate_transaction",
        lambda trace, **kwargs: {"transaction_id": trace["capture_id"]},
    )
    monkeypatch.setattr(
        cli,
        "_save_private_trace",
        lambda trace_dir, trace: (trace_dir / "trace.json").write_text(
            json.dumps(trace)
        ),
    )

    result = cli._execute_settings_suite(
        api_fake,
        SimpleNamespace(
            non_interactive=False,
            route="auto",
            scenario_id="settings_eco_mode",
        ),
        device,
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    change = next(
        step for step in checkpoint["steps"] if step["step_id"] == "eco_mode_on"
    )
    assert result == 2
    assert change["service_attempted"] is True
    assert change["post_state"] == ("off" if cleanup_state == "unchanged" else "on")
    if cleanup_state == "safe":
        restoration = next(
            step
            for step in checkpoint["steps"]
            if step["step_id"] == "restore_after_ambiguous_write"
        )
        assert api_fake.actions == [("eco_mode", "on"), ("eco_mode", "off")]
        assert change["cleanup_status"] == (
            "restoration_inconclusive" if trace_unavailable else "restoration_confirmed"
        )
        assert restoration["outcome"] == (
            "inconclusive" if trace_unavailable else "pass"
        )
    elif cleanup_state == "feature_denied":
        assert api_fake.actions == [("eco_mode", "on")]
        assert change["cleanup_status"] == "manual_inspection_required"
        assert api_fake.state == "on"
    elif cleanup_state == "race_after_cleanup_trace":
        assert api_fake.actions == [("eco_mode", "on")]
        assert change["cleanup_status"] == "restoration_inconclusive"
        restoration = next(
            step
            for step in checkpoint["steps"]
            if step["step_id"] == "restore_after_ambiguous_write"
        )
        assert restoration.get("service_attempted") is not True
        assert "changed after trace start" in restoration["reason"]
    elif cleanup_state == "pending_after_restore":
        assert api_fake.actions == [("eco_mode", "on"), ("eco_mode", "off")]
        assert change["cleanup_status"] == "restoration_inconclusive"
        restoration = next(
            step
            for step in checkpoint["steps"]
            if step["step_id"] == "restore_after_ambiguous_write"
        )
        assert restoration["outcome"] == "inconclusive"
        assert api_fake.state == "off"
    elif cleanup_state == "unchanged":
        assert api_fake.actions == [("eco_mode", "on")]
        assert change["cleanup_status"] == "original_state_confirmed_no_restore_needed"
        assert api_fake.state == "off"
    else:
        assert api_fake.actions == [("eco_mode", "on")]
        assert change["cleanup_status"] == "manual_inspection_required"
        assert change["cleanup_reason"].startswith("fresh same-session state")


@pytest.mark.parametrize("include_control_frame", [True, False])
@pytest.mark.parametrize("requested_route", ["auto", "active_proxy"])
@pytest.mark.parametrize("initial_state", ["off", "on"])
def test_eco_scenario_requires_real_validated_trace_and_matching_control_frame(
    monkeypatch, tmp_path, include_control_frame, requested_route, initial_state
):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from custom_components.allpowers_ble.protocol import SettingsData, WorkMode
    from custom_components.allpowers_ble.protocol import encode_settings_control
    from scripts.hil.discovery import Device
    from scripts.hil.environment import build_environment, build_session
    from scripts.hil.evidence import export_archive, verify_public_archive
    from scripts.hil.storage import write_run

    class TracedSettingsHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.state = initial_state
            self.capture = 0
            self.actions = []
            self.requested_route = requested_route
            self.run_id = "0123456789abcdef"
            self.scenario_id = "settings_eco_mode"

        def hil_capabilities(self, entry_id):
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 9,
                "capabilities": {"write_settings_controls": True},
            }

        def entity_state(self, entity_id):
            assert entity_id == "switch.private_eco_mode"
            return {"state": self.state}

        def control_state(self, key, entity_id):
            return api.HAClient.control_state(self, key, entity_id)

        def call_control(self, key, entity_id, value):
            self.actions.append((key, value))
            self.state = value

        def websocket(self, commands):
            command = commands[0]
            if command["type"].endswith("/start"):
                self.capture += 1
                self.run_id = command["run_id"]
                self.scenario_id = command["scenario_id"]
                return [{"schema_version": 2, "capture_id": f"eco-{self.capture}"}]
            return [self.trace(command["capture_id"])]

        def trace(self, capture_id):
            utc = datetime.now(UTC).isoformat()
            transaction_id = f"tx-eco-{self.capture}"
            common = {
                "schema_version": 2,
                "utc": utc,
                "run_id": self.run_id,
                "scenario_id": self.scenario_id,
                "session_generation": 9,
                "layer": "gatt_api",
                "observed_route": "local_adapter",
            }
            route_event = {
                **common,
                "seq": 1,
                "elapsed_ms": 0,
                "event": "route_observed",
                "backend_kind": "bluez",
                "evidence": "bluez_device_path",
            }
            frame = encode_settings_control(
                SettingsData(
                    eco_enabled=self.state == "on",
                    work_mode=WorkMode.MUTE,
                    car_charger_enabled=False,
                    eco_timeout_hours=2,
                    hardware_version="0.3",
                    firmware_version="1.1",
                    raw_flags=0xA1 if self.state == "on" else 0xA0,
                    raw_hardware_version=3,
                    raw_firmware_version=0x11,
                )
            )
            write_event = {
                **common,
                "seq": 2,
                "elapsed_ms": 1,
                "event": "write_attempt",
                "transaction_id": transaction_id,
                "direction": "tx",
            }
            events = [
                route_event,
                write_event,
                {
                    **common,
                    "seq": 3,
                    "elapsed_ms": 2,
                    "event": "transaction_submitted",
                    "transaction_id": transaction_id,
                    "transaction_kind": "settings",
                },
                {
                    **common,
                    "seq": 4,
                    "elapsed_ms": 3,
                    "event": "transaction_confirmed",
                    "transaction_id": transaction_id,
                    "reason": "matching_validated_telemetry",
                },
            ]
            frames = (
                [
                    {
                        **write_event,
                        "hex": frame.hex(),
                        "command_type": "settings_control",
                        "frame_validation": "validated_tx",
                    }
                ]
                if include_control_frame
                else []
            )
            return {
                "schema_version": 2,
                "capture_scope": "runtime_entry",
                "capture_id": capture_id,
                "run_id": self.run_id,
                "scenario_id": self.scenario_id,
                "requested_route": self.requested_route,
                "observed_route": "local_adapter",
                "capture_layer": "gatt_api_not_rf",
                "private_raw_bytes": True,
                "qualification_allowed": False,
                "closed": True,
                "termination_reason": "requested_stop",
                "expired": False,
                "complete": True,
                "dropped_events": 0,
                "dropped_frames": 0,
                "events": events,
                "frames": frames,
                "event_count": len(events),
                "frame_count": len(frames),
                "has_gatt_frames": bool(frames),
                "route_observations": [
                    {
                        "session_generation": 9,
                        "seq": 1,
                        "utc": utc,
                        "elapsed_ms": 0,
                        "observed_route": "local_adapter",
                        "backend_kind": "bluez",
                        "evidence": "bluez_device_path",
                        "adapter_id": "hci0",
                    }
                ],
            }

    api_fake = TracedSettingsHA()
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={"eco_mode": "switch.private_eco_mode"},
        config_entry_id="entry-safe",
    )
    environment = build_environment({"version": "2026.10.4"}, None)
    session = build_session(
        run_id="0123456789abcdef",
        requested_route=requested_route,
        device=device,
        environment=environment,
        sample={},
    )
    output_dir = write_run(
        tmp_path,
        f"real-trace-{include_control_frame}-{requested_route}-{initial_state}",
        environment,
        session,
    )
    answers = iter(("1", "1", "1", "1"))
    monkeypatch.setattr(cli, "input", lambda _prompt: next(answers), raising=False)

    result = cli._execute_settings_suite(
        api_fake,
        SimpleNamespace(
            non_interactive=False,
            route=requested_route,
            scenario_id="settings_eco_mode",
        ),
        device,
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    first_target = "on" if initial_state == "off" else "off"
    restored_actions = [
        ("eco_mode", first_target),
        ("eco_mode", initial_state),
    ]
    if include_control_frame and requested_route == "auto":
        assert result == 0
        assert api_fake.actions == restored_actions
        assert [step["outcome"] for step in checkpoint["steps"][-2:]] == [
            "pass",
            "pass",
        ]
        assert checkpoint["steps"][0]["outcome"] == "pass"
        if initial_state == "on":
            archive = export_archive(output_dir.parent, confirmed=True)
            manifest, public, _digest = verify_public_archive(
                archive, include_contents=True
            )
            scenario = json.loads(public["scenarios.json"])
            change = next(
                step for step in scenario["steps"] if step["step_id"] == "eco_mode_on"
            )
            restoration = next(
                step
                for step in scenario["steps"]
                if step["step_id"] == "restore_original"
            )
            assert manifest["qualification_status"] == "inconclusive"
            assert change["expected"] == "off"
            assert change["actual"] == "off"
            assert change["outcome"] == "pass"
            assert restoration["actual"] == "on"
            assert restoration["outcome"] == "pass"
            assert "expected `off`; observed `off`" in public["report.md"].decode()

            # Exercise the real child settings runner through the Gold tier
            # aggregator; its successful read-only preflight must not block Gold.
            api_fake.state = initial_state
            api_fake.actions.clear()
            tier_root = tmp_path / "gold-tier"
            parent_dir = write_run(
                tier_root,
                "gold-parent",
                environment,
                {"run_id": "abcdef0123456789"},
            )
            gold_answers = iter(("1", "1", "1", "1"))
            monkeypatch.setattr(
                cli, "input", lambda _prompt: next(gold_answers), raising=False
            )
            tier_result = cli._execute_tier_suite(
                api_fake,
                SimpleNamespace(
                    route="auto", output_root=tier_root, non_interactive=False
                ),
                device,
                environment,
                parent_dir,
                "abcdef0123456789",
                {"requested_tier": "gold", "steps": [{"id": "eco_mode_reversal"}]},
                {
                    "features": {
                        "eco_mode": {
                            "physical_presence": "present",
                            "production_authorized": True,
                            "runtime_ready": True,
                        }
                    }
                },
            )
            tier_execution = json.loads(
                (parent_dir / "tier-execution.json").read_text()
            )
            assert tier_result == 0
            assert tier_execution["steps"][0]["outcome"] == "pass"
    else:
        assert result == 2
        assert api_fake.actions == restored_actions
        change = next(
            step for step in checkpoint["steps"] if step["step_id"] == "eco_mode_on"
        )
        restoration = next(
            step
            for step in checkpoint["steps"]
            if step["step_id"] == "restore_after_ambiguous_write"
        )
        assert change["outcome"] == "inconclusive"
        assert change["cleanup_status"] == "restoration_inconclusive"
        assert restoration["outcome"] == "inconclusive"
        if initial_state == "on":
            archive = export_archive(output_dir.parent, confirmed=True)
            _manifest, public, _digest = verify_public_archive(
                archive, include_contents=True
            )
            scenario = json.loads(public["scenarios.json"])
            public_change = next(
                step for step in scenario["steps"] if step["step_id"] == "eco_mode_on"
            )
            assert public_change["expected"] == "off"
            assert public_change["outcome"] == "inconclusive"
            assert "expected `off`" in public["report.md"].decode()


def test_public_eco_reversal_expected_value_requires_validated_reverse_edge():
    from scripts.hil.evidence import _public_observation

    legitimate = _public_observation(
        "settings_eco_mode",
        {
            "step_id": "eco_mode_on",
            "outcome": "pass",
            "expected": "off",
            "pre_state": "on",
            "post_state": "off",
        },
    )
    arbitrary = _public_observation(
        "settings_eco_mode",
        {
            "step_id": "eco_mode_on",
            "outcome": "pass",
            "expected": "off",
            "pre_state": "off",
            "post_state": "off",
        },
    )
    inconclusive_reverse = _public_observation(
        "settings_eco_mode",
        {
            "step_id": "eco_mode_on",
            "outcome": "inconclusive",
            "expected": "off",
            "pre_state": "on",
            "post_state": None,
        },
    )
    assert legitimate["expected"] == "off"
    assert inconclusive_reverse["expected"] == "off"
    assert arbitrary["expected"] == "on"


@pytest.mark.parametrize(
    ("failed_check", "failed_value"),
    [
        ("pending_transaction", True),
        ("settings_fresh", False),
        ("write_settings_controls", False),
        ("feature_denied", True),
        ("feature_absent", True),
        ("feature_not_ready", True),
        ("feature_denied_after_trace", True),
        ("feature_absent_after_trace", True),
        ("feature_not_ready_after_trace", True),
    ],
)
def test_settings_scenario_blocks_before_write_without_fresh_safe_preflight(
    monkeypatch, tmp_path, failed_check, failed_value
):
    from dataclasses import replace
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    base_services = cli._suite_services
    monkeypatch.setattr(
        cli,
        "_suite_services",
        lambda: replace(base_services(), prompt=lambda _message: "1"),
    )

    class BlockedSettingsHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.actions = []
            self.capability_calls = 0

        def hil_capabilities(self, entry_id):
            self.capability_calls += 1
            result = {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 9,
                "capabilities": {"write_settings_controls": True},
            }
            if failed_check == "write_settings_controls":
                result["capabilities"][failed_check] = failed_value
            elif failed_check.startswith("feature_"):
                result["schema_version"] = 2
                after_trace = failed_check.endswith("_after_trace")
                denied = self.capability_calls >= 2 if after_trace else True
                result["features"] = {
                    "work_mode": {
                        "production_authorized": (
                            not denied or "denied" not in failed_check
                        ),
                        "physical_presence": (
                            "absent"
                            if "absent" in failed_check and denied
                            else "present"
                        ),
                        "candidate_hil_eligible": False,
                        "runtime_ready": (not ("not_ready" in failed_check and denied)),
                    }
                }
            else:
                result[failed_check] = failed_value
            return result

        def control_state(self, key, entity_id):
            return {"available": True, "state": "mute", "options": ["mute", "standard"]}

        def call_control(self, key, entity_id, value):
            self.actions.append((key, value))

    output_dir = tmp_path / failed_check
    output_dir.mkdir(mode=0o700)
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={"work_mode": "select.private_mode"},
        config_entry_id="entry-safe",
    )
    api_fake = BlockedSettingsHA()
    result = cli._execute_settings_suite(
        api_fake,
        SimpleNamespace(
            non_interactive=False,
            route="auto",
            scenario_id="settings_work_mode",
        ),
        device,
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    assert result == 2
    assert api_fake.actions == []
    preflight = next(
        step for step in checkpoint["steps"] if step["step_id"] == "settings_preflight"
    )
    if failed_check.endswith("_after_trace"):
        action = next(
            step
            for step in checkpoint["steps"]
            if step["step_id"] == "work_mode_standard"
        )
        assert action["outcome"] == "inconclusive"
        assert action.get("service_attempted") is not True
    else:
        assert preflight["outcome"] in {"inconclusive", "not_applicable"}
        assert preflight["reason"]


@pytest.mark.parametrize(
    ("supported", "settings_fresh", "expected_outcome"),
    [
        (True, False, "inconclusive"),
        (False, True, "not_applicable"),
    ],
)
def test_settings_schema_v2_distinguishes_runtime_staleness_from_unsupported(
    monkeypatch, tmp_path, supported, settings_fresh, expected_outcome
):
    from dataclasses import replace
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    services_factory = cli._suite_services
    monkeypatch.setattr(
        cli,
        "_suite_services",
        lambda: replace(
            services_factory(),
            prompt=lambda _message: (_ for _ in ()).throw(
                AssertionError("blocked preflight must not prompt")
            ),
        ),
    )

    class SchemaV2SettingsHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.actions = []

        def hil_capabilities(self, _entry_id):
            return {
                "schema_version": 2,
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "settings_fresh": settings_fresh,
                "session_generation": 9,
                "features": {
                    "eco_mode": {
                        "production_authorized": supported,
                        "physical_presence": "present",
                        "candidate_hil_eligible": False,
                        "runtime_ready": False,
                    }
                },
            }

        def control_state(self, _key, _entity_id):
            return {"available": True, "state": "off", "options": ["off", "on"]}

        def call_control(self, *args):
            self.actions.append(args)

    output_dir = tmp_path / f"schema-v2-{supported}-{settings_fresh}"
    output_dir.mkdir(mode=0o700)
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        control_entities={"eco_mode": "switch.private_eco_mode"},
        config_entry_id="entry-safe",
    )
    api_fake = SchemaV2SettingsHA()
    result = cli._execute_settings_suite(
        api_fake,
        SimpleNamespace(
            non_interactive=False, route="auto", scenario_id="settings_eco_mode"
        ),
        device,
        output_dir,
        "0123456789abcdef",
    )
    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    preflight = checkpoint["steps"][0]
    assert result == 2
    assert api_fake.actions == []
    assert preflight["outcome"] == expected_outcome
    if supported:
        assert "stale" in preflight["reason"]
    else:
        assert "explicitly unsupported or unauthorized" in preflight["reason"]


def test_no_ambient_http_proxy_can_receive_loopback_bearer(monkeypatch):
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

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _limit):
            return b'{"version":"2026.10.4"}'

        def info(self):
            return {}

    class MemoryHTTPHandler(api.request.HTTPHandler):
        def http_open(self, req):
            seen.append((req.host, req.get_header("Authorization")))
            return FakeResponse()

    original_build_opener = api.request.build_opener

    def build_with_memory_transport(*handlers):
        return original_build_opener(*handlers, MemoryHTTPHandler())

    monkeypatch.setattr(api.request, "build_opener", build_with_memory_transport)
    for name in ("http_proxy", "HTTP_PROXY", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://untrusted.proxy.invalid:8080")
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.setenv(name, "")

    client = api.HAClient("http://127.0.0.1:8123", "DUMMY_TEST_TOKEN")
    assert client.config()["version"] == "2026.10.4"
    assert seen == [("127.0.0.1:8123", "Bearer DUMMY_TEST_TOKEN")]


def test_rest_disables_proxy_handler_even_under_https(monkeypatch):
    """Verify the default urllib proxy handler is replaced, not just bypassed."""
    observed_handlers = []

    class FakeOpener:
        def open(self, req, timeout):
            del timeout
            raise HTTPError(req.full_url, 503, "fake", {}, None)

    def spy(*handlers):
        observed_handlers.extend(handlers)
        return FakeOpener()

    monkeypatch.setattr(api.request, "build_opener", spy)
    client = api.HAClient("https://example.test", "DUMMY_TEST_TOKEN")
    with pytest.raises(api.HAAPIError, match="HTTP 503"):
        client.config()
    assert any(
        isinstance(handler, api.request.ProxyHandler) and handler.proxies == {}
        for handler in observed_handlers
    )
    assert any(
        isinstance(handler, api._NoRedirectHandler) for handler in observed_handlers
    )


@pytest.mark.parametrize(
    ("connected", "telemetry", "expected"),
    [
        ("on", "on", "ready"),
        ("off", "on", "incomplete"),
        ("on", "off", "incomplete"),
        ("unknown", "on", "inconclusive"),
        ("on", "unknown", "inconclusive"),
        ("unavailable", "unavailable", "inconclusive"),
    ],
)
def test_doctor_checks_connection_and_telemetry_independently(
    monkeypatch, capsys, allpowers_registry, connected, telemetry, expected
):
    fake = FakeHA(allpowers_registry)
    fake.state_overrides = {
        "binary_sensor.my_name_connected": connected,
        "binary_sensor.my_name_telemetry_available": telemetry,
    }
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "DUMMY_TEST_TOKEN")
    result = cli.main(
        ["doctor", "--ha-url", "https://example.test", "--non-interactive"]
    )
    assert result == (0 if expected == "ready" else 2)
    output = capsys.readouterr().out
    assert f"overall={expected}" in output
    assert "DUMMY_TEST_TOKEN" not in output
    assert "HIL qualification" in output or "no HIL qualification" in output


def test_disabled_telemetry_sensor_is_unknown_not_hardware_failure(
    monkeypatch, capsys, allpowers_registry
):
    entities, devices, entries = allpowers_registry
    for entity in entities:
        if entity.get("entity_id") == "binary_sensor.my_name_telemetry_available":
            entity["disabled_by"] = "integration"
    fake = FakeHA((entities, devices, entries))
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "DUMMY_TEST_TOKEN")
    assert (
        cli.main(["doctor", "--ha-url", "https://example.test", "--non-interactive"])
        == 2
    )
    output = capsys.readouterr().out
    assert "BLE=ready" in output
    assert "telemetry=unknown" in output
    assert "overall=inconclusive" in output
    assert "disabled by default" in output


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


class TraceHA(FakeHA):
    """Simulated authenticated WS response, including lost-stop retry."""

    def __init__(self, registry):
        super().__init__(registry)
        self.run_id = None
        self.scenario_id = None
        self.closed = False
        self.lose_stop_reply = False
        self.tamper = False
        self.no_frames = False
        self.runtime_stopped = False
        self.bad_result = None
        self.requested_route = None

    def websocket(self, commands):
        command = commands[0]
        typ = command["type"]
        self.calls.append(("ws", typ))
        if typ == "allpowers_ble/hil/start":
            self.run_id = command["run_id"]
            self.scenario_id = command["scenario_id"]
            self.requested_route = command["requested_route"]
            return [
                {
                    "schema_version": 1,
                    "capture_id": "private-capture",
                    "ttl_seconds": 120,
                }
            ]
        if typ == "allpowers_ble/hil/stop":
            self.closed = True
            if self.lose_stop_reply:
                self.lose_stop_reply = False
                raise api.HAAPIError("Lost stop acknowledgement")
        if typ not in ("allpowers_ble/hil/stop", "allpowers_ble/hil/fetch"):
            raise AssertionError("Unexpected command")
        common = {
            "schema_version": 1,
            "seq": 1,
            "utc": "2026-11-05T00:00:00+00:00",
            "elapsed_ms": 1.0,
            "run_id": self.run_id,
            "scenario_id": self.scenario_id,
            "layer": "gatt_api",
            "session_generation": 1,
            "observed_route": "unverified",
            "event": "write_attempt",
            "transaction_id": None,
        }
        events = [common.copy()]
        frames = (
            []
            if self.no_frames
            else [
                {
                    **common,
                    "direction": "tx",
                    "command_type": "status_request",
                    "frame_validation": "validated_tx",
                    "hex": "a565b1000106010000000000",
                }
            ]
        )
        result = {
            "schema_version": 1,
            "capture_id": "private-capture",
            "run_id": "incorrect" if self.tamper else self.run_id,
            "scenario_id": self.scenario_id,
            "requested_route": self.requested_route,
            "capture_layer": "gatt_api_not_rf",
            "private_raw_bytes": True,
            "has_gatt_frames": bool(frames),
            "closed": self.closed,
            "expired": False,
            "termination_reason": (
                "runtime_stopped" if self.runtime_stopped else "requested_stop"
            ),
            "qualification_allowed": False,
            "observed_route": "unverified",
            "complete": self.closed and not self.runtime_stopped,
            "dropped_events": 0,
            "dropped_frames": 0,
            "event_count": len(events),
            "frame_count": len(frames),
            "events": events,
            "frames": frames,
        }
        if self.bad_result == "missing_schema":
            result.pop("schema_version")
        elif self.bad_result == "negative_drop":
            result["dropped_events"] = -1
        elif self.bad_result == "bad_hex":
            frames[0]["hex"] = "oops"
        elif self.bad_result == "odd_hex":
            frames[0]["hex"] = "abc"
        elif self.bad_result == "orphan_frame":
            frames[0]["seq"] = 2
        elif self.bad_result == "duplicate_seq":
            events.append(events[0].copy())
            result["event_count"] = len(events)
        elif self.bad_result == "out_of_order":
            events[0]["seq"] = 2
            events.append({**common, "seq": 1})
            result["event_count"] = len(events)
        elif self.bad_result == "row_scenario":
            frames[0]["scenario_id"] = "wrong"
        elif self.bad_result == "bad_timestamp":
            events[0]["utc"] = "invalid"
        elif self.bad_result == "nonutc_timestamp":
            events[0]["utc"] = "2026-11-05T01:00:00+01:00"
        elif self.bad_result == "missing_timing":
            events[0].pop("elapsed_ms")
        elif self.bad_result == "bad_generation":
            events[0]["session_generation"] = "ble-secret"
        elif self.bad_result == "bad_direction":
            frames[0]["direction"] = "rx"
        elif self.bad_result == "bad_opcode":
            frames[0]["command_type"] = "invalid_command"
        elif self.bad_result == "bad_validation":
            frames[0]["frame_validation"] = "unvalidated_chunk"
        elif self.bad_result == "bad_event":
            events[0]["event"] = "invalid event"
        elif self.bad_result == "bad_count":
            result["frame_count"] = 7
        elif self.bad_result == "contradictory_complete":
            result["complete"] = False
        elif self.bad_result == "not_private":
            result["private_raw_bytes"] = False
        elif self.bad_result == "wrong_route":
            result["requested_route"] = "other"
        elif self.bad_result == "invalid_frames":
            result["frames"] = [{"seq": 1}, None]
        elif self.bad_result == "frame_generation_mismatch":
            frames[0]["session_generation"] = 2
        elif self.bad_result == "frame_time_mismatch":
            frames[0]["elapsed_ms"] = 2.0
        elif self.bad_result == "frame_utc_mismatch":
            frames[0]["utc"] = "2026-11-05T00:00:01+00:00"
        elif self.bad_result == "frame_transaction_mismatch":
            frames[0]["transaction_id"] = "tx-different-1"
        elif self.bad_result == "frame_transaction_missing":
            frames[0].pop("transaction_id")
        elif self.bad_result == "elapsed_backwards":
            events.append({**common, "seq": 2, "elapsed_ms": 0.5})
            result["event_count"] = len(events)
        elif self.bad_result == "equal_elapsed":
            events.append({**common, "seq": 2})
            result["event_count"] = len(events)
        elif self.bad_result == "observer_loss":
            result["dropped_events"] = 1
            result["complete"] = False
        elif self.bad_result == "orphan_with_drops":
            frames[0]["seq"] = 2
            result["dropped_events"] = 1
            result["complete"] = False
        elif self.bad_result == "matching_with_drops_but_mismatched":
            frames[0]["transaction_id"] = "tx-different-1"
            result["dropped_events"] = 1
            result["complete"] = False
        return [result]


@pytest.mark.parametrize("lose_reply", [False, True])
def test_trace_cli_private_jsonl_agrees_with_manifest_and_recovers_lost_stop(
    monkeypatch, tmp_path, allpowers_registry, lose_reply
):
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
    monkeypatch, tmp_path, allpowers_registry, mode, exit_code
):
    fake = TraceHA(allpowers_registry)
    fake.tamper = mode == "tamper"
    fake.no_frames = mode == "no_frames"
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")

    def sleep_once(_):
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
    monkeypatch, tmp_path, allpowers_registry, scenario, duration
):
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
    monkeypatch, tmp_path, allpowers_registry
):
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
    monkeypatch, tmp_path, allpowers_registry, mode
):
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
    monkeypatch, tmp_path, allpowers_registry, mode, expected_return
):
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
    monkeypatch, tmp_path, allpowers_registry, capsys
):
    from pathlib import Path

    fake = TraceHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    actual_open = cli.os.open

    def fail_second_private_file(path, flags, mode=0o777):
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
    monkeypatch, tmp_path, allpowers_registry
):
    fake = TraceHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    actual_dump = cli.json.dump

    def fail_manifest(data, stream, *args, **kwargs):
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
    monkeypatch, tmp_path, allpowers_registry
):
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
    monkeypatch, tmp_path, capsys, allpowers_registry, command
):
    """Requested route is never proof; trace prints the actual v2 route."""
    if command == "trace":
        from tests.test_route_cli_v2 import V2TraceHA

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


def test_discovery_maps_only_unambiguous_integration_control_entities():
    """Renamed controls resolve by owner/domain/key and ambiguous keys disappear."""
    entities = [
        {
            "device_id": "device-1",
            "platform": "allpowers_ble",
            "entity_id": "switch.renamed_ac",
            "unique_id": "registry_ac_output",
            "config_entry_id": "entry-1",
            "disabled_by": None,
        },
        {
            "device_id": "device-1",
            "platform": "allpowers_ble",
            "entity_id": "switch.second_ac",
            "unique_id": "registry_ac_output",
            "config_entry_id": "entry-1",
            "disabled_by": None,
        },
        {
            "device_id": "device-1",
            "platform": "allpowers_ble",
            "entity_id": "switch.dc_power",
            "unique_id": "registry_dc_output",
            "config_entry_id": "entry-1",
            "disabled_by": None,
        },
        {
            "device_id": "device-1",
            "platform": "allpowers_ble",
            "entity_id": "switch.car_charger",
            "unique_id": "registry_car_charger",
            "config_entry_id": "entry-1",
            "disabled_by": "user",
        },
        {
            "device_id": "device-1",
            "platform": "foreign_integration",
            "entity_id": "select.work_mode",
            "unique_id": "registry_work_mode",
            "config_entry_id": "entry-1",
            "disabled_by": None,
        },
        {
            "device_id": "device-1",
            "platform": "allpowers_ble",
            "entity_id": "sensor.work_mode",
            "unique_id": "registry_work_mode",
            "config_entry_id": "entry-1",
            "disabled_by": None,
        },
        {
            "device_id": "other-device",
            "platform": "allpowers_ble",
            "entity_id": "select.work_mode",
            "unique_id": "registry_work_mode",
            "config_entry_id": "entry-1",
            "disabled_by": None,
        },
    ]
    devices = [
        {
            "id": "device-1",
            "config_entry_id": "entry-1",
            "identifiers": [["allpowers_ble", "private-registry-id"]],
            "model": "R600",
        }
    ]
    entries = [{"entry_id": "entry-1", "domain": "allpowers_ble", "state": "loaded"}]

    (device,) = discovery.find_devices(entities, devices, entries)

    assert device.control_entities == {"dc_output": "switch.dc_power"}
    assert device.config_entry_id == "entry-1"


def test_discovery_maps_only_linked_integration_read_only_refresh_button():
    entities = [
        {
            "device_id": "device-1",
            "platform": "allpowers_ble",
            "entity_id": "button.r600_actualizar_estado",
            "unique_id": "registry_refresh",
            "config_entry_id": "entry-1",
            "disabled_by": None,
        },
        {
            "device_id": "device-1",
            "platform": "allpowers_ble",
            "entity_id": "button.foreign_refresh",
            "unique_id": "registry_refresh",
            "config_entry_id": "entry-2",
            "disabled_by": None,
        },
    ]
    devices = [
        {
            "id": "device-1",
            "config_entry_id": "entry-1",
            "identifiers": [["allpowers_ble", "private-registry-id"]],
            "model": "R600",
        }
    ]
    entries = [{"entry_id": "entry-1", "domain": "allpowers_ble", "state": "loaded"}]

    (device,) = discovery.find_devices(entities, devices, entries)

    assert device.refresh_button is None


@pytest.mark.parametrize(
    "changes",
    [
        {"platform": "foreign_integration"},
        {"device_id": "other-device"},
        {"disabled_by": "user"},
        {"entity_id": "button.invalid.name"},
        {"config_entry_id": "other-entry"},
    ],
)
def test_refresh_discovery_rejects_untrusted_or_invalid_registry_rows(changes):
    entity = {
        "device_id": "device-1",
        "platform": "allpowers_ble",
        "entity_id": "button.r600_actualizar_estado",
        "unique_id": "registry_refresh",
        "config_entry_id": "entry-1",
        "disabled_by": None,
    }
    entity.update(changes)
    (device,) = discovery.find_devices(
        [entity],
        [
            {
                "id": "device-1",
                "config_entry_id": "entry-1",
                "identifiers": [["allpowers_ble", "private-registry-id"]],
                "model": "R600",
            }
        ],
        [{"entry_id": "entry-1", "domain": "allpowers_ble", "state": "loaded"}],
    )
    assert device.refresh_button is None


def test_refresh_discovery_rejects_ambiguous_owned_buttons():
    first = {
        "device_id": "device-1",
        "platform": "allpowers_ble",
        "entity_id": "button.r600_refresh",
        "unique_id": "registry_refresh",
        "config_entry_id": "entry-1",
        "disabled_by": None,
    }
    second = {**first, "entity_id": "button.r600_actualizar_estado"}
    (device,) = discovery.find_devices(
        [first, second],
        [
            {
                "id": "device-1",
                "config_entry_id": "entry-1",
                "identifiers": [["allpowers_ble", "private-registry-id"]],
                "model": "R600",
            }
        ],
        [{"entry_id": "entry-1", "domain": "allpowers_ble", "state": "loaded"}],
    )
    assert device.refresh_button is None


def test_control_state_filters_unavailable_states_and_unknown_options(monkeypatch):
    """Only current values and select choices defined by the integration survive."""
    client = api.HAClient("http://127.0.0.1:8123", "token")
    payloads = {
        "select.mode": {
            "state": "standard",
            "attributes": {"options": ["mute", "standard", "fast", "unsafe"]},
        },
        "switch.offline": {"state": "unavailable", "attributes": {}},
    }
    monkeypatch.setattr(client, "entity_state", payloads.__getitem__)

    assert client.control_state("work_mode", "select.mode") == {
        "available": True,
        "state": "standard",
        "options": ["fast", "mute", "standard"],
    }
    assert client.control_state("ac_output", "switch.offline") == {
        "available": False,
        "state": None,
        "options": [],
    }
    payloads["switch.online"] = {"state": "on", "attributes": {}}
    assert client.control_state("eco_mode", "switch.online")["options"] == [
        "off",
        "on",
    ]


def test_call_control_only_sends_allowlisted_service_targets(monkeypatch):
    client = api.HAClient("http://127.0.0.1:8123", "token")
    commands = []

    def websocket(rows):
        commands.extend(rows)
        return [{"context": {}}]

    monkeypatch.setattr(client, "websocket", websocket)
    client.call_control("ac_output", "switch.station_ac", "on")
    client.call_control("work_mode", "select.station_mode", "fast")
    assert commands == [
        {
            "type": "call_service",
            "domain": "switch",
            "service": "turn_on",
            "target": {"entity_id": "switch.station_ac"},
        },
        {
            "type": "call_service",
            "domain": "select",
            "service": "select_option",
            "service_data": {"option": "fast"},
            "target": {"entity_id": "select.station_mode"},
        },
    ]


@pytest.mark.parametrize(
    "entity_id",
    [
        "button.r600_actualizar_estado",
        "button.r600_refresh",
        "button.r600_refresh_status",
        "button.my_custom_refresh_name",
    ],
)
def test_request_read_only_refresh_uses_only_the_discovered_button(
    monkeypatch, entity_id
):
    client = api.HAClient("http://127.0.0.1:8123", "token")
    commands = []
    monkeypatch.setattr(
        client,
        "websocket",
        lambda rows: commands.extend(rows) or [{"context": {}}],
    )

    button = api.ReadOnlyRefreshButton(
        entity_id=entity_id,
        unique_id="registry_refresh",
        platform="allpowers_ble",
        device_id="device-1",
        config_entry_id="entry-1",
    )
    client.request_read_only_refresh(button)

    assert commands == [
        {
            "type": "call_service",
            "domain": "button",
            "service": "press",
            "target": {"entity_id": entity_id},
        }
    ]
    for untrusted in (
        "button.other_domain_press",
        api.ReadOnlyRefreshButton(
            entity_id="button.foreign_refresh",
            unique_id="registry_refresh",
            platform="foreign_integration",
            device_id="device-1",
            config_entry_id="entry-1",
        ),
        api.ReadOnlyRefreshButton(
            entity_id="button.malformed.id",
            unique_id="registry_refresh",
            platform="allpowers_ble",
            device_id="device-1",
            config_entry_id="entry-1",
        ),
    ):
        with pytest.raises(api.HAAPIError):
            client.request_read_only_refresh(untrusted)
    assert len(commands) == 1


@pytest.mark.parametrize(
    ("key", "entity_id", "value", "domain", "service", "service_data"),
    [
        (key, f"switch.station_{key}", value, "switch", service, None)
        for key in ("ac_output", "dc_output", "light", "eco_mode", "car_charger")
        for value, service in (("on", "turn_on"), ("off", "turn_off"))
    ]
    + [
        (
            "work_mode",
            "select.station_mode",
            option,
            "select",
            "select_option",
            {"option": option},
        )
        for option in ("mute", "standard", "fast")
    ]
    + [
        (
            "eco_timeout",
            "select.station_timeout",
            option,
            "select",
            "select_option",
            {"option": option},
        )
        for option in ("one_hour", "two_hours", "four_hours", "six_hours")
    ],
)
def test_call_control_maps_supported_controls_to_narrow_services(
    monkeypatch, key, entity_id, value, domain, service, service_data
):
    client = api.HAClient("http://127.0.0.1:8123", "token")
    commands = []

    def websocket(rows):
        commands.extend(rows)
        return [{"context": {}}]

    monkeypatch.setattr(client, "websocket", websocket)
    client.call_control(key, entity_id, value)

    expected = {
        "type": "call_service",
        "domain": domain,
        "service": service,
        "target": {"entity_id": entity_id},
    }
    if service_data is not None:
        expected["service_data"] = service_data
    assert commands == [expected]


@pytest.mark.parametrize(
    ("key", "entity_id", "value"),
    [
        ("ac_output", "switch.station_ac", "toggle"),
        ("work_mode", "select.station_mode", "unsafe"),
        ("unknown", "switch.station_ac", "on"),
        ("ac_output", "light.station_ac", "on"),
    ],
)
def test_call_control_rejects_unallowlisted_actions(key, entity_id, value):
    client = api.HAClient("http://127.0.0.1:8123", "token")
    with pytest.raises(api.HAAPIError):
        client.call_control(key, entity_id, value)


def test_recovery_suite_only_observes_operator_action_and_new_route(
    monkeypatch, tmp_path, capsys
):
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    class RecoveryHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.capabilities = iter(((True, 4), (False, 4), (True, 5)))
            self.commands = []
            self.capture = None

        def hil_capabilities(self, entry_id):
            connected, generation = next(self.capabilities)
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": connected,
                "status_fresh": connected,
                "session_generation": generation,
                "observed_route": "local_adapter",
            }

        def request_read_only_refresh(self, button):
            from custom_components.allpowers_ble.protocol.codec import (
                encode_status_request,
            )

            assert button.entity_id == "button.station_refresh"
            self.commands.append(
                {
                    "type": "call_service",
                    "domain": "button",
                    "service": "press",
                    "target": {"entity_id": button.entity_id},
                }
            )
            self.capture.record(
                "write_attempt",
                frame=encode_status_request(),
                direction="tx",
                session_generation=5,
                transaction_id="status-refresh",
            )
            self.capture.record(
                "write_ok", session_generation=5, transaction_id="status-refresh"
            )
            self.capture.record(
                "notification_decoded",
                session_generation=5,
                decoded_packet_types=["StatusData"],
            )

        def websocket(self, commands):
            self.commands.extend(commands)
            if commands[0]["type"].endswith("/start"):
                from custom_components.allpowers_ble.hil_trace import Capture
                from custom_components.allpowers_ble.route_attribution import (
                    ConnectedRoute,
                )

                self.capture = Capture(
                    "entry-safe", "operator", "run-safe", "recovery_reconnect", "auto"
                )
                self.capture.record("capture_started", session_generation=5)
                self.capture.observe_route(
                    5,
                    ConnectedRoute(
                        "local_adapter", "bluez", "bluez_device_path", adapter_id="hci0"
                    ),
                )
                return [
                    {
                        "schema_version": 2,
                        "capture_id": "capture-safe",
                        "ttl_seconds": 120,
                    }
                ]
            if commands[0]["type"].endswith("/fetch"):
                return [self.capture.snapshot()]
            self.capture.stop()
            return [self.capture.snapshot()]

    api_fake = RecoveryHA()
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
        refresh_button=api.ReadOnlyRefreshButton(
            entity_id="button.station_refresh",
            unique_id="private_station_refresh",
            platform="allpowers_ble",
            device_id="private-device",
            config_entry_id="entry-safe",
        ),
    )
    output_dir = tmp_path / "run"
    output_dir.mkdir(mode=0o700)
    answers = iter(("1", "1", "1", "1"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "_save_private_trace", lambda *args, **kwargs: None)

    result = cli._execute_recovery_suite(
        api_fake,
        SimpleNamespace(
            non_interactive=False,
            route="auto",
            guided_reconnect_required=True,
        ),
        device,
        output_dir,
        "run-safe",
    )

    assert result == 0
    prompt_output = capsys.readouterr().out
    assert "observed route: local_adapter" in prompt_output
    assert "Physical USB removal is not required" in prompt_output
    assert "wait for HA to detect the disconnect" in prompt_output
    assert "disrupts every device using that controller" in prompt_output
    assert "does not test a device Bluetooth toggle or an HA reload" in prompt_output
    assert api_fake.commands[0]["type"] == "allpowers_ble/hil/start"
    assert api_fake.commands[1] == {
        "type": "call_service",
        "domain": "button",
        "service": "press",
        "target": {"entity_id": "button.station_refresh"},
    }
    assert [command["type"] for command in api_fake.commands[2:]] == [
        "allpowers_ble/hil/fetch",
        "allpowers_ble/hil/stop",
    ]
    assert api_fake.commands[1]["domain"] == "button"
    stored = json.loads((output_dir / "scenarios.json").read_text())
    assert stored["steps"][-1]["outcome"] == "pass"
    assert stored["steps"][-1]["disconnect_observed"] is True
    assert stored["steps"][-1]["session_generation_before"] == 4
    assert stored["steps"][-1]["session_generation_after"] == 5
    assert stored["steps"][-1]["physical_outcome"] == "yes"


def test_guided_reconnect_waits_for_delayed_status_with_real_v2_trace_validation(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace

    from custom_components.allpowers_ble.hil_trace import Capture
    from custom_components.allpowers_ble.route_attribution import ConnectedRoute

    class DelayedReconnectHA:
        origin = "https://ha.example.test"

        def __init__(self, clock):
            self.clock = clock
            self.capture = None
            self.capture_started_at = None
            self.status_recorded = False
            self.capability_calls = 0
            self.refresh_requested = False

        def hil_capabilities(self, entry_id):
            self.capability_calls += 1
            connected = self.capability_calls != 2
            generation = 4 if self.capability_calls <= 2 else 5
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": connected,
                "status_fresh": connected,
                "session_generation": generation,
                "observed_route": "active_proxy",
            }

        def request_read_only_refresh(self, button):
            from custom_components.allpowers_ble.protocol.codec import (
                encode_status_request,
            )

            assert button.entity_id == "button.station_refresh"
            assert self.capture is not None
            transaction_id = "synthetic-recovery-refresh"
            self.capture.record(
                "write_attempt",
                frame=encode_status_request(),
                direction="tx",
                session_generation=5,
                transaction_id=transaction_id,
            )
            self.capture.record(
                "write_ok", session_generation=5, transaction_id=transaction_id
            )
            self.refresh_requested = True

        def websocket(self, commands):
            command = commands[0]
            if command["type"].endswith("/start"):
                self.capture = Capture(
                    "entry-safe",
                    "operator",
                    "0123456789abcdef",
                    "recovery_reconnect",
                    "auto",
                )
                self.capture_started_at = self.clock[0]
                self.capture.record("capture_started", session_generation=5)
                self.capture.observe_route(
                    5,
                    ConnectedRoute(
                        "active_proxy",
                        "esphome",
                        "esphome_scanner_binding",
                        proxy_id="private-proxy-id",
                    ),
                )
                return [
                    {
                        "schema_version": 2,
                        "capture_id": self.capture.capture_id,
                        "ttl_seconds": 120,
                    }
                ]

            if command["type"].endswith("/fetch"):
                if (
                    not self.status_recorded
                    and self.refresh_requested
                    and self.clock[0] - self.capture_started_at >= 8
                ):
                    self.capture.record(
                        "notification_decoded",
                        session_generation=5,
                        decoded_packets=1,
                        decoded_packet_types=["StatusData"],
                        characteristic_uuid="0000fff1-0000-1000-8000-00805f9b34fb",
                        inferred_model_profile="r600",
                        session_hardware_revision="0.3",
                        discarded_frames=0,
                        discarded_bytes=0,
                    )
                    self.status_recorded = True
                return [self.capture.snapshot()]

            self.capture.stop()
            return [self.capture.snapshot()]

    clock = [100.0]
    api_fake = DelayedReconnectHA(clock)
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
        refresh_button=api.ReadOnlyRefreshButton(
            entity_id="button.station_refresh",
            unique_id="private_station_refresh",
            platform="allpowers_ble",
            device_id="private-device",
            config_entry_id="entry-safe",
        ),
    )
    output_dir = tmp_path / "guided-delayed-status"
    output_dir.mkdir(mode=0o700)
    answers = iter(("1", "1", "1", "1"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )

    result = cli._execute_recovery_suite(
        api_fake,
        SimpleNamespace(
            non_interactive=False,
            route="auto",
            guided_reconnect_required=True,
        ),
        device,
        output_dir,
        "0123456789abcdef",
    )

    stored = json.loads((output_dir / "scenarios.json").read_text())
    observation = stored["steps"][-1]
    assert result == 0
    assert api_fake.capability_calls >= 2
    assert api_fake.status_recorded is True
    assert api_fake.refresh_requested is True
    assert clock[0] - api_fake.capture_started_at >= 8
    assert observation["disconnect_observed"] is True
    assert observation["session_generation_before"] == 4
    assert observation["session_generation_after"] == 5
    assert observation["fresh_status_telemetry"] is True
    assert observation["route_verified"] is True
    assert observation["trace_complete"] is True
    assert observation["physical_outcome"] == "yes"
    assert observation["outcome"] == "pass"


def test_guided_reconnect_is_inconclusive_without_explicit_disconnect(
    monkeypatch, tmp_path, capsys
):
    from types import SimpleNamespace

    class NoObservedOutageHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.calls = 0
            self.trace_commands = []

        def hil_capabilities(self, entry_id):
            self.calls += 1
            if self.calls == 2:
                raise cli.HAAPIError("temporary unavailable")
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "session_generation": 4 if self.calls == 1 else 5,
                "observed_route": "active_proxy",
            }

        def websocket(self, commands):
            self.trace_commands.extend(commands)
            raise AssertionError("must not start recovery trace without disconnect")

    api_fake = NoObservedOutageHA()
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "no-observed-outage"
    output_dir.mkdir(mode=0o700)
    clock = [100.0]
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    answers = iter(("1", "1"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))

    result = cli._execute_recovery_suite(
        api_fake,
        SimpleNamespace(
            non_interactive=False,
            route="auto",
            guided_reconnect_required=True,
        ),
        device,
        output_dir,
        "run-no-observed-outage",
    )

    stored = json.loads((output_dir / "scenarios.json").read_text())
    action = stored["steps"][-1]
    assert result == 2
    assert action["step_id"] == "operator_action"
    assert action["outcome"] == "inconclusive"
    assert action["disconnect_observed"] is False
    assert "explicit disconnected state" in action["reason"]
    assert (
        "Inconclusive: no explicit HA disconnected snapshot" in capsys.readouterr().out
    )
    assert api_fake.trace_commands == []


def test_guided_reconnect_does_not_pass_without_restoration_confirmation(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace

    class InterruptedRouteHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.calls = 0
            self.trace_started = False

        def hil_capabilities(self, entry_id):
            self.calls += 1
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": self.calls != 2,
                "status_fresh": self.calls != 2,
                "session_generation": 4,
                "observed_route": "active_proxy",
            }

        def websocket(self, commands):
            self.trace_started = True
            raise AssertionError("must not capture before restoration is confirmed")

    api_fake = InterruptedRouteHA()
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "restoration-unconfirmed"
    output_dir.mkdir(mode=0o700)
    answers = iter(("1", "1", "0"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(cli, "sleep", lambda _: None)

    result = cli._execute_recovery_suite(
        api_fake,
        SimpleNamespace(
            non_interactive=False,
            route="auto",
            guided_reconnect_required=True,
        ),
        device,
        output_dir,
        "run-restoration-unconfirmed",
    )

    action = json.loads((output_dir / "scenarios.json").read_text())["steps"][-1]
    assert result == 2
    assert action["step_id"] == "operator_action"
    assert action["outcome"] == "inconclusive"
    assert action["disconnect_observed"] is True
    assert "restoration" in action["reason"]
    assert api_fake.trace_started is False


def test_guided_reconnect_cancellation_after_disconnect_keeps_inconclusive_checkpoint(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace

    class InterruptedRouteHA:
        origin = "https://ha.example.test"
        calls = 0

        def hil_capabilities(self, entry_id):
            self.calls += 1
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": self.calls != 2,
                "status_fresh": self.calls != 2,
                "session_generation": 4,
                "observed_route": "active_proxy",
            }

    api_fake = InterruptedRouteHA()
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "cancel-after-disconnect"
    output_dir.mkdir(mode=0o700)
    answers = iter(("1", "1"))

    def cancel_at_restore(_prompt):
        try:
            return next(answers)
        except StopIteration as ex:
            raise KeyboardInterrupt from ex

    monkeypatch.setattr("builtins.input", cancel_at_restore)
    monkeypatch.setattr(cli, "sleep", lambda _: None)

    with pytest.raises(cli.HAAPIError, match="Recovery run interrupted"):
        cli._execute_recovery_suite(
            api_fake,
            SimpleNamespace(
                non_interactive=False,
                route="auto",
                guided_reconnect_required=True,
            ),
            device,
            output_dir,
            "run-cancel-after-disconnect",
        )

    steps = json.loads((output_dir / "scenarios.json").read_text())["steps"]
    action = next(step for step in steps if step["step_id"] == "operator_action")
    assert action["outcome"] == "inconclusive"
    assert action["disconnect_observed"] is True
    assert action["operator_confirmed"] is False
    assert steps[-1] == {"step_id": "interrupted", "outcome": "inconclusive"}


def test_recovery_transient_api_failure_does_not_prove_new_ble_session(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace

    class TransientFailureHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.calls = 0
            self.trace_starts = 0

        def hil_capabilities(self, entry_id):
            self.calls += 1
            if self.calls == 2:
                raise cli.HAAPIError("transient websocket failure")
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "session_generation": 4,
            }

        def websocket(self, commands):
            if commands[0]["type"].endswith("/start"):
                self.trace_starts += 1
                return [{"schema_version": 2, "capture_id": "unexpected"}]
            raise AssertionError("same-generation API recovery must not capture")

    api_fake = TransientFailureHA()
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "transient-recovery"
    output_dir.mkdir(mode=0o700)
    clock = [100.0]
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])

    def advance(seconds):
        clock[0] += seconds

    monkeypatch.setattr(cli, "sleep", advance)
    answers = iter(("1", "1", "1"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    result = cli._execute_recovery_suite(
        api_fake,
        SimpleNamespace(non_interactive=False, route="auto"),
        device,
        output_dir,
        "run-transient",
    )

    stored = json.loads((output_dir / "scenarios.json").read_text())
    assert result == 2
    assert api_fake.trace_starts == 0
    assert stored["steps"][-1]["outcome"] == "inconclusive"
    assert stored["steps"][-1]["disconnect_observed"] is False


def test_recovery_resume_observes_only_and_does_not_repeat_operator_action(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace

    class RecoveryHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.commands = []

        def hil_capabilities(self, entry_id):
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "session_generation": 5,
            }

        def websocket(self, commands):
            self.commands.extend(commands)
            if commands[0]["type"].endswith("/start"):
                return [{"schema_version": 2, "capture_id": "capture-resumed"}]
            return [
                {
                    "schema_version": 2,
                    "observed_route": "active_proxy",
                    "complete": True,
                }
            ]

    api_fake = RecoveryHA()
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "resume"
    output_dir.mkdir(mode=0o700)
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "1")
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "_save_private_trace", lambda *args, **kwargs: None)
    fingerprint = cli._device_fingerprint("0123456789abcdef", device, api_fake.origin)
    resume_state = {
        "run_id": "0123456789abcdef",
        "scenario_id": "recovery_reconnect",
        "device_fingerprint": fingerprint,
        "steps": [
            {
                "step_id": "baseline",
                "outcome": "pass",
                "session_generation": 4,
                "observed_route": "active_proxy",
            },
            {
                "step_id": "operator_action",
                "outcome": "pass",
                "action": "route interruption and restoration",
                "operator_confirmed": True,
                "disconnect_observed": True,
                "observed_connected": False,
                "restoration_confirmed": True,
            },
        ],
    }

    result = cli._execute_recovery_suite(
        api_fake,
        SimpleNamespace(non_interactive=False, route="auto"),
        device,
        output_dir,
        "0123456789abcdef",
        resume_state,
    )

    assert result == 0
    assert len(prompts) == 1
    assert [command["type"] for command in api_fake.commands] == [
        "allpowers_ble/hil/start",
        "allpowers_ble/hil/stop",
    ]


@pytest.mark.parametrize("app_answer", ("1", "2", "3"))
def test_vendor_app_result_is_separate_from_machine_observed_ha_stability(
    monkeypatch, tmp_path, app_answer
):
    from types import SimpleNamespace

    class StableHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.commands = []
            self.calls = 0

        def hil_capabilities(self, entry_id):
            self.calls += 1
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "session_generation": 4,
            }

        def websocket(self, commands):
            self.commands.extend(commands)
            if commands[0]["type"].endswith("/start"):
                return [
                    {
                        "schema_version": 2,
                        "capture_id": "stable-capture",
                        "ttl_seconds": 120,
                    }
                ]
            return [
                {
                    "schema_version": 2,
                    "observed_route": "active_proxy",
                    "complete": True,
                    "events": [
                        {
                            "event": "notification_decoded",
                            "session_generation": 4,
                            "decoded_packet_types": ["StatusData"],
                        }
                    ],
                }
            ]

    api_fake = StableHA()
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "vendor-stable"
    output_dir.mkdir(mode=0o700)
    answers = iter(("2", "1", app_answer))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    clock = [100.0]
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "_save_private_trace", lambda *args, **kwargs: None)

    result = cli._execute_recovery_suite(
        api_fake,
        SimpleNamespace(non_interactive=False, route="auto"),
        device,
        output_dir,
        "stable-run",
    )

    stored = json.loads((output_dir / "scenarios.json").read_text())
    action = next(
        step for step in stored["steps"] if step["step_id"] == "operator_action"
    )
    observation = stored["steps"][-1]
    assert result == (2 if app_answer == "3" else 0)
    assert (
        action["operator_app_result"]
        == (
            {"1": "could_not_connect", "2": "connected", "3": "unable_or_unwilling"}[
                app_answer
            ]
        )
    )
    assert observation["ha_observation"] == (
        "inconclusive" if app_answer == "3" else "ha_stable"
    )
    assert observation["fresh_status_telemetry"] is True
    assert observation["outcome"] == ("inconclusive" if app_answer == "3" else "pass")


@pytest.mark.parametrize(
    ("status_delay", "trace_disconnect"), ((20, False), (None, False), (20, True))
)
def test_vendor_app_waits_for_fresh_status_with_real_v2_trace_validation(
    monkeypatch, tmp_path, status_delay, trace_disconnect
):
    from types import SimpleNamespace

    from custom_components.allpowers_ble.hil_trace import Capture
    from custom_components.allpowers_ble.route_attribution import ConnectedRoute

    class DelayedStatusHA:
        origin = "https://ha.example.test"

        def __init__(self, clock):
            self.clock = clock
            self.capture = None
            self.capture_started_at = None
            self.status_recorded = False

        def hil_capabilities(self, entry_id):
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "session_generation": 4,
            }

        def websocket(self, commands):
            command = commands[0]
            if command["type"].endswith("/start"):
                self.capture = Capture(
                    "entry-safe",
                    "operator",
                    "0123456789abcdef",
                    "recovery_reconnect",
                    "auto",
                )
                self.capture_started_at = self.clock[0]
                self.capture.record("capture_started", session_generation=4)
                self.capture.observe_route(
                    4,
                    ConnectedRoute(
                        "active_proxy",
                        "esphome",
                        "esphome_scanner_binding",
                        proxy_id="private-proxy-id",
                    ),
                )
                if trace_disconnect:
                    self.capture.record("disconnect", session_generation=4)
                return [
                    {
                        "schema_version": 2,
                        "capture_id": self.capture.capture_id,
                        "ttl_seconds": 120,
                    }
                ]

            if command["type"].endswith("/fetch"):
                if (
                    status_delay is not None
                    and not self.status_recorded
                    and self.clock[0] - self.capture_started_at >= status_delay
                ):
                    self.capture.record(
                        "notification_decoded",
                        session_generation=4,
                        decoded_packets=1,
                        decoded_packet_types=["StatusData"],
                        characteristic_uuid="0000fff1-0000-1000-8000-00805f9b34fb",
                        inferred_model_profile="r600",
                        session_hardware_revision="0.3",
                        discarded_frames=0,
                        discarded_bytes=0,
                    )
                    self.status_recorded = True
                return [self.capture.snapshot()]

            self.capture.record("capture_stopped", session_generation=4)
            self.capture.stop()
            return [self.capture.snapshot()]

    clock = [100.0]
    api_fake = DelayedStatusHA(clock)
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / f"delayed-status-{status_delay}"
    output_dir.mkdir(mode=0o700)
    answers = iter(("2", "1", "1"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )

    result = cli._execute_recovery_suite(
        api_fake,
        SimpleNamespace(non_interactive=False, route="auto"),
        device,
        output_dir,
        "0123456789abcdef",
    )

    stored = json.loads((output_dir / "scenarios.json").read_text())
    observation = stored["steps"][-1]
    assert api_fake.capture_started_at is not None
    assert api_fake.clock[0] - api_fake.capture_started_at >= (status_delay or 119)
    evidence_is_complete = status_delay is not None and not trace_disconnect
    assert result == (0 if evidence_is_complete else 2)
    assert observation["trace_complete"] is True
    assert observation["fresh_status_telemetry"] is (status_delay is not None)
    assert observation["ha_observation"] == (
        "ha_stable" if evidence_is_complete else "inconclusive"
    )
    assert observation["outcome"] == (
        "pass" if evidence_is_complete else "inconclusive"
    )


@pytest.mark.parametrize(
    ("observed_route", "complete", "packet_types"),
    (
        ("active_proxy", True, ["SettingsData"]),
        ("unverified", True, ["StatusData"]),
        ("active_proxy", False, ["StatusData"]),
    ),
)
def test_vendor_app_stability_is_inconclusive_without_complete_fresh_route_evidence(
    monkeypatch, tmp_path, observed_route, complete, packet_types
):
    from types import SimpleNamespace

    class StableWithoutTelemetry:
        origin = "https://ha.example.test"

        def hil_capabilities(self, entry_id):
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "session_generation": 4,
            }

        def websocket(self, commands):
            if commands[0]["type"].endswith("/start"):
                return [
                    {"schema_version": 2, "capture_id": "no-status", "ttl_seconds": 120}
                ]
            return [
                {
                    "schema_version": 2,
                    "observed_route": observed_route,
                    "complete": complete,
                    "events": [
                        {
                            "event": "notification_decoded",
                            "session_generation": 4,
                            "decoded_packet_types": packet_types,
                        }
                    ],
                }
            ]

    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "vendor-stale"
    output_dir.mkdir(mode=0o700)
    answers = iter(("2", "1", "1"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    clock = [100.0]
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "_save_private_trace", lambda *args, **kwargs: None)

    result = cli._execute_recovery_suite(
        StableWithoutTelemetry(),
        SimpleNamespace(non_interactive=False, route="auto"),
        device,
        output_dir,
        "stale-run",
    )
    stored = json.loads((output_dir / "scenarios.json").read_text())
    assert result == 2
    observation = stored["steps"][-1]
    assert observation["operator_app_result"] == "could_not_connect"
    assert observation["outcome"] == "inconclusive"
    assert observation["ha_observation"] == "inconclusive"
    if packet_types == ["SettingsData"]:
        assert observation["fresh_status_telemetry"] is False
    if observed_route == "unverified":
        assert observation["route_verified"] is False
    if not complete:
        assert observation["trace_complete"] is False


def test_vendor_app_observed_disconnect_requires_and_records_new_session(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace

    class RecoveredHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.snapshots = iter(
                (
                    (True, 3),  # baseline
                    (False, 3),  # observed disconnect
                    (True, 4),  # new session
                )
            )

        def hil_capabilities(self, entry_id):
            connected, generation = next(self.snapshots)
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": connected,
                "status_fresh": connected,
                "session_generation": generation,
            }

        def websocket(self, commands):
            if commands[0]["type"].endswith("/start"):
                return [
                    {
                        "schema_version": 2,
                        "capture_id": "recovered-capture",
                        "ttl_seconds": 120,
                    }
                ]
            return [
                {
                    "schema_version": 2,
                    "observed_route": "active_proxy",
                    "complete": True,
                    "events": [
                        {
                            "event": "notification_decoded",
                            "session_generation": 4,
                            "decoded_packet_types": ["StatusData"],
                        }
                    ],
                }
            ]

    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "vendor-recovered"
    output_dir.mkdir(mode=0o700)
    answers = iter(("2", "1", "1"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(cli, "sleep", lambda _: None)
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "_save_private_trace", lambda *args, **kwargs: None)

    result = cli._execute_recovery_suite(
        RecoveredHA(),
        SimpleNamespace(non_interactive=False, route="auto"),
        device,
        output_dir,
        "recovered-run",
    )
    stored = json.loads((output_dir / "scenarios.json").read_text())
    observation = stored["steps"][-1]
    assert result == 0
    assert observation["disconnect_observed"] is True
    assert observation["ha_observation"] == "ha_recovered"
    assert observation["session_generation_before"] == 3
    assert observation["session_generation_after"] == 4
    assert observation["outcome"] == "pass"


def test_vendor_app_resume_gap_cannot_be_classified_as_ha_stable(monkeypatch, tmp_path):
    from types import SimpleNamespace

    class ResumedHA:
        origin = "https://ha.example.test"

        def hil_capabilities(self, entry_id):
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "session_generation": 4,
            }

        def websocket(self, commands):
            if commands[0]["type"].endswith("/start"):
                return [
                    {
                        "schema_version": 2,
                        "capture_id": "resumed-capture",
                        "ttl_seconds": 120,
                    }
                ]
            return [
                {
                    "schema_version": 2,
                    "observed_route": "active_proxy",
                    "complete": True,
                    "events": [
                        {
                            "event": "notification_decoded",
                            "session_generation": 4,
                            "decoded_packet_types": ["StatusData"],
                        }
                    ],
                }
            ]

    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "vendor-resumed"
    output_dir.mkdir(mode=0o700)
    fingerprint = cli._device_fingerprint(
        "resume-run", device, "https://ha.example.test", "auto"
    )
    resume_state = {
        "run_id": "resume-run",
        "scenario_id": "recovery_reconnect",
        "device_fingerprint": fingerprint,
        "steps": [
            {"step_id": "baseline", "outcome": "pass", "session_generation": 4},
            {
                "step_id": "operator_action",
                "outcome": "pass",
                "action": "vendor-app contention",
                "operator_confirmed": True,
                "operator_app_result": "connected",
            },
        ],
    }
    clock = [100.0]
    monkeypatch.setattr(cli, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        cli, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    monkeypatch.setattr(cli, "_validate_trace_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "_save_private_trace", lambda *args, **kwargs: None)

    result = cli._execute_recovery_suite(
        ResumedHA(),
        SimpleNamespace(non_interactive=False, route="auto"),
        device,
        output_dir,
        "resume-run",
        resume_state,
    )
    stored = json.loads((output_dir / "scenarios.json").read_text())
    observation = stored["steps"][-1]
    assert result == 2
    assert observation["ha_observation"] == "inconclusive"
    assert observation["outcome"] == "inconclusive"


def test_device_fingerprint_is_run_and_server_scoped():
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        config_entry_id="entry-safe",
    )
    same = cli._device_fingerprint("0123456789abcdef", device, "https://ha.example")
    assert same == cli._device_fingerprint(
        "0123456789abcdef", device, "https://ha.example"
    )
    assert same != cli._device_fingerprint(
        "fedcba9876543210", device, "https://ha.example"
    )
    assert same != cli._device_fingerprint(
        "0123456789abcdef", device, "https://other.example"
    )
    assert same != cli._device_fingerprint(
        "0123456789abcdef", device, "https://ha.example", "active_proxy"
    )


def test_soak_requires_a_verified_normalized_telemetry_value():
    assert cli._has_verified_telemetry(
        {"battery": {"value": 89, "source": "ha_rest_entity_state", "verified": True}}
    )
    assert not cli._has_verified_telemetry(
        {"battery": {"value": None, "source": "unavailable", "verified": False}}
    )
    assert not cli._has_verified_telemetry({"battery": 89})
    non_measurements = {
        key: {"value": value, "source": "ha_rest_entity_state", "verified": True}
        for key, value in {
            "connected": "on",
            "telemetry_available": "on",
            "hardware_version": "0.3",
            "firmware_version": "0.2",
        }.items()
    }
    assert not cli._has_verified_telemetry(non_measurements)
    assert not cli._has_verified_telemetry(
        {"battery": {"value": True, "source": "ha_rest_entity_state", "verified": True}}
    )


@pytest.mark.parametrize(
    "failure",
    [
        "changed_state",
        "capabilities",
        "control_state",
        "feature_denied",
        "feature_absent",
        "feature_not_ready",
    ],
)
def test_output_suite_rechecks_pre_state_after_authorization(
    monkeypatch, tmp_path, failure
):
    from types import SimpleNamespace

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

    class HA:
        origin = "https://ha.example.test"
        state = "off"
        actions = []
        commands = []
        capability_calls = 0
        control_calls = 0

        def hil_capabilities(self, _entry):
            self.capability_calls += 1
            if failure == "capabilities" and self.capability_calls > 1:
                raise cli.HAAPIError("capability snapshot unavailable")
            result = {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "pending_transaction": False,
                "status_fresh": True,
                "session_generation": 3,
                "capabilities": {"write_output_controls": True},
            }
            if failure.startswith("feature_"):
                authorized = self.capability_calls == 1
                result.update(
                    {
                        "schema_version": 2,
                        "features": {
                            "ac_output": {
                                "production_authorized": authorized
                                if failure == "feature_denied"
                                else True,
                                "physical_presence": "absent"
                                if failure == "feature_absent"
                                and self.capability_calls > 1
                                else "present",
                                "candidate_hil_eligible": False,
                                "runtime_ready": (
                                    False
                                    if failure == "feature_not_ready"
                                    and self.capability_calls > 1
                                    else True
                                ),
                            }
                        },
                    }
                )
            return result

        def control_state(self, _key, _entity):
            self.control_calls += 1
            if failure == "control_state" and self.control_calls > 1:
                raise cli.HAAPIError("control state unavailable")
            return {"available": True, "state": self.state}

        def call_control(self, *_args):
            self.actions.append(_args)

        def websocket(self, commands):
            command = commands[0]
            self.commands.append(command["type"])
            if command["type"].endswith("/start"):
                return [{"schema_version": 2, "capture_id": "capture"}]
            return [{}]

    api = HA()
    output_dir = tmp_path / "run"
    output_dir.mkdir(mode=0o700)

    def authorize(_prompt):
        if failure == "changed_state":
            api.state = "on"  # Simulate another HA actor changing it at the prompt.
        return "1"

    monkeypatch.setattr(cli, "input", authorize, raising=False)
    result = cli._execute_output_suite(
        api,
        SimpleNamespace(
            non_interactive=False, route="auto", scenario_id="output_ac_cycle"
        ),
        device,
        {},
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    assert result == 2
    assert api.actions == []
    assert api.commands == ["allpowers_ble/hil/start", "allpowers_ble/hil/stop"]
    assert checkpoint["steps"][0]["outcome"] == "inconclusive"
    assert "pre-write recheck" in checkpoint["steps"][0]["reason"]


def test_soak_without_numeric_measurements_cannot_start_a_passing_segment(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace

    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )

    class SoakHA:
        origin = "https://ha.example.test"

        def hil_capabilities(self, _entry):
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 1,
                "model": "R600",
                "profile": "r600-hw-0.3",
                "settings_options": {
                    "keepalive_enabled": True,
                    "keepalive_interval_seconds": 540,
                    "stale_timeout_seconds": 600,
                },
                "capabilities": {"write_settings_keepalive": True},
            }

    def interrupt_sleep(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "monotonic", lambda: 100.0)
    monkeypatch.setattr(cli, "sleep", interrupt_sleep)
    monkeypatch.setattr(
        cli,
        "read_only_sample",
        lambda *_: {
            key: {"value": value, "source": "ha_rest_entity_state", "verified": True}
            for key, value in {
                "connected": "on",
                "telemetry_available": "on",
                "hardware_version": "0.3",
                "firmware_version": "0.2",
            }.items()
        },
    )
    output_dir = tmp_path / "soak-non-measurements"
    output_dir.mkdir(mode=0o700)

    result = cli._execute_soak_suite(
        SoakHA(),
        SimpleNamespace(route="auto"),
        device,
        output_dir,
        "0123456789abcdef",
    )

    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    sample_lines = (output_dir / "soak_samples_001.jsonl").read_text().splitlines()
    assert result == 2
    assert checkpoint["steps"] == []
    assert json.loads(sample_lines[-1])["event"] == "sample_gap"


class _SoakObserverStarted(Exception):
    """Stop gate tests at the first point where soak observation would begin."""


def _soak_gate_services(prompt):
    from types import SimpleNamespace

    def start_observer():
        raise _SoakObserverStarted

    scenario = SimpleNamespace(
        id="soak_24h_observation",
        parameters={"duration_seconds": 86_400, "trace_interval_seconds": 3_600},
    )
    return SimpleNamespace(
        load_scenarios=lambda: [scenario],
        device_fingerprint=lambda *_: "private-test-fingerprint",
        write_scenario_progress=lambda *_: None,
        monotonic=start_observer,
        prompt=prompt,
    )


def _soak_gate_snapshot(*, enabled, supported=True, include_settings=True):
    snapshot = {
        "verified": True,
        "identity_conflicted": False,
        "connected": True,
        "status_fresh": True,
        "session_generation": 1,
        "capabilities": {"write_settings_keepalive": supported},
    }
    if include_settings:
        snapshot["settings_options"] = {
            "keepalive_enabled": enabled,
            "keepalive_interval_seconds": 540,
            "stale_timeout_seconds": 600,
        }
    return snapshot


def _run_soak_gate(api_fake, services, tmp_path, *, non_interactive, allow=False):
    from types import SimpleNamespace

    from scripts.hil.soak import _execute_soak_suite

    device = SimpleNamespace(config_entry_id="entry-safe", entry_state="loaded")
    return _execute_soak_suite(
        api_fake,
        SimpleNamespace(
            route="auto",
            non_interactive=non_interactive,
            allow_keepalive_disabled=allow,
        ),
        device,
        tmp_path,
        "0123456789abcdef",
        services,
    )


def test_soak_keepalive_gate_blocks_noninteractive_without_override(tmp_path, capsys):
    class FakeHA:
        origin = "https://ha.example.test"
        websocket_calls = []

        def hil_capabilities(self, _entry):
            return _soak_gate_snapshot(enabled=False)

        def websocket(self, commands):
            self.websocket_calls.extend(commands)
            return []

    api_fake = FakeHA()
    samples = []
    services = _soak_gate_services(prompt=lambda _question: "")
    services.read_only_sample = lambda *_: samples.append("sample") or {}

    result = _run_soak_gate(api_fake, services, tmp_path, non_interactive=True)

    assert result == 2
    assert "Enable settings keepalive" in capsys.readouterr().out
    assert samples == []
    assert api_fake.websocket_calls == []


def test_soak_keepalive_gate_rereads_after_interactive_enable(tmp_path):
    class FakeHA:
        origin = "https://ha.example.test"
        websocket_calls = []

        def __init__(self):
            self.snapshots = [
                _soak_gate_snapshot(enabled=False),
                _soak_gate_snapshot(enabled=True),
            ]
            self.capability_reads = 0

        def hil_capabilities(self, _entry):
            self.capability_reads += 1
            return self.snapshots.pop(0)

        def websocket(self, commands):
            self.websocket_calls.extend(commands)
            return []

    api_fake = FakeHA()
    prompts = []
    services = _soak_gate_services(
        prompt=lambda question: prompts.append(question) or ""
    )

    with pytest.raises(_SoakObserverStarted):
        _run_soak_gate(api_fake, services, tmp_path, non_interactive=False)

    assert api_fake.capability_reads == 2
    assert len(prompts) == 1
    assert api_fake.websocket_calls == []


def test_soak_keepalive_override_starts_with_warning_and_no_writes(tmp_path, capsys):
    class FakeHA:
        origin = "https://ha.example.test"
        websocket_calls = []

        def hil_capabilities(self, _entry):
            return _soak_gate_snapshot(enabled=False)

        def websocket(self, commands):
            self.websocket_calls.extend(commands)
            return []

    api_fake = FakeHA()
    services = _soak_gate_services(prompt=lambda _question: "")

    with pytest.raises(_SoakObserverStarted):
        _run_soak_gate(
            api_fake,
            services,
            tmp_path,
            non_interactive=True,
            allow=True,
        )

    assert "explicit override" in capsys.readouterr().out
    assert api_fake.websocket_calls == []


@pytest.mark.parametrize(
    ("include_settings", "supported"),
    [(False, True), (True, False)],
)
def test_soak_keepalive_override_still_requires_verified_supported_option(
    tmp_path, include_settings, supported
):
    class FakeHA:
        origin = "https://ha.example.test"
        websocket_calls = []

        def hil_capabilities(self, _entry):
            return _soak_gate_snapshot(
                enabled=False,
                supported=supported,
                include_settings=include_settings,
            )

        def websocket(self, commands):
            self.websocket_calls.extend(commands)
            return []

    api_fake = FakeHA()
    services = _soak_gate_services(prompt=lambda _question: "")

    result = _run_soak_gate(
        api_fake,
        services,
        tmp_path,
        non_interactive=True,
        allow=True,
    )

    assert result == 2
    assert api_fake.websocket_calls == []


@pytest.mark.parametrize(
    ("suite", "mode", "expected_outcome"),
    [
        ("soak-24h", "steady", "pass"),
        ("stability-short", "steady", "pass"),
        ("stability-short", "mixed_routes", "inconclusive"),
        ("stability-short", "trace_incomplete", "inconclusive"),
        ("stability-short", "missing_telemetry", "inconclusive"),
        ("stability-short", "cached_notifications", "inconclusive"),
        ("stability-short", "marker_loss", "pass"),
        ("stability-short", "cutoff", "inconclusive"),
        ("stability-short", "session_change", "inconclusive"),
        ("stability-short", "repeated_cutoff", "inconclusive"),
        ("stability-short", "interrupted", "inconclusive"),
        ("stability-short", "overlong_gap", "inconclusive"),
        ("stability-short", "clock_jump", "inconclusive"),
        ("stability-short", "storage_cap", "inconclusive"),
        ("stability-short", "recovering_gap", "pass"),
        ("stability-short", "resumed", "pass"),
    ],
)
def test_soak_fake_clock_preserves_scope_and_fails_closed(
    monkeypatch, tmp_path, suite, mode, expected_outcome
):
    from datetime import UTC, datetime, timedelta
    import os
    from types import SimpleNamespace

    from scripts.hil.discovery import Device

    class FakeClock:
        value = 10_000.0
        overlong_gap_injected = False

        def monotonic(self):
            return self.value

        def sleep(self, seconds):
            self.value += seconds
            if (
                mode in {"overlong_gap", "recovering_gap"}
                and not self.overlong_gap_injected
            ):
                self.value += 700 if mode == "overlong_gap" else 120
                self.overlong_gap_injected = True
            if mode == "interrupted" and self.value - 10_000 >= 600:
                raise KeyboardInterrupt

    class FakeDateTime:
        @staticmethod
        def now(tz=UTC):
            base = datetime(2026, 1, 1, tzinfo=tz)
            elapsed = clock.value - 10_000.0
            if mode == "clock_jump" and elapsed >= 600:
                elapsed += 1200
            return base + timedelta(seconds=elapsed)

    clock = FakeClock()

    class SoakHA:
        origin = "https://ha.example.test"

        def __init__(self):
            self.capture = 0
            self.commands = []

        def hil_capabilities(self, entry_id):
            elapsed = clock.value - 10_000
            connected = not (
                (mode == "cutoff" and elapsed >= 600)
                or (
                    mode == "repeated_cutoff"
                    and (600 <= elapsed < 900 or 1500 <= elapsed < 2400)
                )
            )
            status_fresh = connected and not (
                mode == "cached_notifications" and elapsed >= 600
            )
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": connected,
                "status_fresh": status_fresh,
                "settings_fresh": True,
                "session_generation": 2
                if mode == "session_change" and elapsed >= 900
                else 1,
                "status_notification_count": (
                    None
                    if mode == "marker_loss" and elapsed >= 600
                    else 12
                    if mode == "cached_notifications"
                    else int(
                        (
                            elapsed - 900
                            if mode == "session_change" and elapsed >= 900
                            else elapsed
                        )
                        // 60
                    )
                ),
                "model": "R600",
                "profile": "r600-hw-0.3",
                "settings_options": {
                    "keepalive_enabled": True,
                    "keepalive_interval_seconds": 540,
                    "stale_timeout_seconds": 600,
                },
                "capabilities": {"write_settings_keepalive": True},
            }

        def websocket(self, commands):
            command = commands[0]
            self.commands.append(command["type"])
            if command["type"].endswith("/start"):
                self.capture += 1
                return [
                    {
                        "schema_version": 2,
                        "capture_id": f"capture-{self.capture}",
                        "ttl_seconds": 30,
                    }
                ]
            if mode == "trace_incomplete":
                route = "unverified"
                events = []
                route_observations = []
                dropped_events = 1
                complete = False
            else:
                route = (
                    "active_proxy"
                    if mode == "mixed_routes" and self.capture % 2 == 0
                    else "local_adapter"
                )
                utc = datetime(2026, 1, 1, tzinfo=UTC).isoformat()
                proof = (
                    {
                        "backend_kind": "bluez",
                        "evidence": "bluez_device_path",
                        "adapter_id": "hci0",
                    }
                    if route == "local_adapter"
                    else {
                        "backend_kind": "esphome",
                        "evidence": "esphome_scanner_binding",
                        "proxy_id": "proxy-test",
                    }
                )
                observation = {
                    "session_generation": 2
                    if mode == "session_change" and clock.value - 10_000 >= 900
                    else 1,
                    "seq": 1,
                    "utc": utc,
                    "elapsed_ms": 1,
                    "observed_route": route,
                    **proof,
                }
                events = [
                    {
                        "schema_version": 2,
                        "seq": 1,
                        "utc": utc,
                        "elapsed_ms": 1,
                        "run_id": "0123456789abcdef",
                        "scenario_id": (
                            "short_stability_observation"
                            if suite == "stability-short"
                            else "soak_24h_observation"
                        ),
                        "event": "route_observed",
                        "session_generation": 2
                        if mode == "session_change" and clock.value - 10_000 >= 900
                        else 1,
                        "layer": "gatt_api",
                        "observed_route": route,
                        **proof,
                    }
                ]
                route_observations = [observation]
                dropped_events = 0
                complete = True
            return [
                {
                    "schema_version": 2,
                    "capture_scope": "runtime_entry",
                    "capture_id": command["capture_id"],
                    "run_id": "0123456789abcdef",
                    "scenario_id": (
                        "short_stability_observation"
                        if suite == "stability-short"
                        else "soak_24h_observation"
                    ),
                    "requested_route": "auto",
                    "qualification_allowed": False,
                    "observed_route": route,
                    "capture_layer": "gatt_api_not_rf",
                    "private_raw_bytes": True,
                    "closed": True,
                    "expired": False,
                    "complete": complete,
                    "termination_reason": "requested_stop",
                    "event_count": len(events),
                    "frame_count": 0,
                    "dropped_events": dropped_events,
                    "dropped_frames": 0,
                    "has_gatt_frames": False,
                    "events": events,
                    "frames": [],
                    "route_observations": route_observations,
                }
            ]

    duration = 1800 if suite == "stability-short" else 86400
    minimum_samples = 31 if suite == "stability-short" else 289
    minimum_traces = 6 if suite == "stability-short" else 24
    api_fake = SoakHA()
    device = Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        entry_state="loaded",
        config_entry_id="entry-safe",
    )
    output_dir = tmp_path / "soak"
    output_dir.mkdir(mode=0o700)
    monkeypatch.setattr(cli, "monotonic", clock.monotonic)
    monkeypatch.setattr(cli, "sleep", clock.sleep)
    monkeypatch.setattr(cli, "datetime", FakeDateTime)
    monkeypatch.setattr(
        cli,
        "read_only_sample",
        lambda *_: (
            {}
            if mode == "missing_telemetry"
            else {
                "battery": {
                    "value": 89,
                    "source": "ha_rest_entity_state",
                    "verified": True,
                }
            }
        ),
    )

    def save_trace(trace_dir, trace):
        fd = os.open(
            trace_dir / "trace.json", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
        )
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"observed_route": trace["observed_route"]}, stream)

    monkeypatch.setattr(cli, "_save_private_trace", save_trace)

    resume_state = None
    if mode == "resumed":
        resume_state = {
            "steps": [
                {
                    "step_id": "soak_segment",
                    "segment": 1,
                    "outcome": "inconclusive",
                    "trace_count": 1,
                    "sample_file_index": 1,
                    "measured_seconds": 600.0,
                }
            ]
        }
    if mode == "storage_cap":
        load_scenarios = cli.load_scenarios

        def load_capped_scenarios():
            scenarios = load_scenarios()
            for scenario in scenarios:
                if scenario.id == "short_stability_observation":
                    scenario.parameters["max_bytes"] = 4096
            return scenarios

        monkeypatch.setattr(cli, "load_scenarios", load_capped_scenarios)

    result = cli._execute_soak_suite(
        api_fake,
        SimpleNamespace(route="auto", suite=suite),
        device,
        output_dir,
        "0123456789abcdef",
        resume_state,
    )

    assert result == (0 if expected_outcome == "pass" else 2)
    checkpoint = json.loads((output_dir / "checkpoint.json").read_text())
    if suite == "stability-short":
        assert checkpoint["scenario_id"] == "short_stability_observation"
    else:
        assert checkpoint["scenario_id"] == "soak_24h_observation"
    assert checkpoint["steps"][-1]["outcome"] == expected_outcome
    if mode in {"steady", "mixed_routes"}:
        segment = checkpoint["steps"][-1]
        assert segment["measured_seconds"] >= duration
        assert segment["sample_count"] >= minimum_samples
        assert segment["trace_count"] >= minimum_traces
    if mode == "mixed_routes":
        assert checkpoint["steps"][-1]["route"] == "mixed"
    if suite == "stability-short" and mode == "steady":
        segment = checkpoint["steps"][-1]
        assert segment["status_notifications_observed"] == 30
        sample_rows = []
        for sample_path in sorted(output_dir.glob("stability_samples_*.jsonl")):
            sample_rows.extend(
                json.loads(line)
                for line in sample_path.read_text(encoding="utf-8").splitlines()
                if json.loads(line).get("event") == "sample"
            )
        deltas = [
            row["status_notifications_since_previous_poll"] for row in sample_rows
        ]
        assert sum(deltas) == segment["status_notifications_observed"]
        assert any(delta > 0 for delta in deltas)
    if mode == "cutoff":
        assert all(step["outcome"] != "fail" for step in checkpoint["steps"])
        assert any(
            step.get("disconnect_observed") is True for step in checkpoint["steps"]
        )
        cutoff_segment = next(
            step for step in checkpoint["steps"] if step.get("disconnect_observed")
        )
        assert cutoff_segment["sample_count"] > 0
        assert cutoff_segment["trace_count"] > 0
        assert "station_cutoff_observed" not in cutoff_segment
    if mode == "session_change":
        segments = [
            step for step in checkpoint["steps"] if step["step_id"] == "soak_segment"
        ]
        assert len(segments) == 2
        assert segments[0]["reason"] == "GATT session generation changed"
        assert segments[0]["sample_count"] < minimum_samples
        assert segments[0]["measured_seconds"] < duration
        assert segments[0]["trace_count"] < minimum_traces
        assert segments[1]["sample_count"] < minimum_samples
        assert segments[1]["measured_seconds"] < duration
        assert segments[1]["trace_count"] < minimum_traces
        assert segments[1]["last_session_generation"] == 2
        assert segments[0]["status_notifications_observed"] == 14
        sample_rows = []
        for sample_path in sorted(output_dir.glob("stability_samples_*.jsonl")):
            sample_rows.extend(
                json.loads(line)
                for line in sample_path.read_text(encoding="utf-8").splitlines()
                if json.loads(line).get("event") == "sample"
            )
        first_generation_deltas = [
            row["status_notifications_since_previous_poll"]
            for row in sample_rows
            if row["session_generation"] == 1
        ]
        second_generation_deltas = [
            row["status_notifications_since_previous_poll"]
            for row in sample_rows
            if row["session_generation"] == 2
        ]
        assert sum(first_generation_deltas) == 14
        assert second_generation_deltas[0] is None
        assert (
            sum(delta for delta in second_generation_deltas if delta is not None)
            == (segments[1]["status_notifications_observed"])
        )
        assert segments[1]["status_notifications_observed"] > 0
        assert all(delta in {0, 1} for delta in first_generation_deltas)
        assert all(delta in {None, 0, 1} for delta in second_generation_deltas)
    if mode == "cached_notifications":
        segment = next(
            step for step in checkpoint["steps"] if step.get("sample_count", 0) > 0
        )
        assert segment["fresh_status_sample_count"] > 0
        assert segment["status_notification_marker_available"] is True
        assert segment["status_notifications_observed"] == 0
        sample_rows = []
        for sample_path in sorted(output_dir.glob("stability_samples_*.jsonl")):
            sample_rows.extend(
                json.loads(line)
                for line in sample_path.read_text(encoding="utf-8").splitlines()
                if json.loads(line).get("event") == "sample"
            )
        assert len(sample_rows) > 1
        assert all(row["status_fresh"] is True for row in sample_rows)
        assert all(row["status_notification_count"] == 12 for row in sample_rows)
        assert all(
            row["status_notifications_since_previous_poll"] == 0 for row in sample_rows
        )
        from scripts.hil.evidence import _public_observation

        public = _public_observation(checkpoint["scenario_id"], segment)
        assert public["observation"]["status_notification_marker_available"] is True
        assert public["observation"]["status_notifications_observed"] == 0
    if mode == "marker_loss":
        segment = checkpoint["steps"][-1]
        sample_rows = []
        for sample_path in sorted(output_dir.glob("stability_samples_*.jsonl")):
            sample_rows.extend(
                json.loads(line)
                for line in sample_path.read_text(encoding="utf-8").splitlines()
                if json.loads(line).get("event") == "sample"
            )
        lost_marker_rows = [
            row for row in sample_rows if row["status_notification_count"] is None
        ]
        assert lost_marker_rows
        assert all(
            row["status_notifications_since_previous_poll"] is None
            for row in lost_marker_rows
        )
        assert segment["status_notification_marker_available"] is False
        assert segment["status_notifications_observed"] is None
        from scripts.hil.evidence import _public_observation

        public = _public_observation(checkpoint["scenario_id"], segment)
        assert public["observation"]["status_notification_marker_available"] is False
        assert "status_notifications_observed" not in public["observation"]
    if mode in {"cutoff", "repeated_cutoff", "missing_telemetry"}:
        terminal = checkpoint["steps"][-1]
        assert terminal["measured_seconds"] == 0
        assert terminal["sample_count"] == 0
        assert terminal["fresh_status_sample_count"] == 0
        assert terminal["trace_count"] == 0
        from scripts.hil.evidence import _public_observation

        public = _public_observation(checkpoint["scenario_id"], terminal)
        assert public["actual"] == "inconclusive"
        assert public["observation"]["measured_seconds"] == 0
        assert public["observation"]["sample_count"] == 0
    if mode == "repeated_cutoff":
        assert len(checkpoint["steps"]) >= 3
    if mode == "overlong_gap":
        assert any(
            step.get("maximum_gap_seconds", 0) > 120 for step in checkpoint["steps"]
        )
    if mode == "recovering_gap":
        segments = [
            step for step in checkpoint["steps"] if step["step_id"] == "soak_segment"
        ]
        assert len(segments) == 2
        assert segments[0]["outcome"] == "inconclusive"
        assert segments[1]["outcome"] == "pass"
        assert segments[1]["measured_seconds"] >= duration
        assert segments[1]["trace_count"] >= minimum_traces
        assert segments[1]["maximum_gap_seconds"] <= 120
    if mode == "clock_jump":
        assert any(
            step.get("clock_discontinuities", 0) > 0 for step in checkpoint["steps"]
        )
    if mode == "storage_cap":
        assert checkpoint["steps"][-1]["data_limit_hit"] is True
    if mode == "resumed":
        assert len(checkpoint["steps"]) == 2
        assert checkpoint["steps"][0]["restart_discontinuity"] is True
        assert checkpoint["steps"][0]["outcome"] == "inconclusive"
        assert checkpoint["steps"][1]["segment"] == 2
        assert checkpoint["steps"][1]["outcome"] == "pass"
    assert len(api_fake.commands) % 2 == 0
    assert all(
        command in {"allpowers_ble/hil/start", "allpowers_ble/hil/stop"}
        for command in api_fake.commands
    )
    if mode in {"steady", "mixed_routes", "cutoff", "repeated_cutoff"}:
        sample_prefix = "stability" if suite == "stability-short" else "soak"
        assert (output_dir / f"{sample_prefix}_samples_001.jsonl").exists()


def test_scenario_control_eligibility_requires_fresh_authoritative_capabilities():
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        control_entities={
            "ac_output": "switch.renamed_ac",
            "eco_mode": "switch.renamed_eco",
            "car_charger": "switch.renamed_car",
        },
    )

    class Controls:
        @staticmethod
        def control_state(key, entity_id):
            return {"available": True, "state": "off", "options": []}

    capabilities = {
        "connected": True,
        "pending_transaction": False,
        "status_fresh": True,
        "settings_fresh": False,
        "capabilities": {
            "write_output_controls": True,
            "write_settings_controls": True,
            "car_charger_enabled": False,
        },
    }

    result = cli._scenario_controls(Controls(), device, capabilities)

    assert result["ac_output"]["eligible"] is True
    assert result["eco_mode"]["eligible"] is False
    assert result["car_charger"]["eligible"] is False
    assert result["car_charger"]["availability_verified"] is True
    assert result["dc_output"]["available"] is False


def test_scenario_control_read_failure_is_not_verified_unavailability():
    from scripts.hil.guided import build_tier_plan

    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        control_entities={"car_charger": "switch.car_charger"},
    )

    class FailedControlRead:
        @staticmethod
        def control_state(_key, _entity_id):
            raise api.HAAPIError("Home Assistant read failed")

    capabilities = {
        "schema_version": 2,
        "verified": True,
        "identity_conflicted": False,
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "pending_transaction": False,
        "session_generation": 1,
        "capabilities": {"car_charger_enabled": False},
        "features": {"car_charger": {"physical_presence": "unknown"}},
    }

    result = cli._scenario_controls(FailedControlRead(), device, capabilities)

    assert result["car_charger"]["available"] is False
    assert result["car_charger"]["availability_verified"] is False
    plan = build_tier_plan("gold", capabilities, result, observed_route="active_proxy")
    exclusion = next(
        step for step in plan["steps"] if step["id"] == "car_charger_reversal"
    )
    assert exclusion["action"] == "write"
    assert exclusion["eligibility"] == "blocked"


def test_ambiguous_car_charger_registry_does_not_qualify_as_unavailable(
    allpowers_registry,
):
    from scripts.hil.guided import build_tier_plan

    entities, devices, entries = allpowers_registry
    car_entities = [
        {
            "device_id": "secret-device-id-012345",
            "platform": "allpowers_ble",
            "entity_id": entity_id,
            "unique_id": "AA:BB:CC:DD:EE:FF_car_charger",
            "config_entry_id": "secret-entry-1",
            "disabled_by": None,
        }
        for entity_id in ("switch.car_charger", "switch.car_charger_duplicate")
    ]
    (device,) = discovery.find_devices(entities + car_entities, devices, entries)
    assert device.control_entities.get("car_charger") is None
    assert device.ambiguous_controls == {"car_charger"}

    class NoArbitraryRead:
        @staticmethod
        def control_state(*_args):
            pytest.fail("ambiguous entities must not be selected for a state read")

    capabilities = {
        "schema_version": 2,
        "verified": True,
        "identity_conflicted": False,
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "pending_transaction": False,
        "session_generation": 1,
        "capabilities": {"car_charger_enabled": False},
        "features": {
            "car_charger": {
                "physical_presence": "unknown",
                "runtime_ready": True,
            }
        },
    }
    controls = cli._scenario_controls(NoArbitraryRead(), device, capabilities)
    assert controls["car_charger"]["available"] is False
    assert controls["car_charger"]["availability_verified"] is False
    plan = build_tier_plan(
        "gold", capabilities, controls, observed_route="active_proxy"
    )
    exclusion = next(
        step for step in plan["steps"] if step["id"] == "car_charger_reversal"
    )
    assert exclusion["action"] == "write"
    assert exclusion["eligibility"] == "blocked"

    (unambiguous_device,) = discovery.find_devices(entities, devices, entries)
    unambiguous_controls = cli._scenario_controls(
        NoArbitraryRead(), unambiguous_device, capabilities
    )
    assert unambiguous_controls["car_charger"]["availability_verified"] is True


def test_car_charger_exclusion_rechecks_and_persists_live_state(
    tmp_path, allpowers_registry
):
    from argparse import Namespace

    from scripts.hil.guided import build_tier_plan

    _entities, _devices, _entries = allpowers_registry
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="1.1",
        state_entities={},
        entry_state="loaded",
        control_entities={"car_charger": "switch.car_charger"},
        config_entry_id="private-entry",
    )

    def snapshot(*, enabled, firmware="1.1"):
        return {
            "schema_version": 2,
            "model": "R600",
            "hardware_revision": "0.3",
            "firmware_revision": firmware,
            "profile": "r600-hw-0.3",
            "verified": True,
            "identity_conflicted": False,
            "connected": True,
            "status_fresh": True,
            "settings_fresh": True,
            "pending_transaction": False,
            "session_generation": 2,
            "capabilities": {"car_charger_enabled": enabled},
            "features": {
                "car_charger": {
                    "physical_presence": "unknown",
                    "runtime_ready": True,
                }
            },
        }

    initial_capabilities = snapshot(enabled=False)
    initial_controls = {
        "car_charger": {
            "available": False,
            "state": None,
            "options": [],
            "availability_verified": True,
            "eligible": False,
            "candidate_eligible": False,
        }
    }
    plan = build_tier_plan(
        "gold", initial_capabilities, initial_controls, observed_route="active_proxy"
    )
    exclusion = next(
        step for step in plan["steps"] if step["id"] == "car_charger_reversal"
    )
    assert exclusion["action"] == "exclude"
    run_id = "live-refresh-run"
    root = storage.write_run(
        tmp_path,
        run_id,
        {},
        {
            "run_id": run_id,
            "runtime_capabilities": initial_capabilities,
            "controls": initial_controls,
            "device": {
                "model": {
                    "value": "R600",
                    "verified": True,
                    "source": "ha_device_registry",
                },
                "hardware_version": {
                    "value": "0.3",
                    "verified": True,
                    "source": "ha_device_registry",
                },
                "firmware_version": {
                    "value": "1.1",
                    "verified": True,
                    "source": "ha_device_registry",
                },
            },
            "test_plan": plan,
        },
    )

    class StateChangesAfterBronze:
        def __init__(self):
            self.control_reads = 0
            self.writes = []

        @staticmethod
        def discovery():
            return (
                [
                    {
                        "device_id": "private-device",
                        "platform": "allpowers_ble",
                        "entity_id": "switch.car_charger",
                        "unique_id": "private_car_charger",
                        "config_entry_id": "private-entry",
                        "disabled_by": None,
                    }
                ],
                [
                    {
                        "id": "private-device",
                        "config_entry_id": "private-entry",
                        "identifiers": [["allpowers_ble", "private-id"]],
                        "model": "R600",
                    }
                ],
                None,
                [
                    {
                        "entry_id": "private-entry",
                        "domain": "allpowers_ble",
                        "state": "loaded",
                    }
                ],
            )

        @staticmethod
        def hil_capabilities(entry_id):
            assert entry_id == "private-entry"
            return snapshot(enabled=True)

        def control_state(self, _key, _entity_id):
            self.control_reads += 1
            if self.control_reads == 1:
                return {"available": False, "state": None, "options": []}
            return {"available": True, "state": "off", "options": []}

        def call_control(self, *args, **kwargs):
            self.writes.append((args, kwargs))
            pytest.fail("exclusion preflight must never write to car_charger")

    api_fake = StateChangesAfterBronze()
    result = cli._execute_tier_suite(
        api_fake,
        Namespace(route="active_proxy", output_root=tmp_path, non_interactive=True),
        device,
        {},
        root,
        run_id,
        {**plan, "steps": [exclusion]},
        initial_capabilities,
    )
    execution = json.loads((root / "tier-execution.json").read_text())
    saved_session = json.loads((root / "session.json").read_text())
    saved_exclusion = next(
        step
        for step in saved_session["test_plan"]["steps"]
        if step["id"] == "car_charger_reversal"
    )
    assert result == 2
    assert execution["steps"] == [
        {
            "step_id": "car_charger_reversal",
            "outcome": "blocked",
            "reason": "optional-control exclusion proof is unavailable",
        }
    ]
    assert (
        saved_session["runtime_capabilities"]["capabilities"]["car_charger_enabled"]
        is True
    )
    assert saved_session["controls"]["car_charger"]["available"] is True
    assert saved_exclusion["action"] == "write"
    assert saved_exclusion["safe_disable_proof"] is None
    assert api_fake.writes == []


def test_car_charger_exclusion_blocks_changed_runtime_identity(
    tmp_path, allpowers_registry
):
    from argparse import Namespace

    from scripts.hil.guided import build_tier_plan

    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="1.1",
        state_entities={},
        entry_state="loaded",
        control_entities={"car_charger": "switch.car_charger"},
        config_entry_id="private-entry",
    )
    capabilities = {
        "schema_version": 2,
        "model": "R600",
        "hardware_revision": "0.3",
        "firmware_revision": "1.1",
        "profile": "r600-hw-0.3",
        "verified": True,
        "identity_conflicted": False,
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "pending_transaction": False,
        "session_generation": 2,
        "capabilities": {"car_charger_enabled": False},
        "features": {
            "car_charger": {"physical_presence": "unknown", "runtime_ready": True}
        },
    }
    controls = {
        "car_charger": {
            "available": False,
            "state": None,
            "options": [],
            "availability_verified": True,
            "eligible": False,
            "candidate_eligible": False,
        }
    }
    plan = build_tier_plan(
        "gold", capabilities, controls, observed_route="active_proxy"
    )
    exclusion = next(
        step for step in plan["steps"] if step["id"] == "car_charger_reversal"
    )
    root = storage.write_run(
        tmp_path,
        "changed-identity-run",
        {},
        {
            "run_id": "changed-identity-run",
            "runtime_capabilities": capabilities,
            "controls": controls,
            "device": {
                "model": {
                    "value": "R600",
                    "verified": True,
                    "source": "ha_device_registry",
                },
                "hardware_version": {
                    "value": "0.3",
                    "verified": True,
                    "source": "ha_device_registry",
                },
                "firmware_version": {
                    "value": "1.1",
                    "verified": True,
                    "source": "ha_device_registry",
                },
            },
            "test_plan": plan,
        },
    )

    class ChangedFirmware:
        writes = []

        @staticmethod
        def discovery():
            return (
                [
                    {
                        "device_id": "private-device",
                        "platform": "allpowers_ble",
                        "entity_id": "switch.car_charger",
                        "unique_id": "private_car_charger",
                        "config_entry_id": "private-entry",
                        "disabled_by": None,
                    }
                ],
                [
                    {
                        "id": "private-device",
                        "config_entry_id": "private-entry",
                        "identifiers": [["allpowers_ble", "private-id"]],
                        "model": "R600",
                    }
                ],
                None,
                [
                    {
                        "entry_id": "private-entry",
                        "domain": "allpowers_ble",
                        "state": "loaded",
                    }
                ],
            )

        @staticmethod
        def hil_capabilities(_entry_id):
            return {**capabilities, "firmware_revision": "9.9"}

        @staticmethod
        def control_state(_key, _entity_id):
            return {"available": False, "state": None, "options": []}

        def call_control(self, *args, **kwargs):
            self.writes.append((args, kwargs))
            pytest.fail("exclusion identity mismatch must never write")

    fake = ChangedFirmware()
    result = cli._execute_tier_suite(
        fake,
        Namespace(route="active_proxy", output_root=tmp_path, non_interactive=True),
        device,
        {},
        root,
        "changed-identity-run",
        {**plan, "steps": [exclusion]},
        capabilities,
    )
    execution = json.loads((root / "tier-execution.json").read_text())
    saved = json.loads((root / "session.json").read_text())
    step = next(
        item
        for item in saved["test_plan"]["steps"]
        if item["id"] == "car_charger_reversal"
    )
    assert result == 2
    assert execution["steps"][0]["outcome"] == "blocked"
    assert execution["steps"][0]["reason"] == (
        "optional-control exclusion proof is unavailable"
    )
    assert step["action"] == "write"
    assert step["eligibility"] == "blocked"
    assert step["safe_disable_proof"] is None
    assert saved["runtime_capabilities"]["firmware_revision"] == "9.9"
    assert fake.writes == []


def test_capability_snapshot_is_strict_and_discards_unrecognized_fields(monkeypatch):
    """Normalize the admin-only reply without retaining IDs or unknown fields."""
    client = api.HAClient("http://127.0.0.1:8123", "token")
    response = {
        "schema_version": 1,
        "model": "R600",
        "profile": "r600-hw-0.3",
        "classification": "verified",
        "verified": True,
        "identity_conflicted": False,
        "hardware_revision": "0.3",
        "raw_hardware_revision": 3,
        "firmware_revision": "0.2",
        "raw_firmware_revision": 2,
        "capabilities": {
            "read_telemetry": True,
            "write_output_controls": True,
            "write_settings_controls": True,
            "write_settings_keepalive": True,
            "car_charger_enabled": False,
        },
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "session_generation": 4,
        "observed_route": "active_proxy",
        "status_notification_count": 12,
        "pending_transaction": False,
        "entry_id": "private-entry",
        "raw_address": "AA:BB:CC:DD:EE:FF",
    }
    calls = []
    monkeypatch.setattr(
        client, "websocket", lambda commands: calls.append(commands) or [response]
    )

    normalized = client.hil_capabilities("entry-123")

    assert calls == [
        [{"type": "allpowers_ble/hil/capabilities", "entry_id": "entry-123"}]
    ]
    assert normalized["model"] == "R600"
    assert normalized["session_generation"] == 4
    assert normalized["observed_route"] == "active_proxy"
    assert normalized["status_notification_count"] == 12
    assert "entry_id" not in normalized
    assert "raw_address" not in normalized


def test_capability_snapshot_rejects_unsafe_model_and_flags(monkeypatch):
    client = api.HAClient("http://127.0.0.1:8123", "token")
    monkeypatch.setattr(
        client,
        "websocket",
        lambda commands: [
            {
                "schema_version": 1,
                "model": "R600 AA:BB:CC:DD:EE:FF",
                "profile": "r600-hw-0.3",
                "classification": "verified",
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "settings_fresh": True,
                "capabilities": {},
            }
        ],
    )

    with pytest.raises(api.HAAPIError):
        client.hil_capabilities("entry-123")


@pytest.mark.parametrize(
    "observed_route", ["active_proxy", "local_adapter", "unverified"]
)
def test_reconnect_instructions_follow_only_observed_route(capsys, observed_route):
    from scripts.hil.recovery import _print_reconnect_instructions

    _print_reconnect_instructions(observed_route)
    output = capsys.readouterr().out
    assert f"observed route: {observed_route}" in output
    if observed_route == "active_proxy":
        assert "ESPHome Bluetooth Proxy unavailable" in output
        assert "Do not turn off the station" in output
    elif observed_route == "local_adapter":
        assert "Physical USB removal is not required" in output
        assert "power off" in output and "power on" in output
        assert "disrupts every device" in output
    else:
        assert "route is not verified" in output
        assert "do not infer a route from --route" in output


@pytest.mark.parametrize(
    ("expected_route", "actual_route", "matches"),
    [
        ("active_proxy", "active_proxy", True),
        ("active_proxy", "local_adapter", False),
        ("local_adapter", "active_proxy", False),
        ("unverified", "local_adapter", False),
    ],
)
def test_manual_reconnect_requires_same_observed_route(
    expected_route, actual_route, matches
):
    from scripts.hil.recovery import _route_recovered_on_same_lane

    assert _route_recovered_on_same_lane(expected_route, actual_route) is matches


@pytest.mark.parametrize("observed_route", [None, [], {}, "mixed", True])
def test_capability_snapshot_rejects_malformed_observed_route(
    monkeypatch, observed_route
):
    client = api.HAClient("http://127.0.0.1:8123", "token")
    monkeypatch.setattr(
        client,
        "websocket",
        lambda commands: [
            {
                "schema_version": 1,
                "model": "R600",
                "profile": "r600-hw-0.3",
                "classification": "verified",
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "settings_fresh": True,
                "session_generation": 4,
                "observed_route": observed_route,
                "pending_transaction": False,
                "capabilities": {
                    "read_telemetry": True,
                    "write_output_controls": True,
                    "write_settings_controls": True,
                    "write_settings_keepalive": True,
                    "car_charger_enabled": False,
                },
            }
        ],
    )

    with pytest.raises(api.HAAPIError, match="observed route"):
        client.hil_capabilities("entry-123")


@pytest.mark.parametrize("count", [True, -1, 1_000_000_001])
def test_capability_snapshot_rejects_malformed_status_notification_count(
    monkeypatch, count
):
    client = api.HAClient("http://127.0.0.1:8123", "token")
    response = {
        "schema_version": 1,
        "model": "R600",
        "profile": "r600-hw-0.3",
        "classification": "verified",
        "verified": True,
        "identity_conflicted": False,
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "session_generation": 1,
        "status_notification_count": count,
        "pending_transaction": False,
        "capabilities": {
            "read_telemetry": True,
            "write_output_controls": True,
            "write_settings_controls": True,
            "write_settings_keepalive": True,
            "car_charger_enabled": False,
        },
    }
    monkeypatch.setattr(client, "websocket", lambda _commands: [response])
    with pytest.raises(api.HAAPIError, match="status notification count"):
        client.hil_capabilities("entry-123")


def test_capability_snapshot_accepts_strict_v2_feature_facts(monkeypatch):
    client = api.HAClient("http://127.0.0.1:8123", "token")
    response = {
        "schema_version": 2,
        "model": "R600",
        "profile": "r600-hw-0.3",
        "classification": "verified",
        "verified": True,
        "identity_conflicted": False,
        "hardware_revision": "0.3",
        "raw_hardware_revision": 3,
        "firmware_revision": None,
        "raw_firmware_revision": None,
        "capabilities": {
            "read_telemetry": True,
            "write_output_controls": True,
            "write_settings_controls": True,
            "write_settings_keepalive": True,
            "car_charger_enabled": False,
        },
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "session_generation": 1,
        "pending_transaction": False,
        "output_states": {
            "ac_output": False,
            "dc_output": None,
            "light_output": True,
        },
        "features": {
            name: {
                "physical_presence": "unknown",
                "production_authorized": True,
                "candidate_hil_eligible": False,
                "runtime_ready": True,
            }
            for name in (
                "ac_output",
                "dc_output",
                "light_output",
                "eco_mode",
                "work_mode",
                "eco_timeout",
                "car_charger",
                "telemetry",
            )
        },
    }
    monkeypatch.setattr(client, "websocket", lambda _commands: [response])
    normalized = client.hil_capabilities("entry-123")
    assert normalized["features"]["ac_output"]["runtime_ready"] is True
    assert normalized["output_states"] == {
        "ac_output": False,
        "dc_output": None,
        "light_output": True,
    }


@pytest.mark.parametrize(
    ("model", "profile"),
    [
        ("AP R1500 LITE", "ap-r1500-lite-hw-0.1-evidence"),
        ("S300", "ap-s300-evidence"),
    ],
)
def test_capability_snapshot_accepts_read_only_models_and_redacts_identity(
    monkeypatch, model, profile
):
    client = api.HAClient("http://127.0.0.1:8123", "token")
    names = (
        "ac_output",
        "dc_output",
        "light_output",
        "eco_mode",
        "work_mode",
        "eco_timeout",
        "car_charger",
        "telemetry",
    )
    response = {
        "schema_version": 2,
        "model": model,
        "profile": profile,
        "classification": "experimental_read_only",
        "verified": False,
        "identity_conflicted": False,
        "hardware_revision": "0.1",
        "raw_hardware_revision": 1,
        "firmware_revision": None,
        "raw_firmware_revision": None,
        "capabilities": {
            "read_telemetry": True,
            "write_output_controls": False,
            "write_settings_controls": False,
            "write_settings_keepalive": False,
            "car_charger_enabled": False,
        },
        "features": {
            name: {
                "physical_presence": "absent" if name == "light_output" else "present",
                "production_authorized": False,
                "candidate_hil_eligible": False,
                "runtime_ready": True,
            }
            for name in names
        },
        "connected": True,
        "status_fresh": True,
        "settings_fresh": True,
        "session_generation": 1,
        "pending_transaction": False,
        "raw_address": "AA:BB:CC:DD:EE:FF",
    }
    monkeypatch.setattr(client, "websocket", lambda _commands: [response])
    normalized = client.hil_capabilities("entry-123")
    assert normalized["model"] == model
    assert normalized["features"]["light_output"]["physical_presence"] == "absent"
    assert not normalized["features"]["ac_output"]["production_authorized"]
    assert not normalized["features"]["dc_output"]["production_authorized"]
    assert "raw_address" not in normalized
