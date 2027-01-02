# Development guide

## Environment

The targeted Home Assistant release requires Python 3.14.2 or newer.

```bash
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements_test.txt -r requirements_hil.txt
pre-commit install
```

The custom integration itself does not install a separate protocol package. At
runtime it uses the Bleak and retry connector versions supplied by Home Assistant.

## Agent-assisted work

Agents can use the role prompts, review rubric, and acceptance procedure in the
[canonical agent workflow](agent-workflow.md). It complements this guide and
`AGENTS.md`; repository validation commands and merge authority remain defined
by their existing owners.

## Change-aware local validation

Fetch the branch the PR targets, inspect the selected checks, then execute the
plan against a clean committed tree:

```bash
git fetch origin devel
make check-plan
make check
```

The selector compares the merge base of `origin/devel` and `HEAD`, then unions
committed branch paths with staged, unstaged, and untracked non-ignored paths.
It uses NUL-delimited Git output, includes deleted paths, and treats both sides
of a rename as changes. An unavailable baseline selects FULL or fails clearly;
unmerged index entries fail. Planning makes no network requests and installs no
packages. Select another already-fetched base with `make check BASE=REF` or
`make check-plan BASE=REF`, for example `make check-plan BASE=origin/main`;
`origin/main` always selects FULL for planning and execution. `make check-full
BASE=REF` forces the full locally reproducible CI sequence against that fetched
target.

Profiles are allowlist-first and additive. Ordinary Markdown in the repository
root, `docs/`, reviewed template locations, and editorial fixture notes selects
DOCS by default, including new guides and non-contract ADRs. DOCS runs changed
file hooks and outgoing/incoming link checks. Consumer contracts add their real
checks: support-baseline documents run the read-only HA support validator;
`CONTRIBUTING.md` and `docs/development.md` run the Pylint policy test;
`docs/quality.md` runs the readiness table validator and its behavior test; and
both PR templates run their actual consumer tests. HIL fixture reports and
matrix-referenced notes use HIL metadata/provenance checks rather than the
ordinary prose profile. `CHANGELOG.md` remains release-managed and selects FULL.

Images under `docs/assets/` with a `.png`, `.jpg`, `.jpeg`, `.gif`, `.svg`, or
`.webp` extension, matched without regard to case, also select DOCS. Added,
modified, deleted, and renamed images run the link check against incoming
references from Markdown files; the image itself is never parsed as Markdown.
The check covers Markdown links, Markdown images with or without alternative
text, and local HTML `img` sources. Deleting or renaming an image that is still
referenced fails, while deleting an unreferenced image stays in DOCS.
`docs/assets/branding/` keeps its own rules: `.png` selects the resource profile
and other image formats select FULL. Unsupported formats and images in other
unreviewed locations also select FULL.

Workflow YAML runs changed-file hooks, pinned Actionlint, workflow contracts,
and mapped behavior tests. Every change under `scripts/` selects FULL,
including additions, modifications, deletions, and both sides of renames;
this covers release tools, repository automation, and HIL helpers. Release
notices retain the archive checks. Resource metadata uses existing repository
validation, while distributed brand assets also build and validate the HACS
archive. Every top-level `translations/<language>.json` selects the translation
profile: the English/Spanish reference locales run JSON syntax, key and
placeholder parity, and nonempty command-exception message checks, while
community locales run JSON syntax, language-tag file name, unknown-key and
placeholder checks and may omit keys. Transaction safety and
qualification/build-identity trust boundaries remain FULL.

Only read-only HA entity adapters use the narrow HA profile. Shared entity
authorization and all config-flow source files use FULL because they include
write-safety, freshness, or identity decisions. Explicit `test_*.py` modules
run their containing suites, and changes under `tests/_config_flow` retain the
100% config-flow coverage gate across config_flow, _config_flow.options, _config_flow.reconfigure, and _config_flow.discovery. Shared test helpers, global fixtures, global
`conftest.py`, package initializers, dependencies, validators, and ambiguous
inputs use FULL. Reviewed local fixtures use only their demonstrated consumer
suites. Reviewed non-script document or asset deletions may remain narrow only
with incoming-reference, required-file, consumer, and repository checks;
unknown or critical deletions select FULL. Script deletions always select FULL.
Renames retain both paths, so a broken incoming reference to a
removed name still fails validation.

For mixed changes the checks are unioned and FULL dominates while preserving
applicable narrow checks that are not already covered by an equivalent full
check. For example, a mixed FULL and Markdown change still checks links in the
changed document. Equivalent checks run once. The plan prints
the base/merge/head SHAs, every changed path and classification, exact commands,
reasons, and major omitted lanes. `make check` runs each selected check once,
reports elapsed time, stops on the first failure, and returns nonzero. Mixed
profiles use a fixed prerequisite order. An inapplicable check is reported as
SKIPPED, distinct from a passing check. Missing required test mappings fail
closed. A missing tool, empty required test selection, or failed check is not a
pass. It has no persistent
result cache; run it again after changing relevant content or the environment.
If pre-commit fixes files, the run stops so the new content can be reviewed,
signed, and checked again. For final evidence, use a clean signed commit tree and
report local checks separately from hosted results. Required hosted CI, exact
head SHA validation, branch protection, promotion checks, and human merge review
are unchanged. Selective local validation does not claim full coverage or
physical device behavior.

Paired wall-clock samples were collected on 2026-12-11 in the same Dev
Container with Python 3.14.10 and Actionlint 1.7.12. Each selective command ran
first, followed by the full command, against the same checkout with one
temporary comment as the only change. Bash's `time` measured the complete
commands; Actionlint was available at `/tmp/actionlint`.

| Change | Selective command and wall time | Full command and wall time |
| --- | --- | --- |
| Markdown comment in `README.md` | `PATH=/tmp:$PATH make check BASE=HEAD` — 2.769 s | `PATH=/tmp:$PATH make check-full BASE=HEAD` — 307.365 s |
| YAML comment in `.github/workflows/promote-devel.yml` | `PATH=/tmp:$PATH make check BASE=HEAD` — 12.284 s | `PATH=/tmp:$PATH make check-full BASE=HEAD` — 437.807 s |

Both full runs passed all locally reproducible checks. These are one paired
sample per change type, not a controlled benchmark or a historical before/after
comparison. Host load varied between samples, as the full-run times show; cache
state and process startup can also affect elapsed time. Treat the results as
illustrative measurements from this container, not a performance guarantee.

The Dev Container image supplies Actionlint from the official release with an
architecture-specific SHA-256 check. Outside that image, install the same pinned
release before validating workflow changes. This is a standalone
external tool; the repository does not build or maintain a Go toolchain.

## Coordinated test-stack upgrades

Dependabot excludes every package in the managed `requirements_test.txt` block
from independent routine updates, while tooling outside the block remains
eligible. Repository validation checks that the ignore list matches the managed
pins, so adding or removing an HA component dependency requires a reviewed policy
update too. The block is generated from the selected Home Assistant release's
`bluetooth`, `esphome`, and `usb` component manifests, plus the official
`pytest-homeassistant` fixture at the same release version. It also includes
the exact `pytest-xdist` pin declared by that fixture's package metadata, so
the test runner remains resolvable. Other Home Assistant transitive dependencies
remain resolver-managed.

<!-- BEGIN SELECTED HA BASELINE (managed by scripts/sync_ha_test_deps.py) -->
The selected test release is Home Assistant `2026.12.3` with
`pytest-homeassistant[bluetooth]==2026.12.3`. This exact HA release is the
release that passes the complete test suite. The HACS minimum is
`2026.11.3`, the installation floor; in CI, only the real HA suite runs
against it. Intermediate or later releases may work but are not claimed as
tested; versions below the minimum are unsupported.

[HA 2026.12.3 fixture documentation](https://github.com/home-assistant/core/blob/2026.12.3/packages/pytest-homeassistant/README.md)
<!-- END SELECTED HA BASELINE -->

The selected release in `requirements_test.txt` is the release run through the
complete CI test suite. `hacs.json` sets a separate installation floor. The
`real_ha_tests` CI job has `selected` and `minimum` matrix branches: `selected`
uses the checked-in test stack, while `minimum` reads `hacs.json`, installs the
matching HA and fixture, synchronizes a disposable runner checkout, then runs
the real Home Assistant suite. The minimum branch does not run the remaining
unit suites.

To reproduce the minimum branch, use a disposable copy of the checkout and a
clean Python 3.14 environment. The synchronizer changes generated test-stack
and support files in that copy, while preserving `hacs.json`:

```bash
HA_VERSION="$(python -c 'from scripts.hil.ha_version import minimum_ha_version; print(minimum_ha_version())')"
uv pip install --python "$(command -v python)" \
  "homeassistant==$HA_VERSION" \
  "pytest-homeassistant[bluetooth]==$HA_VERSION"
python scripts/sync_ha_test_deps.py --sync --ha-version "$HA_VERSION"
uv pip install --python "$(command -v python)" -r requirements_test.txt -r requirements_hil.txt
uv pip check --python "$(command -v python)"
python scripts/sync_ha_test_deps.py --check
USE_REAL_HOMEASSISTANT=1 pytest tests/homeassistant
```

Raising the HACS minimum is a separate support decision: edit `hacs.json` and
run the synchronizer again. The selected test release must be at least as new
as the installation floor.

Maintainers select releases manually, normally the latest patch of the previous
monthly release series. This is guidance, not an automatic selection or a hard
calendar restriction.
The official plugin loads automatically and must not be installed alongside
`pytest-homeassistant-custom-component`. The `-p no:respx` pytest option disables
respx's separate plugin while keeping the `respx` API available to tests.
The fixture documentation specifies the matching release, automatic plugin
loading, and the prohibition on installing the overlapping legacy plugin.
The suite installs the `bluetooth` extra because real HA tests import the
Bluetooth component, whose dependency chain includes the supervisor package.
The synchronizer also pins HA-owned Bluetooth, ESPHome, and USB component
requirements from their manifests.

To deliberately select another HA release, resolve it together with the
official fixture at the same version in a clean Python 3.14 environment. Then
generate the component pins and resolve the full test requirements:

```bash
HA_VERSION=2026.x.y
uv pip install --python "$(command -v python)" \
  "homeassistant==$HA_VERSION" \
  "pytest-homeassistant[bluetooth]==$HA_VERSION"
python scripts/sync_ha_test_deps.py \
  --sync \
  --ha-version "$HA_VERSION"
uv pip install --python "$(command -v python)" -r requirements_test.txt -r requirements_hil.txt
uv pip check --python "$(command -v python)"
python scripts/sync_ha_test_deps.py --check
USE_REAL_HOMEASSISTANT=1 pytest tests/homeassistant
```

When using `--requirements PATH` for an isolated synchronization, the directory
containing `PATH` is the root for every managed support declaration. Put a
complete copy of the managed baseline tree beside that requirements file; the
command does not update support files in the repository checkout on its behalf.

Review the generated diff against those exact installed manifests, then run the
ordinary CI suite. `requirements_test.txt` is the selected HA and fixture stack;
the minimum CI branch regenerates that stack from `hacs.json` in its disposable
checkout. `--check` confirms the installed versions and every managed requirement
match the installed HA manifests and fixture metadata before `uv pip check`. The
synchronizer derives the fixture pin
from the HA version, requires its `bluetooth` extra, derives the exact xdist pin
from the selected fixture, and rejects mismatched pins or an installed legacy
fixture. If an HA manifest
pin cannot support required tests, stop and document a minimal HA-version-specific
exception with a resolved install and relevant real-HA coverage before changing
the synchronizer. Other pip dependencies, including independent test and
static-analysis tools, remain eligible for routine updates; `pytest-xdist` is
excluded because its version is set by the selected Home Assistant fixture.

## Proposed Home Assistant releases

Dependabot checks `requirements/ha-candidate/requirements.txt` monthly and may
open an informational PR against `devel` for **Home Assistant only**. The
`ha-version-proposal` label and `build(ha-proposal)` title identify these
notifications. This file is advisory: `requirements_test.txt` remains the
selected environment baseline. CI rejects a proposal whose candidate pin differs
from the selected baseline, so an informational PR cannot be merged as an
upgrade. Review the release and select it together with its matching official fixture
through the coordinated upgrade workflow.

Dependabot reads its authoritative configuration from default branch `main`.
The matching `devel` configuration keeps local policy validation and development
behavior aligned, but changing only `devel` does not activate the proposals. The
small Dependabot configuration change must reach `main` separately; do not
promote other `devel` changes just to activate it. The existing root pip update
entry continues to ignore every HA-managed stack pin, leaving independent tools
and security updates enabled.

To prepare a coordinated upgrade, use **Actions → Prepare coordinated Home
Assistant upgrade → Run workflow** on `main`, entering the explicit HA version.
The dispatch workflow on `main` must match the publisher entry point on live
`devel`. During rollout, suspend upgrade dispatches after this change reaches
`devel` and until the matching workflow is promoted to `main`: the old `main`
workflow passes `TESTED_BASE_SHA`, while the new `devel` publisher requires
`PREPARATION_BASE_SHA`.
The workflow derives the official fixture version from that selection, checks
out trusted `devel` code, creates an isolated Python 3.14 environment, resolves
the matching HA and fixture needed for authoritative manifest generation, and
reuses `scripts/sync_ha_test_deps.py` to prepare managed pins and support text.
It confirms generated paths before minting a short-lived token for the
repository's dedicated GitHub App and publishing the prepared PR. Configure the
repository variable `BOT_APP_CLIENT_ID` and secret `BOT_APP_PRIVATE_KEY`; the
App installation should be restricted to this repository and have only
`contents:write` and `pull-requests:write` permissions. The private key remains
in GitHub Actions secrets and is never written to the checkout or logs.

The workflow records the exact `devel` source/preparation base SHA. It builds
the tree from that source commit with changes limited to the explicit managed
baseline files. GitHub's Git Database API creates the commit with that exact
parent, and the publisher requires the API's `verification.verified` result
before moving the automation ref. The generated PR body and workflow summary
identify the selected HA release and source SHA, and mark the proposal prepared
pending ordinary PR CI. Preparation does not claim that full-stack resolution,
static analysis, or compatibility tests passed. Normal `pull_request` CI is the
mandatory compatibility gate; resolver, collection, lint/type, and behavioral
failures stay visible on that PR and block its merge gate. The dispatch does not
run a duplicate test suite before opening the PR.

Before publishing, the workflow rechecks `devel`, the
automation ref, and PR identity; after changing the ref, it confirms the new
head before editing PR metadata. GitHub may briefly return the previous PR head
after the ref update, so the publisher retries that read for a five-second
polling budget at half-second intervals while the PR repository, author,
branch, base, and number still match. Each REST request can itself take up to 30
seconds, so total elapsed time can exceed five seconds and a matching response
may be accepted after the polling deadline. It checks the branch ref during
each stale or temporarily empty PR-list response and immediately before editing
metadata PATCH. The new-PR path also rechecks the expected branch SHA
immediately before `POST pulls`; observable movement prevents PR creation. The
POST itself submits the title and body, so if it succeeds but PR-view or
post-creation ref verification fails, the error identifies the created PR and
expected/observed SHA, says submitted metadata may remain, and confirms that no
rollback was attempted. If the POST response is uncertain, it says a PR may
already exist. A safe rerun reconciles and reuses that PR, commit, and ref
instead of creating duplicates. For an existing PR, a stale-head timeout or
final-ref mismatch identifies the PR and states that its metadata was not
edited by that attempt; a later dispatch can repair it without another commit.
These checks detect stale and most
concurrent changes, but the REST API has no atomic compare-and-swap, so an
external writer can race after the final GET and before the following PR POST
or PATCH. The serialized
workflow is the exclusive writer while a proposal is bot-owned and untouched.
When the source parent, selected version, and generated tree exactly match the existing
verified, one-commit bot proposal, a rerun reuses its commit and only repairs
stale PR metadata if needed. If those values differ, the publisher may replace
the proposal only after validating that it is still the expected bot-authored,
one-commit branch containing only allowed generated changes. An agent or
maintainer commit, unexpected file, or other ownership/history mismatch is
preserved and reported with the existing PR URL and reason; resolve that PR
explicitly with the maintainer instead of rerunning over the work. A ref update
can succeed while a later PR metadata update fails; a retry repairs stale PR
metadata. The token action is pinned to an immutable release commit. Without an
explicit supersession, the publisher creates or refreshes one
`automation/ha-stack-upgrade` PR against `devel`; repeated dispatches reuse that
PR. If an older coordinated proposal has agent or maintainer work, the ordinary
dispatch preserves it and reports the conflict. To prepare a newer proposal
without replacing that work, dispatch from `main` with the optional
`supersedes-pr` input set to the older PR number. The publisher validates its
repository, bot creator, `devel` target, recognized branch, current ref/head,
and matching HA/fixture selection. It creates a separate
`automation/ha-stack-upgrades/<version>` branch from the exact current `devel`
SHA, links the old PR and observed head, and leaves the old PR, branch, commits,
and metadata unchanged. Retry of the same selection reuses the eligible new
bot-only proposal. If that new proposal gains human commits, the publisher
preserves it and stops. Review and manually transfer relevant fixes before
merging the new proposal; explicitly close the old proposal as superseded only
after its work is accounted for. The new proposal does not prove that old fixes
were transferred. Multiple other open coordinated proposals require maintainer
resolution. Version comparisons are numeric, including multi-digit patches.
If a dispatch finds the requested baseline already selected on `devel`, it
validates remote state and completes as a no-op without returning or changing
an existing PR. This includes the case where a merge leaves the automation
branch behind. Review the upgrade diff and CI before merging.

Merge coordinated Home Assistant upgrades one at a time. The merge gate checks
each proposal against the exact `devel` base recorded for that run, so an
earlier green gate does not account for a later `devel` advance. The gate and
the merge are not atomic, and this window is not closed automatically. If
`devel` advanced after the gate ran, a maintainer must close and reopen the PR
to trigger fresh required checks, then confirm that they passed for the current
base and head before merging. Do not use GitHub's **Update branch** button: it
adds a commit that makes the publisher reject the branch on later dispatches.
After each merge, wait for the push CI described
in [Validating the integrated `devel` revision](#validating-the-integrated-devel-revision)
to pass before merging another upgrade.

After the coordinated upgrade merges, run **Actions → Reconcile Home Assistant
advisory proposals → Run workflow** on `main`, supplying the merged coordinated PR number.
Its code comes from trusted `devel`; it verifies the PR was opened by the
upgrade App from a recognized coordinated-upgrade branch and that current `devel` selects
the same Home Assistant and official fixture versions. It reads Dependabot
proposal metadata and the candidate manifest from the commit tree at each PR
head without checking out or running proposal code. The workflow closes only
validated Dependabot
proposals for the selected or an older version. It reports already-closed
proposals as no-ops, leaves newer and unrelated PRs open, and can be rerun
safely. Preparation failures, failed CI, unmerged upgrades, or a mismatched
`devel` baseline do not close proposals. The close is a separate manual action
after merge; it also requires a successful `Gate all required checks` result on
the coordinated PR head. A read-only workflow token inspects PR and check state;
a separately scoped App token can close pull requests. GitHub does not provide
an atomic compare-and-close operation, so the workflow revalidates each proposal
immediately before requesting closure.
Proposal links in the coordinated PR are advisory and never select the target.

An agent-assisted upgrade may leave agent commits on the automation branch after
merge or after a proposal is explicitly closed as superseded. A later dispatch
validates that branch before checking for a no-op, so it will reject and preserve
the retained agent commit even when `devel` already has the selected version.
Keep the branch while its PR is open or any fix remains untransferred. After a
proposal is merged, or closed as superseded and every relevant fix has been
reviewed and transferred, the maintainer may verify the retained commits are
accounted for and manually delete the stale branch. The next ordinary dispatch
can then create a fresh legacy branch and PR. Closing an old proposal does not
authorize discarding its work; do not delete the ref while any fix remains
untransferred or under active review.

The dispatch workflows must first be present on default branch `main` to appear
in the Actions UI. Their code runs from trusted `devel` and does not execute a
Dependabot PR. The preparation workflow's default token has contents read
permission; its short-lived App token receives contents and pull-request write
permissions. The reconciliation workflow's default token has contents,
pull-request, and check read permissions; its App token receives contents read
and pull-request write permissions. The generated PR
still requires normal CI and manual review; the workflow never enables
auto-merge. Preparing the branch successfully is not a substitute for those PR
checks. A successful local simulation of the GitHub API cannot establish that
GitHub will sign the commit; the hosted dispatch must confirm a Verified commit
after this workflow reaches `main` and the App is configured.

### Triage a Home Assistant upgrade run

Start with the **HA upgrade preparation diagnostics** step summary. It reports
the observed phase and step outcome and links to the original Actions run. Open
the failed step's log for resolver output, package/version details, or the
preparation error. A failed dependency preparation or resolution step followed
by blocked/not-run test steps is an environment or dependency result; it is not
a BLE or Home Assistant behavior failure. Unknown outcomes stay unknown until
the logs provide evidence.

For a generated upgrade PR, start with the **CI lane diagnostics** summary in
the required **Python, tests, and release validation** run. Follow the run link
to the failed job and inspect its first failed step. The lane name identifies
which job failed, not its root cause. In the manual preparation workflow, when
pytest produces a JUnit report, its summary distinguishes collection errors from
executed test failures and includes the test reference. Keep the aggregate check
and Merge Gate red until the failing phase is resolved; after changing a commit,
rerun all CI jobs so their evidence belongs to the same attempt.

## Fast unit suite

The normal unit suite installs lightweight API-shaped Home Assistant and BLE stubs
before importing the integration. This keeps protocol, task, flow, entity, and
error-path tests fast and deterministic:

```bash
USE_REAL_HOMEASSISTANT=0 pytest --ignore=tests/homeassistant
```

When adding lifecycle or command-transaction tests, prefer deterministic stateful
fakes over ad-hoc mocks or sleeps. Keep transport sequencing explicit by modeling
blocked awaits, delayed callbacks, and ordered notifications so regressions remain
reproducible across environments.

Coverage:

```bash
USE_REAL_HOMEASSISTANT=0 pytest \
  --ignore=tests/homeassistant \
  --cov=custom_components/allpowers_ble \
  --cov-branch \
  --cov-report=term-missing \
  --cov-report=xml

# Dedicated config-flow gate (must stay at 100% line+branch coverage)
USE_REAL_HOMEASSISTANT=0 pytest tests/_config_flow \
  --cov=custom_components.allpowers_ble.config_flow \
  --cov=custom_components.allpowers_ble._config_flow.options \
  --cov=custom_components.allpowers_ble._config_flow.reconfigure \
  --cov=custom_components.allpowers_ble._config_flow.discovery \
  --cov-branch \
  --cov-report=term-missing \
  --cov-fail-under=100
```

## Real Home Assistant lifecycle harness

CI installs the pinned Home Assistant release and runs lifecycle-oriented
integration tests against real Home Assistant APIs (config entries, registries,
entity platforms, reload/unload behavior, service calls, and diagnostics):

```bash
USE_REAL_HOMEASSISTANT=1 pytest tests/homeassistant
```

The `USE_REAL_HOMEASSISTANT=1` lane is the repository's gating compatibility
lane for Home Assistant-facing contracts. Hardware-in-the-loop validation remains
necessary before marking another model verified.

### Config-entry update and reload contract

The config-entry update listener owns reload decisions. Config flows must use
`async_update_and_abort()` for one atomic data/title/unique-ID update, never
`async_update_reload_and_abort()`, and pass `reload_on_update=False` to
`_abort_if_unique_id_configured()`.

Options-only changes apply to the existing coordinator and BLE client without
reconnection. Data or title changes schedule one reload through
`async_schedule_reload()` so the client, registry metadata, entities, and Repairs
use the new configuration. Unchanged reconfiguration does not reload. Identity
and conflict updates learned by the active client update its runtime baseline
before persistence and therefore do not cause reload loops. Old client callbacks
cannot overwrite a pending reconfiguration.

The real lifecycle tests cover address, display-name, model-identity, unchanged,
failed, and cancelled reconfiguration, plus callback/listener/entity cleanup.
They enable Core's existing `ReportBehavior.ERROR` for custom-integration API
misuse and include a negative control rejecting the previous reloading helper.
This checks the announced 2026.12 reload/listener restriction on the currently
available Core APIs; it is not certification against an unreleased 2026.12 build.
Run the same gating lane against a Core release containing enforcement when
available before claiming that version is tested.

The optional [read-only HIL preflight CLI](hil-cli.md) uses a separate
`requirements_hil.txt` and never changes Home Assistant or sends BLE commands.
It supports HA Container and remote API deployments but cannot prove the exact
runtime commit or BLE connection route on its own.

For step-by-step real hardware execution and evidence capture, follow
`docs/hil-qualification.md`.

## Static analysis

```bash
ruff format --check custom_components scripts tests
ruff check custom_components scripts tests
mypy
PYTHONPATH=. pylint --errors-only --recursive=y custom_components scripts tests
```

Static-analysis policy:

- Ruff enforces correctness and bug-risk findings (`E4`, `E7`, `E9`, `F`, `B`).
- The Ruff rule expansion is measured and tracked in the subsection below.
- Mypy runs with `follow_imports = normal` and no global `ignore_missing_imports`.
- Missing-import allowances must remain explicit and limited to external libraries.
- Pylint remains error-focused to keep only non-redundant runtime-safety checks.
- Pre-commit hooks are mandatory before push and are re-checked in CI.

Any new ignore must document why the check is noisy, why the scope is minimal, and
why moving the exception to test-only code is not possible.

### Ruff rule expansion baseline and decisions

The read-only candidate baseline was measured after fetching `origin/devel`,
before lint fixes, at revision
`93016c04d92a246fa8b0c252c46918c55f226a93`. It used Python 3.14.10 and the
pinned Ruff 0.17.6 from `requirements_test.txt`. The effective configuration
was `target-version = "py314"`, `line-length = 88`, and
`select = ["E4", "E7", "E9", "B", "F"]`, with the existing per-file ignores
for `scripts/*` and `tests/*`. The baseline command
`ruff check --output-format json custom_components scripts tests` produced no
diagnostics. For a like-for-like timing comparison, the same command was run
seven times against an archive of that `origin/devel` revision and seven times
against the candidate tree: median 0.0159 seconds at baseline and 0.0136 seconds
with the selected rules. The first process startup was slower in both samples;
the 2.3 ms median difference is below the observed cache/startup variation, so
no additional lint time was measurable. Candidate families were measured
independently with `ruff check --extend-select FAMILY --output-format json
custom_components scripts tests`; no autofixes were used during inventory.
Single-family runs took 0.014–0.139 seconds in this Dev Container, depending on
family and cache state.

| Candidate | Integration | Scripts | Tests | Decision |
| --- | ---: | ---: | ---: | --- |
| `I001` | 37 | 86 | 192 | Defer. The 315 findings touch 280 files; sorting changes import order in compatibility facades and test bootstraps. Handle this as a dedicated reviewed import-order phase. |
| `UP` | 4 | 16 | 18 | Enable `UP012`, `UP017`, `UP035`, `UP037`, and `UP041` (28 findings). Defer `UP040`, `UP042`, and `UP043` pending review of runtime type aliases, stub fidelity, and default type arguments. Defer `UP046`/`UP047` because PEP 695 can change generic variance and typing introspection. |
| `ASYNC` | 9 | 4 | 49 | Enable `ASYNC240` with a four-line exception in the benchmark's synchronous CLI preflight, before its first `await`. Defer `ASYNC109`: it flags timeout parameters across runtime APIs and tests, where moving timeout ownership can change cancellation and operation boundaries. |
| `PGH003`, `PGH004` | 0 | 0 | 0 | Enable both qualified-suppression checks for future comments; there were no baseline findings. |
| `RUF100` | 0 | 60 | 0 | Enable and remove the 60 unused suppression directives; explicit re-export aliases and active `E402` suppressions remain intact. |
| `PT` | 0 | 0 | 90 | Enable `PT011` (2 broad `ValueError` assertions, now message-checked). Defer `PT018` (69 composite assertions) for a separate assertion-by-assertion review; defer `PT006`, `PT007`, and `PT022` as style-only or fixture-lifecycle changes. |
| `SIM` | 5 | 18 | 25 | Enable `SIM115` (19 test file reads now use `Path.read_text`). Defer the remaining 29 simplifications for individual readability review. |
| `C4` | 2 | 2 | 8 | Defer; the 12 comprehension simplifications are style/performance choices without a demonstrated defect. |
| `PIE` | 2 | 2 | 5 | Defer; the 9 findings are local expression simplifications and do not justify unrelated churn. |
| `RET` | 0 | 3 | 2 | Defer; the 5 return simplifications have no demonstrated behavior or clarity benefit. |
| `PERF` | 0 | 20 | 2 | Defer `PERF401`; list-comprehension rewrites are not justified by measured performance needs. |
| `TRY` | 88 | 674 | 190 | Defer; 952 findings are dominated by `TRY003` (881), which would churn user-facing and validation error messages. |
| `S` | 16 | 12 | 198 | Defer blanket security-family adoption; 226 findings include expected test assertions and controlled CLI subprocesses. Review individual security rules against actual input boundaries in a later pass. |
| `PTH` | 0 | 11 | 20 | Defer; 31 path API style findings do not establish unsafe path handling. |
| `N` | 0 | 0 | 6 | Defer; naming conventions are not a reliability concern for these test-only findings. |
| `D` | 88 | 51 | 1,083 | Reject blanket adoption; 1,222 docstring/style findings are disproportionate to this repository's current documentation policy. |
| `C901` | 3 | 47 | 8 | Measure at complexity 20; stage blocking enforcement after focused remediation. |
| `PLR0912` | 8 | 59 | 7 | Measure at 15 branches; stage blocking enforcement after focused remediation. |
| `PLR0915` | 4 | 31 | 29 | Measure at 80 statements; stage blocking enforcement after focused remediation. |

The structural baseline command was
`ruff check --extend-select C901,PLR0912,PLR0915 --config
lint.mccabe.max-complexity=20 --config lint.pylint.max-branches=15 --config
lint.pylint.max-statements=80 --output-format json custom_components scripts
tests`. It used Ruff 0.17.6 with the exact proposed 20/15/80 settings. It found
152 diagnostics across 70 integration/scripts functions (15 integration, 137
scripts) plus 44 diagnostics across 33 test functions that remain advisory
under the proposed policy. Notable measured functions include
`custom_components.allpowers_ble.async_setup_entry` (26 complexity, 18
branches, 108 statements), `scripts.hil.live_commands.execute_live_command`
(62, 64, 213), and `scripts.hil.soak._execute_soak_suite` (57, 60, 237).
The original inventory would have made the existing Ruff CI command fail, so
the measured thresholds were adopted only after the integration and scripts
scope reached zero diagnostics. Refactors were organized by cohesive subsystem
and retained authorization, read-only, restoration, cancellation, and evidence
assertions. Tests remain advisory for these three rules through exact
test-only ignores. Issue #476 owns the detailed release structural report; this
baseline records the evidence used to select the #478 gates.

Issue #478 remediation snapshot (2026-12-08): the complete
`custom_components/allpowers_ble` and `scripts` trees report zero `C901`,
`PLR0912`, and `PLR0915` diagnostics at 20/15/80. These rules are selected by
the normal Ruff command. Tests remain advisory through exact `tests/*` ignores.
The full local CI unit suite passed 2,147 tests with 100% line and branch
coverage; real Home Assistant lifecycle tests passed 107 tests, merge-gate
tests passed 121 tests, and config-flow coverage passed all 59 tests at 100%.
The simulated transaction-safety gate passed 41 synthetic cases; HIL
metadata validation and the isolated standalone CLI help checks passed. These
synthetic tests and repository checks do not establish physical BLE behavior.
The first unit-suite attempt inherited an SSH signing key from the local Git
configuration, which is absent in this container; the completed run isolated
Git's system and global configuration for its temporary repository fixtures.
Agent commits continue to require a verified signature.
Structural fixtures in `tests/repository/quality/test_ruff_policy.py` exercise all three globally
selected rules at 20/15/80, verify compliant boundaries, verify integration
and scripts violations, and confirm test-scope advisory behavior. Exact
thresholds and test-only ignores are defined in `pyproject.toml`.

The previously adopted rule families remain enforced by the existing
`ruff check` command, which covers all three owned source trees. Controlled
stdin fixtures in `tests/repository/quality/test_ruff_policy.py` exercise the configured rules and
their thresholds and scope. Existing `F401` remains active. No workflow,
dependency, formatter, or existing lint rule was removed. Static lint does not
establish BLE safety or physical behavior.

## CI dependency graph

The pull-request CI workflow keeps `Python, tests, and release validation` as
the required aggregate check. Quality checks, the unit suite, the serial real
Home Assistant lifecycle suite, the short-validation suite, and release
validation run as separate GitHub Actions jobs on separate runners. Each checks
out the same commit and installs the pinned test stack. Quality runs
`pre-commit run --all-files` on the checkout and fails if hooks fail or leave
tracked or untracked changes. Ruff check and format are covered by those
pre-commit hooks. It then runs the full repository source validation and HA
candidate workflow validation once in Quality, followed by parallel Mypy and
Pylint lanes. Module-size validation runs in pre-commit and is not repeated by
the full repository validator in this job. Other jobs retain only post-test
generated-cache checks, while Release checks the built archive layout.

The unit suite is split into HIL review tests and the remaining tests, with four
xdist workers per shard. A same-revision full-suite comparison verified that
the two shards produce the same JUnit case identities and skip state. The
aggregate combines only the two shard coverage databases and enforces 100%
branch coverage before uploading `coverage.xml`. Release validation builds and
checks the archive on another runner concurrently. The aggregate waits for all
five jobs and succeeds only when each succeeds. The short-validation job groups
the merge gate, simulated HIL transaction-safety check, config-flow coverage
gate, HIL metadata validation, and standalone HIL CLI smoke check. Pytest runs
have separate coverage/cache paths and remove their own temporary and cache
directories after each invocation.

Coverage settings have separate responsibilities. `requirements_coverage.txt`
is the single pinned coverage package manifest; `requirements_test.txt` includes
it, and the aggregate job installs it directly. Both unit shards explicitly use
`pyproject.toml` and `--cov-fail-under=0` to collect branch data without applying
the global threshold independently. The aggregate rejects shards without branch
arcs and applies the 100% line and branch threshold from `pyproject.toml` before
publishing coverage. The short-validation config-flow job retains its separate
100% line and branch gate. Update the package pin only in the shared manifest;
keep the global reporting policy in `pyproject.toml` and the config-flow gate in
its workflow command.

## Python and uv version authority

`.python-version` is the development Python major/minor authority. Normal CI,
benchmark, HIL, and trusted automation workflows select Python with the pinned
`setup-python` action's `python-version-file` input. `quality-audit.yml` checks
out trusted `main` and selects Python from that workspace before it checks out
candidate or baseline files into separate directories. Ordinary test workflows
select from the tested checkout; the HA upgrade and advisory workflows select
from trusted `devel`. Ruff, Mypy, Pylint, and the Dev Container Python base tag
are projections of the same major/minor version and are checked by repository
validation. The release build selects Python from the authorized tag checkout,
and the publishing job selects Python from the trusted workflow revision on
`main`. The merge gate retains an explicit Python bootstrap pin because it
evaluates a pull-request revision. A Python upgrade must update that pin and
its validator constant alongside the development authority.

`[tool.uv].required-version` in `pyproject.toml` is the exact uv version
authority for setup-uv in CI, release builds, benchmark, quality-audit, and
HA upgrade preparation. The setup action reads that field through its `version-file`
input; uv itself enforces the required version when invoked. The Dev Container
reads the same pin during image construction. Rebuild the container after changing
the pin. These Python and uv
authorities are independent: changing one does not change the other. The
repository contract accepts equivalent Python major/minor spellings and fails
when a Python Docker or static-analysis projection becomes stale.

Use the Dev Container for a matching local uv. Outside it, install the pinned
version with the installer used on that machine; `uv self update 0.13.6`
works for uv installed by the standalone installation script, while
package-managed installations must be updated through their package manager.

The aggregate rejects repeated `(classname, name)` identities within or across
the available shard JUnit reports, including duplicates split between executed
and skipped states. This proves uniqueness only for cases present in those
reports. The workflow does not currently provide an independent collected-test
inventory to the aggregate, so this check does not prove that the union contains
every expected testcase. The same-revision comparison above is evidence for that
measured comparison only; final per-run inventory comparison remains tracked by
#391.

The merge-gate and config-flow suites still run in both Short validation and the
remaining unit shard. Deduplicating them needs a follow-up that transfers their
JUnit evidence and, for config-flow, combines its coverage into the global
coverage gate while retaining its independent 100% gate. Keeping the current
selection until that evidence path is in place avoids making either required
gate depend on unverified coverage.

Unit shard artifacts include the GitHub Actions run attempt in their names. Use
**Re-run all jobs** after a failed workflow; rerunning only failed jobs creates
a new attempt that cannot download the successful shards from the previous
attempt.

The isolated pytest comparison is available in the
[Phase 1 benchmark run](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/runs/48370798345).
Its three serial and three four-worker unit JUnit reports contain the same 2,205
testcase identities, with zero failures, errors, or skips. Each of the six
coverage reports records 5,253/5,253 lines and 1,404/1,404 branches covered.
This verifies the measured serial/xdist runs selected the same cases and met the
same full-coverage result; it does not prove equivalence for untested revisions.

Two successful hosted trials of the four-job layout are available:
[first CI run](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/runs/48399129618)
and [second CI run](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/runs/48400344919),
with their corresponding strict gates
[first](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/runs/48399129644)
and [second](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/runs/48400344909).
On the second run, SHA `3a658e559718f99d83feab16b52a67b27d18f2a5`, the workflow
was created at 20:40:22 UTC and completed at 20:42:13 UTC: 111 seconds elapsed,
including queue/dispatch and the aggregate job. The four independent jobs
started together at 20:40:26 and took 80 seconds (quality), 99 seconds (unit),
70 seconds (real HA), and 53 seconds (release/archive smoke), totaling 302
runner-seconds. The aggregate job took another 4 seconds, so the five CI jobs
used about 306 runner-seconds; this excludes the separate strict-gate workflow.
The strict gate also passed on this SHA. The first run completed its CI workflow
in 94 seconds, using about 280 runner-seconds including its aggregate. These are
two observations on different SHAs, not a controlled repeated timing study.
The four-runner layout is the accepted experimental scope of issue #419, with
its extra runner usage recorded as a deliberate tradeoff; the timings do not
establish a stable wall-time improvement or lower compute cost. CI evidence does
not establish physical BLE behavior.

The final `Python, tests, and release validation` job is an aggregate check. It
waits for all CI lanes and fails if any lane is not successful. Its exact name
is part of the `merge-gate` required-check contract and must be updated there if
the CI job is renamed.

`make all` runs the standard local sequence.

## Repository validation

```bash
python scripts/validate_repository.py
```

The validator checks:

- one HACS integration under `custom_components`;
- required metadata and brand files;
- manifest/HACS contracts and semantic version. Integration versions use SemVer
  2.0.0, with syntax shared by the tag, release, and promotion checks in
  `scripts/_shared/semver.py`;
- reference-locale key parity and community-locale key and placeholder contracts;
- PNG dimensions;
- text encoding, line endings, whitespace, and generated caches;
- Python syntax;
- HACS archive layout when a release ZIP exists.

## Building a release

```bash
python scripts/build_release.py --clean
python scripts/check_version.py X.Y.Z
python scripts/validate_release_metadata.py --tag X.Y.Z --zip-path dist/allpowers_ble.zip --checksum-path dist/allpowers_ble.zip.sha256 --write-checksum --verify-checksum
```

The builder sorts files, normalizes timestamps and permissions, excludes caches,
and creates a reproducible archive with integration files at its root. The script
prints a SHA-256 digest. `--clean` refreshes only the requested archive after a
complete candidate has been built; it does not remove the output directory or
unrelated files. Custom outputs must be outside the integration source tree and
must end in `.zip`, must not use parent traversal (`..`) or a symbolic link in
the destination path. The source integration path and tree also cannot contain
symlinks. A failed build keeps any previous archive intact and removes its own
temporary candidate.

## Release process

Conventional commits feed Release Please. Merging its release pull request updates
the changelog and manifest version, creates a GitHub release, builds
`allpowers_ble.zip`, and uploads the HACS asset with checksum.

Before merging that pull request, add the user-facing summary described in
[Curated release notes](release-checklist.md#curated-release-notes).

A release is valid only when:

- the tag, manifest version, and Release Please manifest agree;
- CI, HACS, and Hassfest succeed;
- the release contains `allpowers_ble.zip` and `allpowers_ble.zip.sha256`;
- the ZIP has `manifest.json` at archive root;
- the checksum file matches the published ZIP digest;
- compatibility claims match tested hardware.

### Preparing a `devel` to `main` promotion

From the default `main` branch, run **Actions → Promote devel to main → Run
workflow**. The workflow checks ancestry and release metadata, then creates or
reuses one draft PR. It does not merge, push, tag, or publish. The repository
setting **Allow GitHub Actions to create and approve pull requests** must be
enabled. Because the PR uses `GITHUB_TOKEN`, GitHub may require someone with
write access to select **Approve workflows to run** before CI begins. The
`Merge gate` workflow's **Gate all required checks** job checks promotion
metadata again at the PR revisions before the PR can pass.

The workflow file must first reach the default `main` branch before GitHub makes
it available to `workflow_dispatch`. A reviewed synchronization/bootstrap may
be needed when `main` and `devel` have diverged or their release metadata does
not agree; resolve that separately before attempting promotion. Do not use this
workflow to synchronize the branches.

## Release structural quality audit

The report-only audit runs in the required Python quality job for PRs targeting
`main`. It analyzes the exact CI-tested merge revision and compares it with the
PR's `main` base SHA. It does not run on ordinary PRs to `devel` and imposes no
score or zero-findings release gate.

Repository validation checks the required audit, upload, pre-commit, mypy,
pylint, and prerequisite steps by their IDs and parsed fields in the `quality`
job. Intentional changes to those steps require updating the structural contract
and its mutation tests in the same change.

Analyzer policy is independent of the audited source's configuration. Radon
runs from an isolated working and home directory with explicit rank, ordering,
and MI options; Vulture uses the checked-in
`scripts/quality_audit/vulture.toml` plus explicit command-line thresholds; and
Pylint uses `/dev/null` with plugins disabled and its audit rules set on the
command line. The candidate and baseline use the same policy. The report
records these settings and the Vulture policy file hash. A run is complete only
when its `audit.json` marker says `completed`; the runner writes that marker
after all raw reports and the Markdown summary are finished.

Install the development requirements, then run the same audit locally:

```bash
python -m pip install -r requirements_test.txt -r requirements_hil.txt
make quality-audit
```

The local command compares the current checkout with `origin/main`. To select
another baseline and output directory, run
`python -m scripts.quality_audit run --baseline-ref <ref> --output-dir <path>`.
Because the report identifies its inputs by Git commit and tree, the candidate
worktree and any explicitly supplied `--baseline-root` must be clean of tracked
and untracked changes, and every analyzed Python source file must be tracked by
that Git revision (including files otherwise ignored by Git). A dirty or
untracked source tree fails before analysis and produces no completed report;
commit or remove the changes first. Baselines selected by `--baseline-ref` are
checked out into a fresh detached worktree.
Reports go under `.quality-audit/` by default and record the exact revision,
Python and analyzer versions, scopes, findings, hotspots, baseline comparison,
duration, and limitations. CI publishes the Markdown summary and raw reports as
a downloadable artifact.

Radon reports top-level integration/scripts blocks (classes, functions, and
methods) at complexity category C and above, maintainability index, and
advisory test complexity. Nested closures remain embedded in Radon's raw output
and are not counted as separate blocks. Vulture reports candidates
from 60% confidence across integration, scripts, and tests. Pylint reports
duplicate code, unreachable code, too many branches, and too many statements
across the same trees; its branch and statement thresholds are 15 and 80.
Analyzer counting differs from Ruff's mandatory integration/scripts policy.
The report also lists the longest functions and near-limit spans from the
existing #475 AST inventory, without creating another size policy.

Review findings in the promotion PR and record whether each material concern is
fixed, deferred, or accepted. False positives from Home Assistant dynamic
registration, pytest fixtures, callbacks, and CLI entry points need a concise
rationale. Findings are review evidence, not proof of dead runtime code,
correctness, or physical BLE behavior. A missing or failed analyzer report is
an execution failure, not a clean audit.

For an independent run, use **Actions → Release quality audit → Run workflow**.
It defaults to `devel`, accepts a same-repository branch, tag, or commit, and
compares it with `main` by default. Prefix ambiguous short refs with `branch:`
or `tag:`; full `refs/heads/...` and `refs/tags/...` names are also accepted.
Its summary labels the result as manual evidence; only the automatic promotion
PR audit is the required merge-revision evidence.
The workflow must first reach default branch `main` to appear in the Actions UI.
Manual evidence does not satisfy or replace the required promotion PR audit and
does not create, modify, or publish repository state.

### Returning production changes from `main` to `devel`

The separate **Sync main to devel** workflow runs on pushes to `main` and may
also be dispatched from default `main` to recover a missed event. It fetches
both current remote branch tips and checks commit ancestry. If `main` is not
already an ancestor of `devel`, it creates or reuses one same-repository PR with
head `main` and base `devel`. Its summary lists actual main-only commits and
observed refs; it does not report test results. GitHub updates the PR as `main`
advances. The workflow never pushes, merges, approves, changes release metadata,
or resolves conflicts.

Enable **Allow GitHub Actions to create and approve pull requests**. PR checks
created with `GITHUB_TOKEN` may remain approval-required until a maintainer
with write access selects **Approve workflows to run**. A workflow run does not
prove release publication or HACS upload.

Merge permanent-branch PRs with merge commits to preserve ancestry in both
directions. Review the proposed merge and the required checks on the actual PR.
GitHub may block a direct sync PR when branch protection requires its `main`
head to include concurrent `devel` commits, when the merge conflicts, or when
linear history is required. Do not update the `main` head from `devel`, relax
protection, or resolve conflicts automatically. Stop for a maintainer-reviewed
recovery that preserves both histories and Release Please metadata. For
ancestry-only divergence with identical trees, the workflow attempts a
reviewable PR and reports if GitHub cannot create it; defer or ask the
maintainer to define a reviewed recovery rather than treating equal files as
synchronized.

The workflow is deployed on `main`; the return-sync run
[48836972900](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/runs/48836972900)
successfully observed the branch tips after reviewed [return-sync #553](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/553).
The active [`devel` merge-method ruleset](https://github.com/dedalodaelus/home-assistant-allpowers-ble/rules/19717313)
permits ordinary squash merges; the explicitly
approved return-sync PR uses a merge commit to preserve ancestry and remains
subject to required checks. The merge-method rule has a configured
repository-role bypass limited to pull requests; an authorized actor must use
that exception for an explicitly maintainer-authorized return-sync merge commit.
It bypasses only the squash-only merge-method rule, not required checks. The
separate required-status-check rulesets have no bypass actor, so **Gate all
required checks** remains mandatory. Do not infer which exception was used for
historical return-sync merges from the resulting merge commits. The gate requires each check's
Actions workflow run to carry an immutable display title
that records workflow/job identity, PR number, repository, base/head SHAs, the
tested `github.sha` merge revision. The gate reads the latest `run_attempt` from
Actions, fetches jobs for that exact attempt, and matches the required job's
check-run ID to the check being evaluated. It does not infer a rerun attempt
from the immutable display title, which can retain the original run name.
PR association fields are mutable and are not accepted as proof.
A base update alone may not trigger every required workflow. If `devel` advances,
a maintainer must close and reopen the PR to trigger fresh `reopened` runs, then
verify every required check links to a successful run whose display title
records the current revisions, and confirm the **Gate all required checks** job
in the `Merge gate` workflow completed for that merge revision. This remains
manual guidance; the active ruleset does not enforce
current-base revalidation. The required-check rulesets on
[`devel`](https://github.com/dedalodaelus/home-assistant-allpowers-ble/rules/19717368)
and [`main`](https://github.com/dedalodaelus/home-assistant-allpowers-ble/rules/26291107)
require **Gate all required checks**; `main` additionally requires an up-to-date
base. Approval of `GITHUB_TOKEN`-created PR workflows may be
required through GitHub's **Approve workflows to run** control. The repository
setting allowing Actions to create and approve PRs does not approve each run;
the required-check ruleset has no bypass actor.

At the observed refs on 2026-12-13, `main` (`f88dcaff`) is an ancestor of
`devel` (`fc4fe66`); this is a commit-graph observation, not an inference from
equal trees. Reviewed history includes return-sync #551, promotion #552, and
return-sync #553. Ordinary development PRs to `devel` use squash merges under
its active ruleset. Return sync is a separately reviewed ancestry-preserving
merge procedure. If a concurrent `devel` change causes the return PR to conflict
or invalidates its base evidence, stop and request a maintainer-reviewed recovery;
never merge unreleased `devel` commits into `main` merely to make the sync pass.

The Release workflow validates the actual HACS ZIP from the released tag
with the existing real Home Assistant installed-archive smoke using simulated
transport. Its build job records the approved commit, tree, and SHA-256. The
publishing job checks the tag commit and candidate digest, uploads missing
assets, and checks the remote pair before reporting completion.

For an incomplete public release, inspect `gh release view TAG --json assets`.
Dispatch **Release** from `main` with the existing tag and `dry_run=true`,
review the plan, then repeat with `dry_run=false` to upload missing assets.
Follow the [release asset recovery procedure](release-checklist.md#release-asset-recovery)
for conflicts and defective releases.

### Validating the integrated `devel` revision

The ordinary **CI** workflow runs on pushes to both `main` and `devel`, and on
pull requests. For a push, it checks out and validates the pushed revision; its
run name identifies the event, branch, and exact SHA. It runs the existing
quality, short validation, unit, real Home Assistant, and release validation
jobs and their required aggregate. Push evidence is separate from PR evidence:
it does not satisfy PR-required checks, which continue to require results tied
to the exact PR, base, head, and tested merge revision.

After every ordinary PR or reviewed return sync is merged into `devel`, open
Actions and filter the **CI** workflow to branch `devel`. Confirm that the latest
run is for the current `devel` HEAD, has event `push`, records that exact SHA,
and completed successfully. A successful run for an earlier revision does not
validate the current branch tip. A newer push can cancel a superseded run; that
old cancellation is not a failure of the newer revision, which still needs its
own completed successful run. Do not merge unrelated changes or promote
`devel` while the current revision's run is missing, pending, cancelled, or
failed.

The successful push run [49147628757](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/runs/49147628757)
validated the observed `devel` base `fc4fe66ef9a407dcf4532030f264c831ff69d522`;
earlier run [49145083415](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/runs/49145083415)
is historical evidence for its prior SHA, not validation of a later candidate.

If the current run fails, inspect its logs and integrate a focused correction
through the existing reviewed PR checks. That corrective PR is the necessary
exception to the stop-on-failure procedure. After it is merged, wait for the
corrected `devel` HEAD's own successful push run before resuming unrelated
merges or promotion. A rerun of an older revision does not validate the current
HEAD.

GitHub can send native Actions failure notifications from
[notification settings](https://github.com/settings/notifications). Configure
the desired failure notifications for the account that needs them; delivery
depends on that account's preferences and the triggering account. Treat a
notification as a prompt to inspect Actions, not as evidence that the branch is
healthy. The Actions workflow and branch filters remain the manual fallback.

This detects regressions after integration; it does not eliminate stale
pre-merge evidence as a cause of integration, add a merge-time block, or lock
`devel` while a post-merge run is pending. The stop procedure is manual, and CI
can detect only failures covered by its existing checks. Revisit this tradeoff
if concurrent integration or repeated post-merge regressions increase.

## Installed release archive smoke

After building a release candidate and writing its checksum, exercise the
candidate ZIP as an installed integration with the selected real-HA test stack:

```bash
python scripts/build_release.py --clean
VERSION="$(python -c 'import json; from pathlib import Path; print(json.loads(Path("custom_components/allpowers_ble/manifest.json").read_text(encoding="utf-8"))["version"])')"
python scripts/validate_release_metadata.py \
  --tag "$VERSION" \
  --zip-path dist/allpowers_ble.zip \
  --checksum-path dist/allpowers_ble.zip.sha256 \
  --write-checksum \
  --verify-checksum
python scripts/smoke_release_archive.py \
  --archive dist/allpowers_ble.zip \
  --checksum dist/allpowers_ble.zip.sha256
```

The smoke runs the intact candidate, a disposable archive missing
`device_client/core.py`, and a run where the source tree is deliberately placed
ahead of the extracted package; both negative cases must fail for their expected
reason. It runs the intact candidate again after those checks. The command
reports measured elapsed time for the complete sequence and removes temporary
archives, pytest caches, and HA configuration directories at exit. Setup,
telemetry, entity creation, and unload use a controlled fake BLE client with the
installed Home Assistant runtime. This validates the packaged software path; it
does not prove physical BLE delivery, convergence, or device compatibility.
The full sequence took 17.61 seconds in a Python 3.14.10 Dev Container with the
HA 2026.11.3 stack; CI reports its own elapsed time because runner load
varies.

## Manual Home Assistant development

For interactive work, copy or symlink `custom_components/allpowers_ble` into a test
Home Assistant configuration. Do not use a production instance for reverse
engineering or early write tests. Enable debug logging only for the shortest useful
period.

## Coding rules

- Keep the protocol package free of Home Assistant imports.
- Use monotonic time for freshness and timeout relationships.
- Use UTC datetimes only for human-readable diagnostics.
- Own, name, cancel, and await every background task.
- Never authorize a write from data belonging to a previous GATT session.
- Treat unknown bits and enum values as information to preserve.
- Avoid persistent writes for telemetry and counters.

## Config-entry migration workflow

When changing persisted `entry.data` or `entry.options`:

- update `CONFIG_ENTRY_VERSION` or `CONFIG_ENTRY_MINOR_VERSION` in
  `custom_components/allpowers_ble/const.py`;
- keep `AllpowersConfigFlow.VERSION` and `.MINOR_VERSION` aligned through those
  constants;
- add or update explicit steps in `async_migrate_entry`;
- reject unsupported future versions with a clear failure (`False`) rather than
  partial setup;
- keep migration local-only (no Bluetooth/network I/O).

Every migration change should include tests for:

- no-op on current schema;
- historical schema fixture to latest schema;
- repeated migration (idempotence);
- malformed persisted input;
- unsupported future version rejection.
