# 0018. Allow reviewed experimental controls from community evidence

- Status: Accepted
- Recorded: 2026-12-20
- Decision state in code: Partially implemented
- Supersedes: None
- Superseded by: None
- Qualifies: [ADR 0012](0012-keep-unverified-controls-read-only-or-opt-in.md)'s production read-only rule and [ADR 0017](0017-reconcile-hil-qualification-with-write-capability-policy.md) decision item 2 for experimental production controls only.

## Context

On 2026-12-11, the maintainer approved a bounded experimental production access
policy for this volunteer-run project. Users often need a working integration
before they can provide feedback. Requiring them to use Git, set up Python and
run a formal physical HIL campaign before any reviewed experimental control is
available makes it hard to gather the evidence needed to offer that control.

ADR 0017 already rejects requiring the full HIL matrix for every operation. This
decision allows preliminary community observations to support a narrowly reviewed
experimental control before complete current-build, operation-specific physical
verification. The project still owns protocol review, independent behavioral
tests, conservative runtime enforcement and communication of residual risk.

The maintainer's 2026-12-14 scope update includes AP R1500 LITE and AP S700 V2.0
AC/DC candidates for 1.4.0. AP S300 is telemetry-only.

## Decision

| Access/evidence category | Minimum basis | Permission |
| --- | --- | --- |
| Read-only candidate | Reliable discovery, bounded active or passive protocol verification and safely interpreted fresh telemetry | Telemetry only. State-changing commands and automatic settings keepalive are blocked. |
| Experimental production control | Maintainer-reviewed, model- and operation-specific evidence meeting the checklist below, with acceptable residual risk | Explicit opt-in per config entry and per control, off by default. Fail closed at the serialized write boundary. |
| Physically validated control | Operation-specific physical outcomes, fresh pre/post GATT observations, restoration, and reviewed scope and assurance under ADR 0017 | Explicitly reviewed production authorization under the profile policy. |

These categories govern production access and evidence. Bronze, Silver, Gold
and Platinum classify HIL support evidence under the existing qualification,
assurance and release requirements. The separate attended, temporary
[#275 candidate grant](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/275)
retains its test-only scope. The existing R600/VOLIX P1800 transitional allowance
continues under ADR 0017.

For an experimental control, recheck live opt-in and eligibility inside the
operation lock immediately before submission. Revoke stale scope or consent.
Opting out takes effect for later submissions and cannot undo a write already
submitted. Treat pending or ambiguous outcomes as a reason to block further
writes pending safe resolution. Never blindly replay a possibly applied command.

Consent never substitutes for protocol review or code authorization. A global
unlock, arbitrary GATT access, authorization inferred from another model, and
automatic promotion from evidence to permission are prohibited. Later positive
evidence requires an explicit review before any permission or qualification
changes.

### Per-operation review checklist

Every applicable requirement must be satisfied before the operation can be
enabled. Otherwise, defer it and keep it read-only.

1. Establish reliable model-specific identification from the available facts
   and a compatible runtime protocol observation. An advertised name, service
   UUID, opt-in or persisted label alone is insufficient.
2. Record available hardware and firmware revisions and specify which revisions
   the profile requires at runtime. Missing or contradictory required values
   block authorization. If a revision is unavailable, record the uncertainty
   and define a narrower profile-specific identification and semantic contract.
3. Record the observed BLE route as provenance. Apply the same current-session,
   transport, freshness and transaction guards on any compatible supported route.
   Restrict a route only for an identified technical incompatibility or concrete
   safety reason. Physical evidence retains its actual route scope.
4. Record credible preliminary physical observations for the operation and
   distinguish observed physical effects from echoed state bits and inference.
   Document restoration or explain the limits of the report.
5. Review the frame, masks, readback and explicit semantic contract. Prove that
   writes preserve sibling, unknown and absent-feature bits or reject writes
   when safe preservation is impossible.
6. Require independent behavioral evidence through a simulated station and the
   real Home Assistant lifecycle harness. [#499][499] owns the common opt-ins
   and R1500 regressions. [#608][608] owns the S700 regressions.
7. Preserve the five ADR 0008/0017 runtime invariants: match the exact
   authorized model and capability, require an active connected GATT session
   and a fresh source snapshot, require profile-specific semantic authorization,
   and block reuse of state made unsafe by a pending or ambiguous transaction.
   [#543][543] requires revalidation under the write lock and was
   implemented in [#575][575]. Production writes also require an explicit
   semantic contract for the runtime profile and command group; HIL candidates
   retain their own mandatory validator as described in [#554][554].
8. Record anomalies, negative evidence and missing observations. Document the
   maintainer's acceptance or rejection of residual risk per operation.
9. Defer when evidence or semantic understanding is insufficient, an anomaly
   or ambiguous state cannot be handled safely, or the effect on sibling or
   unknown bits is unresolved.

Normal Home Assistant controls can be called by automations. Service success can
mean transport submission while convergence and physical effect remain
unconfirmed. A warning does not enforce attended use. Follow the safe-use
instructions and power Home Assistant and the BLE proxy independently of the
tested station during initial checks. [#500][500] owns user-facing guidance.

### Community contribution ladder

1. **Ordinary user.** Share setup, telemetry or control observations, the model
   and version if available, and optional sanitized diagnostics or screenshots.
   Ordinary feedback needs no Git, Python or formal HIL work.
2. **Interested volunteer.** Optionally check one reviewed operation at a time
   under [#502][502] guidance, observe the physical effect and telemetry, restore
   the initial state, and stop on unexpected behavior.
3. **Technical contributor.** Use the existing HIL tools for exact-build,
   firmware and route evidence, restoration and formal qualification review.

All three levels are voluntary. A contributor report retains its original
provenance and assurance. Validated support and a physical PASS require the
existing evidence and review standards.

## Per-operation eligibility review

The tables record the [maintainer's eligibility decisions of 2026-12-20][eligibility].
Eligibility is conditional on the checklist and its software and runtime
prerequisites. A physical PASS, production authorization and HIL qualification
each require their own applicable evidence and review.

Evidence labels are **[P]** reported physical observation, **[L]** log/frame
evidence and **[I]** inference. A contributor's description of confirmation
from a status frame is recorded as a reported frame outcome.

### AP R1500 LITE

Both operations use the reported R600-style `A5 65 00 B1 …` output frame with
AC mask `0x02` and DC mask `0x01`. The current profile expects HW 0.1 and raw
`0x01` when present. The raw value is a code-profile expectation absent from
[#248][248]. The station has no physical light even though it echoes `0x20`.
Preserve that bit and keep light, settings and keepalive outside this scope.

The [2026-11-11 disposition][r1500-disposition] withheld production authorization
from #248 alone and summarized the AC off/on follow-up as physically reported.
The experimental path qualifies the earlier disposition by allowing #248 to
support eligibility after explicit per-operation review and with the checklist
prerequisites. The report still confers no write permission or physical
qualification on its own. The original observation of the proxy losing power
indirectly supports physical AC-off. The later HA AC-on and DC transitions are
classified as reported status-frame readback. The contributor did not watch
the display during the later AC cycle. The contributor also reported that the
AC/DC output flags matched the station's display, which supports the credibility
of readback for both outputs. That comparison does not independently confirm the
physical effect of each reported transition.

| Operation | Provenance | Identity/revision facts | Observed route | Evidence class and outcome | Restoration | Anomalies | Missing evidence | Maintainer decision (2026-12-20) | Residual-risk rationale |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| AC | [#248][248], @healixx, 2026-11-08/09 | HW 0.1 / FW 0.6 from the HA device registry | Active ESPHome proxy, locally patched build | **[P]** Proxy lost its AC supply when the station output went off. **[I]** This indirectly supports physical AC-off. **[L]** Repeated off/on status confirmations with DC unaffected. The reporter observed agreement between AC flags and the station's display in general. | Manually restored AC after the proxy lost power. Later cycled off/on with independent proxy power. | Old `E2` fault cleared on restart, with no established link to AC. About 20 seconds of telemetry silence after a power cycle. One HA-accepted AC-off action left AC on until a new request after reconnect. | Direct physical confirmation in both directions, current-build results and other route evidence. Raw revision was unreported. | Eligible for experimental access under the checklist, subject to #499 and #554. | Indirect physical evidence for AC-off and repeated state confirmations support eligibility. Fail-closed pending and ambiguous handling, no blind replay and the submission-versus-effect warning address the lost-command observation. A submitted write can still fail to take effect. |
| DC | [#248][248], @healixx, 2026-11-08/09 | HW 0.1 / FW 0.6 from the HA device registry | Active ESPHome proxy, locally patched build | **[L]** Off/on confirmed by reported status frames with AC unaffected. The reporter observed agreement between DC flags and the station's display in general. No explicit physical output observation of those transitions. | Reported off/on cycle returned DC to on. Physical restoration was unconfirmed. | One DC write had about 20 seconds of post-power-cycle telemetry silence and was confirmed only after reconnect. | Independent physical DC response and restoration, current-build results, raw revision and other route evidence. | Eligible for experimental access under the checklist, subject to #499 and #554. | A frame echo can diverge from physical behavior, as the absent-light observation shows. The reported DC readback and display agreement support preliminary eligibility while physical effect and restoration remain unconfirmed. Fail closed on stale or ambiguous state, and never blindly replay after reconnect. |

[#499][499] requires both normalized and raw hardware revision plus normalized and raw firmware from the current session. Missing or mismatched revision facts block writes.

### AP S700 V2.0

The evidence comes from an independent client implementation. Spontaneous
`FFF1` notifications supported passive acquisition. Corrected traces show
16-byte notifications and 9-byte output frames, both using XOR checksums,
resolving the earlier checksum-divergence hypothesis. Output and notification
flags have distinct layouts. [#608][608] must implement profile-specific
identification, passive acquisition, XOR framing, preservation of frequency,
light, baseline and sibling bits, and explicit semantic checks. Light, frequency,
settings and automatic settings keepalive are excluded. At runtime, S700 output
consent additionally requires fresh status satisfying its profile contract; the
client never sends `STATUS_REQUEST` for this passive profile.

| Operation | Provenance | Identity/revision facts | Observed route | Evidence class and outcome | Restoration | Anomalies | Missing evidence | Maintainer decision (2026-12-20) | Residual-risk rationale |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| AC | [#608][608], @ahaghshenas, 2026-12-14 | Label AP-SS-007 / V2.0. Firmware unavailable in the report. DIS was not read. | Local adapter, independent client | **[P]** Operator observed on/off with DC on, at 50 Hz and no load. **[L]** Complete before/write/after frames. | AC restored to off with DC on and light off. | Remaining-time estimate fluctuated. Corrected frames resolve the initial checksum hypothesis. | One unit and session. No loaded operation, AC with DC off, machine-readable revision, proxy observation or current-build verification. | Eligible for experimental access, under the checklist, subject to #608 and #554. | Physical effects and frames support the operation in the observed scope. Runtime identity and semantic guards must bound firmware and flag uncertainty. Other combinations have no physical validation here. |
| DC | [#608][608], @ahaghshenas, 2026-12-14 | Label AP-SS-007 / V2.0. Firmware unavailable in the report. DIS was not read. | Local adapter, independent client | **[P]** Operator observed off/on with AC off, at 50 Hz and no load. **[L]** Complete before/write/after frames. | DC restored to on with AC and light off. | Remaining-time estimate fluctuated. Corrected frames resolve the initial checksum hypothesis. | One unit and session. No loaded operation, DC with AC on, machine-readable revision, proxy observation or current-build verification. | Eligible for experimental access, under the checklist, subject to #608 and #554. | Physical effects and frames support the operation in the observed scope. Runtime identity and semantic guards must bound firmware and flag uncertainty. Other combinations have no physical validation here. |

AP S300 ([#609][609]) remains telemetry-only with no control opt-in. The VOLIX
P300 report ([#189][189]) and the V2 catalog work ([#207][207]) remain
investigation references.

## Alternatives considered

- **Require complete current-build physical verification before every new normal
  control.** Retain this standard for physically validated controls. Applying
  it to experimental access would make the initial volunteer contribution
  disproportionate to the bounded rollout.
- **Require the full HIL tier matrix for each operation.** ADR 0017 already
  rejected this. Releases and tier claims retain their applicable matrix gates.
- **Use a generic opt-in, disclaimer or successful read probe as authorization.**
  Each omits the model and operation evidence needed to bound command risk.
- **Keep a control read-only or use the existing attended HIL grant.** Use these
  options when evidence or the software safety contract is insufficient for
  experimental production access.

## Consequences

The project can introduce individually reviewed experimental controls while
gathering stronger evidence voluntarily. Maintainers must preserve precise
evidence provenance and review each operation and residual risk. Preliminary
results may miss firmware, route, load or timing differences. A command may be
submitted without taking effect or its outcome may remain ambiguous after a
disconnect. Default-off opt-in and runtime guards limit exposure. Formal
qualification and the stronger evidence requirements for validated controls
remain in force.

## Evidence

- [#498 policy decision][498] and [#433 rollout][433].
- [#248 R1500 report][248] and [#608 S700 report][608], including the [passive
  acquisition and corrected frames][s700-acquisition], [AC/DC transitions and
  restoration][s700-transitions], and [label and revision details][s700-label].
- [Model/profile selection](../../../custom_components/allpowers_ble/device_client/model_support.py),
  [write transactions](../../../custom_components/allpowers_ble/device_client/transactions.py),
  and [semantic validators](../../../custom_components/allpowers_ble/protocol/semantics.py).
  These paths describe the existing implementation and prerequisites.

## Fitness functions

The implementation reviews under [#499][499], [#608][608] and [#554][554] must
demonstrate independent per-entry and per-control default-off behavior and live
in-lock revalidation. Verify no write when opt-in is revoked, the semantic
contract is missing or a required revision is absent. Assert sibling, unknown
and absent-feature bit preservation at the write boundary, with fail-closed
handling when a safe frame cannot be built. Verify ambiguous submissions are
never blindly replayed. These behavioral assertions belong to the implementation
and safety work. This policy change is checked for document links, decision
consistency and accurate evidence attribution.

## Review triggers

- A new model, revision, firmware, operation or material route incompatibility
  changes an eligibility prerequisite.
- New physical evidence or a field anomaly changes the understood semantic
  contract, confirmation behavior or residual risk.
- A change to runtime authorization or HIL assurance affects the boundary
  between experimental access and physically validated controls.

## Related decisions

- [ADR 0007](0007-publish-immutable-snapshots-and-gate-operations-by-freshness.md)
  defines snapshot freshness.
- [ADR 0009](0009-preserve-unrelated-and-unknown-protocol-bits.md) defines bit preservation.
- [ADR 0011](0011-serialize-writes-and-require-device-confirmation.md) defines
  serialized writes and device confirmation.
- [ADR 0012](0012-keep-unverified-controls-read-only-or-opt-in.md) defines the read-only default.
- [ADR 0017](0017-reconcile-hil-qualification-with-write-capability-policy.md)
  defines production authorization, candidate grants and HIL evidence policy.

[189]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/189
[207]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/207
[248]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/248
[433]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/433
[498]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/498
[499]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/499
[500]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/500
[502]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/502
[543]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/543
[554]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/554
[608]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/608
[609]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/609
[575]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/575
[s700-acquisition]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/608#issuecomment-7706270859
[s700-transitions]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/608#issuecomment-7707545296
[s700-label]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/608#issuecomment-7710580786
[eligibility]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/621#issuecomment-7890267908
[r1500-disposition]: https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/248#issuecomment-6793658511
