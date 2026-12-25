import unittest

from p10ctl_lib import bluez

AE01 = "0000ae01-0000-1000-8000-00805f9b34fb"
AE02 = "0000ae02-0000-1000-8000-00805f9b34fb"
BATTERY = "00002a19-0000-1000-8000-00805f9b34fb"
RCSP_WRITE = "00000001-0000-1000-8000-00805f9b34fb"
RCSP_NOTIFY = "00000002-0000-1000-8000-00805f9b34fb"
SERVICE_A002 = "0000a002-0000-1000-8000-00805f9b34fb"
SERVICE_AE00 = "0000ae00-0000-1000-8000-00805f9b34fb"
SERVICE_BATTERY = "0000180f-0000-1000-8000-00805f9b34fb"

A2DP = "/org/bluez/hci0/dev_11_11_11_11_11_11"
BLE = "/org/bluez/hci0/dev_11_11_11_11_11_11_ble"
ADAPTER = "/org/bluez/hci0"


def dev(path, connected=True, resolved=True, name="Spigen SA-HP P10", address="AA:BB:CC:DD:EE:FF"):
    return {
        path: {
            bluez.DEVICE: {
                "Name": name,
                "Address": address,
                "Connected": connected,
                "ServicesResolved": resolved,
            }
        }
    }


def service(base, index, uuid):
    return {f"{base}/service{index:04d}": {bluez.SERVICE: {"UUID": uuid}}}


def _service_for_char(uuid):
    if bluez.uuid_matches(uuid, "0001") or bluez.uuid_matches(uuid, "0002"):
        return SERVICE_A002
    if bluez.uuid_matches(uuid, "ae01") or bluez.uuid_matches(uuid, "ae02"):
        return SERVICE_AE00
    if bluez.uuid_matches(uuid, "2a19"):
        return SERVICE_BATTERY
    return SERVICE_A002


def chars(base, *items):
    out = {}
    for index, (uuid, flags) in enumerate(items):
        out.update(service(base, index, _service_for_char(uuid)))
        path = f"{base}/service{index:04d}/char{index:04d}"
        out[path] = {bluez.CHARACTERISTIC: {"UUID": uuid, "Flags": flags}}
    return out


def tree(*parts):
    objects = {}
    for part in parts:
        objects.update(part)
    return objects


class TestBluezHelpers(unittest.TestCase):
    def test_uuid_matches(self):
        self.assertTrue(bluez.uuid_matches(AE01, "ae01"))
        self.assertTrue(bluez.uuid_matches(AE01.upper(), "AE01"))
        self.assertTrue(bluez.uuid_matches("0000ae01", "ae01"))
        self.assertTrue(bluez.uuid_matches("ae01", "ae01"))
        self.assertTrue(bluez.uuid_matches("00000001-0000-1000-8000-00805f9b34fb", "0001"))
        self.assertTrue(
            bluez.uuid_matches(RCSP_WRITE, "00000001-0000-1000-8000-00805f9b34fb")
        )
        self.assertFalse(bluez.uuid_matches(AE02, "ae01"))
        self.assertFalse(bluez.uuid_matches("0000180f-0000-1000-8000-00805f9b34fb", "ae01"))
        self.assertFalse(
            bluez.uuid_matches("00001000-0000-1000-8000-00805f9b34fb", "0001")
        )

    def test_name_matches(self):
        self.assertTrue(bluez.name_matches({"Name": "Spigen SA-HP P10"}))
        self.assertTrue(bluez.name_matches({"Alias": "SA-HP P10"}))
        self.assertTrue(bluez.name_matches({"Name": "P10"}))
        self.assertTrue(bluez.name_matches({"Name": "SA-HP P10-APP"}))
        self.assertFalse(bluez.name_matches({"Name": "Some Other Headphones"}))
        self.assertFalse(bluez.name_matches({}))

    def test_is_app_endpoint(self):
        self.assertTrue(bluez.is_app_endpoint({"Name": "SA-HP P10-APP"}))
        self.assertTrue(bluez.is_app_endpoint({"Alias": "Spigen P10-APP"}))
        self.assertFalse(bluez.is_app_endpoint({"Name": "SA-HP P10"}))
        self.assertFalse(bluez.is_app_endpoint({"Name": "SA-HP P10"}))
        self.assertFalse(bluez.is_app_endpoint({"Name": "Some APP device"}))
        self.assertFalse(bluez.is_app_endpoint({}))

    def test_find_adapter(self):
        objects = {ADAPTER: {bluez.ADAPTER: {"Powered": True}}}
        self.assertEqual(bluez.find_adapter(objects), ADAPTER)
        self.assertIsNone(bluez.find_adapter(dev(A2DP)))

    def test_has_write_char(self):
        objects = tree(dev(A2DP), chars(A2DP, (AE01, ["notify"])))
        self.assertFalse(bluez.has_write_char(objects, A2DP))
        objects = tree(dev(A2DP), chars(A2DP, (AE01, ["write", "notify"])))
        self.assertTrue(bluez.has_write_char(objects, A2DP))
        # Another device's characteristic must not count
        other = tree(dev(BLE), chars(BLE, (AE01, ["write"])))
        self.assertFalse(bluez.has_write_char(other, A2DP))
        # Missing parent service fails closed
        orphan_path = f"{A2DP}/service0000/char0000"
        orphan = tree(
            dev(A2DP),
            {orphan_path: {bluez.CHARACTERISTIC: {"UUID": AE01, "Flags": ["write"]}}},
        )
        self.assertFalse(bluez.has_write_char(orphan, A2DP))

    def test_find_device_candidates_ranking_and_separate_objects(self):
        objects = tree(
            {ADAPTER: {bluez.ADAPTER: {}}},
            dev(A2DP, connected=True, resolved=False),
            dev(BLE, connected=False, resolved=True),
            chars(BLE, (AE01, ["write", "notify"])),
        )
        candidates = bluez.find_device_candidates(objects)
        self.assertEqual([path for path, _props in candidates], [BLE, A2DP])
        self.assertFalse(candidates[0][1]["Connected"])
        self.assertTrue(candidates[1][1]["Connected"])

    def test_find_device_candidates_connected_tiebreak_and_address(self):
        objects = tree(
            dev(A2DP, connected=True, address="AA:BB:CC:DD:EE:FF"),
            dev(BLE, connected=False, address="11:22:33:44:55:66"),
        )
        self.assertEqual(
            [path for path, _ in bluez.find_device_candidates(objects)], [A2DP, BLE]
        )
        self.assertEqual(
            [path for path, _ in bluez.find_device_candidates(objects, "11:22:33:44:55:66")],
            [BLE],
        )

    def test_find_device_candidates_prefers_app_endpoint(self):
        app_path = "/org/bluez/hci0/dev_22_22_22_22_22_22"
        objects = tree(
            dev(A2DP, connected=True, name="Spigen SA-HP P10", address="AA:BB:CC:DD:EE:FF"),
            dev(
                app_path,
                connected=False,
                name="SA-HP P10-APP",
                address="11:22:33:44:55:66",
            ),
        )
        candidates = bluez.find_device_candidates(objects)
        self.assertEqual([path for path, _ in candidates], [app_path, A2DP])
        only_classic = bluez.find_device_candidates(objects, "AA:BB:CC:DD:EE:FF")
        self.assertEqual([path for path, _ in only_classic], [A2DP])

    def test_discover_requires_write_and_notify_flags(self):
        objects = tree(
            dev(A2DP),
            chars(
                A2DP,
                (AE01, ["read", "notify"]),
                (AE02, ["write"]),
            ),
        )
        result = bluez.discover_characteristics(objects, A2DP)
        self.assertIsNone(result.write_path)
        self.assertIsNone(result.notify_path)

    def test_discover_ambiguous_fails_closed(self):
        objects = tree(
            dev(A2DP),
            chars(
                A2DP,
                (RCSP_WRITE, ["write"]),
                (RCSP_NOTIFY, ["notify"]),
                (AE01, ["write-without-response"]),
                (AE02, ["notify"]),
                (BATTERY, ["read"]),
            ),
        )
        result = bluez.discover_characteristics(objects, A2DP)
        self.assertIsNone(result.write_path)
        self.assertIsNone(result.notify_path)
        self.assertEqual(
            result.write_candidates,
            [
                f"{A2DP}/service0000/char0000",
                f"{A2DP}/service0002/char0002",
            ],
        )
        self.assertEqual(
            result.notify_candidates,
            [
                f"{A2DP}/service0001/char0001",
                f"{A2DP}/service0003/char0003",
            ],
        )
        self.assertEqual(result.battery_path, f"{A2DP}/service0004/char0004")
        self.assertEqual(result.write_flags, ())

    def test_discover_prefers_rcsp_pair_and_populates_write_flags(self):
        objects = tree(
            dev(A2DP),
            chars(
                A2DP,
                (RCSP_WRITE, ["write-without-response", "write"]),
                (RCSP_NOTIFY, ["notify"]),
                (BATTERY, ["read"]),
            ),
        )
        result = bluez.discover_characteristics(objects, A2DP)
        self.assertEqual(result.write_path, f"{A2DP}/service0000/char0000")
        self.assertEqual(result.notify_path, f"{A2DP}/service0001/char0001")
        self.assertEqual(result.write_flags, ("write", "write-without-response"))

    def test_discover_jieli_pair_only(self):
        objects = tree(
            dev(A2DP),
            chars(
                A2DP,
                (AE01, ["write"]),
                (AE02, ["notify"]),
            ),
        )
        result = bluez.discover_characteristics(objects, A2DP)
        self.assertEqual(result.write_path, f"{A2DP}/service0000/char0000")
        self.assertEqual(result.notify_path, f"{A2DP}/service0001/char0001")
        self.assertEqual(result.write_flags, ("write",))

    def test_discover_write_without_matching_parent_service(self):
        orphan_path = f"{A2DP}/service0000/char0000"
        objects = tree(
            dev(A2DP),
            {orphan_path: {bluez.CHARACTERISTIC: {"UUID": AE01, "Flags": ["write"]}}},
        )
        result = bluez.discover_characteristics(objects, A2DP)
        self.assertIsNone(result.write_path)
        self.assertIsNone(result.notify_path)
        self.assertEqual(result.write_candidates, [])
        self.assertEqual(result.write_flags, ())

    def test_list_characteristics(self):
        objects = tree(
            dev(A2DP),
            dev(BLE),
            chars(BLE, (AE01, ["write", "notify"]), (AE02, ["notify"])),
            chars(A2DP, (AE02, ["notify"])),
        )
        self.assertEqual(
            bluez.list_characteristics(objects, BLE),
            [
                (f"{BLE}/service0000/char0000", AE01, ["notify", "write"]),
                (f"{BLE}/service0001/char0001", AE02, ["notify"]),
            ],
        )
        self.assertEqual(len(bluez.list_characteristics(objects, A2DP)), 1)

    def test_list_services(self):
        objects = tree(
            dev(A2DP),
            dev(BLE),
            service(BLE, 1, SERVICE_AE00),
            service(BLE, 0, SERVICE_A002),
            service(A2DP, 0, SERVICE_BATTERY),
        )
        self.assertEqual(
            bluez.list_services(objects, BLE),
            [
                (f"{BLE}/service0000", SERVICE_A002),
                (f"{BLE}/service0001", SERVICE_AE00),
            ],
        )

    def test_bearer_info(self):
        interfaces = {
            bluez.DEVICE: {"Connected": True},
            bluez.BEARER_BREDR: {"Connected": True},
            bluez.BEARER_LE: {"Connected": False, "Path": "/org/bluez/hci0"},
        }
        self.assertEqual(
            bluez.bearer_info(interfaces),
            [
                (bluez.BEARER_LE, {"Connected": False, "Path": "/org/bluez/hci0"}),
                (bluez.BEARER_BREDR, {"Connected": True}),
            ],
        )
        self.assertEqual(bluez.bearer_info({bluez.DEVICE: {"Connected": True}}), [])

    def test_find_cccd_path(self):
        char_path = f"{A2DP}/service0000/char0000"
        cccd_path = f"{char_path}/desc0000"
        objects = tree(
            dev(A2DP),
            chars(A2DP, (RCSP_NOTIFY, ["notify"])),
            {cccd_path: {bluez.GATT_DESCRIPTOR: {"UUID": bluez.CCCD_UUID}}},
        )
        self.assertEqual(bluez.find_cccd_path(objects, char_path), cccd_path)
        self.assertIsNone(bluez.find_cccd_path(objects, f"{A2DP}/other/char"))
        self.assertIsNone(bluez.find_cccd_path(objects, None))

    def test_find_cccd_path_ignores_other_descriptors(self):
        char_path = f"{A2DP}/service0000/char0000"
        objects = tree(
            dev(A2DP),
            chars(A2DP, (RCSP_NOTIFY, ["notify"])),
            {
                f"{char_path}/desc0000": {
                    bluez.GATT_DESCRIPTOR: {
                        "UUID": "00002901-0000-1000-8000-00805f9b34fb"
                    }
                },
                f"{A2DP}/service0001/char0001/desc0000": {
                    bluez.GATT_DESCRIPTOR: {"UUID": bluez.CCCD_UUID}
                },
            },
        )
        self.assertIsNone(bluez.find_cccd_path(objects, char_path))

    def test_cccd_enabled(self):
        self.assertTrue(bluez.cccd_enabled(b"\x01\x00"))
        self.assertTrue(bluez.cccd_enabled([1, 0]))
        self.assertFalse(bluez.cccd_enabled(b"\x00\x00"))
        self.assertFalse(bluez.cccd_enabled([0, 0]))
        self.assertIsNone(bluez.cccd_enabled(b"\x02\x00"))
        self.assertIsNone(bluez.cccd_enabled(b"\x01"))
        self.assertIsNone(bluez.cccd_enabled(b""))
        self.assertIsNone(bluez.cccd_enabled(None))


if __name__ == "__main__":
    unittest.main()
