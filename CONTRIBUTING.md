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
and local CI checks. The tested host is Docker Engine on Linux/amd64. WSL2,
Docker Desktop, and remote daemon forwarding have not been validated. Use a
dedicated full clone per agent;
linked worktrees whose Git metadata is outside the workspace are unsupported.
Each container gets a separate persistent `.codex` volume keyed by its unique
`devcontainerId`; only image layers are shared. Do not copy or reuse that volume
between agents. Operators are responsible for provisioning enough resources for
concurrent builds and validation.

Install the official Dev Container CLI on the host (that CLI needs Node.js/npm), for example
`npm install --global @devcontainers/cli@0.91.0`. Create one full clone and one
fresh feature branch per agent; use HTTPS for the origin:

```bash
git clone --branch devel https://github.com/dedalodaelus/home-assistant-allpowers-ble.git \
  "$HOME/src/allpowers-agent-one"
cd "$HOME/src/allpowers-agent-one"
git switch --create codex/issue-145-agent-one
devcontainer up --workspace-folder "$PWD"
```

Repeat with a different clone directory and branch for each additional agent.
The clone directory contributes to the Codex volume name, and its Git metadata,
venv, workspace outputs, and Codex login are isolated. Share only Docker image
layers; do not share clones, linked worktrees, caches, or Codex volumes.

The default image and configuration contain no authentication. They install
Python 3.14, Git, `uv`, `gh`, and a pinned standalone Codex binary; Node.js/npm
are needed on the host only to run the Dev Container CLI. In a headless CLI
launch, the container starts without a host home directory, SSH agent, Docker
socket, or private key mount. VS Code credential forwarding is described below.
The first container creation runs `.devcontainer/bootstrap.sh`: it creates
`$HOME/.venvs/allpowers-test` outside the checkout, installs test requirements
with CI's pinned `uv`, checks the synchronized Home Assistant stack and
candidate, runs `uv pip check`, and installs repository pre-commit hooks.

Install the official [Dev Container CLI](https://github.com/devcontainers/cli)
on the host, then start and inspect the clean environment:

```bash
devcontainer up --workspace-folder "$PWD"
devcontainer exec --workspace-folder "$PWD" bash -lc '
  set -euo pipefail
  test "$(id -u)" -ne 0
  test "$VIRTUAL_ENV" = "$HOME/.venvs/allpowers-test"
  case "$(readlink -f "$(command -v python)")" in
    "$PWD"/*) printf "Python interpreter must be outside the checkout\\n" >&2; exit 1 ;;
  esac
  test -z "${SSH_AUTH_SOCK:-}"
  test -z "${GIT_ASKPASS:-}"
  test -z "${SSH_ASKPASS:-}"
  test -z "${VSCODE_GIT_ASKPASS_NODE:-}"
  test -z "${VSCODE_GIT_ASKPASS_MAIN:-}"
  test -z "${VSCODE_GIT_ASKPASS_EXTRA_ARGS:-}"
  test -z "${GH_TOKEN:-}"
  test -z "${GITHUB_TOKEN:-}"
  test -z "${OPENAI_API_KEY:-}"
  if git config --show-origin --get-regexp "^credential(\\..*)?\\.helper$" >/dev/null 2>&1; then
    printf "Unexpected Git credential helper in credential-free container\\n" >&2
    exit 1
  fi
  python --version && uv --version && gh --version && codex --version
  bash scripts/devcontainer-doctor.sh
'
```

The doctor is read-only. Base mode checks the non-root user, Python, managed
environment, Git, `uv`, and dependency consistency; absent optional credentials
do not make it fail. `bash scripts/devcontainer-doctor.sh --agent` additionally
requires an HTTPS origin on a feature branch, GitHub API read access, an
effective `gh auth setup-git` helper that resolves the supplied `GH_TOKEN` (or
`GITHUB_TOKEN`) exactly, and an HTTPS read of the origin. To prevent cumulative
Git helper chains from selecting unrelated credentials, the doctor accepts
the GitHub-specific helper reset followed by the absolute installed `gh`
executable, plus the same optional pair for `gist.github.com` that
`gh auth setup-git` configures. It rejects generic helpers, additional entries,
and askpass integrations; the headless workflow starts from a clean Git
configuration. It also requires an active Codex login, exactly one forwarded
Ed25519 key matching the selected public key, clone-local SSH signing, and an
allowed-signers entry for the exact principal and public key. It reports
readiness only and never prints tokens, environment values, private keys, or
credential-file contents. A successful read check does not prove that the
token has write permission.

Bootstrap's ordinary mode updates/installs requirements but does not remove
extra packages left in a reused environment. `uv pip check` verifies dependency
compatibility, not that no extra packages exist. To discard the managed virtual
environment and recreate it before installing requirements, run:

```bash
bash .devcontainer/bootstrap.sh --recreate
```

The Python image is pinned by digest, and the standalone Codex binary is pinned
by version and SHA-256 for Linux amd64 and arm64. GitHub CLI is installed from
its signed package repository at a pinned version. Other Debian packages and
Python dependency transitives are resolved at build/bootstrap time; this is a
CI-compatible environment, not a fully reproducible image.

Bootstrap installs pre-commit hooks into the checkout's Git metadata. Use a
dedicated clone for container development, and rerun `pre-commit install
--install-hooks` in the relevant environment when switching between host and
container so hooks use the intended executable and environments.

#### Optional GitHub, Codex, and commit signing

Use HTTPS remotes and provide a short-lived fine-grained GitHub PAT only when
the agent needs GitHub access. Limit it to this repository (or selected
repositories) and grant only Metadata read (automatic), Contents read/write,
Issues read/write, Pull requests read/write, Actions read, Checks read, and
Commit statuses read. Do not grant Administration or Workflows by default.
Supply it interactively in the container shell, never in the image, build args,
`devcontainer.json`, command arguments, shell history, `.env`, or remote URL:

```bash
devcontainer exec --workspace-folder "$PWD" bash
read -rs -p 'GitHub fine-grained PAT: ' GH_TOKEN
printf '\n'
export GH_TOKEN
gh auth status
gh auth setup-git
gh repo view dedalodaelus/home-assistant-allpowers-ble
git ls-remote origin HEAD
```

The token enables `gh` and its Git credential helper for HTTPS. Unset it with
`unset GH_TOKEN` when finished and revoke it in GitHub settings when no longer
needed. Do not forward VS Code's general-purpose HTTPS credentials implicitly.

For commit signing, a human must create and register a dedicated, signing-only
Ed25519 key on the host. Keep its private key on the host and load only that key
into a separate agent, optionally with an expiry such as `ssh-add -t 8h`. The
SSH agent socket grants processes in the container the ability to request
signatures; it is not per-commit approval. The key must not be used for Git
fetch/push. Never mount a key file or the host `.ssh` directory.

The default headless CLI container has no signing socket. For an explicitly
credentialed session, first load only the intended signing key into a dedicated
host agent, then create a fresh container with that socket forwarded. The mount is applied
when the container is created; do not assume that running `devcontainer up`
again adds it to an existing container. Use a separate full clone for this
credentialed workspace, as recommended above. Verify the source is the agent
socket you selected:

```bash
test -S "$SSH_AUTH_SOCK"
devcontainer up --workspace-folder "$PWD" \
  --mount "type=bind,source=$SSH_AUTH_SOCK,target=/run/codex-signing-agent.sock"
devcontainer exec --workspace-folder "$PWD" bash
```

The headless Dev Container CLI path above is the credential-minimized path: it
uses only mounts passed explicitly to that command and does not inherit host
Git configuration. VS Code Dev Containers has different behavior: its Git
credential integration can copy host Git configuration and reuse host HTTPS
credentials, and it can forward an SSH agent
([VS Code credential sharing](https://code.visualstudio.com/remote/advancedcontainers/sharing-git-credentials)).
The checked-in configuration does not establish isolation from those editor
integrations. Inspect the effective Git helper configuration and `SSH_AUTH_SOCK`
in the VS Code container. Continue with signing only when `ssh-add -L` shows
exactly the dedicated signing-only key; do not assume the forwarded socket is
the socket selected for a headless CLI launch.

For a headless CLI launch, the explicit `--mount` command above is the only
signing-socket forwarding path documented here. For VS Code, use the extension's
SSH agent forwarding and verify the resulting socket and identity list inside
the container before configuring signing. Do not combine the two forwarding
methods or assume the headless mount changes an already-created container.

Inside that container shell, set the forwarded socket path and check that the
agent exposes exactly the registered signing key. Compare its fingerprint with
the fingerprint shown in GitHub before saving its public key. The container
does not mount the host `.ssh` directory, so create the public-key and
allowed-signers files inside the container:

```bash
export SSH_AUTH_SOCK=/run/codex-signing-agent.sock
ssh-add -l
ssh-add -L
install -d -m 700 "$HOME/.ssh"
ssh-add -L > "$HOME/.ssh/allpowers-ble-signing.pub"
ssh-keygen -lf "$HOME/.ssh/allpowers-ble-signing.pub"
```

Only continue when that file contains exactly the intended public key. Then
configure local Git identity and signing for this clone, with the matching
email as principal and the selected public key in a nonempty allowed-signers
file:

```bash
git config --local user.name 'Your Name'
git config --local user.email 'you@example.com'
git config --local gpg.format ssh
git config --local user.signingkey "$HOME/.ssh/allpowers-ble-signing.pub"
git config --local commit.gpgsign true
git config --local gpg.ssh.allowedSignersFile "$HOME/.ssh/allpowers-ble-allowed-signers"
printf '%s %s\n' 'you@example.com' "$(cat "$HOME/.ssh/allpowers-ble-signing.pub")" \
  > "$HOME/.ssh/allpowers-ble-allowed-signers"
chmod 600 "$HOME/.ssh/allpowers-ble-allowed-signers"
```

After creating a signed commit, run `git verify-commit HEAD`. This proves local
verification against the selected allowed-signers file. After an authorized
push, separately check that GitHub reports `commit.verification.verified` for
the exact PR head SHA. Neither check substitutes for the other. The owner must
perform key creation/registration and live GitHub/Codex login; do not generate a
real signing key or PAT inside the container.

Log Codex in interactively with `codex login`; `codex login --device-auth` is
available only where the workspace enables device authorization. Check the
result with `codex login status`. Codex state persists in the container's
private `.codex` volume. Use `codex logout` before retiring a workspace, then
remove that container's uniquely named volume with Docker tooling. Never copy
the volume to another agent. Keep Codex's normal sandbox and approval settings;
use `codex --sandbox workspace-write --ask-for-approval on-request` for bounded
repository work. Do not enable privileged containers, host networking, broad
capabilities, a Docker socket, or bypass flags.

After setting up GitHub access, signing, and Codex login, run the opt-in doctor
from the container shell. It checks all three authenticated prerequisites and
the clone-local signing configuration without printing credentials:

```bash
bash scripts/devcontainer-doctor.sh --agent
```

Do not mount production Home Assistant configuration. Physical BLE/HIL access
is not provided by this container. The standard PR CI commands below remain the
single validation pipeline; the container does not change CI or claim physical
hardware evidence.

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
mypy
PYTHONPATH=. pylint --errors-only --recursive=y custom_components scripts tests

USE_REAL_HOMEASSISTANT=0 pytest tests/_merge_gate \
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
  tests/_config_flow \
  --basetemp=.pytest-tmp-config-flow -o cache_dir=.pytest_cache-config-flow \
  --cov=custom_components.allpowers_ble.config_flow \
  --cov=custom_components.allpowers_ble._config_flow.options \
  --cov=custom_components.allpowers_ble._config_flow.reconfigure --cov-branch \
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

### Python source-size budgets

The full-tree check `python scripts/check_module_sizes.py` enforces physical
line limits of 600 for `custom_components/allpowers_ble`, 600 for `scripts`,
and 1,000 for `tests`. It counts `str.splitlines()`, including blank and comment
lines, and ignores generated caches, local virtual environments, and build
outputs. The check is also part of `pre-commit run --all-files`,
`python scripts/validate_repository.py`, `make validate`, `make all`, and CI.

The same check enforces AST function and method spans of 200 lines in
`custom_components/allpowers_ble` and `scripts`, and 300 lines in `tests`.
Each span runs from the `def` line through the final body line, counting
multiline signatures, docstrings, comments, and blank lines; decorator lines
are excluded. Nested definitions are checked independently and count toward
their enclosing definition. Malformed or unreadable Python source fails the
check. `[tool.function-span-budgets]` must contain exactly the approved scopes
and values; TOML exceptions and limit increases are rejected.

These fixed limits are review prompts, not a requirement to split cohesive
code. The checker rejects every non-empty legacy table and any TOML change to
the approved 600/600/1,000 values. A future policy change requires a separately
reviewed update to both the checker and configuration; do not add TOML-only
exceptions or budget increases.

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
