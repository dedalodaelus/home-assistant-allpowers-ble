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
- Share ordinary feedback on experimental controls without Git, Python or HIL.
  [ADR 0018](docs/architecture/decisions/0018-allow-reviewed-experimental-controls-from-community-evidence.md)
  describes the contribution paths. The
  [optional feedback checklist](docs/user-guide.md#optional-feedback-checklist)
  has the steps, stop conditions, and a report template.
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

The Python image is pinned by its existing digest, and the standalone Codex
binary is pinned by version and SHA-256 for Linux amd64 and arm64. GitHub CLI is
installed from its versioned official release `.deb`; the architecture-specific
SHA-256 is verified before installation. Actionlint uses the same versioned
release-asset and checksum pattern. Other Debian packages and Python dependency
transitives are resolved at build/bootstrap time; this is a CI-compatible
environment, not a fully reproducible image.

Bootstrap installs pre-commit hooks into the checkout's Git metadata. Use a
dedicated clone for container development, and rerun `pre-commit install
--install-hooks` in the relevant environment when switching between host and
container so hooks use the intended executable and environments.

#### Optional local agent instructions

`AGENTS.md` lists optional, Git-ignored files for instructions that apply only
to your environment. If you create `CLAUDE.local.md`, start it with a line
containing `@AGENTS.md`. By default, Claude Code stops reading `AGENTS.md` by
itself when a `CLAUDE.local.md` exists
([Claude Code documentation](https://code.claude.com/docs/en/memory#agents-md)),
so without that import it would miss the repository policy.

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

Git can sign commits with any configuration whose signatures GitHub verifies.
The forwarded SSH agent described below is the recommended setup for this
container, not a requirement for signing, so a missing `SSH_AUTH_SOCK` does not
by itself mean that signing is unavailable. The checks below that require the
socket, including `devcontainer-doctor.sh --agent`, apply only to this setup.
With any signing setup, never mount a key file or the host `.ssh` directory into
the container.

For the forwarded-agent setup, a human must create and register a dedicated, signing-only
Ed25519 key on the host. Keep its private key on the host and load only that key
into a separate agent, optionally with an expiry such as `ssh-add -t 8h`. The
SSH agent socket grants processes in the container the ability to request
signatures; it is not per-commit approval. The key must not be used for Git
fetch/push.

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
is not provided by this container. The hosted PR CI remains unchanged and
continues to run all required checks; local validation selects checks from the
change impact so prose and narrow automation edits do not repeat unrelated
integration suites.

After fetching the target branch, inspect and execute the plan with:

```bash
make check-plan
make check
```

`make check-plan` is read-only. By default it compares the cumulative branch
diff to `origin/devel`, including committed, staged, unstaged, and untracked
non-ignored paths. Set `BASE=REF` on `make check-plan` or `make check` to use
another fetched target, for example `make check-plan BASE=origin/main`.
Promotions targeting `origin/main` always select FULL. Unknown paths, unsafe
deletions, shared fixtures/configuration, dependencies, validation-policy
changes, and BLE/write-safety paths conservatively select the full local CI
profile. Reviewed non-script Markdown and asset deletions retain
incoming-reference and consumer checks. Mixed changes union their checks in a stable prerequisite
order; FULL dominates and retains any applicable narrow check not covered by an
equivalent full check.
`make check-full` forces all locally reproducible CI checks regardless of the
path profile.

The full profile uses the CI Pylint invocation:
`PYTHONPATH=. pylint --errors-only --recursive=y custom_components scripts tests`.

Profiles keep global pre-commit invariants, local contracts, and relevant tests
while omitting unrelated suites. Ordinary Markdown in the repository root,
`docs/`, reviewed template locations, and editorial fixtures selects DOCS by
default; new guides and non-contract ADRs do not need a filename allowlist.
Support-baseline documents run their read-only validator, contributor policy
documents run the Pylint contract test, and `docs/quality.md` runs the readiness
validator and behavior test. HIL report Markdown remains tied to qualification
metadata and evidence-provenance checks. `CHANGELOG.md` remains release-managed
and selects FULL. Workflow-only changes use the Actionlint release pinned by
the Dev Container image, plus repository workflow contracts and mapped tests.
Both PR templates run their actual consumer tests. Reference (English/Spanish)
translations run syntax, key parity, placeholder parity, nonempty string leaf,
and nonempty command-exception message contracts; community locales run syntax,
language-tag file name, unknown-key, placeholder, and nonempty string leaf
contracts and may omit keys. Reviewed resources use repository and packaging
checks; release notices retain their archive and fingerprint checks.
Every change under `scripts/` selects FULL, including additions, modifications,
deletions, and both sides of renames. This covers release tools, repository
automation, and HIL helpers.

Images under `docs/assets/` (`.png`, `.jpg`, `.jpeg`, `.gif`, `.svg`, `.webp`,
in any letter case) also select DOCS and check incoming references from Markdown
files, so deleting or renaming a referenced image fails. Branding images keep
their existing resource or FULL checks; other formats and locations select FULL.

Only actual `test_*.py` modules select a test-only profile; shared helpers,
fixtures, global `conftest.py`, package initializers, and ambiguous test paths
select FULL. Reviewed local fixtures use their demonstrated consumer suites.
Test-only changes run the containing suite, and changes under
`tests/_config_flow` retain the 100% config-flow coverage gate. Only read-only
entity adapters such as `sensor.py` and `binary_sensor.py` use the narrow HA
profile; shared entity authorization and all config-flow source files select
FULL because they can affect output/settings write safety. Other environments
must provide the same pinned
Actionlint release on `PATH`. The selector does not install dependencies or
interpret workflow YAML as a CI engine. It reuses the synchronized Python 3.14
test environment; dependency changes select FULL and require dependency checks.

Run the final `make check` against a clean committed tree before pushing. If
pre-commit changes files, stop, inspect and sign the corrected commit, then run
the plan again. Report local commands, failures, and omitted lanes with reasons;
a selective run is not full local validation. Hosted CI still checks the exact
PR merge candidate, and local simulations do not establish physical BLE
behavior. Neither command publishes a release.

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

Run the plan for the current diff, or explicitly force full local validation:

```bash
make check-plan
make check
# or: make check-full
```

Pre-commit policy:

- Normal staged Git hooks remain mandatory. FULL validation runs
  `pre-commit run --all-files`; selective profiles run it on changed existing
  files while retaining the global module-size hook.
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
- The active `devel` ruleset permits ordinary squash merges. The explicitly
  approved return-sync PR is an ancestry-preserving exception to that ordinary
  workflow; it does not waive required checks. **Gate all required checks**
  accepts required checks only when their Actions run is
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
  confirm **Gate all required checks** completed for that revision. Current-base
  revalidation is manual, not enforced by the active ruleset. See the
  [development guide](docs/development.md#returning-production-changes-from-main-to-devel)
  for current workflow state, authorization, conflict recovery, and evidence links.
- A sync PR does not prove release publication or HACS asset upload. Release
  Please remains responsible for publishing those assets.
- Direct commits into `devel` and `main` are not permitted.
- Urgent production fixes may target `main` only from a `hotfix/*` branch cut
  from `main`; the same fix must be propagated back to `devel` in a follow-up PR.
- Rulesets require a single status check: `Gate all required checks`. The
  correspondingly named job in the `Merge gate` workflow enforces downstream
  validation checks transitively.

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

## Translations

`translations/en.json` is the authoritative English text and key structure;
there is no `strings.json` (see
[#549](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/549)).
Translations are validated in two tiers:

- **Reference locales** (`en.json`, `es.json`) must have the same keys as
  `en.json`, non-empty string values, the same `{placeholder}` names, and a
  message for every command exception. When changing or adding a key, edit
  `en.json` first, then `es.json` in the same pull request.
- **Community locales** (any other `translations/<language>.json`, tracked by
  [#137](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/137))
  may omit keys; Home Assistant shows English for them. They must be valid JSON,
  must not contain keys that `en.json` lacks, must use non-empty strings, and
  must keep the `{placeholder}` names of every key they translate. Adding a key
  to `en.json` therefore never requires updating community locales in the same
  pull request. Removing or renaming a key does, because the validator rejects
  community keys that `en.json` lacks.
- **Meaning changes:** the validator cannot detect a community translation whose
  meaning is out of date. When a pull request changes the meaning of an
  existing English string, it must update that key in every community locale
  or remove it there, so Home Assistant shows the current English text instead
  of outdated wording. This is mandatory for safety, warning, and recovery
  text; never keep a translation that softens or contradicts the English.

A locale file name must be a Home Assistant language tag such as `de`, `pt-BR`
or `zh-Hans`. To correct or add a community translation, edit or create only
that file and open a pull request; changes to top-level locale files select the
TRANSLATION validation profile. Run `make check`; the validator checks keys and
placeholders, not wording.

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
