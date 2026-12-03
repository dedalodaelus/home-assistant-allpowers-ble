"""Deterministic, evidence-only hardware support tier evaluation."""

from __future__ import annotations

from typing import Any

from scripts.hil._qualification.evaluation.evidence import (
    ALL_FEATURES,
    BASIC_OUTPUTS,
    GOLD_SCENARIOS,
    OFFLINE_REGRESSION_GATE,
    _assurance_label,
    _contract_excluded,
    _latest_outcome,
    _latest_run,
    _pass,
    _presence,
    _presence_item,
    _proof,
    _result,
    _review_record,
    _reviewed_fail,
    _scope_run,
    _stamp,
)
from scripts.hil._qualification.evaluation.artifacts import (
    _read_artifact,
    _scope_artifact,
    _scope_matches,
)
from scripts.hil._qualification.proofs.soak import normalize_soak_evidence
from scripts.hil._qualification.evaluation.gates import (
    _bound_capture,
    _bound_restoration,
    _bronze_proof,
    _feature_pass,
    _output_pass,
    _restoration_pass,
    _scenario_pass,
    _soak_pass,
)
from scripts.hil._qualification.evaluation.calculation import _report, _tier_for_scope
from pathlib import Path
from scripts.hil._qualification.context import resolve_root

__all__ = [
    "ALL_FEATURES",
    "BASIC_OUTPUTS",
    "GOLD_SCENARIOS",
    "OFFLINE_REGRESSION_GATE",
    "_assurance_label",
    "_bound_capture",
    "_bound_restoration",
    "_bronze_proof",
    "_contract_excluded",
    "_feature_pass",
    "_latest_outcome",
    "_latest_run",
    "_output_pass",
    "_pass",
    "_presence",
    "_presence_item",
    "_proof",
    "_read_artifact",
    "_report",
    "_restoration_pass",
    "_result",
    "_review_record",
    "_reviewed_fail",
    "_scenario_pass",
    "_scope_artifact",
    "_scope_matches",
    "_scope_run",
    "_soak_pass",
    "_stamp",
    "_tier_for_scope",
    "evaluate_tiers",
    "normalize_soak_evidence",
]


def evaluate_tiers(
    matrix: dict[str, Any], *, repo_root: Path | None = None
) -> dict[str, Any]:
    """Calculate the highest evidence-supported tier independently per exact scope."""
    root = resolve_root(repo_root)
    results: list[dict[str, Any]] = []
    for revision in matrix.get("revisions", []):
        if not isinstance(revision, dict):
            continue
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for run in revision.get("runs", []):
            if _scope_run(run, repo_root=root):
                grouped.setdefault((run["firmware_version"], run["route"]), []).append(
                    run
                )
        for (firmware, route), runs in sorted(grouped.items()):
            results.append(
                _tier_for_scope(revision, firmware, route, runs, repo_root=root)
            )
        if not grouped:
            results.append(
                {
                    "tier": "unqualified",
                    "scope": {
                        "model": revision.get("model"),
                        "revision_id": revision.get("id"),
                        "hardware_revision": revision.get("hardware_version"),
                        "firmware": None,
                        "observed_route": None,
                    },
                    "evidence_links": [],
                    "qualified_features": [],
                    "exclusions": [],
                    "feature_presence": {
                        feature: "unknown" for feature in ALL_FEATURES
                    },
                    "offline_regression_gate": OFFLINE_REGRESSION_GATE,
                    "unmet_requirements": [
                        "No production run has an exact firmware and verified observed route"
                    ],
                }
            )
    results.sort(
        key=lambda item: (
            str(item["scope"]["revision_id"]),
            item["scope"]["firmware"],
            item["scope"]["observed_route"],
        )
    )
    return {"schema_version": 1, "tiers": results}
