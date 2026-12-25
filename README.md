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

**Early development — pre-v0.1.** Nothing is released yet. The CLI name, the commands, and their
output are still planned rather than shipped, and the interfaces may change before v0.1. Treat the
usage section below as the intended shape of the tool, not as a working release.

## Requirements

- Linux with **BlueZ** (the system Bluetooth stack)
- **Python 3.10 or newer**
- A working BLE adapter
- **No pip installs** — the goal is to run from a checkout with the Python standard library and
  the system BlueZ stack only

## Planned usage

```sh
# switch ANC profile: deep | adaptive | commuting | anti-wind | transparency | off
p10ctl anc deep

# show current ANC profile, battery and gaming mode
p10ctl status

# print the battery level
p10ctl battery

# toggle low-latency gaming mode
p10ctl gaming on
```

## Credits

The BLE protocol details were worked out from the reference implementation
[SurajPa05/Spigen-Audio-CTRL-Linux](https://github.com/SurajPa05/Spigen-Audio-CTRL-Linux),
which is MIT licensed. Thanks to its author for publishing the protocol notes.

## License

MIT — see [LICENSE](LICENSE).
