"""Exported environment and build provenance contracts."""

import json
from pathlib import Path
import pytest
from typing import Any
from scripts.hil.api import HAAPIError
from scripts.hil.evidence import export_archive, verify_public_archive
from scripts.hil.storage import write_run
from tests.hil.support.tier_plans import complete_plan_steps


def _archive_contents(path: Path) -> tuple[dict[str, Any], dict[str, bytes], str]:
    result = verify_public_archive(path, include_contents=True)
    assert isinstance(result, tuple)
    return result


def test_real_environment_checkout_and_mismatch_facts_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hil import environment

    monkeypatch.setattr(
        environment,
        "local_commit",
        lambda: {"value": "a" * 40, "source": "runner_git_checkout", "verified": True},
    )
    monkeypatch.setattr(environment, "local_manifest_version", lambda: "2.0.0")
    monkeypatch.setattr(
        environment, "_local_integration_snapshot", lambda: ("a" * 64, [])
    )
    monkeypatch.setattr(environment, "_checkout_clean", lambda paths: True)
    env = environment.build_environment(
        {"version": "2026.11.3", "installation_type": "Home Assistant OS"},
        {"version": "1.0.0"},
        remote_fingerprint="b" * 64,
    )
    write_run(
        tmp_path,
        "environment",
        env,
        {
            "schema_version": 1,
            "run_id": "0123456789abcdef",
            "qualification_status": "inconclusive",
        },
    )
    archive = export_archive(tmp_path / "environment", confirmed=True)
    manifest = verify_public_archive(archive)
    assert isinstance(manifest, dict)
    assert manifest["build_provenance"]["runner_checkout_commit"] == "a" * 40
    assert manifest["build_provenance"]["verification"] == "mismatch"
    assert manifest["build_provenance"]["checkout_fingerprint"] == "a" * 64
    assert manifest["build_provenance"]["installed_fingerprint"] == "b" * 64


def test_verified_build_provenance_survives_report_and_public_zip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hil import environment

    fingerprint = "c" * 64
    commit = "d" * 40
    monkeypatch.setattr(environment, "local_manifest_version", lambda: "0.3.0")
    monkeypatch.setattr(
        environment, "_local_integration_snapshot", lambda: (fingerprint, [])
    )
    monkeypatch.setattr(environment, "_checkout_clean", lambda paths: True)
    monkeypatch.setattr(
        environment,
        "local_commit",
        lambda: environment.observed(commit, "runner_git_checkout"),
    )
    facts = environment.build_environment(
        {"version": "2026.11.3", "installation_type": "Home Assistant Core"},
        {"version": "0.3.0"},
        remote_fingerprint=fingerprint,
    )
    assert facts["integration"]["build_match"] == "verified"
    assert facts["integration"]["installed_commit"]["value"] == commit
    assert facts["integration"]["verification_reason"] is None
    assert facts["integration"]["qualification_allowed"] is False

    run = write_run(
        tmp_path,
        "verified-build",
        facts,
        {
            "schema_version": 1,
            "run_id": "0123456789abcdef",
            "qualification_status": "inconclusive",
        },
    )
    archive = export_archive(run, confirmed=True)
    manifest, members, _ = _archive_contents(archive)
    assert manifest["build_provenance"]["verification"] == "verified"
    assert manifest["build_provenance"]["installed_commit"] == commit
    public_integration = json.loads(members["environment.json"])["data"]["integration"]
    assert public_integration["build_match"]["verified"] is True
    assert public_integration["installed_commit"]["value"] == commit
    assert commit in members["report.md"].decode()
    assert manifest["qualification_status"] == "inconclusive"


@pytest.mark.parametrize("verified", [False, True])
def test_export_projects_only_verified_runtime_capabilities(
    tmp_path: Path, verified: bool
) -> None:
    session: dict[str, Any] = {
        "schema_version": 1,
        "run_id": "0123456789abcdef",
        "qualification_status": "inconclusive",
        "runtime_capabilities": {
            "verified": verified,
            "connected": True,
            "status_fresh": True,
            "settings_fresh": True,
            "pending_transaction": False,
            "capabilities": {
                "read_telemetry": True,
                "write_output_controls": True,
            },
        },
    }
    run = write_run(tmp_path, f"runtime-{verified}", {"schema_version": 1}, session)

    archive = export_archive(run, confirmed=True)
    _manifest, members, _digest = _archive_contents(archive)
    public = json.loads(members["session.json"])["data"]["runtime_capabilities"]

    assert public["available"] is verified
    assert public["capabilities"] == (
        {"read_telemetry": True, "write_output_controls": True} if verified else {}
    )
    for field in (
        "connected",
        "status_fresh",
        "settings_fresh",
        "pending_transaction",
    ):
        expected = session["runtime_capabilities"][field] if verified else None
        assert public[field] is expected


def test_candidate_pending_authorization_survives_real_public_preview_and_export(
    tmp_path: Path,
) -> None:
    run = write_run(
        tmp_path,
        "candidate-plan",
        {"schema_version": 1},
        {
            "schema_version": 1,
            "run_id": "0123456789abcdef",
            "qualification_status": "inconclusive",
            "mode": "guided_tier",
            "test_plan": complete_plan_steps(
                {
                    "schema_version": 1,
                    "requested_tier": "silver",
                    "execution_tier": "silver",
                    "attained_tier": None,
                    "review_state": "pending",
                    "device": {
                        "model": "S500",
                        "hardware_revision": "0.1",
                        "firmware_revision": "1.0",
                        "profile": "s500-reviewed-candidate",
                        "verified_route": "local_adapter",
                        "build_provenance": {},
                    },
                    "operator_actions_estimate": 7,
                    "restoration_plan": "restore only after separate consent",
                    "steps": [
                        {
                            "id": "dc_output_cycle",
                            "feature": "dc_output",
                            "eligibility": "pending_authorization",
                            "outcome": "pending",
                            "reasons": [
                                "candidate needs a fresh, single-use backend HIL grant"
                            ],
                            "human_review": "pending",
                        }
                    ],
                }
            ),
        },
    )
    private = run
    (private / "tier-execution.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": "0123456789abcdef",
                "requested_tier": "silver",
                "execution_tier": "silver",
                "attained_tier": None,
                "review_state": "pending",
                "requested_route": "auto",
                "device": {
                    "model": "S500",
                    "hardware_version": "0.1",
                    "firmware_version": "1.0",
                },
                "steps": [],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(HAAPIError, match="explicit confirmation"):
        export_archive(run, confirmed=False)
    archive = export_archive(run, confirmed=True)

    manifest, members, _ = _archive_contents(archive)
    public_session = json.loads(members["session.json"])
    plan = public_session["data"]["test_plan"]
    assert plan["steps"][0]["eligibility"] == "pending_authorization"
    assert plan["steps"][0]["reasons"] == [
        "candidate needs a fresh, single-use backend HIL grant"
    ]
    assert plan.get("execution_tier", plan["requested_tier"]) == "silver"
    assert manifest["qualification_status"] == "inconclusive"
