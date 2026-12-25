# RCSP protocol — Spigen SA-HP P10 over BLE

Unofficial notes. Not affiliated with Spigen. Protocol facts come from the reference
implementations listed at the bottom and from the public JieLi RCSP ecosystem.

## Transport

- BLE GATT via BlueZ. No pairing/bonding is required on the BLE side.
- Vendor control service: `0000a002-0000-1000-8000-00805f9b34fb`
  - write `00000001-0000-1000-8000-00805f9b34fb` (write / write-without-response)
  - notify `00000002-0000-1000-8000-00805f9b34fb`
- Sibling JieLi firmware uses `0000ae00-…` with `ae01` (write) / `ae02` (notify). Accept only
  these exact UUIDs; do not substring-match.
- Battery: standard `180f` / `2a19` when present (read-only), plus BlueZ `Battery1.Percentage`.
- The control endpoint advertises as `SA-HP P10-APP` (reference Windows app); the classic audio
  endpoint is `Spigen SA-HP P10`. Classic A2DP being connected does **not** mean the LE bearer is
  connected — `ServicesResolved` is one device-wide flag that BR/EDR service discovery also sets.

## Frame format

    command : FE DC BA [flags] [opcode] [len_hi] [len_lo] [sequence] [payload…] EF
    response: FE DC BA [flags] [opcode] [len_hi] [len_lo] [status] [sequence] [payload…] EF

- `flags`: bit7 = command (1) / response (0), bit6 = response expected (`0xC0` request, `0x80`
  no-response command, `0x00` response). Other bits 0.
- `len` = body length (big-endian): `sequence` + payload for commands; `status` + `sequence` +
  payload for responses.
- `sequence`: one byte, increments per frame, `0` skipped. Responses echo the request sequence.
- No checksum, no encryption at this layer. Notifications may be split or coalesced; reassemble
  on the magic `FE DC BA` and the length.
- Response payload of 0x03/0xC1 is LTV: `[len][type][value…]` with `len` counting the type byte.
  Battery level is LTV type 1 (opcode 0x03 reply); gaming mode is LTV type 5 of 0xC1 (value[0]==2
  means on); name type 1, firmware type 9.

## Opcodes used by this project

| Opcode | Name | Direction | Payload used |
|---|---|---|---|
| `0x03` | GetTargetInfo / battery request | request / response | request `FF FF FF FF 00` |
| `0xC1` | GetADVInfo (read) | request / response | `FF FF FF FF` |
| `0xC0` | SetADVInfo (write) | request | TLV(s): gaming `02 05 02\|01`, key remap `04 02 [key] [action] [function]` |
| `0xFF` | CustomCmd | request | ANC `17 03 [mode] [scene] [level]`; EQ `20 [len] [mode] [master] [freq,gain,Q]×10` (not exposed yet) |

ANC mode triples (mode, scene, level), with the transparency quirk `(3,1,0)` sent as `(3,2,0)`:

| Profile | bytes |
|---|---|
| deep | 01 01 02 |
| adaptive | 01 05 00 |
| commuting | 01 02 00 |
| antiwind | 01 04 00 |
| transparency | 03 01 04 |
| off | 02 00 00 |

## Safety — hard limits

Maintainer's hard requirement: **this tool must never be able to damage the headphones.** Every
rule below is binding on the implementation; the transport must enforce them with an allowlist
gate before any D-Bus write, with unit tests per rule. A rule may only be relaxed after an
explicit maintainer decision recorded with the change.

### 1. Only the documented RCSP write characteristic
- Writes go only to the exact RCSP write characteristic: `00000001-…` under service `0000a002-…`
  on this model (`ae01` under `ae00` for sibling JieLi firmware).
- Match UUIDs **exactly** (full UUID, or short form as `0000<short>-0000-1000-8000-00805f9b34fb`
  or the bare 4-digit form). No substring matching.
- If zero or more than one candidate matches, or its `Flags` lack `write`/`write-without-response`,
  refuse — fail closed, send nothing.

### 2. Allowlist of frames the CLI may send
Only the frames below. Anything else raises before a D-Bus call is made.

| Opcode | Allowed payload | Purpose |
|---|---|---|
| `0x03` | exactly `FF FF FF FF 00` | battery/target info request (read-only) |
| `0xC1` | exactly `FF FF FF FF` | hardware/work-mode info request (read-only) |
| `0xC0` | exactly `02 05 02` or `02 05 01` | gaming mode on / off |
| `0xC0` | exactly `04 02 [key] [action] [function]` with key ∈ {3,5,7}, action ∈ {1,2,3,5}, function in 0..127 | button remapping (documented in the reference, not yet exposed by the CLI) |
| `0xFF` | exactly `17 03 [m] [s] [l]` with `(m,s,l)` from the ANC table above | set ANC profile |
| `0xFF` | EQ frame `20 …` only as documented by the reference (10 bands, gains -8..+8 dB) | not yet exposed by the CLI |

To add an opcode or payload shape later: it needs a citation to a public reference capture, an
exact payload rule, a refusal path for every other shape, and tests — before it can be sent.

### 3. Never send
- Firmware update / DFU / OTA: `0xE1`–`0xE8`, OTA blocks, `0x01` XM data channel, file transfer
  (`0x0C`–`0x29`), `0x30` data transfer, format/delete, anything that writes flash.
- Factory reset / restore defaults / clear pairing records: `0xC5` with `01` or `02`.
- Reboot / power off: `0xE7` (and `0x06` disconnect classic).
- Any opcode not in the table in §2 — including reserved, unknown, or "probe" frames.
- Any arbitrary or fuzzed payload, any payload longer than the documented shape, any packet
  built by hand outside `protocol.py`.
- Writes to any characteristic other than the RCSP write characteristic.

### 4. Read-only by default
- `status`/`battery` are read-only: opcode `0x03` request, `0xC1` request, Battery `2a19`
  `ReadValue`, `Battery1.Percentage` property read.
- Reads never write to a characteristic. No write is issued unless the user ran a command that
  changes a setting (`anc`, `gaming`, and future set commands).

### 5. Rate limit and bounded behaviour
- One write in flight at a time; at least 50 ms between writes; writes serialized.
- No retry storms: at most 2 retries of the identical, already-allowlisted frame on a transport
  error; no retry with a modified payload.
- Bounded waits (the existing timeouts) — no infinite loops, no background writes.

### 6. Never touch pairing, trust or adapter state
- Never call `Device1.Pair()`, `Device1.Remove()`, `Adapter1.Set(...)`, adapter power/discoverable
  changes, `Device1.Disconnect()` on a link we did not open, or `Bearer.*.Disconnect()`.
- Never change `Trusted`, `Alias`, `Blocked`, `PreferredBearer`, `WakeAllowed` or any property.
- Never unplug/power off/reboot the headphones, never send the pairing-record clear, never enter
  pairing mode on the user's behalf.
- Connecting the LE bearer of an already-paired device is allowed only as a plain link attach
  (the D-Bus equivalent of `bluetoothctl le connect`); if the device is not paired, stop and tell
  the user to pair it with `bluetoothctl` themselves.
- The classic audio link must stay up; `close()` disconnects only a link this process opened.

### 7. Fail closed, report plainly
- Validation failure, ambiguous characteristic, missing characteristic, missing bearer -> raise
  a clear error; nothing is written.
- On failure, report the BlueZ object state (device path, bearer state, characteristics) so the
  user can diagnose; never guess or try alternatives automatically.

## References

- SurajPa05/Spigen-Audio-CTRL-Linux (MIT) — frame layout, ANC/gaming/EQ/key frames, BlueZ flow.
- Depth118/Spigen-audio-ctrl (MIT) — service A002 / 0001 / 0002, LE advert name, opcode table.
- 0-Name-Alex/Spigen-Audio-CTRL-Windows (MIT) — bleak flow, UUID matching notes.
- JieLi RCSP ecosystem: JieLi-Tech Android-JL_Bluetooth / Android-JL_OTA, OpenRCSP-SDK PROTOCOL.md
  (SPP/RFCOMM ch1 + RcspAuth on other models), libboat, QCY JieLi notes.
- BlueZ 5.88 source (device.c, bearer.c) and docs (org.bluez.Device, org.bluez.Bearer.LE).
