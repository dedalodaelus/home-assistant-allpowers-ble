# 0011. Serialize writes and require device confirmation

- Status: Accepted
- Recorded: 2026-07-26
- Decision state in code: Implemented
- Supersedes: None
- Superseded by: None
- Provenance: Retrospective reconstruction from versioned command transactions and tests.

## Context

Output and settings commands are derived from shared device state. If two writes
are constructed concurrently from the same snapshot, the second can overwrite the
first. A successful GATT write only confirms that bytes reached the transport; it
does not prove that the station applied the intended state.

Delayed, duplicate, contradictory, or missing notifications must not allow stale
state to authorize later commands.

## Decision

Serialize all commands for a config entry with one write lock. Before sending a
shared-state command, open a versioned transaction containing the active session
generation, source state version, expected result, and confirmation deadline.
Complete the transaction only when a matching device notification arrives from the
same session. Block reuse of the source state while confirmation is pending, and
invalidate transactions on disconnect, new session, or timeout.

Issue #197 tightens the earlier optimistic chaining contract from issue #24:
reject dependent commands without queuing and never use a requested target as a
snapshot. Publish `SENDING` before the awaited write, retain matching observations
until transport return, and enter `AWAITING_CONFIRMATION` if not converged. A
contradictory observation during sending revokes provisional convergence. Failed
or canceled writes require newer telemetry even if a matching packet was seen
during the await. An unknown group is represented by its blocked version threshold,
not a rolled-back requested state.

Manual keepalive obeys the same guard. Automatic keepalive defers pending settings
until the next keepalive interval, then renews an unsafe session rather than
replaying user mutations or relying indefinitely on status requests to yield
settings. The new session requires its own fresh `0x03`. Early initial-keepalive
recovery uses bounded status requests. Without settings across sessions, controls
remain unavailable and session renewal is paced by the keepalive interval; no
physical inactivity-cutoff prevention is promised. Genuine no-op commands create
no transaction, but cannot bypass any existing guard. Explicit keepalive remains
an intentional unchanged write.
Car-charger opt-in is checked when the client admits a request and again under
the operation lock before submission. A request received while opt-in is off is
rejected immediately and cannot be revived by enabling it later; a queued request
admitted while enabled is rejected if opt-in is off when it reaches the lock.
Automatic keepalive also checks its live option under the lock, while the manual
button remains an explicit request. Once a GATT write has been submitted to the
transport, changing an option cannot recall or automatically undo it; subsequent
device state remains authoritative.
Freshness and confirmation use independent clocks. Freshness still guards the
snapshot used to construct output, settings, and keepalive writes. Confirmation
starts only after the GATT write returns successfully and the connection check
passes. A matching notification received during the write remains provisional
until then. Output commands have a provisional 30-second confirmation window;
settings commands and keepalive have 60 seconds. The exact deadline is accepted,
and a later packet cannot confirm the command. A valid late packet can still
become a new snapshot; invalid output telemetry leaves the group blocked until a
later valid status. Expiration is scheduled by maintenance even in silence,
emits one terminal timeout, and blocks dependent writes until eligible newer
telemetry arrives. The requested target is never replayed. Keepalive interval
and recovery policy remain independent of these confirmation windows.

The 30-second output window is provisional: the 0.35-second refresh delay plus
one default 20-second status poll fits inside it. `status_interval` is
configurable up to 120 seconds, so with a slower interval only the 0.35-second
refresh may occur within the output window. A status poll does not guarantee a
settings response. If the device applies a command but its response is lost,
the command times out and dependent output writes remain blocked until newer
valid output telemetry arrives; a later status response restores the write
base automatically. These are engineering starting points, not measured
physical maxima. Confirm or adjust them after recording response latency on an
R600 through both the local adapter and active ESPHome proxy. If maintenance is
inside another serialized GATT operation at the deadline, it records expiration
when that operation returns; the original deadline does not move. A transaction
in `SENDING` is owned by its writer, so cancellation or disconnect during
submission produces one write failure outcome. After successful submission,
confirmation, timeout, or disconnect owns its terminal outcome.

The protocol has no transaction ID; matching same-session telemetry proves
observed convergence, not which write or actor caused it.

The ordinary Home Assistant switch/select actions retain submission-only
completion. The additive `allpowers_ble.set_switch_and_confirm` and
`allpowers_ble.select_option_and_confirm` actions attach a one-shot listener to
the same transaction and return `confirmed` or `already_satisfied` per entity.
The listener receives the terminal decision already made by transaction logic;
it does not add a second confirmation rule or issue polling commands. Output
confirmation remains bounded by 30 seconds and settings by 60 seconds, with a
caller-owned wait limit so a busy maintenance loop cannot leave the action
pending indefinitely. The action waits after releasing the operation lock.

Timeout, session end, and a possible post-submission write failure are distinct
translated errors. Each warns that the command may have applied and asks the
user to inspect state before retrying. Valid newer telemetry that disagrees is
recorded as contradictory evidence but does not end the wait early: the frame
could have been in transit before the command. If the deadline expires, the
error reports `contradictory`; otherwise a later matching frame can still
confirm. A rejected preflight remains a normal command error because no GATT
write was attempted.

## Alternatives considered

### Treat the GATT write call as success

This measures transport acceptance, not device state, and can produce optimistic
state that the station never applied.

### Allow parallel writes and let later commands win

This improves throughput but loses deterministic read-modify-write ordering and can
revert sibling bits.

### Update a local optimistic shadow immediately

This improves UI responsiveness but makes local assumptions authoritative and
creates reconciliation complexity after rejection or disconnect.

### Sleep for a fixed delay after every write

This reduces overlap but does not identify the confirming state or handle variable
radio latency reliably.

## Consequences

### Positive

- Commands have deterministic ordering.
- Transaction confirmation is tied to observed device-state convergence. Service
  completion reports transport submission, not physical acknowledgement.
- A timed-out or disconnected operation cannot silently seed the next command.
- Race behavior can be tested with deterministic notification sequences.

### Negative and trade-offs

- GATT writes are serialized per station; dependent writes are blocked separately
  for the output and settings groups until their confirmation arrives.
- A command can fail even when the device applied it but confirmation was lost.
- More transaction and timeout state must be maintained and cleared correctly.

## Evidence

- [`client.py`](../../../custom_components/allpowers_ble/client.py)
- [Existing architecture summary](../implementation-architecture.md#safe-command-construction)
- [Quality strategy](../../quality.md#deterministic-sequence-regression-fixtures)
- [User guide: safety model](../../user-guide.md#safety-model)

## Fitness functions

- Tests hold one write, start another, and assert serialization.
- Sequence fixtures cover delayed, duplicate, contradictory, missing, and
  old-session confirmations.
- Tests assert pending transactions are invalidated by disconnect, new session,
  shutdown, and timeout.
- Completion requires a newer matching status or settings version from the active
  generation.

## Review triggers

- The protocol adds command acknowledgements with transaction identifiers.
- Hardware evidence proves independent commands can execute safely in parallel.
- Home Assistant service timeout expectations require a different confirmation
  contract.

## Related decisions

- [0007](0007-publish-immutable-snapshots-and-gate-operations-by-freshness.md)
- [0008](0008-authorize-writes-with-verified-capabilities-and-semantic-state.md)
- [0009](0009-preserve-unrelated-and-unknown-protocol-bits.md)
- [0010](0010-re-resolve-routes-and-isolate-session-generations.md)
