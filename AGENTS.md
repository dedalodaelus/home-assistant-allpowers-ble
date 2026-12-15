# AGENTS.md — Repository Agent Instructions

These instructions apply to AI coding agents. Human contributors follow
`CONTRIBUTING.md`; commit signing remains optional for them.

## 1. General rules

- Read the assigned issue, including discussion and acceptance criteria,
  `CONTRIBUTING.md`, `.github/PULL_REQUEST_TEMPLATE.md`, and relevant project
  documentation before working.
- Use English for repository-facing content, including documentation, commits,
  pull requests, and review discussions.
- Follow existing architecture and safety requirements. Keep changes focused
  and proportionate to this mostly single-developer project; avoid unrelated
  refactors, speculative abstractions, and unnecessary dependencies.
- For role-specific planning, approved-plan execution, independent review, and
  revalidation, follow the applicable section of
  [the agent workflow](docs/agent-workflow.md), including its shared context-
  efficiency guidance. This reference does not replace the repository policies
  in this file, the PR template, or the applicable checks and branch rules.

- Use Python for repository-owned executable CI/CD, release automation,
  validation scripts, and their tests. Keep GitHub Actions YAML declarative;
  short shell commands for invoking tools and scripts are fine, but put
  substantial logic in testable Python modules. Reuse shared policy
  implementations and the existing pytest and Python quality tooling.
- Do not introduce or expand repository-owned JavaScript, TypeScript, Node.js,
  or other language-specific implementation or test toolchains without explicit
  maintainer approval. External GitHub Actions and tools implemented in other
  languages are permitted; this rule concerns code and toolchains maintained by
  this repository. Do not refactor unrelated existing code solely to enforce
  this policy.

## 2. Branches and development workflow

- Fetch the latest `origin/devel` and create an isolated feature branch or
  worktree from it. Do not rely on local `devel` or commit directly to `devel`
  or `main`.
- Work from the assigned issue, check for existing pull requests, and implement
  only the requested scope with meaningful tests and applicable validation.
- Open a pull request targeting `devel` autonomously when the work is mature;
  no extra approval is needed to open it. Address review feedback on that same
  pull request. Never merge a pull request.
- Keep parallel work in separate worktrees and branches. Do not overwrite
  another contributor's uncommitted work.

For an explicitly requested urgent production hotfix only, branch from fresh
`origin/main` using `hotfix/*`, target `main`, and propagate the fix to `devel`
in a follow-up pull request.

## 3. Commits and pull requests

- Use Conventional Commits and sign every agent-created commit with a signature
  GitHub verifies. Do not bypass signing or pre-commit hooks (`--no-verify` is
  forbidden). Keep normal staged hooks enabled, and run the change-aware
  pre-push plan described below. FULL runs `pre-commit run --all-files`; narrow
  profiles run hooks on changed existing files while the global size/span
  invariants remain active. Verify signatures before presenting the pull request
  as ready. If verified signing is unavailable, report the blocker; do not make
  unsigned commits.
- Use a Conventional Commits pull request title, target `devel` except for an
  authorized hotfix, and link the assigned issue.
- Preserve every heading in `.github/PULL_REQUEST_TEMPLATE.md`. Evaluate each
  checkbox against the actual change and validation: mark `[x]` only when the
  item is satisfied, and leave incomplete, unverified, or inapplicable items
  unchecked. Explain any inapplicable or incomplete items in the PR description.
  Describe the change, rationale, actual validation, safety impact, and known
  limitations. Distinguish checks run locally from remote CI results, and
  simulation from physical hardware evidence. Do not edit `CHANGELOG.md`; release
  tooling owns it.
- A mature pull request may be opened before remote CI finishes. Fix CI failures
  on the same pull request. Opening a pull request is not approval; passing CI
  alone does not prove correctness or authorize merging.
- Before a normal push, inspect the current [CI workflow](.github/workflows/ci.yml)
  and applicable pull-request workflows, fetch the target branch, and use
  Python 3.14 with the existing test environment. Run `make check-plan` to
  inspect the cumulative change-aware plan, then `make check` on the final,
  clean, signed commit tree. `make check-full` forces the complete locally
  reproducible CI sequence. Unknown paths, shared test/build/validation
  configuration, dependencies, critical BLE/write-safety changes, and main
  promotions select FULL. Do not add a blocking pre-push hook.
- Keep the selector conservative and allowlist-first. Ordinary Markdown in
  reviewed documentation locations selects DOCS by default, including new
  guides and non-contract ADRs. Map machine-consumed documents to their actual
  contracts: HA support baseline, Pylint policy, quality readiness, PR template
  consumers, release notices, and HIL evidence integrity. Do not keep a growing
  filename allowlist for ordinary prose. Actual `test_*.py` modules have
  explicit related-suite mappings; global test support, fixtures, `conftest.py`,
  package initializers, and ambiguous test paths select FULL. Reviewed local
  fixtures use their demonstrated consumer suites. Every change under `scripts/`
  selects FULL, including additions, modifications, deletions, and both sides of
  renames; script paths do not use narrow consumer maps. Reviewed non-script
  repository resources, supported translations, templates, release notices,
  and HIL evidence use their maintained consumer maps. Keep FULL for shared
  validators, merge trust, BLE/write safety, and unvalidated inputs. Only
  reviewed non-script Markdown and asset deletions may remain narrow, with
  incoming-reference and required-consumer checks; critical or unknown
  deletions select FULL. The planner includes committed
  changes since the target merge base plus staged, unstaged, and untracked
  non-ignored files; deletions and both sides of renames affect classification.
  Missing/unreliable baselines or unmerged paths fail or select FULL. Planning
  does not fetch or install dependencies. Do not add persistent validation
  caches or arbitrary skip options. A changed relevant input requires its check
  to run again; an autofixing pre-commit hook invalidates the run.
- The profiles combine in a fixed prerequisite order for mixed changes, with
  FULL dominating: prose-only
  Markdown runs affected pre-commit hooks, local document contracts, and link
  checks; workflow YAML runs changed-file hooks, pinned Actionlint, workflow
  contracts, and mapped automation tests; reviewed non-script templates and
  release notices use their mapped consumer checks; every script change runs
  FULL. Test-only changes run their
  containing suite, and config-flow test changes retain the 100% coverage gate;
  known translations run JSON, key-parity, and command-exception message checks;
  only read-only HA entity adapters stay narrow, while write authorization and
  config-flow source changes use FULL; HIL changes run their relevant suites.
  FULL must preserve every applicable narrow check not covered by an equivalent
  full check, with no unnecessary duplicate execution. Use the
  exact commands and HA modes in the named check catalog. `make check-full`
  retains dependency synchronization and `uv pip check`, pre-commit, repository
  and HA candidate validation, lint/type checks, coverage gates, real HA,
  simulated transaction safety, HIL metadata and CLI smoke, cache cleanup,
  release build, metadata dry-run, archive smoke, and archive-layout validation.
  Do not publish a release.
- Report checks run, failed checks, and checks omitted with their selected
  profile and reason. A selective local run is not full local validation. All
  required hosted checks, exact-head verification, merge gate, protections,
  promotion audit, and maintainer approval remain mandatory.
- Before local CI checks, identify whether the session is running in a container
  and whether it is specifically a Dev Container. Check runtime signals such as
  `/.dockerenv`, `/run/.containerenv`, `/proc/1/mountinfo`, and
  `systemd-detect-virt --container`. Use reliable launcher or runtime metadata,
  including VS Code metadata or explicitly configured Dev Container markers,
  when available. Support both VS Code and headless Dev Container CLI sessions.
  Report container detection and Dev Container confirmation separately.
  Missing metadata means the environment is unconfirmed, not necessarily absent.
  Neither a workspace path nor the presence of `.devcontainer/` alone proves
  that the session is running in a Dev Container. Unconfirmed detection must not
  block local CI or require additional privileges or Docker socket access.
  A command sandbox failure (for example, failure to create a `bwrap` namespace)
  is a separate restriction and does not establish that commands such as `gh`
  cannot run in the container. If the sandbox blocks a locally reproducible CI
  check, report the exact command and error; when an approved execution path is
  available, retry the same check without weakening or skipping it. Report any
  check that could not be completed.
  Record the observed container and Dev Container detection result during local
  validation. State whether per-invocation pytest cleanup was exercised, and
  distinguish observed validation behavior from this intended cleanup policy.
- After each `pytest` process exits, remove that invocation's own `--basetemp`
  and `cache_dir`, whether it passed or failed. Before cleanup, preserve any
  diagnostic output required to investigate failures or substantiate validation
  claims. Use unique paths for parallel checks so cleanup cannot remove another
  running check's files. After all checks have finished, remove remaining
  generated `.pytest_cache*`, `.pytest-tmp-*`, `__pycache__`, and `.pyc` artifacts
  belonging to the current validation session before the final repository
  validation. Preserve required HIL reports and diagnostic evidence outside
  disposable paths. Do not remove another session's artifacts or modify
  unrelated files.
- A failing check blocks a green validation claim. After any fix or autofix,
  rerun the complete applicable local CI pipeline on the final tree. Do not
  skip failures, suppress results, lower coverage, weaken tests, or change CI to
  obtain a pass. If an environment limitation prevents a check, name the exact
  command and blocker; do not present the PR as ready or locally validated.
- After pushing, inspect remote PR check results for the exact latest head SHA.
  Verify `Python, tests, and release validation`, `HACS validation`, `Home
  Assistant Hassfest`, `Analyze Python`, `Review dependency changes`,
  `Validate title`, and `Gate all required checks`, plus any other applicable
  PR-triggered check. A missing, pending, skipped/not-applicable, or older-SHA
  result is not a pass. Investigate failures, fix the same PR, rerun local
  checks, and verify the new head's remote results. Hosted checks need not be
  imitated locally. Follow additional branch-specific gates, such as opt-in HIL
  qualification for `main` when enabled.
- In the PR description, state the observable behavior or safety invariant the
  change guarantees, its preconditions, the behavioral assertion or evidence
  that supports each material claim, what regression that check would detect,
  and the claim's limits. For documentation-only changes, describe the workflow
  or policy behavior changed and how it was verified. Separate local results
  from remote CI results and simulations from physical-device observations;
  synthetic tests do not prove physical BLE or Home Assistant behavior. Report
  omissions and environment limitations explicitly.

## 4. Code quality, BLE safety, and testing

- Before adding a repository script or test, inspect the existing layout and
  identify the responsibility, feature, or behavior it belongs to. Prefer
  extending a cohesive module or placing it beside related code in an existing
  responsibility-based package. Create a package only for a meaningful boundary
  or a cohesive group of related modules. Keep fake/stub Home Assistant tests
  separate from real Home Assistant tests, and preserve HIL, protocol,
  transport, repository-tooling, and shared-support boundaries.
- Avoid adding implementation or test modules directly under `scripts/` or
  `tests/` by default; root placement is allowed when there is a clear technical
  reason, such as a public CLI/CI/pre-commit entry point, suite-wide
  configuration or fixtures, shared support with no natural owner, or a
  required stable path. Use a thin entry point delegating to the owning package
  when useful, but do not add a wrapper or directory solely to satisfy this
  convention. In the PR description, explain the purpose of each new root
  module and why an existing package is not a better home.
- Preserve existing command paths, import boundaries, test discovery, fixture
  scope, and independent behavioral assertions. Do not move unrelated legacy
  files, merge independent tests, or create speculative abstractions to enforce
  placement. Improve discoverability and maintainability without increasing
  nesting or reducing file count as goals in themselves.

- Enforce the progressive physical-line budgets in `[tool.module-size-budgets]`
  for `custom_components/allpowers_ble` (600), `scripts` (600), and `tests`
  (1,000). The check counts `str.splitlines()` and runs over the full source
  tree through pre-commit and repository validation. Do not split cohesive code
  only to satisfy a count. Exact-path exceptions require explicit maintainer
  approval, a technical rationale, and an individual maximum within the
  absolute ceilings (900/900/1,500); the checker validates structure, not human
  approval. Keep the exception table empty absent that approval. See
  [Python source-size guardrails](docs/quality.md#python-source-size-guardrails)
  for the schema and maintenance policy. The checker rejects legacy entries
  and TOML changes to ordinary limits.
- Enforce inclusive AST function and method spans with approved fixed limits
  of 200 lines in `custom_components/allpowers_ble` and `scripts`, and 300 in
  `tests`, through `[tool.function-span-budgets]`. The span starts at `def` and
  ends at the final body line; decorators are excluded. Nested definitions are
  checked independently and included in the enclosing span. TOML cannot add
  exceptions or change these limits, and unreadable or malformed source fails.
  Ruff complexity, branch, and statement limits are also unchanged by module
  size exceptions.
- Test observable behavior and relevant success and failure paths, including
  malformed input, stale data, timeout, disconnect, cancellation, retry, and
  recovery where applicable. Use realistic protocol fixtures and validated
  traces where relevant; do not mock away the behavior under test.
- Preserve unknown protocol fields and bits. Require fresh, authoritative state
  from the current GATT session before writes. Keep protocol code independent of
  Home Assistant and BLE transport where practical.
- Keep read-only HIL workflows free of unapproved writes, keepalive changes, and
  output controls. Sanitize diagnostics and captures. Clearly distinguish
  simulations, observed physical behavior, and proven protocol behavior; do not
  attribute failures to unverified causes.
- Keep validation claims factual and scope proportional to risk. Do not claim
  tests or hardware validation that were not performed.

## 5. Independent PR review

- Read and evaluate all findings from an independent review. Fix material
  defects and coverage gaps in commits to the existing pull request, respond
  with a technical rationale when disagreeing, and rerun applicable checks.
- CI passing does not invalidate a substantive finding. Avoid unnecessary PR
  replacements and do not resolve threads without addressing their substance.
- The human maintainer decides whether to merge.

## 6. Post-merge issue maintenance

Only after the human maintainer merges, verify the actual destination-branch
merge and review each issue acceptance criterion against the merged code, tests,
documentation, and evidence. Mark an issue checkbox `[x]` only when its criterion
is demonstrably satisfied; preserve all other issue content and leave incomplete
or unverified criteria unchecked. Close an issue as completed only when its
entire scope is resolved. A PR merged into `devel` may not close an issue
automatically. Report remaining criteria directly to the maintainer.

Do not post issue comments unless explicitly instructed, including progress or
completion notes. This does not restrict necessary discussion on an active PR.
PR-template checkboxes reflect verified work and validation, with unsatisfied
items left unchecked. Issue acceptance checkboxes are updated only after
verified post-merge completion. A merged PR does not by itself mean the issue is
complete.
