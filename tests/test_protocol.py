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

    def test_encode_profiles_with_levels(self):
        cases = [
            ("deep", 3, "FEDCBAC0FF0006021703010103EF"),
            ("deep", 0, "FEDCBAC0FF0006021703010100EF"),
            ("adaptive", 4, "FEDCBAC0FF0006021703010504EF"),
            ("commuting", 1, "FEDCBAC0FF0006021703010201EF"),
            ("antiwind", 2, "FEDCBAC0FF0006021703010402EF"),
            ("transparency", 0, "FEDCBAC0FF0006021703030100EF"),
            ("transparency", 3, "FEDCBAC0FF0006021703030103EF"),
            ("off", 1, "FEDCBAC0FF0006021703020001EF"),
        ]
        for profile, level, expected in cases:
            with self.subTest(profile=profile, level=level):
                self.assertEqual(
                    protocol.encode_anc(profile, 2, level),
                    bytes.fromhex(expected),
                )

    def test_anc_id_bytes_explicit_level_skips_quirk(self):
        self.assertEqual(protocol.anc_id_bytes("transparency", 0), (3, 1, 0))
        self.assertEqual(protocol.anc_id_bytes("transparency"), (3, 1, 4))
        self.assertEqual(protocol.anc_id_bytes("deep", 4), (1, 1, 4))

    def test_anc_id_bytes_rejects_invalid_levels(self):
        for level in (5, -1, 255, True, "2"):
            with self.subTest(level=level):
                with self.assertRaises(ValueError):
                    protocol.anc_id_bytes("deep", level)
        with self.assertRaises(ValueError):
            protocol.encode_anc("deep", 1, 5)

    def test_anc_level_constants(self):
        self.assertEqual(protocol.ANC_LEVEL_MIN, 0)
        self.assertEqual(protocol.ANC_LEVEL_MAX, 4)
        self.assertEqual(protocol.ANC_LEVELS, (0, 1, 2, 3, 4))
        self.assertEqual(
            protocol.ANC_SCENES,
            frozenset(((1, 1), (1, 5), (1, 2), (1, 4), (3, 1), (2, 0))),
        )

    def test_unknown_profile(self):
        with self.assertRaises(ValueError):
            protocol.encode_anc("nope")

    def test_quirk(self):
        self.assertEqual(protocol.apply_anc_quirk(3, 1, 0), (3, 2, 0))
        self.assertEqual(protocol.apply_anc_quirk(3, 1, 4), (3, 1, 4))


class TestAncRead(unittest.TestCase):
    GOLDEN_REQUEST = bytes.fromhex("FEDCBAC0FF00043EFE0117EF")
    GOLDEN_REPLY = bytes.fromhex("FEDCBA00FF0007003E1703010102EF")

    def test_golden_request(self):
        self.assertEqual(protocol.encode_anc_read(0x3E), self.GOLDEN_REQUEST)
        self.assertEqual(
            protocol.encode_anc_read(1),
            bytes.fromhex("FEDCBAC0FF000401FE0117EF"),
        )

    def test_golden_reply(self):
        self.assertEqual(
            protocol.parse_custom_reply(self.GOLDEN_REPLY),
            (0x17, bytes.fromhex("010102")),
        )
        self.assertEqual(protocol.parse_anc_read(self.GOLDEN_REPLY), (1, 1, 2))
        self.assertEqual(protocol.anc_profile_name((1, 1, 2)), "deep")

    def test_profile_names(self):
        cases = {
            (1, 5, 0): "adaptive",
            (1, 2, 0): "commuting",
            (1, 4, 0): "antiwind",
            (3, 1, 4): "transparency",
            (3, 2, 0): "transparency",
            (3, 1, 0): "transparency",
            (2, 0, 0): "off",
            (1, 1, 2): "deep",
        }
        for ids, name in cases.items():
            with self.subTest(ids=ids):
                self.assertEqual(protocol.anc_profile_name(ids), name)
                self.assertEqual(protocol.anc_profile_name(list(ids)), name)
        self.assertIsNone(protocol.anc_profile_name((9, 9, 9)))

    def test_profile_name_ignores_level(self):
        self.assertEqual(protocol.anc_profile_name((1, 1, 3)), "deep")
        self.assertEqual(protocol.anc_profile_name((1, 2, 3)), "commuting")
        self.assertEqual(protocol.anc_profile_name([1, 4, 2]), "antiwind")
        for ids in ((3, 1, 0), (3, 2, 0), (3, 1, 4)):
            with self.subTest(ids=ids):
                self.assertEqual(protocol.anc_profile_name(ids), "transparency")
        self.assertIsNone(protocol.anc_profile_name((9, 9, 9)))
        for junk in (None, 123, "abcdef", object()):
            with self.subTest(junk=junk):
                self.assertIsNone(protocol.anc_profile_name(junk))

    def test_scene_name_pairs(self):
        cases = {
            (1, 1): "deep",
            (1, 5): "adaptive",
            (1, 2): "commuting",
            (1, 4): "antiwind",
            (3, 1): "transparency",
            (3, 2): "transparency",
            (2, 0): "off",
        }
        for (mode, scene), name in cases.items():
            with self.subTest(pair=(mode, scene)):
                self.assertEqual(protocol.anc_scene_name(mode, scene), name)
                self.assertEqual(protocol.anc_scene_name((mode, scene)), name)
                self.assertEqual(protocol.anc_scene_name([mode, scene]), name)
        self.assertIsNone(protocol.anc_scene_name(9, 9))
        for junk in (None, "xx", (1,), [1, 2, 3], ({}, 1), (True, 1)):
            with self.subTest(junk=junk):
                self.assertIsNone(protocol.anc_scene_name(junk))

    def test_parse_anc_read_rejections(self):
        cases = [
            protocol.pack_rcsp(0xFF, bytes.fromhex("1703010102"), 1),
            bytes.fromhex("FEDCBA00C00007003E1703010102EF"),
            bytes.fromhex("FEDCBA00FF0007013E1703010102EF"),
            bytes.fromhex("FEDCBA00FF0007003E2003010102EF"),
            bytes.fromhex("FEDCBA00FF0007003E1704010102EF"),
            bytes.fromhex("FEDCBA00FF0006003E17020101EF"),
            b"",
            b"not a frame",
        ]
        for data in cases:
            with self.subTest(data=data.hex()):
                self.assertIsNone(protocol.parse_anc_read(data))

    def test_parse_custom_reply_rejections(self):
        cases = [
            protocol.pack_rcsp(0xFF, bytes.fromhex("1703010102"), 1),
            bytes.fromhex("FEDCBA00C00007003E1703010102EF"),
            bytes.fromhex("FEDCBA00FF0007013E1703010102EF"),
            bytes.fromhex("FEDCBA00FF0007003E1704010102EF"),
            b"",
            b"not a frame",
        ]
        for data in cases:
            with self.subTest(data=data.hex()):
                self.assertIsNone(protocol.parse_custom_reply(data))

    def test_wrong_type_and_short_data_are_valid_custom_replies(self):
        wrong_type = bytes.fromhex("FEDCBA00FF0007003E2003010102EF")
        self.assertEqual(
            protocol.parse_custom_reply(wrong_type),
            (0x20, bytes.fromhex("010102")),
        )
        short = bytes.fromhex("FEDCBA00FF0006003E17020101EF")
        self.assertEqual(
            protocol.parse_custom_reply(short),
            (0x17, bytes.fromhex("0101")),
        )

    def test_anc_read_allowlisted(self):
        frame = protocol.encode_anc_read(1)
        protocol.validate_write_frame(frame)
        self.assertTrue(protocol.is_allowed_frame(frame))
        for payload in (
            b"\xfe\x01",
            b"\xfe\x01\x20",
            b"\xfe\x01\x17\x00",
            b"\xfe\x01\x18",
        ):
            refused = protocol.pack_rcsp(0xFF, payload, 1)
            with self.subTest(payload=payload.hex()):
                with self.assertRaises(protocol.FrameRefused):
                    protocol.validate_write_frame(refused)
                self.assertFalse(protocol.is_allowed_frame(refused))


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
    def test_adv_info_request_golden(self):
        self.assertEqual(
            protocol.encode_adv_info_request(1),
            bytes.fromhex("FEDCBAC0C1000501FFFFFFFFEF"),
        )

    def test_adv_info_request_custom_mask(self):
        self.assertEqual(
            protocol.encode_adv_info_request(2, 0x00000005),
            bytes.fromhex("FEDCBAC0C100050200000005EF"),
        )


class TestParseFrame(unittest.TestCase):
    GOLDEN_REQUEST = bytes.fromhex("FEDCBAC0C1000501FFFFFFFFEF")
    GOLDEN_RESPONSE = bytes.fromhex("FEDCBA00C100050001020049EF")

    def test_golden_command_frame(self):
        frame = protocol.parse_frame(self.GOLDEN_REQUEST)
        self.assertIsNotNone(frame)
        self.assertEqual(frame.flags, 0xC0)
        self.assertEqual(frame.opcode, protocol.OPCODE_GET_ADV_INFO)
        self.assertIsNone(frame.status)
        self.assertEqual(frame.sequence, 1)
        self.assertEqual(frame.payload, b"\xff\xff\xff\xff")
        self.assertTrue(frame.is_command)

    def test_golden_response_frame(self):
        frame = protocol.parse_frame(self.GOLDEN_RESPONSE)
        self.assertIsNotNone(frame)
        self.assertEqual(frame.flags, 0x00)
        self.assertEqual(frame.opcode, protocol.OPCODE_GET_ADV_INFO)
        self.assertEqual(frame.status, 0)
        self.assertEqual(frame.sequence, 1)
        self.assertEqual(frame.payload, bytes.fromhex("020049"))
        self.assertFalse(frame.is_command)

    def test_malformed_frames_rejected(self):
        cases = [
            b"",
            b"\xfe\xdc\xba",
            bytes.fromhex("FEDCBA00C10005"),  # truncated
            bytes.fromhex("FFDCBA00C100050001020049EF"),  # bad magic
            bytes.fromhex("FEDCBA00C100050001020049EE"),  # bad end
            bytes.fromhex("FEDCBA00C100060001020049EF"),  # bad length
            bytes.fromhex("FEDCBA00C1000000EF"),  # command without sequence
            bytes.fromhex("FEDCBA00C1000100EF"),  # response without sequence
        ]
        for data in cases:
            with self.subTest(data=data.hex()):
                self.assertIsNone(protocol.parse_frame(data))

    def test_non_bytes_rejected(self):
        self.assertIsNone(protocol.parse_frame(None))
        self.assertIsNone(protocol.parse_frame("FEDCBA"))


class TestParseAdvInfo(unittest.TestCase):
    GOLDEN_RESPONSE_73 = "FEDCBA00C100050001020049EF"
    GOLDEN_RESPONSE_CHARGING = "FEDCBA00C1000500010200C9EF"
    GOLDEN_MULTI = (
        "FEDCBA00C100180007"
        "050150313000"
        "0702070103050502"
        "020502"
        "0409656E00"
        "EF"
    )
    GOLDEN_MULTI_OFF = (
        "FEDCBA00C100180007"
        "050150313000"
        "0702070103050502"
        "020501"
        "0409656E00"
        "EF"
    )

    GOLDEN_HARDWARE_SHAPED = (
        "FEDCBA00C1000E000102005A"
        "050150313000"
        "020502"
        "EF"
    )
    GOLDEN_HARDWARE_SHAPED_CHARGING = (
        "FEDCBA00C1000E00010200DA"
        "050150313000"
        "020502"
        "EF"
    )
    GOLDEN_HARDWARE_SHAPED_OUT_OF_RANGE = (
        "FEDCBA00C1000E00010200E5"
        "050150313000"
        "020502"
        "EF"
    )

    def test_golden_battery_73_not_charging(self):
        info = protocol.parse_adv_info(bytes.fromhex(self.GOLDEN_RESPONSE_73))
        self.assertIsNotNone(info)
        self.assertEqual(info.battery_level, 73)
        self.assertFalse(info.charging)
        self.assertEqual(
            protocol.parse_battery(bytes.fromhex(self.GOLDEN_RESPONSE_73)), 73
        )

    def test_golden_battery_73_charging(self):
        info = protocol.parse_adv_info(
            bytes.fromhex(self.GOLDEN_RESPONSE_CHARGING)
        )
        self.assertIsNotNone(info)
        self.assertEqual(info.battery_level, 73)
        self.assertTrue(info.charging)
        self.assertEqual(
            protocol.parse_battery(bytes.fromhex(self.GOLDEN_RESPONSE_CHARGING)),
            73,
        )

    def test_golden_multi_tlv_gaming_on(self):
        info = protocol.parse_adv_info(bytes.fromhex(self.GOLDEN_MULTI))
        self.assertIsNotNone(info)
        self.assertEqual(info.device_name, "P10")
        self.assertEqual(info.language, "en")
        self.assertTrue(info.gaming_mode)
        self.assertIsNone(info.battery_level)
        self.assertIsNone(info.charging)

    def test_golden_multi_tlv_gaming_off(self):
        info = protocol.parse_adv_info(bytes.fromhex(self.GOLDEN_MULTI_OFF))
        self.assertIsNotNone(info)
        self.assertEqual(info.device_name, "P10")
        self.assertEqual(info.language, "en")
        self.assertFalse(info.gaming_mode)

    def test_golden_hardware_shaped_battery_90_gaming_on(self):
        frame = bytes.fromhex(self.GOLDEN_HARDWARE_SHAPED)
        info = protocol.parse_adv_info(frame)
        self.assertIsNotNone(info)
        self.assertEqual(info.battery_level, 90)
        self.assertFalse(info.charging)
        self.assertEqual(info.device_name, "P10")
        self.assertTrue(info.gaming_mode)
        self.assertEqual(protocol.parse_battery(frame), 90)

    def test_golden_hardware_shaped_battery_90_charging(self):
        frame = bytes.fromhex(self.GOLDEN_HARDWARE_SHAPED_CHARGING)
        info = protocol.parse_adv_info(frame)
        self.assertIsNotNone(info)
        self.assertEqual(info.battery_level, 90)
        self.assertTrue(info.charging)
        self.assertEqual(info.device_name, "P10")
        self.assertTrue(info.gaming_mode)
        self.assertEqual(protocol.parse_battery(frame), 90)

    def test_golden_hardware_shaped_out_of_range_ignored(self):
        frame = bytes.fromhex(self.GOLDEN_HARDWARE_SHAPED_OUT_OF_RANGE)
        info = protocol.parse_adv_info(frame)
        self.assertIsNotNone(info)
        self.assertIsNone(info.battery_level)
        self.assertIsNone(info.charging)
        self.assertEqual(info.device_name, "P10")
        self.assertTrue(info.gaming_mode)
        self.assertIsNone(protocol.parse_battery(frame))

    def test_alias_is_adv_info(self):
        self.assertIs(protocol.HardwareInfo, protocol.AdvInfo)

    def test_rejects_command_layout(self):
        command = protocol.pack_rcsp(0xC1, bytes.fromhex("020049"), 1)
        self.assertIsNone(protocol.parse_adv_info(command))
        self.assertIsNone(protocol.parse_battery(command))

    def test_rejects_wrong_opcode(self):
        frame = bytes.fromhex("FEDCBA00C000050001020049EF")
        self.assertIsNone(protocol.parse_adv_info(frame))
        self.assertIsNone(protocol.parse_battery(frame))

    def test_rejects_nonzero_status(self):
        frame = bytes.fromhex("FEDCBA00C100050101020049EF")
        self.assertIsNone(protocol.parse_adv_info(frame))
        self.assertIsNone(protocol.parse_battery(frame))

    def test_malformed_tlv_breaks_cleanly(self):
        truncated = bytes.fromhex("FEDCBA00C100050001030049EF")
        info = protocol.parse_adv_info(truncated)
        self.assertIsNotNone(info)
        self.assertIsNone(info.battery_level)
        self.assertIsNone(protocol.parse_battery(truncated))

        # A valid leading TLV survives a malformed trailing one.
        partial = bytes.fromhex("FEDCBA00C1000700010200490201EF")
        info = protocol.parse_adv_info(partial)
        self.assertIsNotNone(info)
        self.assertEqual(info.battery_level, 73)
        self.assertIsNone(info.device_name)

        zero_length = bytes.fromhex("FEDCBA00C100050001000049EF")
        info = protocol.parse_adv_info(zero_length)
        self.assertIsNotNone(info)
        self.assertIsNone(info.battery_level)

    def test_out_of_range_battery_ignored(self):
        frame = bytes.fromhex("FEDCBA00C1000500010200E5EF")
        info = protocol.parse_adv_info(frame)
        self.assertIsNotNone(info)
        self.assertIsNone(info.battery_level)
        self.assertIsNone(info.charging)
        self.assertIsNone(protocol.parse_battery(frame))

    def test_empty_and_garbage(self):
        self.assertIsNone(protocol.parse_adv_info(b""))
        self.assertIsNone(protocol.parse_battery(b""))
        self.assertIsNone(protocol.parse_adv_info(b"not a frame"))


class TestValidateWriteFrame(unittest.TestCase):
    def test_all_encoders_are_allowed(self):
        frames = [
            protocol.encode_adv_info_request(),
            protocol.encode_target_info_request(),
            protocol.AUTH_RESET_FRAME,
            protocol.encode_gaming(True),
            protocol.encode_gaming(False),
            protocol.encode_anc_read(),
        ]
        frames += [protocol.encode_anc(profile) for profile in protocol.ANC_PROFILES]
        for frame in frames:
            with self.subTest(frame=frame.hex()):
                protocol.validate_write_frame(frame)
                self.assertTrue(protocol.is_allowed_frame(frame))

    def test_target_info_request_allowed(self):
        frame = protocol.encode_target_info_request(1)
        self.assertEqual(
            frame, bytes.fromhex("FEDCBAC003000601FFFFFFFF00EF")
        )
        protocol.validate_write_frame(frame)
        self.assertTrue(protocol.is_allowed_frame(frame))

    def test_target_info_other_payload_refused(self):
        for payload in (b"", b"\xff\xff\xff\xff"):
            frame = protocol.pack_rcsp(0x03, payload, 1)
            with self.subTest(payload=payload.hex()):
                with self.assertRaises(protocol.FrameRefused) as ctx:
                    protocol.validate_write_frame(frame)
                self.assertIn("0x03", str(ctx.exception))
                self.assertFalse(protocol.is_allowed_frame(frame))

    def test_auth_reset_frame_exactly_allowed(self):
        self.assertTrue(protocol.is_allowed_frame(protocol.AUTH_RESET_FRAME))
        self.assertEqual(
            protocol.pack_rcsp(0x06, b"\x01", 0),
            protocol.AUTH_RESET_FRAME,
        )
        other_0x06 = [
            protocol.pack_rcsp(0x06, b"\x01", 1),
            protocol.pack_rcsp(0x06, b"", 1),
            protocol.pack_rcsp(0x06, b"\x02", 0),
        ]
        for frame in other_0x06:
            with self.subTest(frame=frame.hex()):
                with self.assertRaises(protocol.FrameRefused) as ctx:
                    protocol.validate_write_frame(frame)
                self.assertFalse(protocol.is_allowed_frame(frame))
                if frame != protocol.pack_rcsp(0x06, b"\x02", 0):
                    self.assertIn("0x06", str(ctx.exception))

    def test_anc_levels_allowed_for_every_scene(self):
        for profile, (mode, scene, _default) in protocol.ANC_PROFILES.items():
            for level in protocol.ANC_LEVELS:
                frame = protocol.pack_rcsp(
                    0xFF,
                    bytes((0x17, 0x03, mode, scene, level)),
                    1,
                )
                with self.subTest(profile=profile, level=level):
                    protocol.validate_write_frame(frame)
                    self.assertTrue(protocol.is_allowed_frame(frame))

    def test_anc_unknown_pair_refused(self):
        cases = [
            ("1703090900", "09 09"),
            ("1703010900", "01 09"),
            ("1703000000", "00 00"),
            ("1703020100", "02 01"),
        ]
        for payload_hex, pair_hex in cases:
            frame = protocol.pack_rcsp(
                0xFF, bytes.fromhex(payload_hex), 1
            )
            with self.subTest(payload=payload_hex):
                with self.assertRaises(protocol.FrameRefused) as ctx:
                    protocol.validate_write_frame(frame)
                message = str(ctx.exception)
                self.assertIn("pair", message)
                self.assertIn("six documented ANC scenes", message)
                self.assertIn(pair_hex, message)
                self.assertFalse(protocol.is_allowed_frame(frame))

    def test_anc_level_out_of_range_refused(self):
        payloads = [
            bytes.fromhex("1703010105"),
            bytes.fromhex("17030101FF"),
            bytes.fromhex("1703030105"),
        ]
        for payload in payloads:
            frame = protocol.pack_rcsp(0xFF, payload, 1)
            with self.subTest(payload=payload.hex()):
                with self.assertRaises(protocol.FrameRefused) as ctx:
                    protocol.validate_write_frame(frame)
                message = str(ctx.exception)
                self.assertIn("ANC level", message)
                self.assertIn(f" {payload[4]} ", message)
                self.assertIn("0..4", message)
                self.assertFalse(protocol.is_allowed_frame(frame))

    def test_anc_wrong_length_or_subtype_refused(self):
        payloads = [
            bytes.fromhex("17030101"),
            bytes.fromhex("170301010000"),
            bytes.fromhex("1704010102"),
        ]
        for payload in payloads:
            frame = protocol.pack_rcsp(0xFF, payload, 1)
            with self.subTest(payload=payload.hex()):
                with self.assertRaises(protocol.FrameRefused) as ctx:
                    protocol.validate_write_frame(frame)
                self.assertIn("not a documented ANC frame", str(ctx.exception))
                self.assertFalse(protocol.is_allowed_frame(frame))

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

    def test_system_operation_0xc5_refused_with_clear_reason(self):
        for payload in (b"", b"\x01", b"\x02", b"\x01\x00"):
            frame = protocol.pack_rcsp(0xC5, payload, 1)
            with self.subTest(payload=payload.hex()):
                with self.assertRaises(protocol.FrameRefused) as ctx:
                    protocol.validate_write_frame(frame)
                message = str(ctx.exception)
                self.assertIn("0xC5", message)
                self.assertIn("SystemOperation", message)
                self.assertFalse(protocol.is_allowed_frame(frame))

    def test_sleep_timer_refused_with_clear_reason(self):
        frame = protocol.pack_rcsp(0xFF, bytes.fromhex("140401000000"), 1)
        with self.assertRaises(protocol.FrameRefused) as ctx:
            protocol.validate_write_frame(frame)
        message = str(ctx.exception)
        self.assertIn("SleepTimer", message)
        self.assertIn("power", message)
        self.assertFalse(protocol.is_allowed_frame(frame))

    def test_eq_frame_refused_with_clear_reason(self):
        frame = protocol.pack_rcsp(0xFF, b"\x20\x0c\x01\x00", 1)
        with self.assertRaises(protocol.FrameRefused) as ctx:
            protocol.validate_write_frame(frame)
        self.assertIn("EQ", str(ctx.exception))
        self.assertFalse(protocol.is_allowed_frame(frame))

    def test_refused_opcodes(self):
        for opcode in (
            0xC5, 0xE1, 0xE4, 0xE7, 0xE8, 0x06, 0x01, 0x0C, 0x29, 0x30, 0x55,
        ):
            frame = protocol.pack_rcsp(opcode, b"", 1)
            with self.subTest(opcode=hex(opcode)):
                with self.assertRaises(protocol.FrameRefused) as ctx:
                    protocol.validate_write_frame(frame)
                if opcode == 0x06:
                    self.assertIn("0x06", str(ctx.exception))
                self.assertFalse(protocol.is_allowed_frame(frame))

    def test_refused_payloads(self):
        cases = [
            (0xC1, b"\xff\xff\xff"),
            (0xC1, b"\xff\xff\xff\xff\x00"),
            (0xC0, b"\x02\x05\x03"),
            (0xC0, b"\x04\x02\x04\x01\x05"),
            (0xC0, b"\x04\x02\x03\x04\x05"),
            (0xC0, b"\x04\x02\x03\x01\x80"),
            (0xC0, b"\x04\x02\x03\x01\x05\x00"),
            (0xFF, b"\x17\x03\x03\x02\x00"),
            (0xFF, b"\x17\x03\x01\x01"),
        ]
        for opcode, payload in cases:
            frame = protocol.pack_rcsp(opcode, payload, 1)
            with self.subTest(opcode=hex(opcode), payload=payload.hex()):
                with self.assertRaises(protocol.FrameRefused):
                    protocol.validate_write_frame(frame)
                self.assertFalse(protocol.is_allowed_frame(frame))

    def test_malformed_frames_refused(self):
        valid = protocol.encode_adv_info_request(1)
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
            bytes.fromhex("FEDCBAC0C10000EF"),
            protocol.pack_rcsp(0xC1, b"\xff\xff\xff\xff", 0),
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
        frame = protocol.pack_rcsp(0xC1, b"\xff\xff\xff\xff", 0)
        with self.assertRaises(protocol.FrameRefused) as ctx:
            protocol.validate_write_frame(frame)
        self.assertIn("sequence 0", str(ctx.exception))


class TestParseTargetBattery(unittest.TestCase):
    GOLDEN_RESPONSE = "FEDCBA000300050001020149EF"
    GOLDEN_COMMAND = bytes.fromhex("FEDCBAC003000401020149EF")

    def test_command_layout_golden(self):
        frame = protocol.pack_rcsp(0x03, bytes((2, 1, 73)), 1)
        self.assertEqual(frame, self.GOLDEN_COMMAND)
        self.assertEqual(protocol.parse_target_battery(frame), 73)

    def test_response_layout_golden(self):
        self.assertEqual(
            protocol.parse_target_battery(bytes.fromhex(self.GOLDEN_RESPONSE)),
            73,
        )

    def test_rejects_nonzero_status(self):
        frame = bytes.fromhex("FEDCBA000300050101020149EF")
        self.assertIsNone(protocol.parse_target_battery(frame))

    def test_rejects_wrong_opcode(self):
        frame = bytes.fromhex("FEDCBA000400050001020149EF")
        self.assertIsNone(protocol.parse_target_battery(frame))

    def test_rejects_no_tag_1(self):
        frame = bytes.fromhex("FEDCBA000300050001020201EF")
        self.assertIsNone(protocol.parse_target_battery(frame))

    def test_rejects_out_of_range_battery(self):
        frame = bytes.fromhex("FEDCBA000300050001020179EF")
        self.assertIsNone(protocol.parse_target_battery(frame))

    def test_malformed_tlv_breaks_cleanly(self):
        truncated = bytes.fromhex("FEDCBA0003000400010301EF")
        self.assertIsNone(protocol.parse_target_battery(truncated))
        empty = protocol.pack_rcsp(0x03, b"", 1)
        self.assertIsNone(protocol.parse_target_battery(empty))
        not_a_frame = b"\x01\x02\x03"
        self.assertIsNone(protocol.parse_target_battery(not_a_frame))


if __name__ == "__main__":
    unittest.main()
