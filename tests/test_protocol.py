import unittest

from p10ctl_lib import protocol


class TestPackRcsp(unittest.TestCase):
    def test_pack_with_response(self):
        self.assertEqual(
            protocol.pack_rcsp(0xC0, b"\x02\x05\x02", 9),
            bytes.fromhex("FEDCBAC0C0000409020502EF"),
        )

    def test_pack_without_response(self):
        self.assertEqual(
            protocol.pack_rcsp(0xC0, b"\x02\x05\x02", 9, has_response=False),
            bytes.fromhex("FEDCBA80C0000409020502EF"),
        )


class TestAnc(unittest.TestCase):
    def test_encode_profiles(self):
        cases = {
            "deep": "FEDCBAC0FF0006021703010102EF",
            "adaptive": "FEDCBAC0FF0006021703010500EF",
            "commuting": "FEDCBAC0FF0006021703010200EF",
            "antiwind": "FEDCBAC0FF0006021703010400EF",
            "transparency": "FEDCBAC0FF0006021703030104EF",
            "off": "FEDCBAC0FF0006021703020000EF",
        }
        for profile, expected in cases.items():
            with self.subTest(profile=profile):
                self.assertEqual(
                    protocol.encode_anc(profile, 2), bytes.fromhex(expected)
                )

    def test_unknown_profile(self):
        with self.assertRaises(ValueError):
            protocol.encode_anc("nope")

    def test_quirk(self):
        self.assertEqual(protocol.apply_anc_quirk(3, 1, 0), (3, 2, 0))
        self.assertEqual(protocol.apply_anc_quirk(3, 1, 4), (3, 1, 4))


class TestGaming(unittest.TestCase):
    def test_gaming_on(self):
        self.assertEqual(
            protocol.encode_gaming(True, 4),
            bytes.fromhex("FEDCBAC0C0000404020502EF"),
        )

    def test_gaming_off(self):
        self.assertEqual(
            protocol.encode_gaming(False, 4),
            bytes.fromhex("FEDCBAC0C0000404020501EF"),
        )


class TestRequests(unittest.TestCase):
    def test_battery_request(self):
        self.assertEqual(
            protocol.encode_battery_request(1),
            bytes.fromhex("FEDCBAC003000601FFFFFFFF00EF"),
        )

    def test_hardware_request(self):
        self.assertEqual(
            protocol.encode_hardware_request(1),
            bytes.fromhex("FEDCBAC0C1000501FFFFFFFFEF"),
        )


class TestParseBattery(unittest.TestCase):
    def test_valid_level(self):
        frame = protocol.pack_rcsp(0x03, bytes((2, 1, 73)), 1)
        self.assertEqual(protocol.parse_battery(frame), 73)

    def test_out_of_range_level(self):
        frame = protocol.pack_rcsp(0x03, bytes((2, 1, 150)), 1)
        self.assertIsNone(protocol.parse_battery(frame))

    def test_wrong_opcode(self):
        self.assertIsNone(protocol.parse_battery(protocol.pack_rcsp(0xC1, b"", 1)))

    def test_empty(self):
        self.assertIsNone(protocol.parse_battery(b""))


class TestParseHardwareInfo(unittest.TestCase):
    @staticmethod
    def _golden_data(gaming_value: int = 2) -> bytes:
        header = bytes(13)
        name = b"P10\0"
        keys = bytes((7, 1, 3, 5, 5, 2))
        firmware = b"1.2.3\0"
        return (
            header
            + bytes((len(name) + 1, 1))
            + name
            + bytes((len(keys) + 1, 2))
            + keys
            + bytes((2, 5, gaming_value))
            + bytes((len(firmware) + 1, 9))
            + firmware
            + b"\xef"
        )

    def test_golden_gaming_on(self):
        info = protocol.parse_hardware_info(self._golden_data(2))
        self.assertEqual(info.device_name, "P10")
        self.assertEqual(info.firmware, "1.2.3")
        self.assertTrue(info.gaming_mode)

    def test_golden_gaming_off(self):
        info = protocol.parse_hardware_info(self._golden_data(1))
        self.assertFalse(info.gaming_mode)

    def test_empty(self):
        info = protocol.parse_hardware_info(b"")
        self.assertIsNone(info.device_name)
        self.assertIsNone(info.firmware)
        self.assertIsNone(info.gaming_mode)


if __name__ == "__main__":
    unittest.main()
