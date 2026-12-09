"""Render public HIL evidence reports from validated public records."""

from __future__ import annotations

from typing import Any


def _scenario_steps_text(scenarios: dict[str, Any]) -> str:
    step_lines = []
    for row in scenarios.get("steps", []):
        refs = ", ".join(f"`{ref}`" for ref in row["evidence"])
        evidence_text = refs if refs else "evidence unavailable"
        if row["missing_evidence"]:
            evidence_text += " (incomplete)"
        cleanup_refs = ", ".join(f"`{ref}`" for ref in row["cleanup_evidence"])
        if cleanup_refs or row["cleanup_missing_evidence"]:
            evidence_text += "; cleanup evidence " + (
                cleanup_refs if cleanup_refs else "unavailable"
            )
            if row["cleanup_missing_evidence"]:
                evidence_text += " (incomplete)"
        if row["observation_evidence"] or row["missing_observation_evidence"]:
            observation_refs = ", ".join(
                f"`{ref}`" for ref in row["observation_evidence"]
            )
            evidence_text += "; observation evidence " + (
                observation_refs if observation_refs else "unavailable"
            )
            if row["missing_observation_evidence"]:
                evidence_text += " (incomplete)"
        for field, label in (
            ("expected", "expected"),
            ("actual", "observed"),
            ("target", "target"),
            ("limitation_reason", "limitation"),
            ("physical_observation", "physical observation"),
            ("cleanup_physical_observation", "cleanup observation"),
            ("started_at_utc", "started"),
            ("ended_at_utc", "ended"),
        ):
            if row[field] is not None:
                evidence_text += f"; {label} `{row[field]}`"
        if row["observation"]:
            summary = ", ".join(
                f"{key} `{value}`" for key, value in sorted(row["observation"].items())
            )
            evidence_text += f"; observations {summary}"
        if row["elapsed_seconds"] is not None:
            evidence_text += f"; elapsed {row['elapsed_seconds']} s"
        step_lines.append(
            f"- `{row['step_id']}`: **{row['outcome']}**; {evidence_text}"
        )
    return (
        "\n".join(step_lines)
        if step_lines
        else "No correlated scenario steps were recorded."
    )


def _read_only_snapshot(session_data: dict[str, Any]) -> str:
    if session_data.get("mode") != "read_only_preflight":
        return ""
    route = session_data.get("route", {})
    preflight = session_data.get("preflight", {})
    checks = preflight.get("checks", {})
    telemetry = session_data.get("telemetry", {})
    runtime = session_data.get("runtime_capabilities", {})
    check_text = (
        ", ".join(f"{name} `{checks[name]}`" for name in sorted(checks))
        or "unavailable"
    )
    telemetry_text = (
        ", ".join(
            f"{key} `{record['value'] if record['value'] is not None else 'unavailable'}`"
            for key, record in sorted(telemetry.items())
        )
        or "unavailable"
    )
    capability_text = (
        ", ".join(
            f"{name} `{value}`"
            for name, value in sorted(runtime.get("capabilities", {}).items())
        )
        or "unavailable"
    )
    return (
        "## Initial read-only preflight snapshot\n\n"
        + f"- Snapshot type: `{session_data['mode']}`\n"
        + f"- Requested route: `{route.get('requested', 'unavailable')}`\n"
        + f"- Preflight: `{preflight.get('overall', 'inconclusive')}`; {check_text}\n"
        + f"- Telemetry: {telemetry_text}\n"
        + f"- Runtime capabilities available: `{runtime.get('available', False)}`; "
        + f"connected `{runtime.get('connected', 'unavailable')}`, "
        + f"status fresh `{runtime.get('status_fresh', 'unavailable')}`, "
        + f"settings fresh `{runtime.get('settings_fresh', 'unavailable')}`; "
        + f"capabilities {capability_text}\n\n"
    )


def _report_intro(
    run_id: str,
    scenarios: dict[str, Any],
    tier_execution: dict[str, Any] | None,
) -> str:
    if isinstance(tier_execution, dict):
        status = "Acquisition status: pre-review evidence snapshot; hardware qualification pending."
    else:
        status = (
            "Qualification: **inconclusive**. This report summarizes collected "
            "software evidence and does not qualify hardware or prove RF behavior."
        )
    scenario = (
        f"Scenario: `{scenarios.get('scenario_id', 'unavailable')}`\n\n"
        if scenarios.get("scenario_id")
        else ""
    )
    return f"# HIL evidence report\n\nRun: `{run_id}`\n\n{scenario}{status}"


def _gatt_summary(
    tier_execution: dict[str, Any] | None,
    event_count: int,
    capture_count: int,
    route_summary: str,
) -> str:
    if isinstance(tier_execution, dict):
        return (
            f"GATT evidence: {event_count} allowlisted events across {capture_count} "
            f"captures; observed route `{route_summary}`.\n\n"
        )
    return f"GATT evidence: {event_count} allowlisted events across {capture_count} captures.\n\n"


def _guided_step_details(
    step_id: str,
    step: dict[str, Any],
    artifacts_by_id: dict[str, Any],
    bronze_read_only: dict[str, Any] | None,
) -> list[str]:
    details = []
    references = step.get("machine_evidence", [])
    if isinstance(references, list):
        for reference in references:
            if not isinstance(reference, dict):
                continue
            artifact_id = reference.get("artifact_id")
            if not isinstance(artifact_id, str):
                continue
            artifact = artifacts_by_id.get(artifact_id)
            if not isinstance(artifact, dict):
                continue
            if isinstance(artifact.get("outcome"), str):
                details.append(f"artifact outcome `{artifact['outcome']}`")
            for key in (
                "physical_change_outcome",
                "physical_restore_outcome",
                "final_restore_outcome",
            ):
                if isinstance(artifact.get(key), str):
                    details.append(f"{key.replace('_', ' ')} `{artifact[key]}`")
            details.extend(_output_cycle_details(artifact.get("output_cycles")))
    if step_id in {
        "read_only_probe",
        "physical_plausibility_observation",
    } and isinstance(bronze_read_only, dict):
        observation = bronze_read_only.get("physical_observation")
        if isinstance(observation, str):
            details.append(f"operator-reported physical plausibility `{observation}`")
        if bronze_read_only.get("fresh_verified_samples") is True:
            details.append("fresh verified telemetry samples present")
        elif bronze_read_only.get("fresh_verified_samples") is False:
            details.append("fresh verified telemetry samples missing")
        if bronze_read_only.get("protocol_probe") in {"verified", "inconclusive"}:
            details.append(
                f"read-only protocol probe `{bronze_read_only['protocol_probe']}`"
            )
    return details


def _output_cycle_details(cycles: Any) -> list[str]:
    if not isinstance(cycles, list):
        return []
    valid_outcomes = {"correct", "incorrect", "unable_to_observe"}
    details = []
    for index, cycle in enumerate(cycles[:2], start=1):
        if not isinstance(cycle, dict):
            continue
        initial = cycle.get("initial_state")
        target = cycle.get("target_state")
        change = cycle.get("physical_change_outcome")
        restore = cycle.get("physical_restore_outcome")
        if (
            isinstance(initial, str)
            and initial in {"on", "off"}
            and isinstance(target, str)
            and target in {"on", "off"}
            and isinstance(change, str)
            and change in valid_outcomes
            and isinstance(restore, str)
            and restore in valid_outcomes
        ):
            details.append(
                f"output cycle {index} ({initial} to {target}): "
                f"physical change `{change}`; physical restoration `{restore}`"
            )
    return details


def _render_report(
    run_id: str,
    environment: dict[str, Any],
    session: dict[str, Any],
    scenarios: dict[str, Any],
    event_count: int,
    capture_count: int,
    route_summary: str,
    tier_execution: dict[str, Any] | None = None,
    tier_artifacts: dict[str, Any] | None = None,
    bronze_read_only: dict[str, Any] | None = None,
    capture_stats: list[dict[str, Any]] | None = None,
) -> bytes:
    env_data = environment.get("data", {})
    ha_facts = env_data.get("home_assistant", {})
    integration_facts = env_data.get("integration", {})
    device = session.get("data", {}).get("device", {})
    session_data = session.get("data", {})
    model = device.get("model", {}).get("value", "unavailable")
    firmware = device.get("firmware_version", {}).get("value", "unavailable")
    hardware = device.get("hardware_version", {}).get("value", "unavailable")
    read_only_text = _read_only_snapshot(session_data)
    steps_text = _scenario_steps_text(scenarios)
    guided_text = ""
    if isinstance(tier_execution, dict):
        artifact_values = (
            tier_artifacts.get("artifacts", [])
            if isinstance(tier_artifacts, dict)
            else []
        )
        artifacts_by_id = {}
        for item in artifact_values:
            if not isinstance(item, dict):
                continue
            artifact_id = item.get("artifact_id")
            content = item.get("content")
            if isinstance(artifact_id, str) and isinstance(content, dict):
                artifacts_by_id[artifact_id] = content
        guided_lines = []
        steps = tier_execution.get("steps", [])
        if isinstance(steps, list):
            for step in steps:
                if not isinstance(step, dict):
                    continue
                step_id = step.get("step_id")
                outcome = step.get("outcome")
                if not isinstance(step_id, str) or not isinstance(outcome, str):
                    continue
                details = _guided_step_details(
                    step_id, step, artifacts_by_id, bronze_read_only
                )
                guided_lines.append(
                    f"- `{step_id}`: **{outcome}**"
                    + (
                        "; " + "; ".join(details)
                        if details
                        else "; supporting details unavailable"
                    )
                )
        guided_steps = "\n".join(guided_lines) or "No guided tier steps were recorded."
        requested_tier = tier_execution.get("requested_tier", "unavailable")
        execution_tier = tier_execution.get("execution_tier", requested_tier)
        requested_route = session_data.get("route", {}).get("requested", "unavailable")
        build_match = integration_facts.get("build_match", {}).get(
            "value", "unverified"
        )
        scenario_note = (
            "No correlated scenario steps were recorded; guided tier steps above are a separate acquisition record."
            if not scenarios.get("steps")
            else "Correlated scenario steps and guided tier steps are separate evidence records."
        )
        safe_captures = capture_stats if isinstance(capture_stats, list) else []
        complete_captures = sum(row.get("complete") is True for row in safe_captures)
        dropped_events = sum(
            row.get("dropped_events", 0)
            for row in safe_captures
            if type(row.get("dropped_events", 0)) is int
        )
        dropped_frames = sum(
            row.get("dropped_frames", 0)
            for row in safe_captures
            if type(row.get("dropped_frames", 0)) is int
        )
        guided_text = (
            "## Guided tier acquisition\n\n"
            + f"- Requested tier: `{requested_tier}`; executed tier: `{execution_tier}`\n"
            + f"- Requested BLE route: `{requested_route}`; observed route: `{route_summary}`\n"
            + f"- Installed build identity: `{build_match}`\n"
            + f"- Capture summary: {complete_captures}/{len(safe_captures)} complete; {dropped_events} dropped events; {dropped_frames} dropped frames.\n"
            + "- Acquisition status: pre-review snapshot; hardware qualification pending.\n\n"
            + guided_steps
            + "\n\n"
            + scenario_note
            + "\n\n"
        )
    report = (
        _report_intro(
            run_id,
            scenarios,
            tier_execution,
        )
        + "\n\n"
        + "## Environment\n\n"
        + f"- Home Assistant: {ha_facts.get('version', {}).get('value', 'unavailable')}\n"
        + f"- Integration manifest version: {integration_facts.get('installed_manifest_version', {}).get('value', 'unavailable')} (installed build identity {integration_facts.get('build_match', {}).get('value', 'unverified')})\n"
        + f"- Installed integration commit: {integration_facts.get('installed_commit', {}).get('value') or integration_facts.get('verification_reason', {}).get('value', 'unverified')}\n"
        + f"- Device: {model}; hardware {hardware}; firmware {firmware}\n"
        + f"- Observed GATT route: {route_summary}\n\n"
        + read_only_text
        + guided_text
        + "## Scenario results\n\n"
        + steps_text
        + "\n\n"
        + _gatt_summary(tier_execution, event_count, capture_count, route_summary)
        + "## Limitations\n\n- Event payloads and frame bytes are omitted by policy.\n- Missing or uncorrelated observations remain inconclusive.\n- Review `hil-evidence.zip` locally before attaching it manually to an issue or PR.\n"
    )
    return report.encode()
