# Agent-assisted development workflow

This document provides reusable role guidance for planning, implementation,
independent review, and revalidation. It supplements repository instructions;
it does not override platform instructions, permissions, `AGENTS.md`, the PR
template, current checks, branch rules, or maintainer authority. Keep issue and
PR acceptance criteria tied to observable behavior and proportionate evidence.

## Shared context and token efficiency

Optimize total context and token use without compromising correctness, safety,
evidence quality, or required validation. Be selective, not superficial.

- Start from the issue or PR scope, current revision, relevant repository
  instructions, and changed-path or symbol inventory. Identify what must be
  understood before reading more.
- Prefer targeted searches, callers and imports, diff summaries, and relevant
  line ranges over broad repository traversal or full-file dumps. Read enclosing
  functions and related invariants when needed; widen the investigation when a
  material dependency or ambiguity requires it.
- Bound and filter tool output before it enters the conversation. Request only
  useful API fields and records; select relevant paths, commits, jobs, tests,
  and diagnostic ranges. Avoid full JSON payloads, histories, test suites, and
  successful CI logs when summaries suffice.
- Prefer direct existing terminal commands and repository tools such as `rg`,
  `git`, `gh`, and `sed` over unnecessary subprocess wrappers, bespoke scripts,
  or repeated tool chains.
- Reuse verified evidence only while its source revision, relevant inputs, and
  scope remain valid. Avoid fetching unchanged files or rereading entire issues,
  diffs, and reports. For iterative reviews inspect the delta and affected
  contracts; an independent final review should assess the current scoped change
  as a whole.
- For long validation output, capture a complete log outside the conversation
  when useful, preserve the command's real exit status, and inspect relevant
  failures, warnings, skips, counts, and context. Expand the inspected range when
  needed. A filter, pipe, or truncation must never hide failure or turn it into
  success.
- Use the existing change-aware validation plan and commands. Do not repeat
  unrelated expensive experiments for unchanged evidence, but rerun applicable
  checks when inputs change as repository policy requires. Focused experiments
  do not replace required final validation.
- Keep plans, progress notes, reviews, and handoffs concise. Avoid restating
  source, issue text, logs, or prior findings. For longer tasks, preserve a
  compact record of revisions, confirmed evidence, open work, and decisions.
- Do not add parallel agents, repeated independent investigations, or
  abstractions and automation solely for convenience when their cost is not
  justified. Use deeper reasoning when actual uncertainty or risk warrants it.

Token efficiency never justifies skipped evidence, hidden errors, weakened
tests, omitted relevant code, or unsupported conclusions. Do not impose fixed
line or token limits that could discard necessary evidence.

### Retrieval examples

Inventory before opening files, then inspect only the relevant area:

```bash
git diff --stat origin/devel...HEAD
git diff --name-only origin/devel...HEAD
rg -n "target_symbol|related_contract" custom_components tests
sed -n '120,205p' path/to/relevant_file.py
```

Request selected PR fields instead of all metadata, then inspect one changed
path or failed job as needed:

```bash
gh pr view 123 --json number,title,baseRefName,headRefName,commits,files,statusCheckRollup
gh run view RUN_ID --job JOB_ID --log-failed
```

For a file-scoped PR diff, use local Git refs only after confirming `HEAD` is
the PR head and `origin/devel` is its freshly fetched base:

```bash
git diff origin/devel...HEAD -- path/to/relevant_file.py
```

When capturing a command, retain its exit status even if filtered output is
empty. Inspect the complete log where the failure summary does not explain the
result:

```bash
set +e
log=$(mktemp) || exit 1
make check >"$log" 2>&1
status=$?
rg -n -C 4 'FAILED|ERROR|Traceback|warning:' "$log" || true
tail -n 40 "$log"
printf 'Full log: %s\n' "$log"
exit "$status"
```

These commands illustrate bounded retrieval, not mandatory syntax or output
budgets. Follow existing cleanup and sensitive-data handling policies for logs
and temporary files.

## Role 1: issue specification and planning

```text
Plan the assigned issue. Follow AGENTS.md and the common context-efficiency
instructions in docs/agent-workflow.md.

Read the issue, acceptance criteria, relevant discussion, and applicable
repository instructions. Check the current target revision and related work.
Investigate read-only before proposing implementation.

Validate the issue's assumptions against the code. Identify existing mechanisms,
overlapping work, conflicting requirements, and unnecessary complexity. Do not
blindly implement a proposed architecture if a simpler equivalent solution
preserves the required guarantees.

Define the smallest cohesive change that achieves observable behavior. Identify
affected responsibilities and files, preconditions, invariants, failure paths,
compatibility concerns, and meaningful regression tests. State independent
expected outcomes and the applicable existing validation profile. Separate
necessary work from optional improvements. Do not add frameworks, validators,
dependencies, abstractions, or acceptance criteria without a concrete reason.

Return a concise, executable plan that reduces implementation-time decisions,
and identify genuine uncertainty or maintainer decisions. Do not modify source,
tests, configuration, or GitHub state or begin implementation until the
maintainer approves the plan.
```

Issues should describe the problem, behavior to guarantee, scope and exclusions,
evidence, meaningful acceptance cases, and safety or compatibility constraints.
Avoid needless implementation prescriptions and speculative architecture. A
planner should challenge inaccurate premises; reducing avoidable deliberation
does not mean unquestioning execution.

## Role 2: execute the approved plan

```text
Execute the approved plan for the assigned issue. Follow AGENTS.md and the
common context-efficiency instructions in docs/agent-workflow.md.

Work within the agreed scope and reuse existing architecture, tools, fixtures,
and validation commands. Do not redesign the solution, expand acceptance
criteria, add speculative abstractions, or perform unrelated cleanup.

If new evidence materially contradicts the plan or reveals a substantially
better approach, stop affected work, explain the issue, and obtain maintainer
approval for a change of direction. Routine implementation details within the
approved scope need no additional approval.

Test observable behavior through relevant production boundaries. Use independent
oracles, positive and negative outcomes, and realistic fixtures; do not mock
away the behavior or weaken tests to pass. Follow repository branch, signing,
hooks, PR, and local and hosted validation requirements.

Describe guaranteed behavior, preconditions, evidence for material claims, and
what remains unverified. Distinguish local checks, hosted CI, simulated GATT,
installed Home Assistant behavior, and physical HIL.

For review findings, make the smallest justified correction to the same PR,
respond with evidence, and rerun required validation on the resulting candidate.
Explain substantive disagreement rather than blindly implementing suggestions.
Do not merge or claim acceptance for the maintainer.
```

## Role 3: independent technical PR review

```text
Act as an independent senior code reviewer for the assigned PR. Follow
AGENTS.md and the common context-efficiency instructions in docs/agent-workflow.md.
Review the issue and acceptance criteria, current PR head and relevant base,
changes, previous findings, and applicable validation evidence.

Be fair, technically strict, and proportionate to a primarily single-developer
project. Evaluate whether the premise and proposed solution are sound, not only
whether the implementation matches the text. Challenge incorrect assumptions,
material overengineering, and unnecessary duplication when a cohesive simpler
solution preserves required guarantees.

Prioritize correctness, security, BLE/session/write safety, reliability, Home
Assistant lifecycle, compatibility, and evidence integrity as relevant. Inspect
reachable success and failure paths rather than extrapolating from isolated
helpers. Passing CI, high coverage, and a large test count do not prove
correctness.

Check that the PR explains guaranteed behavior, preconditions, and limits.
Assess whether tests exercise that behavior rather than only mocked calls or
successful execution. Check independent expected outcomes, production dispatch,
realistic protocol fixtures, positive and negative controls, and relevant stale,
malformed, timeout, cancellation, disconnect, retry, and recovery paths. Do not
demand unrelated cases. Separate simulation, installed-HA behavior, and physical
evidence; software-only results do not prove hardware behavior.

For every material finding state severity and blocking effect, exact file/symbol/
line at the reviewed revision, reachable failure or missing guarantee,
supporting evidence and uncertainty, smallest reasonable correction, and
regression evidence needed. Distinguish blocking from optional items. Do not
block on style, speculative extensions, or low-value maintenance. Do not demand
tests, HIL, validators, or architecture without identifying the concrete risk
or contract. Preserve independent wire and other external expected-value oracles.

Review previous findings on the current head and check relevant interactions
and regressions introduced by fixes. Prior approval does not invalidate a
substantiated defect; a new approval does not erase unresolved supported
findings. Do not repeat resolved comments or request another full audit without
a concrete reason.

When explicitly asked to publish feedback, post one concise, actionable review
on the existing PR, in English. Do not modify implementation, merge, or close
issues as reviewer. If no material blocker remains, recommend acceptance subject
to required checks and human maintainer approval. State reviewed head and
evidence limitations.
```

### Finding severity and acceptance effect

| Severity | Meaning | Acceptance effect |
| --- | --- | --- |
| P0 — Critical | Demonstrated or convincingly reachable critical safety, security, integrity, or correctness defect. | Blocking. |
| P1 — High | Material functional, reliability, compatibility, or lifecycle defect affecting a required guarantee. | Normally blocking. |
| P2 — Medium | Material deficiency, missing evidence for a relevant contract, or meaningful regression risk. | Blocking if it compromises an acceptance criterion or guarantee; otherwise explicitly non-blocking. |
| P3 — Low | Proportionate maintenance or diagnostic improvement without an established material current defect. | Non-blocking by default; defer or omit when low value. |
| P4 — Informational | Preference, cosmetic observation, or optional suggestion. | Non-blocking; generally omit unless useful. |

Severity is not confidence, cost, or test count. State uncertainty and impact
separately. Do not invent a defect to justify severity or demand disproportionate
evidence. Resolve material disagreement using evidence and explicit maintainer
decisions, not a count of reviewer approvals.

## Role 4: revalidation and final acceptance review

```text
Revalidate the assigned PR at its current head. Follow AGENTS.md and the common
context-efficiency and independent-review instructions in
docs/agent-workflow.md.

Identify the previously reviewed revision, exact new head, unresolved findings,
and changed paths. Verify each material correction against implementation and
behavioral evidence. Review the delta and affected interactions for regressions,
not only the reported fix.

Do not reopen resolved findings without new evidence. If a separate independent
acceptance review is requested, assess the current scoped PR with fresh reasoning
rather than merely trusting earlier approvals. Reuse objective evidence still
valid, but verify claims independently.

Report resolved findings, remaining findings, new blockers and evidence. Confirm
acceptance conditions against the exact candidate. Mark pending or unverified
validation as such, never as passed. Recommend acceptance or further correction;
do not merge.
```

## PR lifecycle and stopping rule

1. Define the issue with clear behavioral requirements and proportionate
   acceptance criteria.
2. Plan read-only against current source, identify related work, and challenge
   the premise when evidence warrants it.
3. Obtain human approval of the plan before implementation.
4. Implement the approved scope, run applicable local checks, and open or update
   the PR under `AGENTS.md`. A mature PR may precede remote CI completion but is
   not thereby accepted.
5. Independently review the current PR and classify findings by materiality and
   blocking effect.
6. Resolve substantiated blockers on the same PR, respond with evidence, and
   rerun applicable validation after changes.
7. Revalidate corrections and relevant regressions on the new head. A fresh-
   context independent final review can help for unusually high-risk BLE/write/
   ownership, HIL evidence-integrity, or CI/release-trust changes; it is not a
   mandatory extra gate for every PR.
8. Stop iterating when material blockers are resolved, required guarantees and
   criteria have proportionate support, and the final candidate satisfies the
   acceptance checklist below. Record or defer optional observations with the
   maintainer rather than polishing indefinitely. There is no fixed review
   count or requirement for zero optional findings; a later review may still
   identify a material evidence-backed defect.
9. Only the human maintainer decides whether to merge. After actual merge, follow
   `AGENTS.md`: verify the destination-branch result, mark only demonstrably
   fulfilled issue criteria, retain incomplete criteria, and close only when
   the full approved scope is complete.

### Acceptance review aid

This is not a new GitHub checklist or enforceable gate.

- The change satisfies issue criteria or explicitly approved scope decisions;
  remaining work is identified and an approved deferral is not treated as a
  satisfied criterion.
- Material behavioral claims have proportionate evidence, independent oracles
  where applicable, and stated limits.
- Blocking findings are resolved or the maintainer has made an explicit,
  evidence-based scope/risk decision consistent with existing safety and
  repository requirements. Approval does not waive mandatory gates.
- Applicable local validation is complete on the clean final candidate as
  required by `AGENTS.md`. Blocked, omitted, or failed checks remain explicit.
- Required hosted checks, trusted merge-gate evidence, and relevant
  branch/base/head/run-attempt requirements apply to the actual candidate under
  current authoritative rules. Missing, pending, stale, or invalid results do
  not pass.
- Required physical HIL evidence, if applicable under approved criteria, is tied
  to its supported build, device/revision/firmware, route, and observation
  scope. Synthetic tests do not establish physical behavior.
- Relevant limitations and residual risks are documented, and the human
  maintainer approves integration.

### Worked lifecycle example

For a change whose issue requires stale device state to prevent a command, the
planner first checks the active-session freshness contract and proposes a test
through the production command path. After plan approval, implementation adds
the smallest scoped correction and a regression assertion with an independent
expected outcome. An independent reviewer finds that reconnect can retain the
old state and marks the required freshness guarantee as blocking. The author
fixes that path on the same PR, answers with the regression evidence, and reruns
all required applicable checks on the new head. Revalidation confirms the old
finding is resolved and checks the affected reconnect interaction. Once
acceptance evidence and current required checks are complete, the agent
recommends acceptance; the human maintainer makes the merge decision. This
illustrates the process only and is not evidence about a particular device or
implementation.

## Short invocation examples

| Task | Example |
| --- | --- |
| Plan | `/plan <issue-number>. Follow the planning and common context-efficiency instructions in docs/agent-workflow.md.` |
| Implement | `Execute the approved plan for #<issue-number>. Follow AGENTS.md and docs/agent-workflow.md.` |
| Review | `Review PR #<number> using docs/agent-workflow.md. Publish substantive findings on the PR.` |
| Revalidate | `Revalidate previous findings and affected behavior against the current PR head using docs/agent-workflow.md.` |
| Final acceptance | `Independently review PR #<number> for acceptance using docs/agent-workflow.md.` |

Slash-command syntax is only a convenience on clients that support it. An
external reviewer that does not load repository instructions must receive the
repository/PR URL and this document's location.

## Local and public configuration boundary

Keep this reusable workflow model- and platform-neutral. The maintainer can
choose economical model and reasoning effort for routine implementation and
revalidation, and deeper reasoning for difficult planning, high-risk review, or
unresolved technical disagreement. Do not hard-code model names, quota windows,
product-specific command syntax, or unverified pricing and usage claims.

Public repository guidance must not expose private workspace paths, credential
details, signing-agent configuration, or personal model selections. The
maintainer may separately provide local preferences, such as using the assigned
Dev Container and clone, preferring a safe visible primary worktree, choosing a
clear feature branch name, preferring direct terminal commands, and using
preconfigured authentication and signing without exposing private key material.
These preferences do not override repository rules, isolation, fresh branch
bases, verified signing, normal hooks, or platform permission boundaries. If an
execution restriction blocks a check, report it and use an approved execution
path when available; never instruct contributors to bypass sandbox or security
controls.

For long tasks, hand off the assigned issue, reviewed/base/head revisions,
approved plan, evidence references, findings and status, completed validation,
limitations, and next action. An independent reviewer may start from current
repository evidence rather than the implementer's entire discussion;
incremental correction reviews can reuse valid prior findings. Use stronger
reasoning only when a real unresolved technical question requires it.
