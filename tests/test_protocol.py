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


class TestValidateWriteFrame(unittest.TestCase):
    def test_all_encoders_are_allowed(self):
        frames = [
            protocol.encode_battery_request(),
            protocol.encode_hardware_request(),
            protocol.encode_gaming(True),
            protocol.encode_gaming(False),
        ]
        frames += [protocol.encode_anc(profile) for profile in protocol.ANC_PROFILES]
        for frame in frames:
            with self.subTest(frame=frame.hex()):
                protocol.validate_write_frame(frame)
                self.assertTrue(protocol.is_allowed_frame(frame))

    def test_allowed_remap_shapes(self):
        for key in protocol.REMAP_KEYS:
            for action in protocol.REMAP_ACTIONS:
                for function in (0, 10, protocol.REMAP_FUNCTION_MAX):
                    frame = protocol.pack_rcsp(
                        0xC0, bytes((0x04, 0x02, key, action, function)), 1
                    )
                    with self.subTest(key=key, action=action, function=function):
                        protocol.validate_write_frame(frame)
                        self.assertTrue(protocol.is_allowed_frame(frame))

    def test_bytearray_copy_is_accepted(self):
        frame = protocol.encode_gaming(True)
        protocol.validate_write_frame(bytearray(frame))
        self.assertTrue(protocol.is_allowed_frame(bytearray(frame)))

    def test_refused_opcodes(self):
        for opcode in (0xC5, 0xE1, 0xE4, 0xE7, 0xE8, 0x06, 0x01, 0x0C, 0x29, 0x30, 0x55):
            frame = protocol.pack_rcsp(opcode, b"", 1)
            with self.subTest(opcode=hex(opcode)):
                with self.assertRaises(protocol.FrameRefused):
                    protocol.validate_write_frame(frame)
                self.assertFalse(protocol.is_allowed_frame(frame))

    def test_refused_payloads(self):
        cases = [
            (0x03, b"\xff\xff\xff\xff"),
            (0x03, b"\xff\xff\xff\xff\x00\x00"),
            (0x03, b"\x00\x00\x00\x00\x00"),
            (0xC1, b"\xff\xff\xff"),
            (0xC0, b"\x02\x05\x03"),
            (0xC0, b"\x04\x02\x04\x01\x05"),
            (0xC0, b"\x04\x02\x03\x04\x05"),
            (0xC0, b"\x04\x02\x03\x01\x80"),
            (0xC0, b"\x04\x02\x03\x01\x05\x00"),
            (0xFF, b"\x17\x03\x01\x01\x03"),
            (0xFF, b"\x17\x03\x03\x02\x00"),
            (0xFF, b"\x17\x03\x01\x01"),
        ]
        for opcode, payload in cases:
            frame = protocol.pack_rcsp(opcode, payload, 1)
            with self.subTest(opcode=hex(opcode), payload=payload.hex()):
                with self.assertRaises(protocol.FrameRefused):
                    protocol.validate_write_frame(frame)
                self.assertFalse(protocol.is_allowed_frame(frame))

    def test_eq_frame_refused_with_plain_reason(self):
        frame = protocol.pack_rcsp(0xFF, b"\x20\x0c\x01\x00", 1)
        with self.assertRaises(protocol.FrameRefused) as ctx:
            protocol.validate_write_frame(frame)
        self.assertIn("EQ", str(ctx.exception))
        self.assertFalse(protocol.is_allowed_frame(frame))

    def test_malformed_frames_refused(self):
        valid = protocol.encode_battery_request(1)
        bad_length = bytearray(valid)
        bad_length[6] ^= 0x01
        bad_end = bytearray(valid)
        bad_end[-1] = 0x00
        bad_flags = bytearray(valid)
        bad_flags[3] = 0x00
        malformed = [
            b"",
            b"\xfe\xdc\xba",
            b"\x01\x02\x03\x04\x05\x06\x07\x08",
            bytes(bad_length),
            bytes(bad_end),
            bytes(bad_flags),
            protocol.pack_rcsp(0x03, b"\xff\xff\xff\xff\x00", 0),
        ]
        for frame in malformed:
            with self.subTest(frame=frame.hex()):
                with self.assertRaises(protocol.FrameRefused):
                    protocol.validate_write_frame(frame)
                self.assertFalse(protocol.is_allowed_frame(frame))

    def test_non_bytes_refused(self):
        with self.assertRaises(protocol.FrameRefused):
            protocol.validate_write_frame("not bytes")
        self.assertFalse(protocol.is_allowed_frame(None))

    def test_sequence_zero_message(self):
        frame = protocol.pack_rcsp(0x03, b"\xff\xff\xff\xff\x00", 0)
        with self.assertRaises(protocol.FrameRefused) as ctx:
            protocol.validate_write_frame(frame)
        self.assertIn("sequence 0", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
