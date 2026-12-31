# ALLPOWERS BLE protocol notes

This document describes the protocol behavior implemented by the integration. It
is based on observed R600 traffic and intentionally avoids claiming compatibility
with visually similar hardware.

## GATT interface

| Purpose | UUID |
|---|---|
| Service | `0000fff0-0000-1000-8000-00805f9b34fb` |
| Notifications | `0000fff1-0000-1000-8000-00805f9b34fb` |
| Writes | `0000fff2-0000-1000-8000-00805f9b34fb` |

The integration requires all three during the active setup probe.

## Notification envelope

Decoded notifications use this envelope:

| Offset | Size | Meaning |
|---:|---:|---|
| 0 | 2 | Header `A5 65` |
| 2 | 3 | Vendor envelope bytes |
| 5 | 1 | Payload length `N` |
| 6 | 1 | Command |
| 7 | `N` | Payload |
| 7 + `N` | 1 | XOR checksum |

The XOR of every byte in a complete frame must equal zero. A frame therefore has a
total length of `8 + N` bytes.

The stream decoder does not assume that one GATT callback equals one frame. It can
recover:

- a frame split across several callbacks;
- several frames in one callback;
- leading noise;
- an invalid candidate followed by a valid frame;
- an incomplete candidate that is already invalid under current payload rules,
  after two adjacent later frames pass complete packet validation;
- a trailing partial header.

Payload lengths above 128 bytes are rejected as implausible for this protocol.
Decoder input processing is additionally bounded to keep parser memory/work
deterministic under synthetic oversized callbacks:

- each callback is processed in chunks of up to 1024 bytes;
- retained parser buffer is capped at 4096 bytes;
- dropped bytes are counted for diagnostics while preserving resynchronization.

When a candidate is incomplete, the decoder searches for two adjacent complete
frames only after bytes already received prove the leading candidate invalid
under existing command and payload rules. The early-recovery case is a status
candidate whose first eight payload bytes are available and whose battery value
is above 100. The lookahead scans candidate headers from left to right and skips
only candidates already proven invalid. If it encounters an earlier candidate
that is incomplete but still plausible, it stops and waits; if it encounters a
complete valid frame, recovery is allowed only when the immediately following
frame is also complete and valid, otherwise the scan stops. This prevents
recovery from jumping over a valid frame or a plausible extended frame to reach
packet-shaped bytes inside it. Candidates too short for their command's minimum
payload are invalid under the existing decoder rules. Unknown commands remain
plausible until their complete envelope and checksum are available because they
have no command-specific payload check. The confirming pair must pass the normal
complete decoder; a header or checksum match alone is insufficient. If the
leading candidate remains plausible, internal packet-shaped bytes are not
emitted and the decoder waits until its declared length is available, at most
136 bytes from its start. A complete valid outer frame is retained as one frame.

`discarded_frames` counts parser rejection/recovery events, not an exact number
of corrupt frames. Ordinary rejection can count invalid candidates separately,
while early recovery can group multiple invalid candidates into one event.
`discarded_bytes` remains an exact byte count for data removed by stream
recovery; neither counter identifies physical frame boundaries or corruption
causes.

The protocol has no escaping, sequence marker, or authenticity check. Even when
the leading candidate is already invalid, two valid packet-shaped sequences
inside its payload can be indistinguishable from later frames; the recovery rule
is therefore bounded and fail-closed for candidates that remain plausible, not a
proof of packet origin. Unknown packets receive envelope and XOR validation but
no command-specific semantic validation. This is a parser recovery heuristic,
not evidence that the corruption occurs on physical hardware. A byte-based
decoder also cannot recover while no additional bytes arrive.

## Commands

| Command | Direction | Implemented meaning |
|---:|---|---|
| `0x01` | Device → HA | Status notification |
| `0x02` | HA → Device | Settings write |
| `0x03` | Device → HA | Settings notification |
| `0x35` | Device → HA | Optional UTF-8 device name |
| Other | Device → HA | Retained as a validated unknown packet |

### Device-name sanitization (`0x35`)

Device names are accepted as UTF-8 and normalized at the protocol boundary
before being exposed to Home Assistant:

- trailing null padding is removed;
- surrounding whitespace is trimmed;
- Unicode control-category code points are removed;
- names are capped to 64 characters;
- empty results are ignored by the client and do not replace the current title.

### Status request

The exact observed request is:

```text
A5 65 B1 00 01 06 01 00 00 00 00 00
```

Active-poll profiles send it after subscribing and periodically while connected.
The experimental S700 V2.0 profile is passive: it never sends this request and
waits for spontaneous status notifications on the subscribed characteristic.
Accepted AP S300 candidates use active polling. No physical response from an
AP S300 has been recorded by this project.

## Status payload (`0x01`)

The implemented parser requires at least eight payload bytes:

| Offset | Size | Meaning |
|---:|---:|---|
| 0 | 1 | Status flags |
| 1 | 1 | Battery percentage, validated as 0–100 |
| 2 | 2 | Input power in watts, big-endian |
| 4 | 2 | Output power in watts, big-endian |
| 6 | 2 | Remaining time in minutes, big-endian |

Known status masks:

| Mask | Meaning |
|---:|---|
| `0x01` | DC output enabled |
| `0x02` | AC output enabled |
| `0x10` | Light enabled |

The raw flags byte is retained in the immutable model for diagnostics and future
protocol work.

For the experimental S700 V2.0 profile, observed status flags also use
`0x04` for 60 Hz and `0x08` as a set baseline bit. The S700 output command uses
`0x08` for the frequency selection and `0x10` as its baseline bit. These
profile-specific bits are kept separate from the generic output masks below.

For the verified `r600-hw-0.3` profile, output writes are additionally gated by
semantic validation: if status contains unknown flag bits outside `0x01`,
`0x02`, and `0x10`, writes are rejected instead of normalizing potentially
unrelated output-command bits.

## Combined output command

Output writes use one combined flags byte rather than independent commands:

| Mask | Meaning |
|---:|---|
| `0x01` | DC output enabled |
| `0x02` | AC output enabled |
| `0x20` | Light enabled |

The control frame is built as:

```text
A5 65 00 B1 01 01 00 <flags> <xor>
```

Note that the light mask differs between status (`0x10`) and output control
(`0x20`). The integration never builds this command from defaults. It requires a
fresh status snapshot and preserves the other output states. When unknown status
bits are present on a verified profile, the write is rejected because safe
preservation cannot be proven.

The protocol documentation does not claim that undocumented output-command bits
are preserved safely. New guarantees for output-bit preservation require packet
evidence for the target revision and regression vectors that prove no cross-field
side effects.

## Settings notification (`0x03`)

The parser requires at least six payload bytes:

| Offset | Size | Meaning |
|---:|---:|---|
| 0 | 1 | Settings flags |
| 1 | 1 | ECO timeout in hours |
| 2 | 2 | Undocumented/reserved data |
| 4 | 1 | Hardware version byte |
| 5 | 1 | Firmware version byte |

Known settings masks:

| Mask | Meaning |
|---:|---|
| `0x01` | ECO enabled |
| `0x06` | Work mode, two bits shifted right by one |
| `0x10` | Car charger enabled; experimental control |

Known work-mode values are 0 (mute), 1 (standard), and 2 (fast). Unknown values are
kept as `None` rather than coerced to a supported mode.

For the verified `r600-hw-0.3` profile, settings writes are blocked when the
snapshot carries a reserved work-mode value (`None`) or an unsupported ECO
timeout. This keeps structural decoding independent from semantic write
authorization.

Version bytes are displayed as BCD-style `high.low` when both nibbles are decimal;
otherwise the raw hexadecimal byte is shown.

## Settings write (`0x02`)

A settings command is:

```text
A5 65 00 B1 01 02 02 <raw flags> <eco hours> <xor>
```

Only ECO timeouts 1, 2, 4, and 6 hours are writable. Unknown settings flag bits are
preserved from the latest safe notification. The two undocumented notification
bytes and version bytes are not written by the known command format.

## Checksum

For bytes `b[0]` through `b[n]`:

```text
b[0] XOR b[1] XOR ... XOR b[n] == 0
```

The encoder appends the XOR of all existing bytes. The decoder verifies the
complete frame before parsing any payload.

The checksum detects some accidental corruption. It is not a message authentication
code: any sender can calculate a valid value.

## Unknown fields and compatibility policy

Unknown packets and raw flag bits are data, not errors. They are retained where
safe and never overwritten casually. New writable behavior requires packet
captures or equivalent evidence from the exact hardware revision and regression
vectors in the protocol tests.

Documentation guarantees must stay aligned with this boundary: claims can be
promoted only when matching code and tests are merged for the same hardware
profile.

See [Adding models](adding-models.md).

## Profile verification and write authorization

### Verified profiles

A device can receive a verified code profile only when all of the following hold:

1. A canonical family identity is recognized from the setup advertisement or was established earlier and persisted; broad discovery-name matching alone is insufficient.
2. Initial setup completes an active GATT probe for the expected service UUID, notification and write characteristics, and a valid status frame.
3. Settings telemetry from the current GATT session reports a hardware revision signature (for example, `hardware_version=0.3`, `raw_hardware_version=0x03`) that matches a supported profile.
4. No unresolved identity conflict is active.

Production **output and settings write commands** require a verified profile. The only exception is an individually reviewed experimental AC/DC scope, described under [Experimental profiles](#experimental-profiles).

The latest advertisement does not have to repeat a persisted canonical identity:
generic or missing names do not erase it. A conflicting specific model identity
blocks writable capabilities until a later identity observation and current-session
settings telemetry resolve the conflict. Profiles with passive telemetry may
use a compatible status frame from the current connected GATT session as that
evidence. Cached settings or status from an earlier GATT session cannot resolve
the conflict.

At runtime, the BLE client re-evaluates revision-aware profile capabilities for
every write inside the operation lock. Output, settings, and settings-keepalive
commands are rejected at the transport boundary when the active profile does not
explicitly authorize that command category.

### Experimental profiles

Devices that pass steps 1–3 above but either:

- Cannot be matched to a known verified hardware revision, or
- Are matched to a protocol family candidate without full write capability validation

are marked as *experimental* and operate in **read-only mode** by default. Telemetry entities (battery, power, remaining time, RSSI) are exposed. Writable control entities (output enable, settings) are not created.

Reviewed experimental scopes can additionally allow AC or DC output after a
separate, default-off opt-in for each control. AP R1500 LITE requires HW
`0.1`/raw `0x01` and FW `0.6`/raw `0x06` reported in the current GATT session.
S700 V2.0 requires its exact identity and a fresh status frame with baseline bit
`0x08` set and no unknown status bits; it does not report or require HW/FW
versions. The client rechecks scope, consent, fresh state, and semantic contract
inside the operation lock. Light, settings, and settings keepalive stay blocked.
Neither scope has current-build physical qualification; see
[ADR 0018](architecture/decisions/0018-allow-reviewed-experimental-controls-from-community-evidence.md).

### Rejected profiles

Devices that are known to use an incompatible protocol are rejected entirely. Setup is stopped before a persistent config entry is created.

#### AP S700 V2.0 contributor traces

The current S700 V2.0 profile accepts passive telemetry and separate experimental
AC/DC opt-ins. Client logs in
[#608](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/608) from
one unit show the same FFF0/FFF1/FFF2 layout, 16-byte status frames, and 9-byte
output frames. Both use the XOR checksum described above, which corrects the
arithmetic formula in the original report. Status frames arrived after subscription
without a status request. The flags differ from the R600:

| State | Status flag | Output flag |
|---|---:|---:|
| DC output | `0x01` | `0x01` |
| AC output | `0x02` | `0x02` |
| Light | `0x10` | `0x20` |
| 60 Hz AC frequency | `0x04` | `0x08` |
| Set in every observed frame | `0x08` | `0x10` |

R600 output frames omit the frequency and constant bits, so they must not be sent to
this model. The firmware version is unknown. These observations informed an
implemented output contract, but do not establish physical qualification for this
build. The contract requires a fresh status frame with baseline flag `0x08` set
and no unknown status bits; no hardware or firmware version is reported or
required. Proxy behavior remains unverified.

### Why profiles control write access

The protocol provides no cryptographic authentication. Write authorization depends on:

1. **Verified hardware identity**: The exact hardware revision must be documented and tested.
2. **Protocol stability**: The meaning of flag bits, reserved fields, and payload layout must be understood for safe read-modify-write operations.
3. **Semantic constraints**: Each verified profile has documented constraints on valid state transitions and flag combinations (e.g., unknown status bits trigger write rejection).

Write access is not determined by advertised name or service discovery alone. A device that advertises `ALLPOWERS R600` but has an unverified hardware revision remains read-only.

Firmware is not a runtime authorization input for the verified R600 and VOLIX P1800
profiles; they have no firmware-version allowlist. The experimental AP R1500 LITE
scope does require its exact reviewed firmware, and a missing or different value
blocks the write. The reported VOLIX P1800 evidence is limited to
one physical unit running firmware `0xF1`. Other firmware versions lack that
physical qualification evidence, but are not automatically read-only when the
canonical identity and current-session hardware revision match.

### Capability matrix

| Profile | Read telemetry | Write output | Write settings |
|---|---|---|---|
| Verified R600 code profile (hw 0.3) | ✓ | ✓ | ✓ |
| Verified VOLIX P1800 code profile (hw 0.3, R600 protocol profile) | ✓ | ✓ | ✓ |
| AP R1500 LITE exact experimental scope (hw 0.1, fw 0.6) | ✓ | AC/DC only, separate opt-ins | ✗ |
| R600 unverified revision | ✓ | ✗ | ✗ |
| AP S* experimental | ✓ | ✗ | ✗ |
| AP S700 V2.0 exact passive scope | ✓ | AC/DC only, separate opt-ins | ✗ |
| Generic ALLPOWERS | ✓ | ✗ | ✗ |
| Service UUID candidate | ✓ | ✗ | ✗ |
| Rejected (S500, other S700 revisions) | ✗ | ✗ | ✗ |

This matrix describes runtime code capabilities, not completed physical HIL
qualification. VOLIX discovery uses a broad name prefix, but writable capabilities
require a recognized canonical identity and the verified hardware revision;
unrecognized identities and other or missing revisions remain read-only. Physical
qualification status is tracked separately in
[`tests/hil/qualification_matrix.json`](../tests/hil/qualification_matrix.json).

Settings keepalive follows the same capability boundary and is writable only for
profiles that expose `write_settings_keepalive`.
