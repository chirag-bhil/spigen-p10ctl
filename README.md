# spigen-p10ctl

An unofficial Linux command-line controller for the Spigen SA-HP P10 headphones, over BLE (BlueZ).

> **Unofficial — not affiliated with Spigen.** This project is an independent, community-built
> tool. It is not endorsed by, sponsored by, or connected to Spigen or any of its affiliates.
> "Spigen" and "SA-HP P10" are used only to describe the hardware this tool talks to.

## What it does

`p10ctl` drives the Spigen SA-HP P10 headphones from a Linux terminal instead of a phone app:

- **ANC profiles** — deep, adaptive, commuting, anti-wind, transparency, off
- **Battery level** — read the current charge from the headphones
- **Gaming mode** — turn low-latency gaming mode on or off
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

## Usage

From a checkout:

```sh
# list commands and options
./p10ctl --help

# switch ANC profile: deep | adaptive | commuting | antiwind | transparency | off
./p10ctl anc deep

# print the battery level
./p10ctl battery

# toggle low-latency gaming mode
./p10ctl gaming on
./p10ctl gaming off

# show battery and gaming mode
./p10ctl status
```

Pass `--address AA:BB:CC:DD:EE:FF` to select a specific headphone and `--timeout SECONDS` to
change the BLE response timeout (default 3 seconds).
Add `--debug` to print BlueZ discovery progress and a diagnostic report when the control endpoint is not found.

ANC is write-only: the headphones do not report the active profile, so `status` shows it as
unknown. Battery level and gaming mode are read from the device. Run as your normal user, not with
`sudo`.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

The tests do not need Bluetooth or the headphones.

## Credits

The BLE protocol details were worked out from the reference implementation
[SurajPa05/Spigen-Audio-CTRL-Linux](https://github.com/SurajPa05/Spigen-Audio-CTRL-Linux),
which is MIT licensed. Thanks to its author for publishing the protocol notes. The RCSP frame
format and BLE characteristic UUIDs follow that reference implementation.

## License

MIT — see [LICENSE](LICENSE).
