"""Reviewer identity and assurance prompt."""

from __future__ import annotations

from . import support as _wizard


def _reviewer_identity(
    reviewable: list[tuple[str, dict[str, _wizard.Any]]],
    reconnect_candidate: dict[str, _wizard.Any] | None,
    absence_candidates: list[dict[str, _wizard.Any]],
    exclusion_candidates: list[dict[str, _wizard.Any]],
    expected_assurance: str | None,
) -> tuple[str | None, str]:
    reviewed_by = None
    assurance = "unknown"
    if (
        reviewable
        or reconnect_candidate is not None
        or absence_candidates
        or exclusion_candidates
    ):
        if expected_assurance is None:
            _wizard.present(
                "Assurance: [1] operator_attested  [2] independently_reviewed"
            )
            assurance = {
                "1": "operator_attested",
                "operator_attested": "operator_attested",
                "2": "independently_reviewed",
                "independently_reviewed": "independently_reviewed",
            }.get(
                _wizard.prompt_text(
                    "Choose assurance (default unknown): ",
                    choices=("1", "2"),
                    default="unknown",
                )
                .strip()
                .lower(),
                "unknown",
            )
        else:
            assurance = expected_assurance
            _wizard.present(f"Assurance selected by onboarding: {assurance}")
        reviewer_identifier = _wizard.prompt_text(
            "Person attesting (public identifier): "
        ).strip()
        if _wizard.re.fullmatch(r"[A-Za-z0-9_. -]{1,80}", reviewer_identifier):
            reviewed_by = reviewer_identifier
            if assurance == "independently_reviewed" and not _wizard._confirm(
                "Explicitly declare that you are a different person from the HIL operator? [no/yes] (default no): "
            ):
                assurance = "unknown"
        else:
            _wizard.present(
                "Invalid reviewer identifier; all observations remain inconclusive."
            )
    return reviewed_by, assurance
