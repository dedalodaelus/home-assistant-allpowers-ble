"""Adapter-driven HIL output authorization and restoration safety tests."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.hil import api, cli, discovery, storage
from scripts.hil.api import HAClient
from tests.hil.support.interactions import CallbackInteractionAdapter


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
        ([], "skipped", [], "cancel_action"),
        (["1"], "skipped", [], "cancel_grant"),
        (["1", "1"], "inconclusive", [], "stale_after_consent"),
    ],
)
def test_candidate_tier_step_uses_two_grants_and_separate_restore_consent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    answers: list[str],
    expected: str,
    writes: list[bool],
    failure_mode: str | None,
) -> None:
    from argparse import Namespace
    from dataclasses import replace
    from scripts.hil.interaction import InteractionResult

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
        writes: list[bool] = []
        connected = True
        generation = 9

        def hil_capabilities(self, _entry: str) -> dict[str, Any]:
            return {
                "verified": True,
                "identity_conflicted": False,
                "connected": self.connected,
                "status_fresh": True,
                "pending_transaction": False,
                "session_generation": self.generation,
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

        def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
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
        def websocket_session(self) -> Iterator[FakeHA]:
            yield self

        def experimental_output(
            self,
            _entry: str,
            _feature: str,
            target: bool,
            *,
            authorization_confirmed: bool,
            execution_confirmed: bool,
        ) -> dict[str, Any]:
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
    prompt_index = 0

    def answer(_event: Any) -> Any:
        nonlocal prompt_index
        prompt_index += 1
        if failure_mode == "cancel_action" or (
            failure_mode == "cancel_grant" and prompt_index == 2
        ):
            return InteractionResult(cancelled=True)
        if failure_mode == "stale_after_consent" and prompt_index == 1:
            fake.generation += 1
        return next(prompt_answers)

    interaction = CallbackInteractionAdapter(answer)
    services = replace(
        cli._suite_services(),
        validate_trace_result=lambda *_args, **_kwargs: None,
        correlate_transaction=lambda *_args, **_kwargs: {
            "session_generation": fake.generation,
            "kind": "output",
        },
    )
    with cli.use_interaction(interaction):
        result = cli._execute_experimental_output_step(
            cast(HAClient, fake),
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
    grant_prompts = [
        event
        for event in interaction.events
        if event.kind == "prompt" and event.choices
    ]
    assert grant_prompts
    if expected != "skipped":
        assert len(grant_prompts) >= 2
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
            if writes == [True] and failure_mode is None:
                assert result["reason"] == (
                    "restoration was not authorized; manual inspection required"
                )
                assert fake.state == "on"
    if failure_mode == "stale_after_consent":
        assert "same-session pre-write recheck failed" in result["reason"]


def _guided_candidate_fake_ha(include_followup: bool) -> Any:
    class FakeHA:
        origin = "https://example.test"

        def __init__(self) -> None:
            self.state = "off"
            self.writes: list[bool] = []

        def hil_capabilities(self, _entry: str) -> dict[str, Any]:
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
            if include_followup:
                features["ac_output"].update(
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
                    "ac_output": False if include_followup else None,
                    "dc_output": self.state == "on",
                    "light_output": None,
                },
                "features": features,
            }

        def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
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
        def websocket_session(self) -> Iterator[FakeHA]:
            yield self

        def experimental_output(
            self,
            _entry: str,
            _feature: str,
            target: bool,
            *,
            authorization_confirmed: bool,
            execution_confirmed: bool,
        ) -> dict[str, Any]:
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

    return FakeHA()


@pytest.mark.parametrize(
    ("answers", "expected_writes", "expected_outcome", "include_followup"),
    [
        (["1", "1", "1", "1", "1"], [True, False], "pass", False),
        (["2"], [], "skipped", False),
        (["1", "1", "1", "2"], [True], "inconclusive", True),
    ],
)
def test_onboard_dispatches_candidate_through_separate_grant_consents(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    answers: list[str],
    expected_writes: list[bool],
    expected_outcome: str,
    include_followup: bool,
) -> None:
    """Exercise tier dispatch through the candidate HIL executor with Fake HA."""
    from argparse import Namespace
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

    fake = _guided_candidate_fake_ha(include_followup)
    prompt_answers = iter(answers)
    base_services = cli._suite_services()
    monkeypatch.setattr(
        cli,
        "_suite_services",
        lambda: replace(
            base_services,
            validate_trace_result=lambda *_args, **_kwargs: None,
            correlate_transaction=lambda *_args, **_kwargs: {
                "session_generation": 9,
                "kind": "output",
            },
        ),
    )
    root = storage.write_run(tmp_path, "guided-parent", {}, {})
    interaction = CallbackInteractionAdapter(lambda _event: next(prompt_answers))
    capabilities = fake.hil_capabilities("synthetic-entry")
    if include_followup:
        assert capabilities["features"]["ac_output"]["candidate_hil_eligible"] is True
    plan_steps: list[dict[str, Any]] = [
        {
            "id": "dc_output_cycle",
            "action": "write",
            "eligibility": "pending_authorization",
            "reasons": ["candidate needs a fresh, single-use backend HIL grant"],
        }
    ]
    if include_followup:
        plan_steps.append(
            {
                "id": "ac_output_cycle",
                "action": "write",
                "eligibility": "pending_authorization",
                "reasons": ["candidate needs a fresh, single-use backend HIL grant"],
            }
        )
    with cli.use_interaction(interaction):
        result = cli._execute_tier_suite(
            cast(HAClient, fake),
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
            {"requested_tier": "silver", "steps": plan_steps},
            capabilities,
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
    if expected_outcome == "pass":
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
    else:
        assert evidence["outcome"] == "inconclusive"
        assert len(evidence["actions"]) == 1
        assert fake.state == "on"
        assert [row["outcome"] for row in execution["steps"]] == [
            "inconclusive",
            "blocked",
        ]
        assert "not attempted" in execution["steps"][1]["reason"]
        assert evidence["outcome"] == "inconclusive"
        assert "restoration was not authorized" in execution["steps"][0]["reason"]
        from scripts.hil.onboard import assess_run_gate

        feature = {"physical_presence": "unknown"}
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
                "device": {
                    "model": "S500",
                    "hardware_revision": "1",
                    "firmware_revision": "1",
                    "build_provenance": {"build_match": "verified"},
                },
                "steps": plan_steps,
            },
        }
        (root / "session.json").write_text(json.dumps(session), encoding="utf-8")
        (root / "environment.json").write_text(
            json.dumps({"integration": {"build_match": "verified"}}),
            encoding="utf-8",
        )
        blockers = assess_run_gate(root, run_result=result, requested_tier="silver")
        assert any(
            item["step_id"] == "dc_output_cycle"
            and item["outcome"] == "unsafe_restoration"
            for item in blockers
        )
        monkeypatch.setattr(
            cli,
            "write_report",
            lambda *_args, **_kwargs: pytest.fail("unsafe run must not reach export"),
        )
        monkeypatch.setattr(
            cli,
            "export_archive",
            lambda *_args, **_kwargs: pytest.fail("unsafe run must not create ZIP"),
        )
        assert cli._onboard_export(root, result, requested_tier="silver") == 2
        assert not (root / "hil-evidence.zip").exists()
