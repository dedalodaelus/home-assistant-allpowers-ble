"""Regression tests for qualification validator and tier module ownership."""

from __future__ import annotations

import subprocess
import sys


def test_tier_evaluator_does_not_import_the_validator_peer() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from scripts.hil.tiers import evaluate_tiers; "
            "assert 'scripts.hil.qualification_validation' not in sys.modules",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_validator_facade_retains_matrix_and_shared_proof_imports() -> None:
    from scripts.hil import qualification_validation as validator
    from scripts.hil._qualification.provenance import _evidence_digests
    from scripts.hil._qualification.validation.matrix import validate_matrix

    assert validator.validate_matrix is validate_matrix
    assert validator._evidence_digests is _evidence_digests
