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
| `0xFF` | Custom | request / response | ANC set `17 03 [mode] [scene] [level]`; ANC read `FE 01 17`; EQ v2 write `22 49 FF …`; EQ v1 fallback `20 3F FF …`; EQ reads `FE 01 22` then `FE 01 20`; SleepTimer `14 …` **forbidden** |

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

### Why the old v1 frame was replaced

The v1 frame (`20 3F 7E 0000 …`) is byte-identical to four public implementations (Depth118,
SurajPa05, 0-Name-Alex, Byte-256) and none of them has EQ confirmed working: Depth118 has open
issue #1 "10 Band Equalizer not working" (23 Dec 2026), and Reddit reports say "The headset
didn't confirm the equalizer change". On this hardware the v1 write and the `FE 01 20` read get
no reply, no ack and no audible change. The one implementation with EQ confirmed on a real SA-HP
P10 is iamnaveenoff/tonrail (Flutter, v1.1.0), which uses the v2 layout below; OpenRCSP-SDK
names attr `0x22` "Parametric EQ v2" and describes the same layout, and JL SDK requires the
custom mode before new coefficients are audible.

### Confirmed on hardware

- The v2 path is confirmed on a real SA-HP P10 (26 Dec 2026): the `0x22` write gets a `0xFF`
  reply with the same sequence number and status 0, and the curve changes audibly; `eq preset
  rock` read-back returned the full 10-band Rock curve.
- Real stock-curve read reply (capture, sequence byte `01`):

      fedcba00ff00380001223401dafd3c009001280002dc0018fc780002f4016400960002e8039cff960002d007c800780002c4095e015000024c1d2c01780002ef

  Payload starts `22 34 01 DA FD …`; length byte `0x34` = 3 + 7×7; the mode byte on the read
  reply is **`0x01`** (not `0xFF` — the mode byte is what the device reports); master `-5.50` dB;
  seven 7-byte bands: `60 +4.00 Q0.40 t2`, `220 -10.00 Q1.20 t2`, `500 +1.00 Q1.50 t2`,
  `1000 -1.00 Q1.50 t2`, `2000 +2.00 Q1.20 t2`, `2500 +3.50 Q0.80 t2`, `7500 +3.00 Q1.20 t2`.
  There is no 5000/12000/16000 band in the stock tuning; read-back is formatted from the
  frequencies the device actually sent.
- No-op write: the device does not ack an EQ write that does not change the curve (writing the
  stock curve while already on it gets no reply for either version). `p10ctl` therefore reads
  the EQ back after a silent write and compares by frequency (omitted band = 0 dB): a match is
  reported as `confirmed (read-back matches)` and the v1 fallback is **not** sent; only a
  mismatch or a failed read falls back to the v1-0xFF frame, which gets the same
  reply/read-back treatment.

### v2 write (default)

The default 10-band write is Custom `0xFF` with attr `0x22`:

    payload = 22 | n*7+3 (0x49 for 10 bands) | FF |
              <master i16 LE centis> |
              n x (freq u16 LE, gain i16 LE centis, Q i16 LE centis, type u8 0x02 peaking)

The 10-band payload is 75 bytes and the full frame is 84 bytes (header 7 + sequence 1 + payload
75 + end 1; the payload's second byte is `0x49` = 73 = 10*7 + 3). Gains are in dB from -10 to
+8 dB (-1000..+800 centis). Master gain is <= 0 dB and >= -12 dB (-1200..0 centis).

Golden write frame (stock preset, sequence 1):

    FEDCBAC0FF004C012249FFDAFD3C009001280002DC0018FC780002F4016400960002E8039CFF960002D007C800780002C4095E01500002881300007800024C1D2C01780002E02E0000780002803E0000780002EF

Reference: tonrail `lib/protocol/commands.dart` `eq()`, `lib/device/headset_controller.dart`
`_detectEq()` / `_masterFor()`.

### v1 fallback

When the v2 write gets no reply, `p10ctl` sends the same shape with attr `0x20`:

    payload = 20 | 3F | FF | <master i16 LE centis> |
              10 x (freq u16 LE, gain i16 LE centis, Q i16 LE centis)

The payload is 65 bytes and the frame is 74 bytes (header 7 + sequence 1 + payload 65 + end 1).
The legacy `20 3F 7E 0000` shape remains on the allowlist for reference compatibility, but no
command sends it. Features such as reads and confirmation apply to the reply, not the echoed
command.

### Fixed band table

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

### Headroom master

The master gain is a global pre-attenuation computed as the negative peak of the summed RBJ
peaking-filter response across the 10 bands (fs = 44100 Hz, sweep 20–20000 Hz multiplied by 1.03
per step). The magnitude peak is rounded up to the next 0.5 dB (`-ceil(peak*2)/2`), clamped to
the -12 dB wall, and is 0 for a flat curve. Master gain must be <= 0 dB.

Found values: stock -5.5, Rock -6.5, Bass Boost -6.5, Vocal Enhance -8.5, Classical -5.0,
Gaming -8.0, Harman -6.5, community-perfect -11.0, community-krishiii -9.0, community-highs
-6.0, community-alt -5.5, all bands +8 -> -12.0.

### Gain range

Gains are -10..+8 dB, matching the reference app MinGain -10 / MaxGain +8; the stock preset needs
-10 dB. Values outside the range are clamped by `eq set` with a warning.

### EQ reads (Custom Read)

Reads probe `FE 01 22` first and `FE 01 20` second. A reply must be a `0xFF` custom reply with the
same sequence number. Reply payloads:

- v2 (`22 | 49 | FF | master | 7-byte bands`): `[type 0x22][len 0x49][mode 0xFF][master i16 LE
  centis]` then 10 bands of `<HhhB>` (freq u16, gain i16, Q i16, type u8). Bands with freq 0 are
  skipped.
- v1 (`20 | 3F | mode | master | 6-byte bands`): the official-app capture layout, `len 0x3F`,
  mode byte, master i16 LE, then 10 bands of `<HhH>` (freq u16, gain i16, Q u16).

Golden v2 read reply (synthetic stock reply, sequence `0x36`):

    FEDCBA00FF004D00362249FFDAFD3C009001280002DC0018FC780002F4016400960002E8039CFF960002D007C800780002C4095E01500002881300007800024C1D2C01780002E02E0000780002803E0000780002EF

Golden v1 read request (sequence `0x36`): `FEDCBAC0FF000436FE0120EF`.
Golden v2 read request (sequence `0x36`): `FEDCBAC0FF000436FE0122EF`.
Golden v1 read reply (official app HCI capture, sequence `0x36`):

    FEDCBA00FF00430036203F7EA2FE3C005E013200DC0006FF7800F4016AFF8C00E80300008C00D00796008200C4092C0178008813C80082004C1D6AFFB400E02E2C017800803EC8006400EF

Parsed v1 values: mode `126` (custom), master gain `-3.5` dB, gains
`(3.5, -2.5, -1.5, 0.0, 1.5, 3.0, 2.0, -1.5, 3.0, 2.0)`, Q values
`(0.5, 1.2, 1.4, 1.4, 1.3, 1.2, 1.3, 1.8, 1.2, 1.0)`. Unparsable replies are printed as raw
hex instead of being swallowed.

### Write confirmation and one control link

For a write, reply opcode `0xFF` with the same sequence number confirms the write when status is
0; status != 0 is reported with the number, and no reply to either version is reported as such.
Because a no-op write gets no reply, a silent version is read back and compared by frequency (see
Confirmed on hardware); a match confirms it without sending the v1 fallback.
Only one app can hold the BLE control link: close the official Spigen Audio app before using
`p10ctl`; a stuck link can need the headphones forgotten while off, power-cycled and re-paired.

### Presets

The preset tables are copied EQ curves from the vendor app and the r/headphonesindia community,
not acoustic measurements by this project. Gains are in dB, in band order (60 Hz … 16000 Hz).

Vendor app presets (9, from the vendor desktop app preset table; "Spigen Default (stock)" comes
from tonrail's factory "Signature" preset):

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
| Spigen Default (stock) | 4 | -10 | 1 | -1 | 2 | 3.5 | 0 | 3 | 0 | 0 |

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

Community and vendor curves are copied, not measured.

### Persistence, recovery and transport notes

- The EQ is stored on chip and survives power cycles. `Default Flat` is the recovery preset:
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
| `0xFF` | 75-byte v2 payload `22 49 FF` + master `i16` in -1200..0 + 10 bands of `<HhhB>` (fixed freq/Q tables, gain -1000..+800, type `0x02`) | set the 10-band equalizer (v2, default) |
| `0xFF` | 65-byte v1 payload `20 3F FF` + master `i16` in -1200..0 + 10 bands of `<Hhh>` (fixed freq/Q tables, gain -1000..+800) | set the 10-band equalizer (v1 fallback) |
| `0xFF` | 65-byte legacy payload `20 3F 7E 00 00` + 10 bands of `<Hhh>` (fixed freq/Q tables, gain -1000..+800) | legacy v1 0x7E shape (accepted, not sent) |
| `0xFF` | exactly `FE 01 22` (read-only) | read the equalizer (v2 probe) |
| `0xFF` | exactly `FE 01 20` (read-only) | read the equalizer (v1 probe) |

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
- Any `0xFF` EQ attr `0x20` or `0x22` payload that is not one of the exact shapes in §2 (wrong
  length, attr, mode, master gain, frequency, gain, Q or type) is refused; there are no wildcards
  under `0xFF 0x20`/`0x22`. Everything else — including other EQ attrs such as `0x23` — is refused.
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
- iamnaveenoff/tonrail (v1.1.0, Flutter) — the working EQ v2 layout (attr `0x22`, mode `0xFF`,
  7-byte typed bands), headroom master calculation (`EqMath`), and the stock "Signature" preset.
- Byte-256 — another public implementation with the same v1 EQ frame.
- JonyBepary/OpenRCSP-SDK — OpenRCSP-SDK `PROTOCOL.md` (§8.1/§10.1 GetTargetInfo handshake,
  §11.1 RcspAuth reset/challenge/response; "Parametric EQ v2" attr `0x22`).
- JieLi RCSP ecosystem: JieLi-Tech Android-JL_Bluetooth / Android-JL_OTA, libboat, QCY JieLi notes.
- BlueZ 5.88 source (device.c, bearer.c) and docs (org.bluez.Device, org.bluez.Bearer.LE).
