# spigen-p10ctl

An unofficial Linux command-line controller for the Spigen SA-HP P10 headphones, over BLE (BlueZ).

> **Unofficial — not affiliated with Spigen.** This project is an independent, community-built
> tool. It is not endorsed by, sponsored by, or connected to Spigen or any of its affiliates.
> "Spigen" and "SA-HP P10" are used only to describe the hardware this tool talks to.

## What it does

`p10ctl` drives the Spigen SA-HP P10 headphones from a Linux terminal instead of a phone app:

- **ANC profiles** — deep, adaptive, commuting, anti-wind, transparency, off
- **Battery level** — read the current charge (and charging state) from the headphones
- **Gaming mode** — turn low-latency gaming mode on or off
- **10-band EQ** — set the hardware equalizer by gain values or a built-in preset
- **Status** — one command to show the current state of all of the above

Everything goes through BLE using BlueZ, the Bluetooth stack Linux already ships.

## Status

**Prototype — works with the headphones; interfaces may change before v0.1.** This is a pre-v0.1
implementation, not a stable release.

## Requirements

- Linux with **BlueZ** (the system Bluetooth stack)
- **Python 3.10 or newer**
- System packages: `bluez`, `bluez-utils`, `python-dbus`, `python-gobject`
- **No pip installs**

On Arch:

```sh
sudo pacman -S --needed bluez bluez-utils python python-dbus python-gobject
sudo systemctl enable --now bluetooth.service
```

Pair the headphones once with `bluetoothctl` before using `p10ctl`.

## Endpoints: classic audio vs BLE control

The headphones expose two Bluetooth endpoints:

- **Classic audio** — `Spigen SA-HP P10`, BR/EDR only, with no GATT control service.
- **BLE control** — `SA-HP P10-APP`, with its own address (for example `84:AC:60:15:CF:BD`).
  `p10ctl` talks to this APP endpoint.

The APP endpoint only advertises while classic audio is disconnected. Once BlueZ has seen it,
`bluetoothctl connect <APP address>` attaches the LE bearer, and both links can be connected at
the same time. `--address` takes the APP (BLE) address. Without `--address`, any device whose name
contains `SA-HP` or `P10` is a candidate, and the APP endpoint is tried first.

## Usage

From a checkout:

```sh
# list commands and options
./p10ctl --help

# switch ANC profile: deep | adaptive | commuting | antiwind | transparency | off
./p10ctl anc deep
./p10ctl anc deep --level 3  # ANC level 0..4

# print the battery level
./p10ctl battery

# toggle low-latency gaming mode
./p10ctl gaming on
./p10ctl gaming off

# read or set the 10-band hardware equalizer (gain range -10..+8 dB)
./p10ctl eq get
./p10ctl eq set 3 -2 1 2 4 4 3 2 3 2
./p10ctl eq preset "Default Flat"
./p10ctl eq preset "Spigen Default (stock)"
./p10ctl eq preset rock
./p10ctl eq list

# show ANC, battery and gaming mode
./p10ctl status

# listen for notifications for 10 seconds without writing anything
./p10ctl listen 10

# diagnostic only — writes the RcspAuth reset frame and listens 2 s for a raw reply
# (no auth crypto implemented yet)
./p10ctl auth-probe
```

Pass `--address AA:BB:CC:DD:EE:FF` to select a specific headphone and `--timeout SECONDS` to
change the BLE response timeout (default 7 seconds).
Add `--debug` to print BlueZ discovery progress and, when something fails, a diagnostic report.
It also prints every GATT service and characteristic (UUID + Flags), the chosen write/notify
characteristic, the hex of each written frame (with its write type), the result of
`WriteValue`, the CCCD subscription state read with `GattDescriptor1.ReadValue` and polled up to
2 s (`notify: CCCD <path> = 01 00 (enabled)` / `(DISABLED)`), StartNotify/AcquireNotify results
(StartNotify success and AcquireNotify `InProgress` are both treated as subscribed), the notify
characteristic MTU (`notify: MTU <path> = <value>`), and the hex of every notification received.
`battery` sends `0x03` then `0xC1` 80 ms apart and accepts either reply. ANC readback logs
`anc: read reply mode/scene/level=...`.

`p10ctl listen SECONDS` subscribes like the normal commands but sends no frames at all: it prints
every GATT characteristic `Value` notification from any path plus `Connected` /
`ServicesResolved` device property changes, then a final notification count.

ANC is read back through the Custom `0xFF` read command; `status` shows the active profile and
level (e.g. `ANC:      deep (level 2)`, or unknown if no reply), and `anc` / `gaming` print a
"device reports: …" line after setting.
Battery level, charging state and gaming mode come from the device's `0xC1` GetAdvInfo
response; `status` adds `(charging)` when the battery reports it is charging. Run as your normal
user, not with `sudo`.

The EQ gains are given in band order (60, 220, 500, 1000, 2000, 2500, 5000, 7500, 12000,
16000 Hz) and clamped to -10..+8 dB. The v2 (`0x22`) frame is confirmed working on the SA-HP
P10: a `0xFF` reply with status 0 confirms the write, and a v1 (`0x20`) fallback is sent only
if v2 gets no reply and the read-back does not match. A no-op write that does not change the
curve gets no reply from the device, so `p10ctl` reads the EQ back and compares it by frequency;
a match is reported as `confirmed (read-back matches)`. Read-back prints the bands the device
actually reported — the stock curve has seven bands from 60 to 7500 Hz. `eq list` shows the 9
vendor-app presets (including "Spigen Default (stock)") and 7 r/headphonesindia community
presets. Close the official Spigen Audio app before using `p10ctl` — only one app can hold the
BLE control link at a time. The EQ is stored on the chip, so `./p10ctl eq preset "Default Flat"`
remains the recovery path back to flat; `eq get` prints raw hex for an unparsable reply and "no
reply" if neither read probe (`FE 01 22`, then `FE 01 20`) is answered.

## Safety

Writes are limited to the documented RCSP frames by an allowlist in code: unknown opcodes and
arbitrary payloads are refused before any D-Bus call. The RcspAuth reset frame is the only new
allowed frame and is used only by `p10ctl auth-probe`. Writes are rate-limited (at least 50 ms
apart, one in flight at a time), and read-only commands never write; `p10ctl listen` sends no
writes at all. See [docs/PROTOCOL.md](docs/PROTOCOL.md) for the full protocol and hard limits.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

The tests do not need Bluetooth or the headphones.

## Credits

The BLE protocol details were worked out from the reference implementation
[SurajPa05/Spigen-Audio-CTRL-Linux](https://github.com/SurajPa05/Spigen-Audio-CTRL-Linux)
and confirmed against
[Depth118/Spigen-Audio-CTRL](https://github.com/Depth118/Spigen-Audio-CTRL) (official app HCI
log + decompiled RCSP library), both MIT licensed. Thanks to their authors for publishing the
protocol notes. The confirmed RCSP frame format and response layout follow
Depth118/Spigen-Audio-CTRL, as do the v1 EQ layout and read capture; the working EQ v2 frame
(attr `0x22`), headroom master calculation and stock "Signature" preset come from
[iamnaveenoff/tonrail](https://github.com/iamnaveenoff/tonrail) (v1.1.0, Flutter). The `0x03`
GetTargetInfo handshake, "Parametric EQ v2" layout and RcspAuth reset frame are documented by
[JonyBepary/OpenRCSP-SDK](https://github.com/JonyBepary/OpenRCSP-SDK). EQ presets come from the
vendor app preset table and the r/headphonesindia community (u/itz_Krishiii,
u/Accomplished_Tour_66, u/Naadan_Kaizoku, u/Royal_Bike_3458, u/Reixx_22 and u/Tight-Refuse).

## License

MIT — see [LICENSE](LICENSE).
