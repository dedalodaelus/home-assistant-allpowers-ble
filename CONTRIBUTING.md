# Contributing

Contributions are welcome when they keep protocol safety and compatibility
explicit.

## First-time contributors: start here

- Start from the latest `devel` and target `devel` with your pull request. `main`
  is for releases. This keeps your diff aligned with current development.
- [Open the GitHub comparison page](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare)
  and set the base repository to
  `dedalodaelus/home-assistant-allpowers-ble` and the base branch to `devel`.
  For a fork, choose **compare across forks**, then select your fork and feature
  branch as the head. Confirm all four selections before submitting; GitHub may
  initially select `main` as the base branch.
- Check for an existing issue and pull request before starting, then link the
  issue in your PR description.
- Use a Conventional Commits PR title, such as
  `test: cover status freshness timeout boundary`.
- Descriptive source branch names such as `fix/issue-123-description`,
  `test/...`, or `docs/...` are helpful but optional. An unfamiliar branch name
  alone is not a reason to reject useful work.
- GitHub's **Verified** badge indicates a verified commit signature. Signing
  commits is optional; see [GitHub's signing instructions](https://docs.github.com/en/authentication/managing-commit-signature-verification/signing-commits).
  Do not rewrite otherwise valid work just to obtain the badge; maintainers can
  integrate it while preserving attribution.

See the [pull request template](.github/PULL_REQUEST_TEMPLATE.md) for the
repository's safety and validation checklist.

## Support channel

- Use the public issue forms for bugs and compatibility reports:
  <https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/new/choose>
- Use private vulnerability reporting for security issues:
  <https://github.com/dedalodaelus/home-assistant-allpowers-ble/security/advisories/new>

## Before opening a change

- Search existing issues and pull requests.
- For the short, Git-based path from HIL onboarding through reviewed Bronze,
  Silver, or Gold evidence and a `devel` PR, start with the
  [HIL evidence contributor quickstart](docs/hil-contributor-quickstart.md).
- For an initial, read-only compatibility observation, use the
  [compatibility report form](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/new?template=compatibility_report.yml)
  and report model, hardware revision, firmware, observed route (or `unknown`),
  and per-feature presence/coverage. The guided HIL entry point is
  `python -m scripts.hil onboard`; see the [hardware support tier guidance](docs/compatibility.md#write-authorization-and-hardware-support-tiers)
  and [HIL CLI guide](docs/hil-cli.md). Preliminary read-only reports do not
  require packet captures. Proposing a protocol/profile change or requesting
  qualification still requires the relevant sanitized GATT/protocol evidence
  and review described below and in [Adding models](docs/adding-models.md).
- `onboard` stops before export when its requested tier, required evidence,
  connected route, installed build, or state restoration cannot be verified.
  Bronze, Silver, and Gold acquisitions remain inconclusive until an explicit
  operator attestation or separate independent review, plus the schema-v3
  evaluator, validates the exact run. The guided handoff offers both review
  routes; operator attestation does not require a second person, is not
  independent review, and does not waive physical evidence gates. If review is
  declined or interrupted after import, resume offline with the printed
  `python -m scripts.hil review --run-id archive-... --interactive` command.
  The ZIP report remains a pre-review snapshot; qualification and assurance are
  reported separately from the validated matrix. Platinum remains blocked until
  the public evidence contract can verify a continuous 24-hour soak.
- For deterministic PR descriptions, render structured facts through
  `.github/PULL_REQUEST_TEMPLATE.md` with
  `python -m scripts.generate_pr_body --data pr-facts.json --output pr.md`.
  HTML body markers in the template define where facts go; the renderer fails
  when a required marker is missing, repeated, or unknown. It preserves every
  heading and checklist item, checks only labels explicitly marked true, and
  leaves all other items unchecked. Review the generated body against the
  actual change and validation results.
- For another hardware model, provide the exact model/revision, advertised name,
  GATT service and characteristics, and sanitized packet evidence.
- Do not infer compatibility from product appearance or marketing name.
- Never test experimental output commands with a critical load connected.

## Development setup

### Dev Container (optional)

The checked-in Dev Container provides a Python 3.14 environment for development
and local CI checks. The tested target is Docker Engine on Linux. WSL2 can use
it when the Docker daemon can access the workspace; Docker Desktop or
remote-daemon forwarding is not assumed.

For a credential-minimized container, use the headless
[Dev Container CLI](https://github.com/devcontainers/cli) from a dedicated,
trusted full clone. VS Code is optional for interactive work on a trusted host,
but its Dev Containers extension can forward host Git credentials and SSH-agent
access automatically. The configuration does not disable or verify that host
integration, so VS Code is not a credential-isolated path. VS Code and WSL2
were not validated as isolated environments.

```bash
devcontainer up --workspace-folder "$PWD"
devcontainer exec --workspace-folder "$PWD" bash -lc '
  set -euo pipefail
  test "$(id -u)" -ne 0
  case "$(readlink -f "$(command -v python)")" in
    "$PWD"/*) printf "Python interpreter must be outside the checkout\n" >&2; exit 1 ;;
  esac
  test "$VIRTUAL_ENV" = "$HOME/.venvs/allpowers-test"
  test -z "${SSH_AUTH_SOCK:-}"
  test -z "${GH_TOKEN:-}"
  test -z "${GITHUB_TOKEN:-}"
  test -z "${OPENAI_API_KEY:-}"
  if git config --show-origin --get-all credential.helper >/dev/null 2>&1; then
    printf "Unexpected Git credential helper in container\n" >&2
    exit 1
  fi
  python --version
  uv --version
'
```

The first container creation runs `.devcontainer/bootstrap.sh`. It creates
`$HOME/.venvs/allpowers-test` outside the checkout, installs the test
requirements with CI's pinned `uv`, checks the synchronized Home Assistant stack
and candidate, runs `uv pip check`, and installs the repository's pre-commit
hooks. In the supported headless path, the workspace is bind-mounted but host
home directories, Docker socket, and SSH-agent socket are not configured as
container mounts. The smoke checks above verify the non-root user, interpreter
location, Git credential helper, and SSH-agent socket; no GitHub credentials
are required.

Bootstrap's ordinary mode updates/installs requirements but does not remove
extra packages left in a reused environment. `uv pip check` verifies dependency
compatibility, not that no extra packages exist. To discard the managed virtual
environment and recreate it before installing requirements, run:

```bash
bash .devcontainer/bootstrap.sh --recreate
```

The container is CI-compatible, not a bit-for-bit locked build:
`requirements_test.txt` includes version ranges and resolver-selected
transitives, and Debian packages are installed from the current configured
repository when the image is built. The base Python image is digest-pinned, but
that does not pin those package indexes.

Bootstrap installs pre-commit hooks into the checkout's Git metadata. Use a
dedicated clone for container development, and rerun `pre-commit install
--install-hooks` in the relevant environment when switching between host and
container so hooks use the intended executable and environments.

The container does not install or authenticate GitHub Copilot, Codex, or other
agent tools. Optional support for these agents can be layered on later without
making them prerequisites for this base environment. Agent CLIs, credential
handling, signing delegation, and multi-agent state isolation are deferred. Do
not mount a host home directory, Docker socket, signing key, or production Home
Assistant configuration. Use separate full clones for independent workspaces;
linked worktrees whose Git metadata is outside the workspace are not supported.
Physical BLE/HIL access is not provided by this container.

The commands below mirror the locally reproducible steps in
[`.github/workflows/ci.yml`](.github/workflows/ci.yml). CI is authoritative if
the workflow changes. Run them in order after the bootstrap. They include
coverage and release-archive checks; they do not publish a release.

```bash
set -euo pipefail

PYTHONDONTWRITEBYTECODE=1 python scripts/sync_ha_test_deps.py --check
PYTHONDONTWRITEBYTECODE=1 python scripts/validate_ha_candidate.py
uv pip check --python "$(command -v python)"
pre-commit run --all-files
PYTHONDONTWRITEBYTECODE=1 python scripts/validate_repository.py

ruff format --check custom_components scripts tests
ruff check custom_components scripts tests
mypy custom_components/allpowers_ble
pylint --errors-only custom_components/allpowers_ble

USE_REAL_HOMEASSISTANT=0 pytest tests/test_merge_gate.py \
  --basetemp=.pytest-tmp-merge-gate -o cache_dir=.pytest_cache-merge-gate
COVERAGE_FILE=.coverage.unit USE_REAL_HOMEASSISTANT=0 pytest \
  --ignore=tests/homeassistant \
  --basetemp=.pytest-tmp-unit -o cache_dir=.pytest_cache-unit \
  --cov=custom_components/allpowers_ble --cov-branch \
  --cov-report=term-missing --cov-report=xml:coverage.xml
USE_REAL_HOMEASSISTANT=0 PYTHONDONTWRITEBYTECODE=1 \
  python -m scripts.hil run --suite transaction-safety --simulate \
  --output-root .pytest-tmp-transaction-safety --non-interactive
COVERAGE_FILE=.coverage.config-flow USE_REAL_HOMEASSISTANT=0 pytest \
  tests/test_config_flow.py \
  --basetemp=.pytest-tmp-config-flow -o cache_dir=.pytest_cache-config-flow \
  --cov=custom_components.allpowers_ble.config_flow --cov-branch \
  --cov-report=term-missing --cov-report=xml:coverage-config-flow.xml \
  --cov-fail-under=100
USE_REAL_HOMEASSISTANT=1 pytest tests/homeassistant \
  --basetemp=.pytest-tmp-homeassistant -o cache_dir=.pytest_cache-homeassistant
python scripts/validate_hil_qualification.py

(
  set -euo pipefail
  hil_smoke_root="$(mktemp -d)"
  trap 'rm -rf "$hil_smoke_root"' EXIT
  uv venv --python "$(command -v python)" "$hil_smoke_root/hil-cli-smoke"
  uv pip install --python "$hil_smoke_root/hil-cli-smoke/bin/python" \
    -r requirements_hil.txt
  "$hil_smoke_root/hil-cli-smoke/bin/python" -m scripts.hil --help
  "$hil_smoke_root/hil-cli-smoke/bin/python" -m scripts.hil doctor --help
  "$hil_smoke_root/hil-cli-smoke/bin/python" -m scripts.hil onboard --help
)

find . -type d -name __pycache__ -prune -exec rm -rf {} +
find . -type f -name '*.pyc' -delete
python scripts/validate_repository.py
make clean
python scripts/build_release.py --clean
VERSION="$(python -c 'import json; from pathlib import Path; print(json.loads(Path("custom_components/allpowers_ble/manifest.json").read_text(encoding="utf-8"))["version"])')"
python scripts/validate_release_metadata.py \
  --tag "$VERSION" \
  --zip-path dist/allpowers_ble.zip \
  --checksum-path dist/allpowers_ble.zip.sha256 \
  --write-checksum \
  --verify-checksum
python scripts/validate_repository.py
```

Hosted checks such as HACS validation, Hassfest, CodeQL, dependency review,
pull-request title validation, and the merge gate are not reproduced by these
commands; inspect their results for the actual pull request head.

### Host Python setup

```bash
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements_test.txt
pre-commit install
```

Run the quick local baseline (this does not replace the complete CI sequence
above):

```bash
make all
pre-commit run --all-files
```

Mandatory pre-commit policy:

- Every contributor must run `pre-commit run --all-files` before push.
- Commits that skip local hooks (for example with `--no-verify`) are not accepted.
- The CI workflow runs the same pre-commit hooks and blocks merging when any hook fails.

Build and inspect the HACS asset:

```bash
python scripts/build_release.py --clean
unzip -l dist/allpowers_ble.zip
```

The archive must place `manifest.json` and `__init__.py` at its root.

## Pull requests

Use Conventional Commit syntax in the pull request title, for example:

```text
feat: add verified support for S300 revision 2
fix: invalidate settings shadow after disconnect
```

### Branch and promotion workflow

The repository uses an explicit promotion model:

- Feature, bugfix, docs, and dependency work must target `devel`.
- `main` is release-only and receives reviewed pull requests only from `devel` or
  `hotfix/*` branches.
- Release Please runs from `main` and is the only automation that updates
  `CHANGELOG.md` and release tags.
- To prepare a promotion, run **Actions → Promote devel to main → Run workflow**
  from `main`. It runs preflight checks and opens/reuses a draft PR; it never
  merges, pushes a branch, tags, or publishes a release. The repository setting
  **Allow GitHub Actions to create and approve pull requests** must be enabled.
- A PR created with `GITHUB_TOKEN` may require a maintainer with write access to
  select **Approve workflows to run** before its CI starts. Review the PR and
  wait for the existing `Gate all required checks` before merging manually.
- **Sync main to devel** runs on `main` pushes after deployment and can be
  dispatched manually from default `main` to recover a missed event. It opens
  or reuses a reviewed PR carrying actual production commits and Release Please
  metadata; it never edits branches, merges, or resolves conflicts. Enable
  **Allow GitHub Actions to create and approve pull requests**; a maintainer may
  need to approve the new PR's workflow runs.
- Merge permanent-branch PRs with merge commits so branch ancestry is preserved.
  Do not use **Update branch** on a `main` → `devel` PR if it would merge
  `devel` into `main`. If conflicts, strict up-to-date rules, or linear-history
  rules block the merge, stop for a maintainer-reviewed recovery rather than
  weakening protections or creating a bypass branch.
- The current `devel` ruleset permits squash merges only, so the reviewed sync
  workflow is not ready for deployment. A maintainer must approve an
  ancestry-preserving merge policy and current-base revalidation procedure
  first. The Merge gate accepts required checks only when their Actions run is
  from a `pull_request` event and its immutable run display title records
  workflow/job identity, PR number, repository, base/head SHAs, the checked-out
  `github.sha` merge revision. The gate reads the latest run attempt from
  Actions and matches that attempt's required job to its check-run ID; the
  display title is not used to identify a rerun attempt. Check associations are
  treated as mutable metadata, not evidence. A base update alone
  may not start every required workflow. Before merging a return PR after `devel`
  advances, a maintainer must close and reopen the PR to trigger fresh
  `reopened` runs, then verify each required check links to a successful workflow
  run whose display title records the current base/head and merge revision. Also
  confirm the Merge gate itself completed for that revision. This is a manual
  procedure, not enforced by current branch protection.
- A sync PR does not prove release publication or HACS asset upload. Release
  Please remains responsible for publishing those assets.
- Direct commits into `devel` and `main` are not permitted.
- Urgent production fixes may target `main` only from a `hotfix/*` branch cut
  from `main`; the same fix must be propagated back to `devel` in a follow-up PR.
- Rulesets require a single status check: `Merge gate`. That workflow enforces
  downstream validation checks transitively.

When opening a pull request:

- use `devel` as the base branch;
- include the issue reference and validation evidence;
- document any release-process impact in the same pull request.

A pull request should include:

- the problem and design rationale;
- tests for normal, malformed, stale, disconnected, and retry paths as relevant;
- documentation and translations for user-visible changes;
- aligned updates for `README.md` and `README.es.md` when safety guarantees,
  trust-boundary assumptions, removal steps, or automation guidance change;
- a changelog fragment in the pull request description;
- no generated caches, local configuration, diagnostics, or packet captures with
  identifying data.

## Protocol changes

Keep protocol parsing and encoding under
`custom_components/allpowers_ble/protocol/`. That package must remain independent
from Home Assistant and BLE transport.

Any writable bit or byte requires evidence. Preserve unknown fields during
read-modify-write operations. When a safe current snapshot is unavailable, reject
the write instead of assuming defaults.

Do not document a behavior as guaranteed unless the same pull request (or a
referenced merged pull request) contains the matching implementation and tests.

See [Adding models](docs/adding-models.md) for the verification process.

## Testing expectations

- New behavior must have unit tests.
- Parser changes must include valid and invalid vectors.
- Connection changes must cover cancellation, timeout, retry, and disconnect paths.
- Entity changes must cover availability with fresh, stale, and missing data.
- Overall coverage must remain above the configured threshold.

## Licensing

By submitting a contribution, you agree that it may be distributed under the MIT
license in this repository.
