from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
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
    _presence,
    _presence_item,
    _proof,
    _result,
    _stamp,
)
from scripts.hil._qualification.evaluation.gates import (
    _bronze_proof,
    _feature_pass,
    _scenario_pass,
    _soak_pass,
)


@dataclass(slots=True)
class _ScopeEvidence:
    bronze: bool
    bronze_reviews: list[dict[str, Any]]
    links: set[str] = field(default_factory=set)
    qualified: list[str] = field(default_factory=list)
    exclusions: list[str] = field(default_factory=list)
    feature_presence: dict[str, str] = field(default_factory=dict)
    latest_features: dict[str, dict[str, Any]] = field(default_factory=dict)
    latest_feature_runs: dict[str, dict[str, Any]] = field(default_factory=dict)


def _collect_scope_evidence(
    revision: dict[str, Any],
    runs: list[dict[str, Any]],
    repo_root: Path | None = None,
) -> tuple[_ScopeEvidence, list[str]]:
    reasons: list[str] = []
    links: set[str] = set()
    bronze_reviews: list[dict[str, Any]] = []
    bronze = True
    for requirement in ("identity", "protocol_probe", "fresh_telemetry"):
        proof: dict[str, Any] = {}
        for candidate in sorted(runs, key=_stamp, reverse=True):
            candidate_proof = _bronze_proof(
                candidate, revision, requirement, repo_root=repo_root
            )
            if candidate_proof:
                proof = candidate_proof
                bronze_reviews.append(_proof(candidate, requirement))
                break
        if not proof:
            bronze = False
            reasons.append(f"Bronze requires reviewed {requirement} evidence")
        else:
            links.update(
                item for item in proof.get("evidence", []) if isinstance(item, str)
            )

    feature_presence: dict[str, str] = {}
    latest_features: dict[str, dict[str, Any]] = {}
    latest_feature_runs: dict[str, dict[str, Any]] = {}
    qualified: list[str] = []
    exclusions: list[str] = []
    for scenario in ("reconnect_failover", *GOLD_SCENARIOS, "soak_24h"):
        result = _latest_outcome(runs, "scenarios", scenario, repo_root=repo_root)
        links.update(
            item for item in result.get("evidence", []) if isinstance(item, str)
        )
    for feature in ALL_FEATURES:
        feature_presence[feature] = _presence(runs, feature, repo_root=repo_root)
        latest_features[feature] = _latest_outcome(
            runs, "write_capabilities", feature, repo_root=repo_root
        )
        latest_feature_runs[feature] = (
            _latest_run(runs, "write_capabilities", feature, repo_root=repo_root) or {}
        )
        result = latest_features[feature]
        links.update(
            item for item in result.get("evidence", []) if isinstance(item, str)
        )
        if _feature_pass(
            result, latest_feature_runs[feature], revision, feature, repo_root=repo_root
        ):
            qualified.append(feature)
        if feature_presence[feature] == "absent":
            exclusions.append(feature)
        elif (
            feature in ALL_FEATURES[3:]
            and feature_presence[feature] == "unknown"
            and _contract_excluded(revision, feature, repo_root=repo_root)
        ):
            exclusions.append(f"{feature} (excluded/unverified; safely disabled)")
    return (
        _ScopeEvidence(
            bronze=bronze,
            bronze_reviews=bronze_reviews,
            links=links,
            qualified=qualified,
            exclusions=exclusions,
            feature_presence=feature_presence,
            latest_features=latest_features,
            latest_feature_runs=latest_feature_runs,
        ),
        reasons,
    )


def _silver_decision(
    revision: dict[str, Any],
    runs: list[dict[str, Any]],
    evidence: _ScopeEvidence,
    repo_root: Path | None = None,
) -> tuple[bool, list[str], list[dict[str, Any]]]:
    reasons: list[str] = []
    reconnect_run = (
        _latest_run(runs, "scenarios", "reconnect_failover", repo_root=repo_root) or {}
    )
    reconnect = _result(reconnect_run, "scenarios", "reconnect_failover")
    silver = _scenario_pass(
        reconnect, reconnect_run, revision, "reconnect_failover", repo_root=repo_root
    )
    applicable_basic = [
        feature
        for feature in BASIC_OUTPUTS
        if evidence.feature_presence[feature] != "absent"
    ]
    passed_basic = [
        feature
        for feature in applicable_basic
        if _feature_pass(
            evidence.latest_features[feature],
            evidence.latest_feature_runs[feature],
            revision,
            feature,
            repo_root=repo_root,
        )
    ]
    for feature in BASIC_OUTPUTS:
        state = evidence.feature_presence[feature]
        outcome = evidence.latest_features[feature].get("status")
        if state == "unknown":
            silver = False
            reasons.append(
                f"Silver requires reviewed present/absent inventory for {feature}"
            )
        elif state == "present" and not _feature_pass(
            evidence.latest_features[feature],
            evidence.latest_feature_runs.get(feature, {}),
            revision,
            feature,
            repo_root=repo_root,
        ):
            silver = False
            reasons.append(
                f"Silver requires supervised on/off PASS for {feature}; "
                f"latest result is {outcome or 'missing'}"
            )
        elif state == "absent" and outcome == "pass":
            silver = False
            reasons.append(f"Silver has conflicting PASS for reviewed-absent {feature}")
    if not passed_basic:
        silver = False
        reasons.append(
            "Silver requires at least one physically present basic output PASS"
        )
    if not silver:
        reasons.append("Silver requires a reviewed basic reconnect PASS")
        return False, reasons, []

    reviews = [*evidence.bronze_reviews, reconnect]
    reviews.extend(
        _presence_item(runs, feature)
        for feature in BASIC_OUTPUTS
        if evidence.feature_presence[feature] in {"present", "absent"}
    )
    reviews.extend(
        evidence.latest_features[feature]
        for feature in BASIC_OUTPUTS
        if evidence.feature_presence[feature] == "present"
        and _feature_pass(
            evidence.latest_features[feature],
            evidence.latest_feature_runs[feature],
            revision,
            feature,
            repo_root=repo_root,
        )
    )
    return True, reasons, reviews


def _gold_decision(
    revision: dict[str, Any],
    runs: list[dict[str, Any]],
    evidence: _ScopeEvidence,
    silver_reviews: list[dict[str, Any]],
    repo_root: Path | None = None,
) -> tuple[bool, list[str], list[dict[str, Any]]]:
    reasons: list[str] = []
    gold = True
    for feature in ALL_FEATURES:
        state = evidence.feature_presence[feature]
        result = evidence.latest_features[feature].get("status")
        if (
            feature in ALL_FEATURES[3:]
            and state == "unknown"
            and _contract_excluded(revision, feature, repo_root=repo_root)
        ):
            continue
        if state == "unknown":
            gold = False
            reasons.append(
                f"Gold requires declared present/absent inventory for {feature}"
            )
        elif state == "present" and not _feature_pass(
            evidence.latest_features[feature],
            evidence.latest_feature_runs[feature],
            revision,
            feature,
            repo_root=repo_root,
        ):
            gold = False
            reasons.append(
                f"Gold requires a reviewed PASS for declared {feature}; latest result is {result or 'missing'}"
            )
        elif state == "absent" and result == "pass":
            gold = False
            reasons.append(f"Gold has conflicting PASS for reviewed-absent {feature}")
    for scenario in GOLD_SCENARIOS:
        scenario_run = (
            _latest_run(runs, "scenarios", scenario, repo_root=repo_root) or {}
        )
        if not _scenario_pass(
            _result(scenario_run, "scenarios", scenario),
            scenario_run,
            revision,
            scenario,
            repo_root=repo_root,
        ):
            gold = False
            reasons.append(f"Gold requires reviewed {scenario} PASS")
    if not gold:
        return False, reasons, []

    reviews = list(silver_reviews)
    reviews.extend(
        _presence_item(runs, feature)
        for feature in ALL_FEATURES
        if evidence.feature_presence[feature] in {"present", "absent"}
    )
    reviews.extend(
        evidence.latest_features[feature]
        for feature in ALL_FEATURES
        if _feature_pass(
            evidence.latest_features[feature],
            evidence.latest_feature_runs[feature],
            revision,
            feature,
            repo_root=repo_root,
        )
    )
    reviews.extend(
        _result(
            _latest_run(runs, "scenarios", scenario, repo_root=repo_root) or {},
            "scenarios",
            scenario,
        )
        for scenario in GOLD_SCENARIOS
    )
    contracts = revision.get("feature_contract")
    reviews.extend(
        contracts[feature]
        for feature in ALL_FEATURES[3:]
        if evidence.feature_presence[feature] == "unknown"
        and _contract_excluded(revision, feature, repo_root=repo_root)
        and isinstance(contracts, dict)
    )
    return True, reasons, reviews


def _tier_for_scope(
    revision: dict[str, Any],
    firmware: str,
    route: str,
    runs: list[dict[str, Any]],
    repo_root: Path | None = None,
) -> dict[str, Any]:
    evidence, reasons = _collect_scope_evidence(revision, runs, repo_root=repo_root)
    if not evidence.bronze:
        return _report(
            revision,
            firmware,
            route,
            "unqualified",
            reasons,
            evidence.links,
            evidence.qualified,
            evidence.exclusions,
            evidence.feature_presence,
            assurance={"bronze": "unknown", "silver": "unknown", "gold": "unknown"},
        )

    bronze_assurance = _assurance_label(evidence.bronze_reviews)
    silver, silver_reasons, silver_reviews = _silver_decision(
        revision, runs, evidence, repo_root=repo_root
    )
    reasons.extend(silver_reasons)
    if not silver:
        return _report(
            revision,
            firmware,
            route,
            "bronze",
            reasons,
            evidence.links,
            evidence.qualified,
            evidence.exclusions,
            evidence.feature_presence,
            assurance={
                "bronze": bronze_assurance,
                "silver": "unknown",
                "gold": "unknown",
            },
        )

    silver_assurance = _assurance_label(silver_reviews)
    gold, gold_reasons, gold_reviews = _gold_decision(
        revision, runs, evidence, silver_reviews, repo_root=repo_root
    )
    reasons.extend(gold_reasons)
    if not gold:
        return _report(
            revision,
            firmware,
            route,
            "silver",
            reasons,
            evidence.links,
            evidence.qualified,
            evidence.exclusions,
            evidence.feature_presence,
            assurance={
                "bronze": bronze_assurance,
                "silver": silver_assurance,
                "gold": "unknown",
            },
        )

    soak = _latest_outcome(runs, "scenarios", "soak_24h", repo_root=repo_root)
    soak_run = _latest_run(runs, "scenarios", "soak_24h", repo_root=repo_root) or {}
    if _soak_pass(soak, soak_run, revision, repo_root=repo_root):
        evidence.links.update(
            item for item in soak.get("evidence", []) if isinstance(item, str)
        )
        tier = "platinum"
        platinum_assurance = _assurance_label([*gold_reviews, soak])
    else:
        tier = "gold"
        platinum_assurance = "unknown"
        reasons.append(
            "Platinum requires a reviewed, uninterrupted 86,400-second soak with no resume"
        )
    return _report(
        revision,
        firmware,
        route,
        tier,
        reasons,
        evidence.links,
        evidence.qualified,
        evidence.exclusions,
        evidence.feature_presence,
        assurance={
            "bronze": bronze_assurance,
            "silver": silver_assurance,
            "gold": _assurance_label(gold_reviews),
            "platinum": platinum_assurance,
        },
    )


def _report(
    revision: dict[str, Any],
    firmware: str,
    route: str,
    tier: str,
    reasons: list[str],
    links: set[str],
    qualified: list[str],
    exclusions: list[str],
    presence: dict[str, str],
    assurance: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "tier": tier,
        "scope": {
            "model": revision.get("model"),
            "revision_id": revision.get("id"),
            "hardware_revision": revision.get("hardware_version"),
            "firmware": firmware,
            "observed_route": route,
        },
        "evidence_links": sorted(links),
        "qualified_features": sorted(set(qualified)),
        "exclusions": sorted(set(exclusions)),
        "feature_presence": presence,
        "assurance": assurance
        or {
            "bronze": "unknown",
            "silver": "unknown",
            "gold": "unknown",
            "platinum": "unknown",
        },
        "offline_regression_gate": OFFLINE_REGRESSION_GATE,
        "unmet_requirements": sorted(set(reasons)) if tier != "platinum" else [],
    }
