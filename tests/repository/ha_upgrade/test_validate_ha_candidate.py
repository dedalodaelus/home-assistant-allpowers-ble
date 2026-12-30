"""Tests for the advisory-only Home Assistant version proposal guard."""

import re
from pathlib import Path

import pytest
from scripts.repository.ha_upgrade.validate_ha_candidate import (
    validate_candidate,
    validate_proposal_update,
    validate_upgrade_paths,
    validate_upgrade_workflow,
)
from scripts.repository.ha_upgrade.support_baseline import UPGRADE_PATHS

ACTIVE = """# BEGIN HA TEST STACK (managed by scripts/sync_ha_test_deps.py)
homeassistant==2026.11.3
pytest-homeassistant[bluetooth]==2026.11.3
# END HA TEST STACK
"""

VALID_DEPENDABOT = """version: 2
updates:
  - package-ecosystem: pip
    directory: /requirements/ha-candidate
    target-branch: devel
    allow:
      - dependency-name: homeassistant
    schedule:
      interval: monthly
    open-pull-requests-limit: 1
    labels:
      - ha-version-proposal
"""


def _publisher_text() -> str:
    return "\n".join(
        Path(path).read_text(encoding="utf-8")
        for path in (
            "scripts/ha_upgrade/publisher.py",
            "scripts/ha_upgrade/publisher_support.py",
            "scripts/ha_upgrade/publication.py",
            "scripts/ha_upgrade/supersession.py",
            "scripts/ha_upgrade/remote.py",
            "scripts/repository/ha_upgrade/support_baseline.py",
            "scripts/repository/ha_upgrade/version.py",
            "scripts/repository/ha_upgrade/prepare_ha_upgrade.py",
        )
    )


def test_candidate_must_match_active_ha_baseline() -> None:
    assert validate_candidate(ACTIVE, "homeassistant==2026.11.3\n") == []
    errors = validate_candidate(ACTIVE, "homeassistant==2026.11.4\n")
    assert "must contain only the selected baseline" in errors[0]


def test_candidate_must_contain_only_one_homeassistant_pin() -> None:
    errors = validate_candidate(ACTIVE, "homeassistant==2026.11.3\nbleak==3.0.2\n")
    assert "must contain only the selected baseline" in errors[0]


def test_candidate_rejects_mismatched_official_fixture_version() -> None:
    active = ACTIVE.replace(
        "pytest-homeassistant[bluetooth]==2026.11.3",
        "pytest-homeassistant[bluetooth]==2026.11.2",
    )

    errors = validate_candidate(active, "homeassistant==2026.11.3\n")

    assert "must match the selected Home Assistant" in errors[0]


def test_proposal_dependabot_entry_is_narrow_and_low_volume() -> None:
    assert validate_proposal_update(VALID_DEPENDABOT) == []


def test_proposal_dependabot_entry_rejects_other_packages() -> None:
    invalid = VALID_DEPENDABOT.replace(
        "dependency-name: homeassistant", "dependency-name: bleak"
    )
    assert "allow only homeassistant" in validate_proposal_update(invalid)[0]


def test_upgrade_workflow_uses_trusted_code_and_waits_for_pr_ci() -> None:
    workflow = Path(".github/workflows/prepare-ha-upgrade.yml").read_text(
        encoding="utf-8"
    )
    ci = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert validate_upgrade_workflow(workflow, ci) == []


def test_upgrade_workflow_uses_a_pinned_repo_scoped_app_token_after_validation() -> (
    None
):
    workflow = Path(".github/workflows/prepare-ha-upgrade.yml").read_text(
        encoding="utf-8"
    )
    ci = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    workflow, replacements = re.subn(
        r"actions/create-github-app-token@[0-9a-f]{40}",
        "actions/create-github-app-token@v3",
        workflow,
    )
    assert replacements == 1

    errors = validate_upgrade_workflow(workflow, ci)

    assert any("pinned to a full SHA" in error for error in errors)


def test_upgrade_workflow_rejects_write_permissions_on_default_token() -> None:
    workflow = Path(".github/workflows/prepare-ha-upgrade.yml").read_text(
        encoding="utf-8"
    )
    ci = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    workflow = workflow.replace("      contents: read\n", "      contents: write\n", 1)

    errors = validate_upgrade_workflow(workflow, ci)

    assert any("job token must be read-only" in error for error in errors)


@pytest.mark.parametrize(
    "replacement",
    [
        '          uv venv --python "$(command -v python)" .venv\n',
        '          echo "$GITHUB_WORKSPACE/.venv/bin" >> "$GITHUB_PATH"\n'
        '          uv venv --python "$(command -v python)" .venv\n',
    ],
    ids=("missing-registration", "registration-before-creation"),
)
def test_upgrade_workflow_rejects_missing_or_early_venv_path_registration(
    replacement: str,
) -> None:
    workflow = Path(".github/workflows/prepare-ha-upgrade.yml").read_text(
        encoding="utf-8"
    )
    ci = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    correct_setup = (
        '          uv venv --python "$(command -v python)" .venv\n'
        '          echo "$GITHUB_WORKSPACE/.venv/bin" >> "$GITHUB_PATH"\n'
        "          python_version=$(.venv/bin/python -c 'import platform; print(platform.python_version())')\n"
        '          echo "python-version=$python_version" >> "$GITHUB_OUTPUT"\n'
    )
    workflow = workflow.replace(correct_setup, replacement)

    errors = validate_upgrade_workflow(workflow, ci)

    assert any("register .venv/bin in GITHUB_PATH after creation" in e for e in errors)


def test_upgrade_workflow_does_not_run_duplicate_compatibility_checks() -> None:
    workflow = Path(".github/workflows/prepare-ha-upgrade.yml").read_text(
        encoding="utf-8"
    )
    ci = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    workflow = workflow.replace(
        "      - name: Confirm only managed baseline files changed\n",
        "      - name: Run real Home Assistant lifecycle tests\n"
        "        run: pytest tests/homeassistant\n"
        "      - name: Confirm only managed baseline files changed\n",
    )

    errors = validate_upgrade_workflow(workflow, ci)

    assert any("leave full compatibility checks" in error for error in errors)


def test_upgrade_workflow_leaves_full_stack_resolution_to_pr_ci() -> None:
    workflow = Path(".github/workflows/prepare-ha-upgrade.yml").read_text(
        encoding="utf-8"
    )
    ci = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    workflow = workflow.replace(
        "      - name: Confirm only managed baseline files changed\n",
        "      - name: Resolve full test stack\n"
        "        run: uv pip install --python .venv/bin/python -r requirements_test.txt\n"
        "      - name: Confirm only managed baseline files changed\n",
    )

    errors = validate_upgrade_workflow(workflow, ci)

    assert any("full test-stack resolution" in error for error in errors)


def test_upgrade_workflow_has_one_ha_version_input_and_matching_fixture() -> None:
    workflow = Path(".github/workflows/prepare-ha-upgrade.yml").read_text(
        encoding="utf-8"
    )
    ci = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    workflow = workflow.replace(
        "        type: string\n",
        "        type: string\n      fixture-version:\n        type: string\n",
        1,
    )

    errors = validate_upgrade_workflow(workflow, ci)

    assert any("one HA version input" in error for error in errors)


def test_upgrade_workflow_rejects_a_malformed_version_guard() -> None:
    workflow = Path(".github/workflows/prepare-ha-upgrade.yml").read_text(
        encoding="utf-8"
    )
    ci = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    publisher = _publisher_text()
    publisher = publisher.replace('r"[0-9]+\\.[0-9]+\\.[0-9]+"', 'r".+"')

    errors = validate_upgrade_workflow(workflow, ci, publisher)

    assert any("validate a plain HA version input" in error for error in errors)


def test_upgrade_workflow_validates_before_publication() -> None:
    workflow = Path(".github/workflows/prepare-ha-upgrade.yml").read_text(
        encoding="utf-8"
    )
    ci = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    workflow = workflow.replace(
        "      - name: Confirm only managed baseline files changed\n",
        "      - name: Create or update coordinated upgrade PR\n        run: publish\n"
        "      - name: Confirm only managed baseline files changed\n",
    )

    errors = validate_upgrade_workflow(workflow, ci)

    assert any("must pass before publishing" in error for error in errors)


def test_upgrade_workflow_no_change_exits_without_publishing() -> None:
    workflow = Path(".github/workflows/prepare-ha-upgrade.yml").read_text(
        encoding="utf-8"
    )
    ci = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    publisher = _publisher_text()
    publisher = publisher.replace("if not changed_paths:", "if changed_paths:", 1)

    errors = validate_upgrade_workflow(workflow, ci, publisher)

    assert any("publisher is missing required guard" in error for error in errors)


def test_upgrade_workflow_restricts_generated_branch_and_manifests() -> None:
    workflow = Path(".github/workflows/prepare-ha-upgrade.yml").read_text(
        encoding="utf-8"
    )
    ci = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    publisher = _publisher_text()
    publisher = publisher.replace(
        'allowed_changed = {"requirements_test.txt", CANDIDATE_REQUIREMENTS}',
        'allowed_changed = {"unexpected.txt", CANDIDATE_REQUIREMENTS}',
        1,
    )

    errors = validate_upgrade_workflow(workflow, ci, publisher)

    assert any("publisher is missing required guard" in error for error in errors)


@pytest.mark.parametrize(
    ("step_name", "gate"),
    [
        ("Validate explicit version inputs", "if: always()"),
        ("Confirm only managed baseline files changed", "continue-on-error: true"),
        ("Create or update coordinated upgrade PR", "if: always()"),
    ],
)
def test_upgrade_workflow_critical_steps_cannot_bypass_success_gating(
    step_name: str, gate: str
) -> None:
    workflow = Path(".github/workflows/prepare-ha-upgrade.yml").read_text(
        encoding="utf-8"
    )
    ci = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    workflow = workflow.replace(
        f"      - name: {step_name}\n",
        f"      - name: {step_name}\n        {gate}\n",
        1,
    )

    errors = validate_upgrade_workflow(workflow, ci)

    assert any(
        "success gating" in error or "ignore failure" in error for error in errors
    )


def test_upgrade_path_guard_accepts_exact_managed_baseline_files() -> None:
    assert (
        validate_upgrade_paths([path for path in UPGRADE_PATHS if path != "hacs.json"])
        == []
    )


def test_upgrade_path_guard_rejects_hacs_minimum_changes() -> None:
    assert validate_upgrade_paths(["README.md", "hacs.json"]) == [
        "unexpected generated upgrade file(s): ['hacs.json']"
    ]


def test_upgrade_path_guard_accepts_clean_noop() -> None:
    assert validate_upgrade_paths([]) == []


def test_upgrade_path_guard_rejects_unexpected_file() -> None:
    errors = validate_upgrade_paths(["requirements_test.txt", "scripts/unexpected.py"])
    assert "scripts/unexpected.py" in errors[0]
