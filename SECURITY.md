# Security policy

## Supported versions

Security fixes are applied to the latest released version. Older releases may be
supported when a safe backport is small and does not change protocol behavior.

## Reporting a vulnerability

Do not open a public issue for a suspected vulnerability that could expose Home
Assistant data, execute untrusted code, or cause unsafe device control.

Use GitHub's private **Report a vulnerability** function in the repository Security
section. Include:

- affected version and Home Assistant version;
- installation method;
- a minimal reproduction;
- expected and observed behavior;
- relevant logs with Bluetooth addresses, tokens, and personal data removed;
- an assessment of impact and whether physical access is required.

A report will be acknowledged after it can be reviewed. Valid issues are handled
privately until a fix and release are available.

## Scope and design boundaries

The integration communicates only over the local Home Assistant Bluetooth stack.
It stores no cloud credentials and does not expose an HTTP endpoint. Device-control
commands are nevertheless physically consequential: test changes with loads
removed when reverse-engineering a new model.

The diagnostics implementation redacts the configured Bluetooth address and omits
the stored advertised name. Contributors must not add packet captures, addresses,
serial numbers, location data, or Home Assistant diagnostics to the repository.

## BLE trust model and authentication boundaries

The station protocol has no cryptographic authentication. The checks below reduce
mistakes and unsafe writes. They do not prove that a station is genuine.

### What the integration checks

- **Protocol compatibility**: The setup probe checks for the expected GATT service and characteristics and a valid status frame. This shows a compatible protocol, not which physical device answered.
- **Frame integrity**: Incoming frames are checked for headers, lengths, checksums, and payload structure. The one-byte XOR checksum detects some accidental corruption. It does not authenticate a message, because any sender can calculate it.
- **Reported revision**: Hardware and firmware versions, when available, are values that the device reports in the current GATT session. The R1500 LITE experimental scope requires exact HW/FW values; S700 V2.0 does not report or require them. A device could report false values.
- **Capability-based write authorization**: Verified profiles use production permissions. Reviewed experimental profiles can expose only individually opted-in controls for their model-specific live scope: exact current-session HW/FW for R1500 LITE, and exact identity plus fresh compatible status for S700 V2.0. Every output write requires current-session identity, fresh telemetry, and semantic validation. Other experimental profiles remain read-only.

### What is not authenticated

- **Device identity**: Another BLE device in range could imitate the name, service UUID, frames, and reported revision.
- **Messages**: The application protocol has no signature or sequence number, so the integration cannot verify who sent a frame.
- **Bluetooth link**: The integration does not request pairing or bonding and does not check whether the link is encrypted. The project has not evaluated the link-layer security of the stations. Do not assume an encrypted or authenticated link.
- **Replay**: Fresh telemetry from the same GATT session keeps a read-modify-write command from using old state. It does not protect against captured and replayed frames.

### Separate controls

| Control | What it does | What it does not do |
|---|---|---|
| Home Assistant users and entity permissions | Decide who can call an entity action, including remotely | Identify the station or require someone nearby |
| Experimental opt-in | Allows one reviewed AC or DC control for one entry; off by default | Act as a user permission, enforce attended use, or validate hardware |
| Attended HIL authorization | Lets a Home Assistant administrator request a temporary, single-use grant for a pre-reviewed test operation | Create normal entities or authorize production writes |
| BLE adapter or proxy | Carries the messages | Authenticate the station or the messages |
| Physical observation | Lets a person confirm the real effect on the station | Happen automatically; telemetry and successful actions do not replace it |

### Trust assumptions

1. **Radio proximity**: Only devices within Bluetooth range of Home Assistant or a proxy can be reached. This limits exposure but does not prove identity. Authorized users and automations can still act through Home Assistant from anywhere.
2. **Trusted Home Assistant and transport**: Home Assistant, its adapters, and its proxies are managed by trusted administrators. A proxy can see and relay the messages it carries.
3. **Profile verification**: Production writes require a matching verified hardware profile. Experimental AC/DC writes additionally require independent stored consent, fresh state, and a matching semantic contract. R1500 LITE also requires exact current-session HW/FW evidence; S700 V2.0 instead requires exact identity and compatible fresh status, with no reported HW/FW version.

### Credentials

- The integration needs no vendor cloud account, stores no cloud credentials, and uses no station key.
- The HIL command-line tool is a separate developer tool. It needs a Home Assistant access token, which it does not save. HIL write grants are temporary and kept in memory.
- Treat access tokens as secrets. Remove them from logs, screenshots, and reports.

### Mitigations and limitations

- **Fail-closed for unreviewed devices**: Devices without verified production permissions or an exact reviewed experimental control scope remain read-only, regardless of protocol validity or appearance. AP R1500 LITE AC/DC opt-ins require HW 0.1/raw `0x01` and FW 0.6/raw `0x06` in the current session. S700 V2.0 AC/DC opt-ins require its exact identity and fresh status with baseline bit `0x08` set and no unknown bits; hardware/firmware versions are not required. Neither scope has current-build physical qualification, and the S700 proxy route is unverified.
- **Semantic write validation**: Writable profiles reject writes when unknown flag bits or semantic inconsistencies are detected in device state.
- **Address redaction**: Diagnostics do not expose Bluetooth addresses or advertised names, limiting information leakage in shared logs.

### Attack scenarios within scope

- **Local spoofing**: A nearby device could imitate a station. Probe validation and profile matching reject incompatible or unreviewed devices, but they cannot detect a faithful imitation.
- **Interception or modification of the Bluetooth link**: A nearby attacker could try to observe or change messages. Trusted adapter and proxy placement reduces exposure but does not add authentication.
- **Replay**: The protocol has no known replay protection. Freshness checks only prevent the integration from building commands on stale state.

### Out of scope

- **Remote access to Home Assistant**: The integration exposes no cloud or HTTP endpoint. Its HIL WebSocket commands require a Home Assistant administrator. Anyone authorized in Home Assistant can control permitted entities remotely if remote access is enabled; securing that access is part of the Home Assistant setup.
- **Home Assistant compromise**: If Home Assistant itself is compromised, any protection boundary fails. Assume Home Assistant and its configuration are managed by trusted administrators.
- **Bluetooth driver vulnerabilities**: Bugs in the underlying BLE implementation are outside the integration's control.
