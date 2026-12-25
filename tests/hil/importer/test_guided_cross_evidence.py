"""Semantic consistency of guided evidence at the public archive boundary."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
import zipfile

import pytest

from scripts.hil._review.wizard.core import _trace_operation_reference
from scripts.hil.api import HAAPIError
from scripts.hil.evidence import verify_public_archive
from scripts.hil.importer import _build_proposal
from tests.hil.support.archives import _matrix
from tests.hil.support.export_archive_fixtures import _rewrite_archive_members
from tests.hil.support.standard_tier_archive import _standard_tier_suite_archive


@pytest.fixture(scope="module")
def gold_archive(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _standard_tier_suite_archive(
        tmp_path_factory.mktemp("guided-cross-evidence")
    )


def _guided_members(archive: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    with zipfile.ZipFile(archive) as source:
        return (
            json.loads(source.read("public/tier-execution.json")),
            json.loads(source.read("public/tier-artifacts.json")),
        )


def _rewrite_guided(archive: Path, destination: Path, bundle: dict[str, Any]) -> Path:
    _rewrite_archive_members(
        archive, destination, {"tier-artifacts.json": json.dumps(bundle).encode()}
    )
    return destination


def test_nested_route_contradiction(gold_archive: Path, tmp_path: Path) -> None:
    execution, bundle = _guided_members(gold_archive)
    step = next(
        step for step in execution["steps"] if step["step_id"] == "ac_output_cycle"
    )
    ids = {ref["artifact_id"] for ref in step["machine_evidence"]}
    traces = [
        item["content"]
        for item in bundle["artifacts"]
        if item["artifact_id"] in ids
        and item["content"]["kind"] == "gatt_trace_metadata"
    ]
    assert traces
    for trace in traces:
        assert trace["observed_route"] == "local_adapter"
        trace["observed_route"] = "active_proxy"
    changed = _rewrite_guided(gold_archive, tmp_path / "contradictory.zip", bundle)

    with pytest.raises(HAAPIError, match="route contradicts its route observations"):
        verify_public_archive(changed)
    matrix = _matrix(tmp_path)
    before = matrix.read_bytes()
    with pytest.raises(HAAPIError, match="route contradicts its route observations"):
        _build_proposal(changed, matrix, repo_root=tmp_path)
    assert matrix.read_bytes() == before
    assert not (tmp_path / "tests/hil/fixtures").exists()


def _output_action(
    bundle: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], str]:
    action = next(
        entry["content"]["actions"][0]
        for entry in bundle["artifacts"]
        if entry["content"]["kind"] == "guided_step_evidence"
        and entry["content"]["step_id"] == "ac_output_cycle"
    )
    trace_entry = next(
        entry
        for entry in bundle["artifacts"]
        if entry["content"]["kind"] == "gatt_trace_metadata"
        and entry["source_sha256"] in action["trace_evidence_sha256"]
    )
    return action, trace_entry["content"], trace_entry["source_sha256"]


def _sibling(
    bundle: dict[str, Any], trace: dict[str, Any], channel: str
) -> dict[str, Any]:
    return next(
        entry["content"]
        for entry in bundle["artifacts"]
        if entry["content"]["kind"] == f"gatt_{channel}"
        and entry["source_sha256"] == trace[f"{channel}_sha256"]
    )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("dropped_events", 1, "Complete public guided trace reports dropped rows"),
        ("event_count", 0, "rows exceed the declared counters"),
        ("frame_count", 0, "rows exceed the declared counters"),
        ("schema_version", 1, "v1 trace contains a concrete route claim"),
        ("observed_route", "mixed", "route contradicts its route observations"),
        ("events_sha256", "0" * 64, "rows disagree with same-step sibling evidence"),
    ],
)
def test_trace_metadata_contradictions(
    gold_archive: Path, tmp_path: Path, field: str, value: Any, message: str
) -> None:
    _, bundle = _guided_members(gold_archive)
    _, trace, _ = _output_action(bundle)
    assert trace[field] != value
    trace[field] = value
    changed = _rewrite_guided(gold_archive, tmp_path / "changed.zip", bundle)
    with pytest.raises(HAAPIError, match=message):
        verify_public_archive(changed)


@pytest.mark.parametrize(
    ("channel", "index", "field", "value", "message"),
    [
        (
            "events",
            1,
            "observed_route",
            "unverified",
            "route contradicts observation timing",
        ),
        ("events", 1, "seq", 1, "sequences are not strictly increasing"),
        (
            "events",
            1,
            "event",
            "route_observed",
            "Invalid public guided trace route observation generation",
        ),
        ("frames", 0, "seq", 20, "frame has no corresponding event"),
        (
            "frames",
            0,
            "session_generation",
            20,
            "frame contradicts its corresponding event",
        ),
    ],
)
def test_trace_row_contradictions(
    gold_archive: Path,
    tmp_path: Path,
    channel: str,
    index: int,
    field: str,
    value: Any,
    message: str,
) -> None:
    _, bundle = _guided_members(gold_archive)
    _, trace, _ = _output_action(bundle)
    assert trace[channel][index][field] != value
    trace[channel][index][field] = value
    _sibling(bundle, trace, channel)["rows"][index][field] = value
    changed = _rewrite_guided(gold_archive, tmp_path / "changed.zip", bundle)
    with pytest.raises(HAAPIError, match=message):
        verify_public_archive(changed)


def test_trace_disagrees_with_sibling_rows(gold_archive: Path, tmp_path: Path) -> None:
    _, bundle = _guided_members(gold_archive)
    _, trace, _ = _output_action(bundle)
    _sibling(bundle, trace, "events")["rows"][0]["elapsed_ms"] += 1
    changed = _rewrite_guided(gold_archive, tmp_path / "changed.zip", bundle)
    with pytest.raises(
        HAAPIError, match="rows disagree with same-step sibling evidence"
    ):
        verify_public_archive(changed)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        (
            "trace_evidence_sha256",
            ["0" * 64],
            "action references evidence outside its step",
        ),
        ("trace_route", "active_proxy", "action contradicts its trace metadata"),
        ("trace_complete", False, "action contradicts its trace metadata"),
    ],
)
def test_trace_action_contradictions(
    gold_archive: Path, tmp_path: Path, field: str, value: Any, message: str
) -> None:
    _, bundle = _guided_members(gold_archive)
    action, _, _ = _output_action(bundle)
    assert action[field] != value
    action[field] = value
    changed = _rewrite_guided(gold_archive, tmp_path / "changed.zip", bundle)
    with pytest.raises(HAAPIError, match=message):
        verify_public_archive(changed)


def test_trace_action_digest_from_another_step(
    gold_archive: Path, tmp_path: Path
) -> None:
    execution, bundle = _guided_members(gold_archive)
    by_id = {entry["artifact_id"]: entry for entry in bundle["artifacts"]}
    other_step = next(
        step for step in execution["steps"] if step["step_id"] == "dc_output_cycle"
    )
    other_trace = next(
        by_id[ref["artifact_id"]]
        for ref in other_step["machine_evidence"]
        if by_id[ref["artifact_id"]]["content"]["kind"] == "gatt_trace_metadata"
    )
    action, _, _ = _output_action(bundle)
    action["trace_evidence_sha256"] = [other_trace["source_sha256"]]
    changed = _rewrite_guided(gold_archive, tmp_path / "changed.zip", bundle)
    with pytest.raises(HAAPIError, match="action references evidence outside its step"):
        verify_public_archive(changed)


@pytest.mark.parametrize(
    ("field", "value"), [("confirmed_seq", 5), ("transaction_sha256", "0" * 64)]
)
def test_trace_transaction_contradictions(
    gold_archive: Path, tmp_path: Path, field: str, value: Any
) -> None:
    _, bundle = _guided_members(gold_archive)
    action, _, _ = _output_action(bundle)
    assert action["transaction"][field] != value
    action["transaction"][field] = value
    changed = _rewrite_guided(gold_archive, tmp_path / "changed.zip", bundle)
    with pytest.raises(HAAPIError, match="transaction disagrees with its trace rows"):
        verify_public_archive(changed)


@pytest.mark.parametrize("route", ["local_adapter", "active_proxy"])
def test_exported_gold_routes_verify(
    gold_archive: Path, tmp_path: Path, route: str
) -> None:
    archive = (
        gold_archive
        if route == "local_adapter"
        else _standard_tier_suite_archive(tmp_path / "proxy", route=route)
    )
    manifest = verify_public_archive(archive)
    assert isinstance(manifest, dict)
    assert {item["route"] for item in manifest["captures"]["by_capture"]} == {route}


_HISTORICAL_RUNS = sorted(
    (Path(__file__).resolve().parents[1] / "fixtures/r600-hw03/runs").glob(
        "*/manifest.json"
    )
)


@pytest.mark.parametrize(
    "manifest_path", _HISTORICAL_RUNS, ids=lambda path: path.parent.name[:16]
)
def test_historical_r600_public_archive_verifies(
    manifest_path: Path, tmp_path: Path
) -> None:
    manifest = json.loads(manifest_path.read_bytes())
    original = manifest_path.parent
    archive = tmp_path / "historical.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as target:
        target.write(manifest_path, "public/manifest.json")
        for item in manifest["files"]:
            name = item["name"]
            target.write(original / name, f"public/{name}")
    assert verify_public_archive(archive) == manifest


@pytest.mark.parametrize("diagnostic", ["incomplete", "mixed", "unverified"])
def test_trace_diagnostics_verify_without_qualifying(
    gold_archive: Path, tmp_path: Path, diagnostic: str
) -> None:
    _, bundle = _guided_members(gold_archive)
    action, trace, digest = _output_action(bundle)
    lookup = {digest: trace}
    assert (
        _trace_operation_reference(
            action, lookup, feature="ac_output", state="on", route="local_adapter"
        )
        is not None
    )
    original_observation = trace["events"][0]
    assert original_observation["event"] == "route_observed"
    if diagnostic == "incomplete":
        trace["events"].pop(0)
        trace.update(complete=False, dropped_events=1, event_count=len(trace["events"]))
        action["trace_complete"] = False
    elif diagnostic == "mixed":
        trace["events"].append(
            {
                **original_observation,
                "seq": 5,
                "session_generation": 8,
                "observed_route": "active_proxy",
            }
        )
        trace.update(observed_route="mixed", event_count=len(trace["events"]))
        del action["trace_route"]
    else:
        trace["events"].pop(0)
        for row in trace["events"]:
            row["observed_route"] = "unverified"
        trace.update(observed_route="unverified", event_count=len(trace["events"]))
        action["trace_route"] = "unverified"
    _sibling(bundle, trace, "events")["rows"] = trace["events"]

    changed = _rewrite_guided(gold_archive, tmp_path / "diagnostic.zip", bundle)
    verify_public_archive(changed)
    proposal = _build_proposal(changed, _matrix(tmp_path), repo_root=tmp_path)
    assert proposal["run"]["qualification_status"] == "inconclusive"
    assert (
        _trace_operation_reference(
            action, lookup, feature="ac_output", state="on", route="local_adapter"
        )
        is None
    )


def test_unbundled_v1_trace_keeps_only_metadata_claims(
    gold_archive: Path, tmp_path: Path
) -> None:
    _, bundle = _guided_members(gold_archive)
    action, trace, _ = _output_action(bundle)
    for field in ("events", "frames", "events_sha256", "frames_sha256"):
        del trace[field]
    trace.update(schema_version=1, observed_route="unverified")
    action["trace_route"] = "unverified"
    legacy = _rewrite_guided(gold_archive, tmp_path / "legacy.zip", bundle)
    verify_public_archive(legacy)

    trace["dropped_frames"] = 1
    changed = _rewrite_guided(gold_archive, tmp_path / "changed.zip", bundle)
    with pytest.raises(
        HAAPIError, match="Complete public guided trace reports dropped rows"
    ):
        verify_public_archive(changed)


def test_trace_transaction_requires_validated_write_frame(
    gold_archive: Path, tmp_path: Path
) -> None:
    _, bundle = _guided_members(gold_archive)
    action, trace, _ = _output_action(bundle)
    frame = next(
        row
        for row in trace["frames"]
        if row["seq"] == action["transaction"]["write_seq"]
    )
    del frame["output_states"]
    frame["frame_validation"] = "unvalidated_chunk"
    _sibling(bundle, trace, "frames")["rows"] = trace["frames"]
    changed = _rewrite_guided(gold_archive, tmp_path / "changed.zip", bundle)
    with pytest.raises(HAAPIError, match="transaction disagrees with its trace rows"):
        verify_public_archive(changed)


def test_inconclusive_action_can_cite_complete_trace(
    gold_archive: Path, tmp_path: Path
) -> None:
    _, bundle = _guided_members(gold_archive)
    action, trace, _ = _output_action(bundle)
    assert trace["complete"] is True
    assert trace["observed_route"] == "local_adapter"
    # The runner marks the action incomplete when its backend and trace disagree.
    action.update(
        outcome="inconclusive",
        confirmed=False,
        trace_valid=False,
        trace_complete=False,
        route="active_proxy",
    )
    changed = _rewrite_guided(gold_archive, tmp_path / "inconclusive.zip", bundle)
    verify_public_archive(changed)
    proposal = _build_proposal(changed, _matrix(tmp_path), repo_root=tmp_path)
    assert proposal["run"]["qualification_status"] == "inconclusive"
    assert (
        proposal["run"]["write_capabilities"]["ac_output"]["status"] == "inconclusive"
    )


def _rejected_at_archive_boundary(changed: Path, tmp_path: Path, message: str) -> None:
    with pytest.raises(HAAPIError, match=message):
        verify_public_archive(changed)
    matrix = _matrix(tmp_path)
    before = matrix.read_bytes()
    with pytest.raises(HAAPIError, match=message):
        _build_proposal(changed, matrix, repo_root=tmp_path)
    assert matrix.read_bytes() == before


def _set_nested_setting_states(bundle: dict[str, Any], key: str, replace: Any) -> int:
    """Rewrite one setting-state scalar in every trace and sibling frame row."""
    changed = 0
    for entry in bundle["artifacts"]:
        content = entry["content"]
        channel = {"gatt_trace_metadata": "frames", "gatt_frames": "rows"}
        for row in content.get(channel.get(content["kind"], ""), []):
            states = row.get("setting_states")
            if isinstance(states, dict):
                replacement = replace(states[key])
                if replacement is not states[key]:
                    states[key] = replacement
                    changed += 1
    return changed


def test_unchanged_rewritten_guided_archive_still_verifies(
    gold_archive: Path, tmp_path: Path
) -> None:
    _, bundle = _guided_members(gold_archive)
    assert _set_nested_setting_states(bundle, "work_mode", lambda value: value) == 0
    verify_public_archive(_rewrite_guided(gold_archive, tmp_path / "same.zip", bundle))


@pytest.mark.parametrize(
    ("key", "replace"),
    [
        pytest.param("work_mode", float, id="work-mode-float"),
        pytest.param(
            "work_mode",
            lambda value: bool(value) if value in (0, 1) else value,
            id="work-mode-bool",
        ),
        pytest.param("work_mode", lambda _: 3, id="work-mode-out-of-range"),
        pytest.param("eco_timeout", float, id="eco-timeout-float"),
        pytest.param(
            "eco_timeout",
            lambda value: True if value == 1 else value,
            id="eco-timeout-bool",
        ),
        pytest.param("eco_timeout", lambda _: 3, id="eco-timeout-out-of-range"),
        pytest.param("eco_mode", int, id="eco-mode-int"),
        pytest.param("car_charger", lambda value: "on", id="car-charger-string"),
    ],
)
def test_nested_setting_state_scalar_types_are_rejected(
    gold_archive: Path, tmp_path: Path, key: str, replace: Any
) -> None:
    _, bundle = _guided_members(gold_archive)
    assert _set_nested_setting_states(bundle, key, replace) > 0
    changed = _rewrite_guided(gold_archive, tmp_path / "scalar.zip", bundle)
    _rejected_at_archive_boundary(
        changed, tmp_path, "Invalid public guided artifact entry"
    )


@pytest.mark.parametrize(
    ("step_id", "field", "value"),
    [
        ("work_mode_reversal", "target_state", 2.0),
        ("work_mode_reversal", "initial_state", False),
        ("eco_timeout_reversal", "target_state", 4.0),
        ("eco_timeout_reversal", "restored_state", True),
        ("work_mode_reversal", "step_id", "platinum_probe"),
    ],
)
def test_guided_step_evidence_vocabulary_and_scalars_are_rejected(
    gold_archive: Path, tmp_path: Path, step_id: str, field: str, value: Any
) -> None:
    _, bundle = _guided_members(gold_archive)
    evidence = next(
        entry["content"]
        for entry in bundle["artifacts"]
        if entry["content"]["kind"] == "guided_step_evidence"
        and entry["content"]["step_id"] == step_id
    )
    if field != "step_id":
        # Equal-valued lookalikes isolate the JSON scalar type from semantics.
        assert evidence[field] == value
        assert type(evidence[field]) is not type(value)
    evidence[field] = value
    changed = _rewrite_guided(gold_archive, tmp_path / "step.zip", bundle)
    _rejected_at_archive_boundary(
        changed, tmp_path, "Invalid public guided artifact entry"
    )
