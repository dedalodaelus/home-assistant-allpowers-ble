"""Adapter-driven HIL output authorization and restoration safety tests."""

from __future__ import annotations

from contextlib import contextmanager
import json

import pytest

from scripts.hil import api, cli, discovery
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
    monkeypatch, tmp_path, answers, expected, writes, failure_mode
):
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
        writes = []
        connected = True
        generation = 9

        def hil_capabilities(self, _entry):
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
    prompt_index = 0

    def answer(_event):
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
