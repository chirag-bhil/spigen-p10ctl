import unittest

from p10ctl_lib import bluez

AE01 = "0000ae01-0000-1000-8000-00805f9b34fb"
AE02 = "0000ae02-0000-1000-8000-00805f9b34fb"
BATTERY = "00002a19-0000-1000-8000-00805f9b34fb"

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


def chars(base, *items):
    out = {}
    for index, (uuid, flags) in enumerate(items):
        path = f"{base}/service000{index}/char000{index}"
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
        self.assertFalse(bluez.uuid_matches(AE02, "ae01"))
        self.assertFalse(bluez.uuid_matches("0000180f-0000-1000-8000-00805f9b34fb", "ae01"))

    def test_name_matches(self):
        self.assertTrue(bluez.name_matches({"Name": "Spigen SA-HP P10"}))
        self.assertTrue(bluez.name_matches({"Alias": "SA-HP P10"}))
        self.assertTrue(bluez.name_matches({"Name": "P10"}))
        self.assertFalse(bluez.name_matches({"Name": "Some Other Headphones"}))
        self.assertFalse(bluez.name_matches({}))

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

    def test_discover_prefers_ae01_ae02_and_finds_battery(self):
        objects = tree(
            dev(A2DP),
            chars(
                A2DP,
                ("00000001-0000-1000-8000-00805f9b34fb", ["write"]),
                ("00000002-0000-1000-8000-00805f9b34fb", ["notify"]),
                (AE01, ["write-without-response"]),
                (AE02, ["notify"]),
                (BATTERY, ["read"]),
            ),
        )
        result = bluez.discover_characteristics(objects, A2DP)
        self.assertEqual(result.write_path, f"{A2DP}/service0002/char0002")
        self.assertEqual(result.notify_path, f"{A2DP}/service0003/char0003")
        self.assertEqual(result.battery_path, f"{A2DP}/service0004/char0004")
        self.assertEqual(result.write_candidates[0], result.write_path)
        self.assertEqual(result.notify_candidates[0], result.notify_path)
        self.assertEqual(len(result.write_candidates), 2)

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


if __name__ == "__main__":
    unittest.main()
