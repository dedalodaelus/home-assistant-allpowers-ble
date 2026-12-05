"""Deterministic adapter contract for guided HIL interaction flows."""

from __future__ import annotations

import argparse
import sys

from scripts.hil import cli
from scripts.hil.discovery import Device
from scripts.hil.interaction import (
    InteractionEvent,
    InteractionResult,
    use_interaction,
)


class ScriptedAdapter:
    def __init__(self) -> None:
        self.events: list[InteractionEvent] = []

    def interact(self, event: InteractionEvent) -> InteractionResult:
        self.events.append(event)
        if event.kind == "prompt":
            return InteractionResult(value="2")
        return InteractionResult()


def test_experimental_output_denial_uses_typed_adapter_without_console_or_ble(
    tmp_path, monkeypatch
):
    class FakeAPI:
        def hil_capabilities(self, _entry_id):
            return {
                "schema_version": 2,
                "verified": True,
                "identity_conflicted": False,
                "connected": True,
                "status_fresh": True,
                "pending_transaction": False,
                "session_generation": 9,
                "output_states": {"dc_output": False},
                "features": {
                    "dc_output": {
                        "runtime_ready": True,
                        "physical_presence": "present",
                        "candidate_hil_eligible": True,
                    }
                },
            }

        def websocket(self, *_args, **_kwargs):
            raise AssertionError("consent denial must not touch the BLE websocket")

        def websocket_session(self, *_args, **_kwargs):
            raise AssertionError("consent denial must not open a BLE session")

    def forbidden_output(*_args, **_kwargs):
        raise AssertionError("consent denial must not write an output")

    monkeypatch.setattr(
        "scripts.hil.experimental_output._execute_output_action", forbidden_output
    )
    sys.modules.pop("scripts.hil.console_interaction", None)
    adapter = ScriptedAdapter()
    device = Device(
        device_id="synthetic-device",
        model="S300",
        hardware=None,
        firmware=None,
        state_entities={},
        entry_state="loaded",
        config_entry_id="synthetic-entry",
    )
    with use_interaction(adapter):
        result = cli._execute_experimental_output_step(
            FakeAPI(),
            argparse.Namespace(route="auto", non_interactive=False),
            device,
            tmp_path,
            "synthetic-run",
            "dc_output_cycle",
            "dc_output",
            cli._suite_services(),
        )

    assert result["outcome"] == "skipped"
    assert [event.kind for event in adapter.events] == ["message", "prompt"]
    assert "Experimental HIL only" in adapter.events[0].text
    assert "Type 1 to authorize" in adapter.events[1].text
    assert "scripts.hil.console_interaction" not in sys.modules
