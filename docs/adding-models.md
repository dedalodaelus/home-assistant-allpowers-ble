# Adding a new model

Adding a model is a protocol-validation task, not a name-list change.

## 1. Identify the exact hardware

Record the complete product name, revision, firmware, advertised name, and any
regional variant. Photograph labels for your own reference, but remove serial
numbers before sharing them.

## 2. Verify the GATT contract

Confirm the service and characteristic UUIDs, properties, notification behavior,
and whether the device requires pairing or authentication. The existing transport
expects:

- service FFF0;
- FFF1 notifications;
- FFF2 writes without response.

A UUID match alone is insufficient.

## 3. Capture read-only behavior first

Start with advertisements, service discovery, status notifications, and the
known status request only when the device is known to support it. Some profiles
such as AP S700 V2.0 require passive acquisition and must never receive a status
request. Do not transmit control frames until the payload and checksum are
understood.

Sanitize captures before committing or attaching them. Remove Bluetooth addresses,
serial numbers, timestamps that reveal occupancy, Home Assistant identifiers, and
unrelated traffic.

## 4. Add immutable models and vectors

Protocol changes belong in `protocol/`. Add representative byte vectors covering:

- minimum valid frame;
- realistic values;
- every documented flag;
- boundary values;
- unknown enum or flag values;
- bad header, length, checksum, and payload;
- fragmentation, concatenation, and noise.

Keep parsing independent from Home Assistant and BLE transport.

## 5. Prove write safety

For every write command determine whether fields are independent or combined.
Record the complete pre-write and post-write state. Verify that toggling one field
does not silently change another.

The preferred pattern is:

1. require a fresh device snapshot;
2. begin with the raw field value;
3. change only the known mask;
4. preserve unknown bits;
5. serialize writes;
6. clear temporary shadows on disconnect;
7. request and verify fresh state after the command.

In addition to structural payload parsing, define profile-driven semantic checks
that decide whether a snapshot may authorize writes. Keep semantically invalid
values observable for diagnostics while denying writes that depend on them.
`protocol/semantics.py` owns these value contracts; `device_client/model_support.py`
owns feature authorization. A production write needs both. Contracts are keyed
by the runtime profile resolved from current-session revision evidence, so
metadata aliases such as VOLIX's profile key do not create a second contract
when the runtime code profile remains `r600-hw-0.3`. Register output and
settings separately; settings updates and keepalive share one settings
contract. A profile with no additional value restrictions still needs an
explicit contract that returns no errors.

Do not add a guessed default frame as a fallback.

Before adding or newly enabling a physically validated control, require
maintainer-reviewed evidence for the exact model/revision and operation:
understood frame and masks; representative read/write vectors and negative tests;
fresh pre/post GATT observations; operator-confirmed physical effect in both
directions or a safe reversible change and restoration; preservation of unknown
bits; and transaction/reconnect checks. Record tested firmware and observed BLE
route. Require a reviewed equivalence rationale before generalizing to another
firmware or route. Completing both routes, vendor-app contention, the full HIL
scenario set, or a 24-hour soak is not a prerequisite for each individual
control. Experimental production controls follow [ADR 0018](architecture/decisions/0018-allow-reviewed-experimental-controls-from-community-evidence.md)
while HIL tiers and qualification continue under the existing requirements.

## 6. Extend model policy

Put profile data in
`custom_components/allpowers_ble/device_client/model_profiles.py`; keep identity
matching and model selection policy in
`custom_components/allpowers_ble/device_client/model_support.py`. Update either
module only after protocol evidence exists and the individual control's
production evidence has been reviewed. Add a profile data record when evidence
is ready, and change policy logic only when the evidence requires a new
classification or selection rule. Keep explicit rejections ahead of broad
family matches. Add tests for capitalization, missing names, exact rejected
revisions, and generic service-UUID candidates.
is determined by the model policy and evidence plan; it is not production
authorization. The #275 attended candidate grant is enforced at runtime for
eligible HIL operations and does not enable ordinary Home Assistant controls or
qualify physical behavior. Follow the [guided HIL CLI contributor procedure](hil-cli.md#contributor-paths-and-evidence-tiers)
and the grant owner in [`hil/write.py`](../custom_components/allpowers_ble/hil/write.py).
The policy boundary and transition rationale are recorded in
[ADR 0017](architecture/decisions/0017-reconcile-hil-qualification-with-write-capability-policy.md).

## 7. Add Home Assistant entities

Use existing platforms and entity descriptions. New entities should:

- have stable unique IDs;
- use device classes and units where applicable;
- derive availability from relevant freshness;
- be disabled by default when diagnostic, advanced, or experimental;
- translate errors into `HomeAssistantError` for service calls;
- include English and Spanish translation keys.

## 8. Update user-facing material

Update the compatibility matrix, entity table, protocol notes, diagnostics, and
tests. State whether support is verified or experimental and identify the
specific hardware revision. Release Please owns version and changelog updates;
do not edit `CHANGELOG.md` or the manifest version manually. See
[`AGENTS.md`](../AGENTS.md) and the [release process](development.md#release-process).

For verified write-capable profiles, also:

- add a schema-v3 revision record and keep each HIL run scoped to the exact
  firmware and observed route;
- use the public archive importer in review-first mode:

  ```bash
  python -m scripts.hil import /path/to/hil-evidence.zip --dry-run
  python -m scripts.hil import /path/to/hil-evidence.zip --apply
  ```

- review imported evidence under `tests/hil/fixtures/<revision-id>/`; archive
  import creates inconclusive results only and cannot qualify physical behavior;
- record each scenario and write-capability verdict with evidence for that exact
  firmware and observed route. Never copy a PASS or `not_applicable` result across
  scopes. Matrix/tier qualification is distinct from authorizing one individual
  production control;
- run `python scripts/validate_hil_qualification.py --require-pass` for a
  release when policy requires the no-scope strict release gate. This gate is
  separate from an individual scoped tier result or production control and is
  not a prerequisite for qualifying either. Add `--max-age-days N` only for a
  requested freshness audit.

## 9. Classify hardware evidence

Report support evidence separately from code-profile recognition and write
authorization. Record exact model, hardware revision, firmware, and actually
observed route; mark each physical feature present, absent, or unknown and each
claimed control with its scoped outcome. A confirmed absent feature is not
applicable, while unknown or untested claims stay unqualified. One observed route
is sufficient for a scoped tier result. Use
`python -m scripts.hil tiers --matrix tests/hil/qualification_matrix.json` after
physical evidence review with explicit `operator_attested` or
`independently_reviewed` assurance; software simulations, operator consent, and
imported archives alone do not qualify a tier. See the
[compatibility guide](compatibility.md#write-authorization-and-hardware-support-tiers)
and [HIL qualification runbook](hil-qualification.md#calculated-hardware-support-tiers).

## 10. Validate on failure paths

Test unplugged proxies, route changes, Bluetooth restarts, stale telemetry, partial
notifications, rapid consecutive commands, Home Assistant shutdown, and integration
reload. A model is not ready merely because one happy-path read succeeds.
