"""Command-line interface for p10ctl."""

import argparse
import sys

from . import protocol

ANC_CHOICES = ("deep", "adaptive", "commuting", "antiwind", "transparency", "off")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="p10ctl",
        description=(
            "Unofficial Linux CLI controller for the Spigen SA-HP P10 headphones "
            "over BLE (BlueZ)."
        ),
    )
    parser.add_argument(
        "--address",
        metavar="ADDRESS",
        help="headphone Bluetooth address, e.g. AA:BB:CC:DD:EE:FF",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=7.0,
        metavar="SECONDS",
        help="BLE response timeout in seconds (default: 7.0)",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="print BlueZ discovery progress and a diagnostic report on failure",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    anc_parser = subparsers.add_parser("anc", help="set the active ANC profile")
    anc_parser.add_argument("profile", choices=ANC_CHOICES)
    anc_parser.add_argument(
        "--level",
        metavar="N",
        type=int,
        choices=protocol.ANC_LEVELS,
        help="ANC level 0..4 (default: profile default)",
    )

    subparsers.add_parser("battery", help="print the battery level")

    gaming_parser = subparsers.add_parser("gaming", help="turn low-latency gaming mode on or off")
    gaming_parser.add_argument("state", choices=("on", "off"))

    subparsers.add_parser("status", help="show ANC, battery and gaming mode")

    listen_parser = subparsers.add_parser(
        "listen", help="print notifications for a number of seconds without writing"
    )
    listen_parser.add_argument(
        "seconds",
        type=float,
        metavar="SECONDS",
        help="how many seconds to listen",
    )

    subparsers.add_parser(
        "auth-probe",
        help=(
            "write the RcspAuth reset frame and listen 2 s for a raw reply "
            "(diagnostic only)"
        ),
    )

    eq_parser = subparsers.add_parser(
        "eq", help="read or set the 10-band hardware equalizer"
    )
    eq_subparsers = eq_parser.add_subparsers(
        dest="eq_command", required=True
    )
    eq_subparsers.add_parser("get", help="read the current equalizer curve")
    eq_set_parser = eq_subparsers.add_parser(
        "set", help="set 10 band gains in dB (60..16000 Hz)"
    )
    eq_set_parser.add_argument(
        "gains", nargs=10, type=float, metavar="GAIN"
    )
    eq_preset_parser = eq_subparsers.add_parser(
        "preset", help="apply a named equalizer preset"
    )
    eq_preset_parser.add_argument("name")
    eq_subparsers.add_parser(
        "list", help="list the built-in presets (no connection needed)"
    )

    return parser


def _eq_label(version: str) -> str:
    return "v2/0x22" if version == "v2" else "v1/0x20"


def _format_eq_gains(gains, frequencies=None) -> str:
    freqs = protocol.EQ_FREQUENCIES if frequencies is None else frequencies
    return " ".join(
        f"{freq}={gain:+.2f}"
        for freq, gain in zip(freqs, gains)
    )


def _format_eq_profile(profile) -> str:
    return _format_eq_gains(profile.gains, profile.frequencies)


def _print_eq_list() -> None:
    print("Vendor app presets:")
    for name, gains in protocol.VENDOR_EQ_PRESETS.items():
        print(f"  {name}: {_format_eq_gains(gains)}")
    print("Community presets (r/headphonesindia):")
    for name, gains in protocol.COMMUNITY_EQ_PRESETS.items():
        print(f"  {name}: {_format_eq_gains(gains)}")


def _describe_anc(reading) -> str:
    if reading is None:
        return "unknown (no ANC read reply)"
    name = protocol.anc_profile_name(reading)
    if name is not None:
        try:
            _mode, _scene, level = reading
        except (TypeError, ValueError):
            return "unknown (no ANC read reply)"
        return f"{name} (level {level})"
    raw = " ".join(f"{b:02x}" for b in reading)
    return f"unknown (raw {raw})"


def _apply_eq(device, gains, prefix: str) -> int:
    result = device.eq_apply(gains)
    if result.version == "none":
        print(
            f"{prefix}: no reply to the v2/0x22 or v1/0x20 write "
            f"(master {result.master:+.2f} dB)"
        )
    else:
        label = _eq_label(result.version)
        if result.ok and result.readback_confirmed:
            print(
                f"{prefix} via {label} confirmed (read-back matches, "
                f"master {result.master:+.2f} dB)"
            )
        elif result.ok:
            print(
                f"{prefix} via {label} confirmed "
                f"(status 0, master {result.master:+.2f} dB)"
            )
        else:
            print(
                f"{prefix} via {label} refused by device "
                f"(status {result.status}, master {result.master:+.2f} dB)"
            )
    readback = device.eq_read()
    if readback is None:
        print("EQ read-back: no reply")
    elif readback.profile is None:
        print(
            "EQ read-back: unparsable reply "
            f"({_eq_label(readback.version)}): {readback.raw.hex()}"
        )
    else:
        print(
            f"EQ read-back: {_format_eq_profile(readback.profile)} "
            f"({_eq_label(readback.version)})"
        )
    return 0 if result.ok else 1


def _default_device_factory(address, timeout):
    from .ble import Device

    return Device(address=address, timeout=timeout)


def main(argv: list[str] | None = None, device_factory=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if device_factory is None:
        device_factory = _default_device_factory

    if args.command == "eq" and args.eq_command == "list":
        _print_eq_list()
        return 0

    device = None
    try:
        device = device_factory(args.address, args.timeout)
        if args.debug or args.command in ("listen", "auth-probe"):
            device.debug = True
        if args.command in ("listen", "auth-probe"):
            device.listen_mode = True
        device.open()

        if args.command == "auth-probe":
            device.auth_probe()
            return 0

        if args.command == "listen":
            device.listen(args.seconds)
            return 0

        if args.command == "anc":
            if args.level is None:
                device.anc(args.profile)
                label = args.profile
            else:
                device.anc(args.profile, args.level)
                label = f"{args.profile} level {args.level}"
            reading = device.anc_read()
            print(
                f"ANC profile set to {label} "
                f"(device reports: {_describe_anc(reading)})"
            )
            return 0

        if args.command == "gaming":
            enabled = args.state == "on"
            device.gaming(enabled)
            info = device.hardware()
            if info.gaming_mode is None:
                reported = "unknown"
            else:
                reported = "on" if info.gaming_mode else "off"
            print(
                f"Gaming mode {'on' if enabled else 'off'} "
                f"(device reports: {reported})"
            )
            return 0

        if args.command == "eq":
            if args.eq_command == "get":
                result = device.eq_read()
                if result is None:
                    print(
                        "EQ: no reply (tried FE 01 22 and FE 01 20)",
                        file=sys.stderr,
                    )
                    return 1
                label = _eq_label(result.version)
                if result.profile is None:
                    print(
                        "EQ: unparsable reply from device "
                        f"({label}): {result.raw.hex()}",
                        file=sys.stderr,
                    )
                    return 1
                print(
                    f"EQ: {_format_eq_profile(result.profile)} "
                    f"(reported by device, {label})"
                )
                return 0

            if args.eq_command == "set":
                gains = protocol.normalize_eq_gains(args.gains)
                if any(
                    g < protocol.EQ_GAIN_MIN or g > protocol.EQ_GAIN_MAX
                    for g in args.gains
                ):
                    print(
                        "p10ctl: warning: EQ gains are clamped to -10..+8 dB",
                        file=sys.stderr,
                    )
                return _apply_eq(device, gains, "EQ set")

            if args.eq_command == "preset":
                name, gains = protocol.resolve_eq_preset(args.name)
                return _apply_eq(
                    device, gains, f"EQ preset {name} set"
                )

        if args.command == "battery":
            level = device.battery()
            if level is None:
                print(
                    "Battery: unknown (no response from the headphones)",
                    file=sys.stderr,
                )
                return 1
            print(f"Battery: {level}%")
            return 0

        if args.command == "status":
            level = device.battery()
            info = device.hardware()
            reading = device.anc_read()
            anc_line = _describe_anc(reading)
            battery_line = f"{level}%" if level is not None else "unknown"
            if level is not None and info.charging is True:
                battery_line += " (charging)"
            gaming_line = (
                "unknown"
                if info.gaming_mode is None
                else ("on" if info.gaming_mode else "off")
            )
            print(f"ANC:      {anc_line}")
            print(f"Battery:  {battery_line}")
            print(f"Gaming:   {gaming_line}")
            return 0

    except ImportError:
        print(
            "python-dbus and python-gobject are required (system packages — see README)",
            file=sys.stderr,
        )
        return 1
    except Exception as error:
        print(f"p10ctl: {error}", file=sys.stderr)
        return 1
    finally:
        if device is not None:
            try:
                device.close()
            except Exception:
                pass

    return 1
