"""Public guided plans must declare exactly their tier's steps."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
import zipfile

import pytest
from scripts.hil.api import HAAPIError
from scripts.hil.evidence import export_archive, verify_public_archive
from scripts.hil.guided import build_tier_plan
from scripts.hil.importer import _build_proposal
from scripts.hil.storage import write_run
from tests.hil.support.archives import _matrix
from tests.hil.support.export_archive_fixtures import _rewrite_archive_members
from tests.hil.support.tier_plans import TIER_STEP_FEATURES


def _plan_archive(
    tmp_path: Path, requested_tier: str, execution_tier: str | None = None
) -> Path:
    """Export a plan produced by the real builder, as the tier runner stores it."""
    plan = build_tier_plan(
        execution_tier or requested_tier, None, None, observed_route=None
    )
    if execution_tier is not None:
        plan["requested_tier"] = requested_tier
        plan["execution_tier"] = execution_tier
    session = {
        "schema_version": 1,
        "run_id": "0123456789abcdef",
        "qualification_status": "inconclusive",
        "test_plan": plan,
    }
    run = write_run(tmp_path, "plan-declarations", {"schema_version": 1}, session)
    return export_archive(run, confirmed=True)


def _public_session(archive: Path) -> dict[str, Any]:
    with zipfile.ZipFile(archive) as exported:
        return json.loads(exported.read("public/session.json"))


def _rewrite_session(archive: Path, destination: Path, session: dict[str, Any]) -> Path:
    # The manifest sizes and digests are recomputed, so only the plan can fail.
    _rewrite_archive_members(
        archive,
        destination,
        {
            "session.json": (
                json.dumps(session, sort_keys=True, indent=2) + "\n"
            ).encode()
        },
    )
    return destination


@pytest.mark.parametrize(
    ("requested_tier", "execution_tier"),
    [
        ("bronze", None),
        ("silver", None),
        ("gold", None),
        ("gold", "bronze"),
    ],
)
def test_exported_plans_declare_their_effective_tier_and_verify(
    tmp_path: Path, requested_tier: str, execution_tier: str | None
) -> None:
    archive = _plan_archive(tmp_path, requested_tier, execution_tier)
    plan = _public_session(archive)["data"]["test_plan"]
    expected = TIER_STEP_FEATURES[execution_tier or requested_tier]

    assert {step["id"]: step["feature"] for step in plan["steps"]} == expected
    assert len(plan["steps"]) == len(expected)
    control = _rewrite_session(
        archive, tmp_path / "control.zip", _public_session(archive)
    )
    verify_public_archive(control)
    _build_proposal(control, _matrix(tmp_path), repo_root=tmp_path)


def _remove(steps: list[dict[str, Any]], step_id: str) -> None:
    steps[:] = [step for step in steps if step["id"] != step_id]


def _duplicate(steps: list[dict[str, Any]], step_id: str) -> None:
    steps.append(dict(next(step for step in steps if step["id"] == step_id)))


def _relabel(steps: list[dict[str, Any]], step_id: str) -> None:
    next(step for step in steps if step["id"] == step_id)["feature"] = "ac_output"


def _rename(steps: list[dict[str, Any]], step_id: str) -> None:
    next(step for step in steps if step["id"] == step_id)["id"] = "platinum_probe"


def _add_silver_step(steps: list[dict[str, Any]], step_id: str) -> None:
    template = next(step for step in steps if step["id"] == step_id)
    steps.append({**template, "id": "ac_output_cycle", "feature": "ac_output"})


@pytest.mark.parametrize(
    ("requested_tier", "execution_tier", "mutate", "step_id"),
    [
        pytest.param("bronze", None, _remove, "read_only_probe", id="bronze-missing"),
        pytest.param(
            "bronze", None, _duplicate, "read_only_probe", id="bronze-duplicate"
        ),
        pytest.param("bronze", None, _relabel, "read_only_probe", id="bronze-feature"),
        pytest.param("bronze", None, _rename, "read_only_probe", id="unknown-id"),
        pytest.param(
            "bronze", None, _add_silver_step, "read_only_probe", id="bronze-extra"
        ),
        pytest.param("silver", None, _remove, "basic_reconnect", id="silver-missing"),
        pytest.param(
            "gold", None, _remove, "minimum_output_requirement", id="gold-missing"
        ),
        pytest.param("gold", None, _relabel, "guarded_recovery", id="gold-feature"),
        pytest.param(
            "gold",
            "bronze",
            _add_silver_step,
            "read_only_probe",
            id="downgraded-extra",
        ),
    ],
)
def test_inconsistent_plan_declarations_are_rejected_at_archive_boundary(
    tmp_path: Path,
    requested_tier: str,
    execution_tier: str | None,
    mutate: Any,
    step_id: str,
) -> None:
    archive = _plan_archive(tmp_path, requested_tier, execution_tier)
    session = _public_session(archive)
    mutate(session["data"]["test_plan"]["steps"], step_id)
    changed = _rewrite_session(archive, tmp_path / "changed.zip", session)

    with pytest.raises(HAAPIError, match="Invalid public guided tier plan"):
        verify_public_archive(changed)
    matrix = _matrix(tmp_path)
    before = matrix.read_bytes()
    with pytest.raises(HAAPIError, match="Invalid public guided tier plan"):
        _build_proposal(changed, matrix, repo_root=tmp_path)
    assert matrix.read_bytes() == before
