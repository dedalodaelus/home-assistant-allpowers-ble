"""Focused tests for the opt-in legacy WebSocket schema adapter."""

from __future__ import annotations

import probatio

from tests.conftest import _compat_schema_command


def test_legacy_websocket_adapter_reads_mapping_schema_command() -> None:
    assert _compat_schema_command({"type": "test-command"}) == "test-command"


def test_legacy_websocket_adapter_reads_probatio_all_command() -> None:
    schema = probatio.All(probatio.Schema({probatio.Required("type"): "test-command"}))

    assert _compat_schema_command(schema) == "test-command"
