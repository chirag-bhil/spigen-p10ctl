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

- Total frame length is `8 + len`. `flags`: bit7 = command (1) / response (0), bit6 =
  response expected (`0xC0` request, `0x80` no-response command, `0x00` response, `0x40`
  response with bit6 set). Other bits 0.
- `len` = body length (big-endian): command body = `[sequence][payload…]`; response body =
  `[status][sequence][payload…]`. So in a response, `status` = byte 7, `sequence` = byte 8,
  and `payload` starts at byte 9. `status` 0 = success.
- `sequence`: one byte, increments per frame, `0` skipped. Responses echo the request sequence.
- No checksum, no encryption at this layer. Notifications may be split or coalesced; reassemble
  on the magic `FE DC BA` and the length.
- TLV in an ADV info payload: `[length][type][value…]`, where `length` counts the type byte
  (so value length = `length - 1`). `len` in the frame is the body length, not the TLV length.

### GetAdvInfo (0xC1) TLVs

Request payload is a 32-bit big-endian mask: `FF FF FF FF` (0xFFFFFFFF) asks for all types.

| Type | Name | Value |
|---|---|---|
| 0 | Battery | `value[0] & 0x7F` = percent (0..100); bit7 = charging flag |
| 1 | Name | UTF-8 device name, trailing NULs stripped |
| 2 | KeySettings | key/remap settings blob (not exposed by the CLI) |
| 5 | WorkMode | `value[0] == 2` gaming on, `1` gaming off |
| 8 | InEar | in-ear detection state (not exposed by the CLI) |
| 9 | Language | language string, trailing NULs stripped |
| 10 | SleepMode | sleep mode state (not exposed by the CLI) |
| 12 | VolumeBalance | volume balance (not exposed by the CLI) |

Battery is TLV type 0 of the `0xC1` GetAdvInfo response (`value[0] & 0x7F` = percent
0..100, bit 7 = charging). The `0x03` GetTargetInfo response carries **no battery**: the
observed hardware reply had type 0 = `0x14` (20), type 1 = `00000001`, type 2 = classic MAC
(`84ac60273ff58e01`), and further fields through type 12 = `"jl_sdk_ac697_publish"`; none
matched the phone's 90% reading. `battery()` sends `0x03` and then `0xC1` about 80 ms later
and collects every notification for the whole query window instead of stopping at the first
reply — the `0x03` reply does not end the wait. Its `0x03` value is logged and ignored;
only TLV type 0 of the `0xC1` reply supplies the battery number.

## Opcodes used by this project

| Opcode | Name | Direction | Payload used |
|---|---|---|---|
| `0x03` | GetTargetInfo | request / response | request exactly `FF FF FF FF 00`, sent before `0xC1`; response is a TLV list |
| `0x06` | auth reset | request | only the exact frame `FE DC BA C0 06 00 02 00 01 EF`; diagnostic probe only |
| `0xC0` | SetAdvInfo (write) | request | TLV(s): gaming `02 05 02\|01`, key remap `04 02 [key] [action] [function]` |
| `0xC1` | GetAdvInfo (read) | request / response | request mask `FF FF FF FF` (0xFFFFFFFF = all types); response payload is the TLV list above |
| `0xC5` | SystemOperation | request | **forbidden** — includes RestoreSettings `01` and ClearPairedRecords `02` |
| `0xFF` | Custom | request / response | ANC set `17 03 [mode] [scene] [level]`; ANC read `FE 01 17`; EQ 10-band write `20 3F 7E …`; EQ read `FE 01 20`; SleepTimer `14 …` **forbidden** |

`0x03` GetTargetInfo is the app handshake: the OpenRCSP-SDK `PROTOCOL.md` (§8.1/§10.1) and both
Python references send `0x03 FF FF FF FF 00` then `0xC1 FF FF FF FF` about 80 ms apart. The
allowlist permits only that exact `0x03` payload. The `0x03` reply carries no battery; the
battery comes only from TLV type 0 of the `0xC1` GetAdvInfo reply, and `battery()` collects
every notification in the query window (it does not stop at the first `0x03` reply).

ANC write frame is `17 03 [mode] [scene] [level]`: the third data byte is the level.
Profile defaults (used when no level is given), with the transparency quirk
`(3,1,0)` sent as `(3,2,0)`:

| Profile | mode | scene | default level | default bytes |
|---|---|---|---|---|
| deep | 01 | 01 | 02 | 01 01 02 |
| adaptive | 01 | 05 | 00 | 01 05 00 |
| commuting | 01 | 02 | 00 | 01 02 00 |
| antiwind | 01 | 04 | 00 | 01 04 00 |
| transparency | 03 | 01 | 04 | 03 01 04 |
| off | 02 | 00 | 00 | 02 00 00 |

### ANC readback (Custom Read)

Depth118's `EncodeCustomRead` uses the Custom `0xFF` command with a READ payload:
`[FE 01 17]` (`CustomType.Read` = `0xFE`, length `1`, `CustomType.Anc` = `0x17`).

- Request golden frame (sequence `0x3E`): `FEDCBAC0FF00043EFE0117EF`
- Reply payload layout is `[type][len][data…]`, where `len(payload) == len + 2`.
  `ReadCustomAsync` requires the reply type to match the requested type (`0x17` for ANC).
- ANC data is `[mode, scene, level]`, parsed as `(data[0], data[1], data[2])`.
- Reply golden frame (sequence `0x3E`): `FEDCBA00FF0007003E1703010102EF`
  → type `0x17`, len `3`, data `01 01 02` (deep).
- Both golden frames are from the Depth118 official app HCI log.
- A readback of `03 02 00` maps to `transparency` (the device can report either the write
  value `03 01 04` or the quirk/alias form).

### ANC level

The level is the third data byte of the ANC write payload (`17 03 [mode] [scene] [level]`),
and the readback carries `[mode][scene][level]` as its three data bytes. Hypothesis: there is
one shared 0..4 scale across scenes (evidence: deep default 2, transparency default 4, the
other scenes default 0). This is **not yet verified per scene on hardware**, so the allowlist
bounds the level to 0..4 and refuses anything else. An explicit level is sent verbatim without
the transparency quirk (`transparency --level 0` sends `03 01 00`). The level is named
separately from the profile: `deep (level 2)`. There is no wildcard 0..255 level.

Gaming mode readback is `0xC1` GetAdvInfo TLV type 5 (`2` = on, `1` = off), read after
`gaming on|off`.

### PROBE — ANC level discovery (hardware)

For the maintainer on the Arch laptop, with the APP endpoint at address
`84:AC:60:15:CF:BD`: for each scene, write levels 0..4, read back after every write, and
record what the device reports and what the status line prints. Check the current state before
and after:

    ./p10ctl --address 84:AC:60:15:CF:BD status

    for scene in deep adaptive commuting antiwind transparency off; do
      for lvl in 0 1 2 3 4; do
        echo "== $scene $lvl"
        ./p10ctl --address 84:AC:60:15:CF:BD --timeout 3 --debug anc "$scene" --level "$lvl" 2>&1 \
          | grep -E "write: path|write: refused|anc: read|ANC profile|p10ctl:"
      done
    done

    ./p10ctl --address 84:AC:60:15:CF:BD status

Each run reconnects, so a level the firmware ignores will simply read back unchanged.

Send back:

- the full output for every scene and level,
- whether the command errored (and the error text),
- the `anc: read reply mode/scene/level=(...)` value for each write,
- anything the headphones or the vendor app visibly did (for example deep 0..4 changing
  noise-cancelling strength, or the app showing a level).

If any scene turns out to use levels outside 0..4, stop and report it — do **not** widen the
allowlist. The 0..4 bound stays until the maintainer decides otherwise.

### RcspAuth note

OpenRCSP-SDK `PROTOCOL.md` §11.1 documents an RcspAuth exchange: JieLi firmware can drop every
`FE DC BA` frame until the challenge/response exchange completes. `p10ctl auth-probe` only sends
the reset frame and listens for 2 s; no auth crypto is implemented yet.

## Equalizer (10-band hardware DSP)

The 10-band equalizer is written through Custom `0xFF` as a 65-byte payload:

    payload = 20 3F 7E + <master i16 LE, x100> + 10 x (freq u16 LE, gain i16 LE x100, Q i16 LE x100)

The full frame is 74 bytes (header 7 + sequence 1 + payload 65 + end 1). Gains are in dB, bounded
to ±8 dB (±800 centis). The master gain is fixed to `00 00` in this tool.

| Band | Frequency (Hz) | Q |
|---|---|---|
| 0 | 60 | 0.4 |
| 1 | 220 | 1.2 |
| 2 | 500 | 1.5 |
| 3 | 1000 | 1.5 |
| 4 | 2000 | 1.2 |
| 5 | 2500 | 0.8 |
| 6 | 5000 | 1.2 |
| 7 | 7500 | 1.2 |
| 8 | 12000 | 1.2 |
| 9 | 16000 | 1.2 |

Golden write frame (sequence 8, Harman Audiophile Target gains
`4 2 0 0 1 3 4 2 1 0`):

    FEDCBAC0FF004208203F7E00003C0090012800DC00C8007800F40100009600E80300009600D00764007800C4092C0150008813900178004C1DC8007800E02E64007800803E00007800EF

It is built from `pack_rcsp(0xFF, payload, 8)`: flags `C0`, opcode `FF`, body length `00 42`
(sequence `08` + 65-byte payload), payload `20 3F 7E 00 00`, then each band as
`<Hhh>`(frequency, gain centis, Q centis) little-endian, and the trailing `EF`.

### EQ read (Custom Read)

The read request is Custom Read `FE 01 20`:

- Golden request (sequence `0x36`): `FEDCBAC0FF000436FE0120EF`
- Reply custom type `0x20`, custom len `63`: one mode byte, one master `i16` LE (x100), then ten
  bands of `(frequency u16 LE, gain i16 LE x100, Q u16 LE x100)`. Q is unsigned in the reply,
  matching Depth118 `ReadUInt16`.
- Golden reply (official app HCI capture, sequence `0x36`):

      FEDCBA00FF00430036203F7EA2FE3C005E013200DC0006FF7800F4016AFF8C00E80300008C00D00796008200C4092C0178008813C80082004C1D6AFFB400E02E2C017800803EC8006400EF

  Parsed values: mode `126` (custom), master gain `-3.5` dB, gains
  `(3.5, -2.5, -1.5, 0.0, 1.5, 3.0, 2.0, -1.5, 3.0, 2.0)`, Q values
  `(0.5, 1.2, 1.4, 1.4, 1.3, 1.2, 1.3, 1.8, 1.2, 1.0)`, frequencies
  `(60, 220, 500, 1000, 2000, 2500, 5000, 7500, 12000, 16000)`.
- `p10ctl eq get` prints `not supported` if the headset does not answer the read probe.

### Presets

The preset tables are copied EQ curves from the vendor app and the r/headphonesindia community,
not acoustic measurements by this project. Gains are in dB, in band order (60 Hz … 16000 Hz).

Vendor app presets (8, from the vendor desktop app preset table):

| Preset | 60 | 220 | 500 | 1000 | 2000 | 2500 | 5000 | 7500 | 12000 | 16000 |
|---|---|---|---|---|---|---|---|---|---|---|
| Harman Audiophile Target | 4 | 2 | 0 | 0 | 1 | 3 | 4 | 2 | 1 | 0 |
| Default Flat | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| Bass Boost | 6 | 4 | 2 | 0 | -1 | -2 | -1 | 0 | 2 | 3 |
| Pop | -1 | 1 | 2 | 3 | 2 | 0 | 1 | 2 | 3 | 2 |
| Rock | 4 | 2 | -1 | -2 | 0 | 1 | 2 | 3 | 4 | 4 |
| Classical | 3 | 2 | 1 | 0 | 0 | 1 | 2 | 3 | 2 | 1 |
| Vocal Enhance | -2 | -1 | 0 | 2 | 4 | 4 | 3 | 1 | 0 | -1 |
| Gaming Footstep & Spatial | 2 | 0 | -2 | 1 | 3 | 4 | 4 | 3 | 2 | 3 |

Community presets (7, r/headphonesindia community):

| Preset | Attribution | 60 | 220 | 500 | 1000 | 2000 | 2500 | 5000 | 7500 | 12000 | 16000 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| community-krishiii | u/itz_Krishiii | 3 | -2 | 1 | 2 | 4 | 4 | 3 | 2 | 3 | 2 |
| community-perfect | u/Accomplished_Tour_66 | 2 | -4 | 1 | 6 | 7 | 2 | 7 | 2 | 3 | 1 |
| community-daily | u/Naadan_Kaizoku | -2 | -3 | 1 | 3 | 3 | 2 | 2 | 1 | 0 | 0 |
| community-highs | u/Royal_Bike_3458 | 4 | -7 | 1 | 0 | 2 | 1 | 4 | 2 | 2 | 3 |
| community-bass | u/Reixx_22 | 6 | 4 | 2 | 0 | -1 | 0 | 1 | 0 | 2 | 1 |
| community-vocal | u/Tight-Refuse (a) | -2 | -3 | 1 | 3 | 2 | 2 | 2 | 1 | 0 | 0 |
| community-alt | u/Tight-Refuse (b) | 3 | -1 | -3 | -1 | 2 | 3 | 2 | 2 | 2 | 1 |

### Persistence, recovery and transport notes

- The EQ is stored on the chip and survives power cycles. `Default Flat` is the recovery preset:
  `./p10ctl eq preset "Default Flat"`.
- MTU is 247 on this device (logged at subscribe as `notify: MTU <path> = <value>`). No chunking
  is implemented; `_write` refuses a frame larger than MTU-3 with a clear error instead of
  splitting it.
- Notifications are buffered and framed on `FE DC BA` plus the length field (Depth118
  `RcspFrameParser` behaviour) before any matcher sees them, so split and coalesced notifications
  are reassembled.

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
| `0x03` | exactly `FF FF FF FF 00` | GetTargetInfo handshake request (sent before `0xC1`; response is a TLV list) |
| `0x06` | only the exact frame `FE DC BA C0 06 00 02 00 01 EF` (sequence byte `00` is part of the fixed frame) | OpenRCSP-SDK RcspAuth reset frame; diagnostic `p10ctl auth-probe` only |
| `0xC1` | exactly `FF FF FF FF` | GetAdvInfo read (all types: battery, name, key settings, work mode, language, …) |
| `0xC0` | exactly `02 05 02` or `02 05 01` | SetAdvInfo gaming mode on / off |
| `0xC0` | exactly `04 02 [key] [action] [function]` with key ∈ {3,5,7}, action ∈ {1,2,3,5}, function in 0..127 | button remapping (documented in the reference, not yet exposed by the CLI) |
| `0xFF` | `17 03 [m] [s] [l]` with `(m,s)` one of the six ANC scene pairs in the table above and `l` in 0..4 | set ANC profile |
| `0xFF` | exactly `FE 01 17` | read the active ANC profile (read-only) |
| `0xFF` | 65-byte payload `20 3F 7E 00 00` + 10 fixed freq/Q bands, gains ±8 dB (`<Hhh>` per band with the fixed tables above) | set the 10-band equalizer |
| `0xFF` | exactly `FE 01 20` (read-only) | read the equalizer |

The `0x03` and `0x06` rows are narrow exceptions: `0x03` accepts exactly that one payload, and
`0x06` is accepted only as the exact auth reset frame above (every other `0x06` frame and every
sequence-0 frame is refused). To add an opcode or payload shape later: it needs a citation to a
public reference capture, an exact payload rule, a refusal path for every other shape, and tests —
before it can be sent.

### 3. Never send
- Firmware update / DFU / OTA: `0xE1`–`0xE8`, OTA blocks, `0x01` XM data channel, file transfer
  (`0x0C`–`0x29`), `0x30` data transfer, format/delete, anything that writes flash; any
  unknown/OTA opcode is refused.
- `0xC5` SystemOperation — all payloads, explicitly including RestoreSettings `01` (factory
  reset / restore defaults) and ClearPairedRecords `02` (clear pairing records).
- `0xFF` SleepTimer subtype `0x14` (`20`), including `14 04 …` — timer `0` powers the headphones
  off; must stay forbidden.
- Any `0xFF` EQ subtype `0x20` payload that is not the exact 65-byte shape in §2 (wrong length,
  mode, master gain, frequency, gain or Q) is refused; there are no wildcards under `0xFF 0x20`.
- Reboot / power off: `0xE7`; opcode `0x06` is refused for every frame except the exact auth reset
  frame in §2.
- Any opcode not in the table in §2 — including reserved, unknown, or "probe" frames.
- Any arbitrary or fuzzed payload, any payload longer than the documented shape, any packet
  built by hand outside `protocol.py`.
- Writes to any characteristic other than the RCSP write characteristic.

### 4. Read-only by default
- `status`/`battery` are read-only: `0xC1` GetAdvInfo request (`FF FF FF FF` for all types),
  Battery `2a19` `ReadValue`, `Battery1.Percentage` property read.
- Reads never change a setting: no settings-write frame is issued unless the user ran a command
  that changes a setting (`anc`, `gaming`, and future set commands).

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

- Depth118/Spigen-Audio-CTRL (MIT) — authoritative RCSP framing, opcode/TLV layout and response
  status/sequence split; confirmed against the official app HCI log + decompiled RCSP library.
- SurajPa05/Spigen-Audio-CTRL-Linux (MIT) — older protocol reference (ANC/gaming/EQ/key frames,
  BlueZ flow, `0x03` + `0xC1` handshake).
- 0-Name-Alex/Spigen-Audio-CTRL-Windows (MIT) — bleak flow, UUID matching notes.
- JonyBepary/OpenRCSP-SDK — OpenRCSP-SDK `PROTOCOL.md` (§8.1/§10.1 GetTargetInfo handshake,
  §11.1 RcspAuth reset/challenge/response).
- JieLi RCSP ecosystem: JieLi-Tech Android-JL_Bluetooth / Android-JL_OTA, libboat, QCY JieLi notes.
- BlueZ 5.88 source (device.c, bearer.c) and docs (org.bluez.Device, org.bluez.Bearer.LE).
