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

    return parser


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


def _default_device_factory(address, timeout):
    from .ble import Device

    return Device(address=address, timeout=timeout)


def main(argv: list[str] | None = None, device_factory=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if device_factory is None:
        device_factory = _default_device_factory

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
