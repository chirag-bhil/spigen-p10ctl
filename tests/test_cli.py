import contextlib
import io
import subprocess
import sys
import unittest
from pathlib import Path

from p10ctl_lib import cli, protocol

REPO_ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = REPO_ROOT / "p10ctl"


class FakeDevice:
    def __init__(self, address=None, timeout=None, battery=73, hardware=None):
        self.address = address
        self.timeout = timeout
        self.battery_level = battery
        self.hardware_info = hardware or protocol.AdvInfo(gaming_mode=True)
        self.anc_reading = None
        self.eq_read_result = None
        self.eq_read_results = []
        self.eq_apply_result = None
        self.eq_apply_results = []
        self.calls = []
        self.opened = False
        self.closed = False
        self.debug = False
        self.listen_mode = False
        self.notifications = 0

    def open(self):
        self.opened = True
        self.calls.append(("open",))

    def close(self):
        self.closed = True
        self.calls.append(("close",))

    def anc(self, profile, level=None):
        if level is None:
            self.calls.append(("anc", profile))
        else:
            self.calls.append(("anc", profile, level))

    def anc_read(self, timeout=None):
        self.calls.append(("anc_read",))
        return self.anc_reading

    def gaming(self, enabled):
        self.calls.append(("gaming", enabled))

    def battery(self, timeout=None):
        self.calls.append(("battery",))
        return self.battery_level

    def hardware(self, timeout=None):
        self.calls.append(("hardware",))
        return self.hardware_info

    def listen(self, seconds):
        self.calls.append(("listen", seconds))
        return self.notifications

    def auth_probe(self, seconds=2.0):
        self.calls.append(("auth_probe",))
        return self.notifications

    def eq_read(self, timeout=None):
        self.calls.append(("eq_read",))
        if self.eq_read_results:
            return self.eq_read_results.pop(0)
        return self.eq_read_result

    def eq_apply(self, gains, master=None):
        self.calls.append(("eq_apply", tuple(gains)))
        if self.eq_apply_results:
            return self.eq_apply_results.pop(0)
        return self.eq_apply_result


def run_main(argv, device):
    def factory(address, timeout):
        return device

    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv, device_factory=factory)
    return code, out.getvalue(), err.getvalue()


class TestCli(unittest.TestCase):
    def test_help_subprocess(self):
        result = subprocess.run(
            [sys.executable, str(LAUNCHER), "--help"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0)
        for name in ("anc", "battery", "gaming", "status", "listen", "auth-probe"):
            self.assertIn(name, result.stdout)

    def test_listen_help_subprocess(self):
        result = subprocess.run(
            [sys.executable, str(LAUNCHER), "listen", "--help"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("SECONDS", result.stdout)

    def test_anc_help_subprocess(self):
        result = subprocess.run(
            [sys.executable, str(LAUNCHER), "anc", "--help"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("--level", result.stdout)
        self.assertIn("0..4", result.stdout)

    def test_listen_dispatch_sets_mode_and_debug(self):
        device = FakeDevice()
        code, _out, _err = run_main(["listen", "5"], device)
        self.assertEqual(code, 0)
        self.assertTrue(device.debug)
        self.assertTrue(device.listen_mode)
        self.assertIn(("listen", 5.0), device.calls)
        self.assertTrue(device.closed)

    def test_auth_probe_dispatch_sets_mode_and_debug(self):
        device = FakeDevice()
        code, _out, _err = run_main(["auth-probe"], device)
        self.assertEqual(code, 0)
        self.assertTrue(device.debug)
        self.assertTrue(device.listen_mode)
        self.assertIn(("auth_probe",), device.calls)
        self.assertTrue(device.closed)

    def test_default_timeout_is_7s(self):
        parser = cli.build_parser()
        args = parser.parse_args(["battery"])
        self.assertEqual(args.timeout, 7.0)
        args = parser.parse_args(["--timeout", "2.5", "listen", "5"])
        self.assertEqual(args.timeout, 2.5)
        self.assertEqual(args.seconds, 5.0)

    def test_anc(self):
        device = FakeDevice()
        code, out, _err = run_main(["anc", "deep"], device)
        self.assertEqual(code, 0)
        self.assertIn(("anc", "deep"), device.calls)
        self.assertTrue(device.closed)
        self.assertIn("deep", out)

    def test_anc_with_level_dispatch_and_output(self):
        device = FakeDevice()
        device.anc_reading = (1, 1, 3)
        code, out, _err = run_main(["anc", "deep", "--level", "3"], device)
        self.assertEqual(code, 0)
        self.assertIn(("anc", "deep", 3), device.calls)
        self.assertNotIn(("anc", "deep"), device.calls)
        self.assertTrue(device.closed)
        self.assertIn(
            "ANC profile set to deep level 3 "
            "(device reports: deep (level 3))",
            out,
        )

    def test_anc_without_level_keeps_one_arg_call_and_reports_level(self):
        device = FakeDevice()
        device.anc_reading = (1, 1, 2)
        code, out, _err = run_main(["anc", "deep"], device)
        self.assertEqual(code, 0)
        self.assertIn(("anc", "deep"), device.calls)
        self.assertTrue(device.closed)
        self.assertIn(
            "ANC profile set to deep (device reports: deep (level 2))",
            out,
        )

    def test_anc_level_out_of_range_rejected_by_argparse(self):
        for value in ("5", "-1", "x"):
            with self.subTest(value=value):
                device = FakeDevice()
                with self.assertRaises(SystemExit) as raised:
                    run_main(["anc", "deep", "--level", value], device)
                self.assertEqual(raised.exception.code, 2)
                self.assertEqual(device.calls, [])

    def test_gaming_on(self):
        device = FakeDevice()
        code, out, _err = run_main(["gaming", "on"], device)
        self.assertEqual(code, 0)
        self.assertIn(("gaming", True), device.calls)
        self.assertTrue(device.closed)
        self.assertIn("Gaming mode on", out)

    def test_battery_known(self):
        device = FakeDevice(battery=73)
        code, out, _err = run_main(["battery"], device)
        self.assertEqual(code, 0)
        self.assertIn("73%", out)
        self.assertTrue(device.closed)

    def test_battery_unknown(self):
        device = FakeDevice(battery=None)
        code, _out, err = run_main(["battery"], device)
        self.assertEqual(code, 1)
        self.assertIn("Battery: unknown", err)
        self.assertTrue(device.closed)

    def test_status(self):
        device = FakeDevice(
            battery=73,
            hardware=protocol.AdvInfo(
                device_name="P10", language="en", gaming_mode=True
            ),
        )
        code, out, _err = run_main(["status"], device)
        self.assertEqual(code, 0)
        self.assertIn("ANC:", out)
        self.assertIn("Battery:  73%\n", out)
        self.assertIn("Gaming:   on", out)
        self.assertTrue(device.closed)

    def test_status_shows_charging(self):
        device = FakeDevice(
            battery=73,
            hardware=protocol.AdvInfo(charging=True, gaming_mode=True),
        )
        code, out, _err = run_main(["status"], device)
        self.assertEqual(code, 0)
        self.assertIn("Battery:  73% (charging)", out)
        self.assertIn("Gaming:   on", out)
        self.assertTrue(device.closed)

    def test_status_prints_anc_name(self):
        device = FakeDevice()
        device.anc_reading = (1, 1, 2)
        code, out, _err = run_main(["status"], device)
        self.assertEqual(code, 0)
        self.assertIn("ANC:      deep (level 2)", out)
        self.assertIn(("anc_read",), device.calls)

    def test_status_prints_anc_name_with_nondefault_level(self):
        device = FakeDevice()
        device.anc_reading = (1, 2, 3)
        code, out, _err = run_main(["status"], device)
        self.assertEqual(code, 0)
        self.assertIn("ANC:      commuting (level 3)", out)

    def test_status_prints_unknown_raw_anc(self):
        device = FakeDevice()
        device.anc_reading = (9, 9, 9)
        code, out, _err = run_main(["status"], device)
        self.assertEqual(code, 0)
        self.assertIn("ANC:      unknown (raw 09 09 09)", out)

    def test_status_prints_unknown_no_anc_reply(self):
        device = FakeDevice()
        code, out, _err = run_main(["status"], device)
        self.assertEqual(code, 0)
        self.assertIn("ANC:      unknown (no ANC read reply)", out)

    def test_anc_reads_back_after_set(self):
        device = FakeDevice()
        device.anc_reading = (1, 1, 2)
        code, out, _err = run_main(["anc", "deep"], device)
        self.assertEqual(code, 0)
        self.assertIn(
            "ANC profile set to deep (device reports: deep (level 2))", out
        )
        self.assertIn(("anc", "deep"), device.calls)
        self.assertIn(("anc_read",), device.calls)
        self.assertLess(
            device.calls.index(("anc", "deep")),
            device.calls.index(("anc_read",)),
        )

    def test_gaming_on_reads_back_on(self):
        device = FakeDevice(hardware=protocol.AdvInfo(gaming_mode=True))
        code, out, _err = run_main(["gaming", "on"], device)
        self.assertEqual(code, 0)
        self.assertIn("Gaming mode on (device reports: on)", out)
        self.assertIn(("hardware",), device.calls)

    def test_gaming_off_reads_back_off(self):
        device = FakeDevice(hardware=protocol.AdvInfo(gaming_mode=False))
        code, out, _err = run_main(["gaming", "off"], device)
        self.assertEqual(code, 0)
        self.assertIn("Gaming mode off (device reports: off)", out)

    def test_gaming_on_reads_back_unknown(self):
        device = FakeDevice(hardware=protocol.AdvInfo(gaming_mode=None))
        code, out, _err = run_main(["gaming", "on"], device)
        self.assertEqual(code, 0)
        self.assertIn("device reports: unknown", out)

    def test_debug_flag(self):
        device = FakeDevice()
        code, out, _err = run_main(["--debug", "battery"], device)
        self.assertEqual(code, 0)
        self.assertTrue(device.debug)
        self.assertIn("73%", out)

    def test_factory_error(self):
        def factory(address, timeout):
            raise RuntimeError("boom")

        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["battery"], device_factory=factory)
        self.assertEqual(code, 1)
        self.assertIn("boom", err.getvalue())

    def test_help_lists_eq(self):
        result = subprocess.run(
            [sys.executable, str(LAUNCHER), "--help"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("eq", result.stdout)

    def test_eq_help_lists_subcommands(self):
        result = subprocess.run(
            [sys.executable, str(LAUNCHER), "eq", "--help"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0)
        for name in ("get", "set", "preset", "list"):
            self.assertIn(name, result.stdout)

    STOCK_GAINS = protocol.VENDOR_EQ_PRESETS["Spigen Default (stock)"]
    STOCK_FORMATTED = (
        "60=+4.00 220=-10.00 500=+1.00 1000=-1.00 2000=+2.00 "
        "2500=+3.50 5000=+0.00 7500=+3.00 12000=+0.00 16000=+0.00"
    )

    def test_eq_get_prints_profile(self):
        device = FakeDevice()
        device.eq_read_result = protocol.EqReadResult(
            version="v2",
            profile=protocol.EqProfile(gains=self.STOCK_GAINS),
            raw=b"\x22\x49\xff",
        )
        code, out, _err = run_main(["eq", "get"], device)
        self.assertEqual(code, 0)
        self.assertEqual(
            out,
            f"EQ: {self.STOCK_FORMATTED} (reported by device, v2/0x22)\n",
        )
        self.assertIn(("eq_read",), device.calls)
        self.assertNotIn("eq_apply", [call[0] for call in device.calls])
        self.assertTrue(device.closed)

    def test_eq_get_unparsable_reply(self):
        device = FakeDevice()
        device.eq_read_result = protocol.EqReadResult(
            version="v2",
            profile=None,
            raw=bytes.fromhex("2249ff"),
        )
        code, out, err = run_main(["eq", "get"], device)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn(
            "EQ: unparsable reply from device (v2/0x22): 2249ff", err
        )
        self.assertTrue(device.closed)

    def test_eq_get_no_reply(self):
        device = FakeDevice()
        code, out, err = run_main(["eq", "get"], device)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn(
            "EQ: no reply (tried FE 01 22 and FE 01 20)", err
        )
        self.assertTrue(device.closed)

    def test_eq_set_dispatch_order_and_output(self):
        device = FakeDevice()
        gains = (3.0, -2.0, 1.0, 2.0, 4.0, 4.0, 3.0, 2.0, 3.0, 2.0)
        device.eq_apply_result = protocol.EqApplyResult(
            ok=True,
            version="v2",
            status=0,
            master=-5.5,
            payload=b"",
            tried=("v2",),
        )
        device.eq_read_result = protocol.EqReadResult(
            version="v2",
            profile=protocol.EqProfile(gains=gains),
            raw=b"\x22\x49\xff",
        )
        code, out, err = run_main(
            ["eq", "set", "3", "-2", "1", "2", "4", "4", "3", "2", "3", "2"],
            device,
        )
        self.assertEqual(code, 0)
        self.assertIn(("eq_apply", gains), device.calls)
        self.assertEqual(err, "")
        lines = out.splitlines()
        self.assertEqual(
            lines[0],
            "EQ set via v2/0x22 confirmed (status 0, master -5.50 dB)",
        )
        self.assertTrue(lines[1].startswith("EQ read-back: "))
        self.assertTrue(lines[1].endswith("(v2/0x22)"))
        self.assertLess(
            device.calls.index(("eq_apply", gains)),
            device.calls.index(("eq_read",)),
        )

    def test_eq_set_refused_by_device(self):
        device = FakeDevice()
        device.eq_apply_result = protocol.EqApplyResult(
            ok=False,
            version="v2",
            status=3,
            master=-5.5,
            payload=b"",
            tried=("v2",),
        )
        code, out, _err = run_main(
            ["eq", "set", "0", "0", "0", "0", "0", "0", "0", "0", "0", "0"],
            device,
        )
        self.assertEqual(code, 1)
        self.assertIn(
            "EQ set via v2/0x22 refused by device (status 3, master -5.50 dB)",
            out,
        )
        self.assertIn("EQ read-back: no reply", out)

    def test_eq_set_no_reply(self):
        device = FakeDevice()
        device.eq_apply_result = protocol.EqApplyResult(
            ok=False,
            version="none",
            status=None,
            master=-5.5,
            payload=None,
            tried=("v2", "v1"),
        )
        code, out, _err = run_main(
            ["eq", "set", "0", "0", "0", "0", "0", "0", "0", "0", "0", "0"],
            device,
        )
        self.assertEqual(code, 1)
        lines = out.splitlines()
        self.assertEqual(
            lines[0],
            "EQ set: no reply to the v2/0x22 or v1/0x20 write "
            "(master -5.50 dB)",
        )
        self.assertEqual(lines[1], "EQ read-back: no reply")

    def test_eq_set_argparse_rejects_bad_values(self):
        bad = [
            ["eq", "set", "1", "2", "3", "4", "5", "6", "7", "8", "9"],
            ["eq", "set", "1", "2", "3", "4", "5", "6", "7", "8", "9", "x"],
        ]
        for argv in bad:
            with self.subTest(argv=argv):
                device = FakeDevice()
                with self.assertRaises(SystemExit) as raised:
                    run_main(argv, device)
                self.assertEqual(raised.exception.code, 2)
                self.assertEqual(device.calls, [])

    STOCK_STRING = (
        "60=+4.00 220=-10.00 500=+1.00 1000=-1.00 2000=+2.00 "
        "2500=+3.50 7500=+3.00"
    )
    REAL_STOCK_7_BAND_REPLY = bytes.fromhex(
        "fedcba00ff00380001223401dafd3c009001280002dc0018fc780002"
        "f4016400960002e8039cff960002d007c800780002c4095e015000024c1d"
        "2c01780002ef"
    )

    def test_eq_get_prints_real_7_band_profile(self):
        device = FakeDevice()
        device.eq_read_result = protocol.EqReadResult(
            version="v2",
            profile=protocol.parse_eq_reply(self.REAL_STOCK_7_BAND_REPLY),
            raw=b"\x22\x34\x01",
        )
        code, out, _err = run_main(["eq", "get"], device)
        self.assertEqual(code, 0)
        self.assertEqual(
            out,
            f"EQ: {self.STOCK_STRING} (reported by device, v2/0x22)\n",
        )
        self.assertNotIn("5000=", out)

    def test_eq_set_read_back_formats_device_frequencies(self):
        device = FakeDevice()
        gains = (3.0, -2.0, 1.0, 2.0, 4.0, 4.0, 3.0, 2.0, 3.0, 2.0)
        device.eq_apply_result = protocol.EqApplyResult(
            ok=True,
            version="v2",
            status=0,
            master=-5.5,
            payload=b"",
            tried=("v2",),
        )
        device.eq_read_result = protocol.EqReadResult(
            version="v2",
            profile=protocol.parse_eq_reply(self.REAL_STOCK_7_BAND_REPLY),
            raw=b"\x22\x34\x01",
        )
        code, out, _err = run_main(
            ["eq", "set", "3", "-2", "1", "2", "4", "4", "3", "2", "3", "2"],
            device,
        )
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertIn("7500=+3.00", lines[1])
        self.assertNotIn("5000=", out)

    def test_eq_preset_read_back_formats_device_frequencies(self):
        device = FakeDevice()
        rock = protocol.EQ_PRESETS["Rock"]
        device.eq_apply_result = protocol.EqApplyResult(
            ok=True,
            version="v2",
            status=0,
            master=-6.5,
            payload=b"",
            tried=("v2",),
        )
        device.eq_read_result = protocol.EqReadResult(
            version="v2",
            profile=protocol.parse_eq_reply(self.REAL_STOCK_7_BAND_REPLY),
            raw=b"\x22\x34\x01",
        )
        code, out, _err = run_main(["eq", "preset", "rock"], device)
        self.assertEqual(code, 0)
        self.assertIn(("eq_apply", rock), device.calls)
        lines = out.splitlines()
        self.assertIn("7500=+3.00", lines[1])
        self.assertNotIn("5000=", out)

    def test_eq_preset_stock_read_back_confirmed_line(self):
        device = FakeDevice()
        device.eq_apply_result = protocol.EqApplyResult(
            ok=True,
            version="v2",
            status=None,
            master=-5.5,
            payload=b"",
            tried=("v2",),
            readback_confirmed=True,
        )
        code, out, _err = run_main(
            ["eq", "preset", "Spigen Default (stock)"], device
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            out.splitlines()[0],
            "EQ preset Spigen Default (stock) set via v2/0x22 confirmed "
            "(read-back matches, master -5.50 dB)",
        )

    def test_eq_set_clamps_and_warns(self):
        for raw, expected in (("9", 8.0), ("-11", -10.0)):
            with self.subTest(raw=raw):
                device = FakeDevice()
                device.eq_apply_result = protocol.EqApplyResult(
                    ok=True,
                    version="v2",
                    status=0,
                    master=0.0,
                    payload=b"",
                    tried=("v2",),
                )
                args = ["eq", "set", raw] + ["0"] * 9
                code, _out, err = run_main(args, device)
                self.assertEqual(code, 0)
                self.assertIn(
                    (
                        "eq_apply",
                        (expected,) + (0.0,) * 9,
                    ),
                    device.calls,
                )
                self.assertIn("warning", err)
                self.assertIn("clamped to -10..+8 dB", err)

    def test_eq_preset_rock(self):
        device = FakeDevice()
        rock = protocol.EQ_PRESETS["Rock"]
        device.eq_apply_result = protocol.EqApplyResult(
            ok=True,
            version="v2",
            status=0,
            master=-6.5,
            payload=b"",
            tried=("v2",),
        )
        device.eq_read_result = protocol.EqReadResult(
            version="v2",
            profile=protocol.EqProfile(gains=rock),
            raw=b"\x22\x49\xff",
        )
        code, out, _err = run_main(["eq", "preset", "rock"], device)
        self.assertEqual(code, 0)
        self.assertIn(("eq_apply", rock), device.calls)
        lines = out.splitlines()
        self.assertEqual(
            lines[0],
            "EQ preset Rock set via v2/0x22 confirmed "
            "(status 0, master -6.50 dB)",
        )
        self.assertTrue(lines[1].startswith("EQ read-back: "))
        self.assertTrue(lines[1].endswith("(v2/0x22)"))

    def test_eq_preset_stock_and_default_flat(self):
        for slug, name in (
            ("spigen-default-stock", "Spigen Default (stock)"),
            ("default-flat", "Default Flat"),
        ):
            with self.subTest(slug=slug):
                device = FakeDevice()
                device.eq_apply_result = protocol.EqApplyResult(
                    ok=True,
                    version="v2",
                    status=0,
                    master=-5.5,
                    payload=b"",
                    tried=("v2",),
                )
                code, _out, _err = run_main(
                    ["eq", "preset", slug], device
                )
                self.assertEqual(code, 0)
                self.assertIn(
                    ("eq_apply", protocol.EQ_PRESETS[name]),
                    device.calls,
                )

    def test_eq_preset_community_krishiii(self):
        device = FakeDevice()
        gains = protocol.COMMUNITY_EQ_PRESETS["community-krishiii"]
        device.eq_apply_result = protocol.EqApplyResult(
            ok=True,
            version="v2",
            status=0,
            master=-9.0,
            payload=b"",
            tried=("v2",),
        )
        device.eq_read_result = protocol.EqReadResult(
            version="v2",
            profile=protocol.EqProfile(gains=gains),
            raw=b"\x22\x49\xff",
        )
        code, out, _err = run_main(
            ["eq", "preset", "community-krishiii"], device
        )
        self.assertEqual(code, 0)
        self.assertIn(("eq_apply", gains), device.calls)
        self.assertIn(
            "EQ preset community-krishiii set via v2/0x22 confirmed",
            out,
        )

    def test_eq_preset_unknown(self):
        device = FakeDevice()
        code, _out, err = run_main(["eq", "preset", "nope"], device)
        self.assertEqual(code, 1)
        self.assertIn("unknown preset", err)
        self.assertNotIn("eq_apply", [call[0] for call in device.calls])

    def test_eq_list_local_without_open(self):
        device = FakeDevice()
        code, out, err = run_main(["eq", "list"], device)
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertFalse(device.opened)
        self.assertEqual(device.calls, [])
        self.assertIn("Vendor app presets:", out)
        self.assertIn("Community presets (r/headphonesindia):", out)
        lines = out.splitlines()
        self.assertEqual(len(lines), 18)
        self.assertIn("Spigen Default (stock)", out)
        for name in protocol.EQ_PRESETS:
            self.assertIn(name, out)


if __name__ == "__main__":
    unittest.main()
