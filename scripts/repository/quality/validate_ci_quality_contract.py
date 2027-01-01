"""Structural contracts for required steps in the CI quality job."""

from __future__ import annotations

from typing import Any

PROMOTION_IF = "github.event_name == 'pull_request' && github.event.pull_request.base.ref == 'main'"
PYLINT_IF = "always() && steps.dependencies.outcome == 'success' && steps.sync_policy.outcome == 'success' && steps.pre_commit.outcome == 'success' && steps.pre_commit_clean.outcome == 'success' && steps.repository_policy.outcome == 'success' && steps.ha_candidate_validation.outcome == 'success'"
AUDIT_RUN = (
    'python -m scripts.quality_audit run --source-root . --audit-sha "$AUDIT_SHA" '
    '--baseline-ref "$BASELINE_SHA" --evidence-kind promotion-ci '
    '--output-dir "$AUDIT_OUTPUT"'
)


def _normalized(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _steps(errors: list[str], job: dict[str, Any], label: str) -> list[Any]:
    steps = job.get("steps")
    if not isinstance(steps, list):
        errors.append(f"CI {label} job must define a steps list")
        return []
    return steps


def _unique_step(
    errors: list[str], steps: list[Any], step_id: str
) -> dict[str, Any] | None:
    matches = [
        step for step in steps if isinstance(step, dict) and step.get("id") == step_id
    ]
    if len(matches) != 1:
        errors.append(f"CI quality step '{step_id}' must appear exactly once")
        return None
    return matches[0]


def _expect_field(
    errors: list[str], step_id: str, step: dict[str, Any], field: str, expected: str
) -> None:
    if field.startswith(("env.", "with.")):
        section_name, key = field.split(".", 1)
        section = step.get(section_name)
        actual = section.get(key) if isinstance(section, dict) else None
    else:
        actual = step.get(field)
    valid = (
        _normalized(actual) == _normalized(expected)
        if field == "if"
        else actual == expected
    )
    if not valid:
        errors.append(f"CI quality step '{step_id}' has an invalid {field}")


def _validate_continue_on_error(
    errors: list[str], step_id: str, step: dict[str, Any]
) -> None:
    if "continue-on-error" in step and step["continue-on-error"] != "false":
        errors.append(f"CI quality step '{step_id}' must not tolerate errors")


def _validate_quality_step(
    errors: list[str],
    steps: list[Any],
    step_id: str,
    *,
    required_if: str | None = None,
    fields: dict[str, str] | None = None,
    run: str | None = None,
    upload: bool = False,
) -> None:
    step = _unique_step(errors, steps, step_id)
    if step is None:
        return
    if required_if is None:
        if "if" in step:
            errors.append(f"CI quality step '{step_id}' has an invalid if condition")
    else:
        _expect_field(errors, step_id, step, "if", required_if)
    _validate_continue_on_error(errors, step_id, step)
    if run is not None:
        actual = step.get("run")
        if not isinstance(actual, str) or actual.strip() != run:
            errors.append(f"CI quality step '{step_id}' has an invalid run command")
    if upload:
        uses = step.get("uses")
        if not isinstance(uses, str) or not uses.startswith("actions/upload-artifact@"):
            errors.append(f"CI quality step '{step_id}' has an invalid uses action")
    for field, expected in (fields or {}).items():
        _expect_field(errors, step_id, step, field, expected)


def _validate_quality_job(errors: list[str], quality: dict[str, Any]) -> None:
    if "if" in quality:
        errors.append("CI quality job must not have an if condition")
    if "continue-on-error" in quality and quality["continue-on-error"] != "false":
        errors.append("CI quality job must not tolerate errors")
    steps = _steps(errors, quality, "quality")
    checkout_steps = [
        step
        for step in steps
        if isinstance(step, dict)
        and isinstance(step.get("uses"), str)
        and step["uses"].startswith("actions/checkout@")
    ]
    if len(checkout_steps) != 1:
        errors.append("CI quality job must have exactly one actions/checkout step")
    else:
        checkout = checkout_steps[0]
        checkout_with = checkout.get("with", {})
        if not isinstance(checkout_with, dict):
            errors.append("CI quality checkout step has malformed with fields")
        elif "ref" in checkout_with or "repository" in checkout_with:
            errors.append(
                "CI quality checkout step must not override ref or repository"
            )

    audit_fields = {
        "env.AUDIT_SHA": "${{ github.sha }}",
        "env.BASELINE_SHA": "${{ github.event.pull_request.base.sha }}",
        "env.AUDIT_OUTPUT": "${{ runner.temp }}/structural-quality",
    }
    required_steps: tuple[
        tuple[str, str | None, dict[str, str], str | None, bool], ...
    ] = (
        ("structural_audit", PROMOTION_IF, audit_fields, AUDIT_RUN, False),
        (
            "upload_structural_audit_reports",
            f"always() && {PROMOTION_IF}",
            {
                "with.name": "structural-quality-${{ github.sha }}",
                "with.path": "${{ runner.temp }}/structural-quality",
                "with.if-no-files-found": "error",
            },
            None,
            True,
        ),
        ("pre_commit", None, {}, "pre-commit run --all-files", False),
        ("mypy", None, {}, "mypy", False),
        (
            "pylint",
            PYLINT_IF,
            {},
            "pylint --errors-only --recursive=y custom_components scripts tests",
            False,
        ),
        ("dependencies", None, {}, None, False),
        ("sync_policy", None, {}, None, False),
        ("pre_commit_clean", None, {}, None, False),
        ("repository_policy", None, {}, None, False),
        ("ha_candidate_validation", None, {}, None, False),
    )
    for step_id, required_if, fields, run, upload in required_steps:
        _validate_quality_step(
            errors,
            steps,
            step_id,
            required_if=required_if,
            fields=fields,
            run=run,
            upload=upload,
        )


def _validate_quality_aggregate(errors: list[str], aggregate: dict[str, Any]) -> None:
    steps = _steps(errors, aggregate, "quality_aggregate")
    gate = _unique_step(errors, steps, "gate")
    if gate is not None:
        if "if" in gate:
            errors.append(
                "CI quality_aggregate step 'gate' has an invalid if condition"
            )
        if "continue-on-error" in gate and gate["continue-on-error"] != "false":
            errors.append("CI quality_aggregate step 'gate' must not tolerate errors")


def validate_ci_quality_contract(errors: list[str], jobs: Any) -> None:
    """Validate required quality steps from the already parsed CI job map."""
    if not isinstance(jobs, dict):
        errors.append("CI workflow jobs must be a mapping")
        return
    quality = jobs.get("quality")
    if not isinstance(quality, dict):
        errors.append("CI must define the quality job as a mapping")
    else:
        _validate_quality_job(errors, quality)
    aggregate = jobs.get("quality_aggregate")
    if not isinstance(aggregate, dict):
        errors.append("CI must define the quality_aggregate job as a mapping")
    else:
        _validate_quality_aggregate(errors, aggregate)
