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
        self.eq_profile = None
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
        return self.eq_profile

    def eq_set(self, gains):
        self.calls.append(("eq_set", tuple(gains)))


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

    def test_eq_get_prints_profile(self):
        device = FakeDevice()
        device.eq_profile = protocol.parse_eq_read(
            bytes.fromhex(
                "FEDCBA00FF00430036203F7EA2FE3C005E0132"
                "00DC0006FF7800F4016AFF8C00E80300008C00"
                "D00796008200C4092C0178008813C80082004C"
                "1D6AFFB400E02E2C017800803EC8006400EF"
            )
        )
        code, out, _err = run_main(["eq", "get"], device)
        self.assertEqual(code, 0)
        self.assertEqual(
            out,
            "EQ: 60=+3.50 220=-2.50 500=-1.50 1000=+0.00 "
            "2000=+1.50 2500=+3.00 5000=+2.00 7500=-1.50 "
            "12000=+3.00 16000=+2.00\n",
        )
        self.assertIn(("eq_read",), device.calls)
        self.assertNotIn("eq_set", [call[0] for call in device.calls])
        self.assertTrue(device.closed)

    def test_eq_get_not_supported(self):
        device = FakeDevice()
        code, out, err = run_main(["eq", "get"], device)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn(
            "EQ: not supported (no reply to the FE 01 20 read probe)", err
        )
        self.assertTrue(device.closed)

    def test_eq_set_dispatch_order_and_output(self):
        device = FakeDevice()
        gains = (3.0, -2.0, 1.0, 2.0, 4.0, 4.0, 3.0, 2.0, 3.0, 2.0)
        device.eq_profile = protocol.EqProfile(gains=gains)
        code, out, err = run_main(
            ["eq", "set", "3", "-2", "1", "2", "4", "4", "3", "2", "3", "2"],
            device,
        )
        self.assertEqual(code, 0)
        self.assertIn(("eq_set", gains), device.calls)
        self.assertEqual(err, "")
        self.assertEqual(
            out,
            "EQ set (device reports: "
            "60=+3.00 220=-2.00 500=+1.00 1000=+2.00 2000=+4.00 "
            "2500=+4.00 5000=+3.00 7500=+2.00 12000=+3.00 16000=+2.00)\n",
        )
        self.assertLess(
            device.calls.index(("eq_set", gains)),
            device.calls.index(("eq_read",)),
        )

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

    def test_eq_set_clamps_and_warns(self):
        device = FakeDevice()
        code, out, err = run_main(
            ["eq", "set", "9", "0", "0", "0", "0", "0", "0", "0", "0", "0"],
            device,
        )
        self.assertEqual(code, 0)
        self.assertIn(
            (
                "eq_set",
                (8.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
            ),
            device.calls,
        )
        self.assertIn("warning", err)
        self.assertIn("clamped", err)
        self.assertIn("±8 dB", err)
        self.assertEqual(out, "EQ set (device reports: not supported)\n")

    def test_eq_set_reports_not_supported_without_read_reply(self):
        device = FakeDevice()
        code, out, _err = run_main(
            ["eq", "set", "0", "0", "0", "0", "0", "0", "0", "0", "0", "0"],
            device,
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, "EQ set (device reports: not supported)\n")

    def test_eq_preset_rock(self):
        device = FakeDevice()
        device.eq_profile = protocol.EqProfile(
            gains=protocol.EQ_PRESETS["Rock"]
        )
        code, out, _err = run_main(["eq", "preset", "rock"], device)
        self.assertEqual(code, 0)
        self.assertIn(
            ("eq_set", protocol.EQ_PRESETS["Rock"]), device.calls
        )
        self.assertEqual(
            out,
            "EQ preset Rock set (device reports: "
            "60=+4.00 220=+2.00 500=-1.00 1000=-2.00 2000=+0.00 "
            "2500=+1.00 5000=+2.00 7500=+3.00 12000=+4.00 16000=+4.00)\n",
        )

    def test_eq_preset_default_flat(self):
        device = FakeDevice()
        code, out, _err = run_main(
            ["eq", "preset", "default-flat"], device
        )
        self.assertEqual(code, 0)
        self.assertIn(("eq_set", (0.0,) * 10), device.calls)
        self.assertEqual(
            out, "EQ preset Default Flat set (device reports: not supported)\n"
        )

    def test_eq_preset_community_krishiii(self):
        device = FakeDevice()
        gains = protocol.COMMUNITY_EQ_PRESETS["community-krishiii"]
        device.eq_profile = protocol.EqProfile(gains=gains)
        code, out, _err = run_main(
            ["eq", "preset", "community-krishiii"], device
        )
        self.assertEqual(code, 0)
        self.assertIn(("eq_set", gains), device.calls)
        self.assertEqual(
            out,
            "EQ preset community-krishiii set (device reports: "
            "60=+3.00 220=-2.00 500=+1.00 1000=+2.00 2000=+4.00 "
            "2500=+4.00 5000=+3.00 7500=+2.00 12000=+3.00 16000=+2.00)\n",
        )

    def test_eq_preset_unknown(self):
        device = FakeDevice()
        code, _out, err = run_main(["eq", "preset", "nope"], device)
        self.assertEqual(code, 1)
        self.assertIn("unknown preset", err)
        self.assertNotIn("eq_set", [call[0] for call in device.calls])

    def test_eq_list_local_without_open(self):
        device = FakeDevice()
        code, out, err = run_main(["eq", "list"], device)
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertFalse(device.opened)
        self.assertEqual(device.calls, [])
        self.assertIn("Vendor app presets:", out)
        self.assertIn("Community presets (r/headphonesindia):", out)
        for name in protocol.EQ_PRESETS:
            self.assertIn(name, out)


if __name__ == "__main__":
    unittest.main()
