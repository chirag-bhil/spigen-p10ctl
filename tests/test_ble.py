"""Tests for the BlueZ D-Bus transport with stubbed dbus/gi modules."""

import contextlib
import io
import os
import sys
import threading
import time
import types
import unittest
from unittest import mock

from p10ctl_lib import bluez

AE01 = bluez.CHAR_WRITE_UUID
AE02 = bluez.CHAR_NOTIFY_UUID
BATTERY_UUID = bluez.CHAR_BATTERY_UUID
ADAPTER = "/org/bluez/hci0"
A2DP = "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF"
BLE = "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF_ble"


class FakeDBusException(Exception):
    def __init__(self, message="", name=None):
        super().__init__(message)
        self._name = name

    def get_dbus_name(self):
        return self._name or str(self).split(":")[0]


class FakeObject:
    def __init__(self, path):
        self.path = path


class FakeBus:
    def __init__(self, objects):
        self.objects = objects
        self.calls = []
        self.connect_errors = {}
        self.discovery_errors = {}
        self.start_notify_errors = {}
        self.acquire_notify = None
        self.descriptor_values = {}
        self.write_return = None
        self.services = {}
        self.connected_override = {}
        self.on_connect = None
        self.on_start_discovery = None
        self.on_write = None
        self.get_hook = None
        self.signal_receivers = []

    def get_object(self, service, path):
        return FakeObject(path)

    def add_signal_receiver(self, *args, **kwargs):
        self.calls.append(("add_signal_receiver",))
        self.signal_receivers.append((args, kwargs))
        return len(self.signal_receivers)

    def remove_signal_receiver(self, token):
        self.calls.append(("remove_signal_receiver", token))

    def find(self, iface=None, path=None, method=None):
        return [
            call
            for call in self.calls
            if (iface is None or call[0] == iface)
            and (path is None or call[1] == path)
            and (method is None or call[2] == method)
        ]


class FakeInterface:
    def __init__(self, bus, obj, iface):
        self.bus = bus
        self.path = str(obj.path)
        self.iface = iface

    def _log(self, method, *args):
        self.bus.calls.append((self.iface, self.path, method, *args))

    def GetManagedObjects(self):
        self._log("GetManagedObjects")
        return dict(self.bus.objects)

    def Get(self, interface, prop):
        self._log("Get", interface, prop)
        if self.bus.get_hook is not None:
            self.bus.get_hook(self.path, interface, prop)
        if interface == bluez.DEVICE and prop == "Connected" and self.path in self.bus.connected_override:
            return self.bus.connected_override[self.path]
        if interface == bluez.DEVICE and prop == "ServicesResolved" and self.path in self.bus.services:
            values = self.bus.services[self.path]
            if isinstance(values, list):
                return values.pop(0) if len(values) > 1 else values[0]
            return values
        try:
            return self.bus.objects[self.path][interface][prop]
        except KeyError as error:
            raise FakeDBusException(
                f"org.freedesktop.DBus.Error.UnknownProperty: {prop}",
                name="org.freedesktop.DBus.Error.UnknownProperty",
            ) from error

    def Connect(self):
        self._log("Connect")
        error = self.bus.connect_errors.get(self.path)
        if error is not None:
            if isinstance(error, Exception):
                raise error
            error()
        if self.bus.on_connect is not None:
            self.bus.on_connect(self.path)

    def Disconnect(self):
        self._log("Disconnect")

    def SetDiscoveryFilter(self, filt):
        self._log("SetDiscoveryFilter", dict(filt))

    def StartDiscovery(self):
        self._log("StartDiscovery")
        error = self.bus.discovery_errors.get(self.path)
        if error is not None:
            raise error
        if self.bus.on_start_discovery is not None:
            self.bus.on_start_discovery()

    def StopDiscovery(self):
        self._log("StopDiscovery")

    def StartNotify(self):
        self._log("StartNotify")
        error = self.bus.start_notify_errors.get(self.path)
        if error is not None:
            if isinstance(error, Exception):
                raise error
            error()

    def AcquireNotify(self, options):
        self._log("AcquireNotify", dict(options))
        hook = self.bus.acquire_notify
        if hook is None:
            raise FakeDBusException(
                "org.bluez.Error.NotSupported: Operation is not supported",
                name="org.bluez.Error.NotSupported",
            )
        if isinstance(hook, Exception):
            raise hook
        if callable(hook):
            return hook(self.path)
        return hook

    def StopNotify(self):
        self._log("StopNotify")

    def WriteValue(self, value, options):
        if self.bus.on_write is not None:
            self.bus.on_write(self.path, bytes(value), dict(options))
        self._log("WriteValue", bytes(value), dict(options))
        return self.bus.write_return

    def ReadValue(self, options):
        self._log("ReadValue", dict(options))
        if self.iface == bluez.GATT_DESCRIPTOR:
            if self.path in self.bus.descriptor_values:
                values = self.bus.descriptor_values[self.path]
                if isinstance(values, list):
                    return values.pop(0) if len(values) > 1 else values[0]
                return values
            try:
                return bytes(
                    self.bus.objects[self.path][bluez.GATT_DESCRIPTOR]["Value"]
                )
            except KeyError as error:
                raise FakeDBusException(
                    "org.freedesktop.DBus.Error.UnknownProperty: Value",
                    name="org.freedesktop.DBus.Error.UnknownProperty",
                ) from error
        return b"\x4d"


_state = {"bus": None}


def _install_stubs():
    dbus = types.ModuleType("dbus")
    dbus.DBusException = FakeDBusException
    dbus.String = type("String", (str,), {})
    dbus.ByteArray = bytes
    dbus.Boolean = bool
    dbus.ObjectPath = str
    dbus.SystemBus = lambda: _state["bus"]
    dbus.Interface = lambda obj, iface: FakeInterface(_state["bus"], obj, iface)

    mainloop = types.ModuleType("dbus.mainloop")
    glib = types.ModuleType("dbus.mainloop.glib")
    glib.DBusGMainLoop = lambda set_as_default=False: None
    mainloop.glib = glib
    dbus.mainloop = mainloop

    gi = types.ModuleType("gi")
    repository = types.ModuleType("gi.repository")

    class FakeMainLoop:
        def run(self):
            pass

        def quit(self):
            pass

    repository.GLib = types.SimpleNamespace(
        MainLoop=FakeMainLoop,
        timeout_add=lambda *args: 1,
        source_remove=lambda *args: None,
    )
    gi.repository = repository

    sys.modules["dbus"] = dbus
    sys.modules["dbus.mainloop"] = mainloop
    sys.modules["dbus.mainloop.glib"] = glib
    sys.modules["gi"] = gi
    sys.modules["gi.repository"] = repository


_install_stubs()
from p10ctl_lib import ble  # noqa: E402  (dbus/gi stubs must be in place first)


def tearDownModule():
    for name in (
        "p10ctl_lib.ble",
        "dbus",
        "dbus.mainloop",
        "dbus.mainloop.glib",
        "gi",
        "gi.repository",
    ):
        sys.modules.pop(name, None)
    _state["bus"] = None


def device(path, connected=True, resolved=True, name="Spigen SA-HP P10", address="AA:BB:CC:DD:EE:FF"):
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


SERVICE_RCSP_UUID = bluez.SERVICE_RCSP_UUID
SERVICE_JIELI_UUID = bluez.SERVICE_JIELI_UUID
RCSP_WRITE = bluez.CHAR_RCSP_WRITE_UUID
RCSP_NOTIFY = bluez.CHAR_RCSP_NOTIFY_UUID


def _default_service_uuid(uuid):
    if uuid in (AE01, AE02):
        return SERVICE_JIELI_UUID
    if uuid in (RCSP_WRITE, RCSP_NOTIFY):
        return SERVICE_RCSP_UUID
    if uuid == BATTERY_UUID:
        return "0000180f-0000-1000-8000-00805f9b34fb"
    return SERVICE_JIELI_UUID


def characteristic(base, index, uuid, flags, service_uuid=None):
    if service_uuid is None:
        service_uuid = _default_service_uuid(uuid)
    service_path = f"{base}/service000{index}"
    path = f"{service_path}/char000{index}"
    return {
        service_path: {bluez.SERVICE: {"UUID": service_uuid}},
        path: {bluez.CHARACTERISTIC: {"UUID": uuid, "Flags": list(flags)}},
    }


def cccd(char_path, value=b"\x01\x00", name="desc0000"):
    return {
        f"{char_path}/{name}": {
            bluez.GATT_DESCRIPTOR: {
                "UUID": bluez.CCCD_UUID,
                "Value": list(value),
            }
        }
    }


def tlv(tag, value):
    return bytes((len(value) + 1, tag)) + value


def response_frame(opcode, payload=b"", sequence=1, status=0):
    body = bytes((status, sequence)) + payload
    return (
        ble.protocol.FRAME_START
        + bytes((0x00, opcode))
        + len(body).to_bytes(2, "big")
        + body
        + ble.protocol.FRAME_END
    )


def tree(*parts):
    objects = {ADAPTER: {bluez.ADAPTER: {"Powered": True}}}
    for part in parts:
        objects.update(part)
    return objects


class TestBleOpen(unittest.TestCase):
    def _add(self, *parts):
        for part in parts:
            self.objects.update(part)

    def setUp(self):
        self.objects = tree()
        self.bus = FakeBus(self.objects)
        _state["bus"] = self.bus
        self.sleep_patch = mock.patch.object(ble.time, "sleep", return_value=None)
        self.sleep_mock = self.sleep_patch.start()
        ble.SERVICES_TIMEOUT = 0.5
        ble.SCAN_TIMEOUT = 0.25
        ble.POLL_INTERVAL = 0.05

    def tearDown(self):
        self.sleep_patch.stop()
        _state["bus"] = None
        ble.SERVICES_TIMEOUT = 15.0
        ble.SCAN_TIMEOUT = 10.0
        ble.POLL_INTERVAL = 0.25

    def test_connected_device_still_calls_connect_and_polls_services(self):
        self._add(
            device(A2DP, connected=True, resolved=False),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
            characteristic(A2DP, 2, BATTERY_UUID, ["read"]),
        )
        self.bus.services[A2DP] = [False, False, True]
        err = io.StringIO()
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(err):
            dev.open()
        try:
            self.assertEqual(self.bus.find(bluez.DEVICE, A2DP, "Connect"), [(bluez.DEVICE, A2DP, "Connect")])
            self.assertGreaterEqual(len(self.bus.find(bluez.PROPERTIES, A2DP, "Get")), 3)
            self.assertEqual(dev.write_path, f"{A2DP}/service0000/char0000")
            self.assertEqual(dev.notify_path, f"{A2DP}/service0001/char0001")
            self.assertEqual(dev.battery_path, f"{A2DP}/service0002/char0002")
            self.assertEqual(self.bus.find(bluez.CHARACTERISTIC, dev.notify_path, "StartNotify"),
                             [(bluez.CHARACTERISTIC, dev.notify_path, "StartNotify")])
            self.assertFalse(dev._connected_by_us)
            self.assertIn("Connect() succeeded", err.getvalue())
            self.assertIn("ServicesResolved=True", err.getvalue())
        finally:
            dev.close()
        self.assertEqual(self.bus.find(bluez.DEVICE, A2DP, "Disconnect"), [])

    def test_already_connected_dbus_error_is_ignored(self):
        self._add(
            device(A2DP, connected=True),
            characteristic(A2DP, 0, AE01, ["write"]),
        )
        self.bus.connect_errors[A2DP] = FakeDBusException(
            "org.bluez.Error.AlreadyConnected: already connected",
            name="org.bluez.Error.AlreadyConnected",
        )
        err = io.StringIO()
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(err):
            dev.open()
        try:
            self.assertEqual(len(self.bus.find(bluez.DEVICE, A2DP, "Connect")), 1)
            self.assertEqual(dev.write_path, f"{A2DP}/service0000/char0000")
            self.assertFalse(dev._connected_by_us)
        finally:
            dev.close()
        self.assertIn("AlreadyConnected", err.getvalue())

    def test_services_never_resolve_failure_with_debug_report(self):
        self._add(
            device(A2DP, connected=True, resolved=False),
            characteristic(A2DP, 0, AE01, ["write", "notify"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        self.bus.services[A2DP] = [False]
        err = io.StringIO()
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(err):
            with self.assertRaises(ble.BleError):
                dev.open()
        report = err.getvalue()
        self.assertIn(A2DP, report)
        self.assertIn("ServicesResolved=False", report)
        self.assertIn(AE01, report)
        self.assertIn("write", report)
        self.assertIn(AE02, report)
        self.assertIn("notify", report)
        self.assertEqual(len(self.bus.find(bluez.ADAPTER, ADAPTER, "StartDiscovery")), 1)
        self.assertEqual(len(self.bus.find(bluez.ADAPTER, ADAPTER, "StopDiscovery")), 1)

    def test_services_never_resolve_without_debug_is_quiet(self):
        self._add(device(A2DP, connected=True, resolved=False))
        err = io.StringIO()
        dev = ble.Device()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(ble.BleError):
                dev.open()
        self.assertEqual(err.getvalue(), "")

    def test_le_scan_reveals_second_device_with_write_char(self):
        self._add(
            device(A2DP, connected=True),
            characteristic(A2DP, 0, "0000180f-0000-1000-8000-00805f9b34fb", ["read"]),
        )

        def reveal_ble_device():
            self._add(
                device(BLE, connected=False),
                characteristic(BLE, 0, AE01, ["write"]),
                characteristic(BLE, 1, AE02, ["notify"]),
            )

        self.bus.on_start_discovery = reveal_ble_device
        err = io.StringIO()
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(err):
            dev.open()
        self.assertEqual(dev.device_path, BLE)
        self.assertEqual(dev.write_path, f"{BLE}/service0000/char0000")
        self.assertEqual(dev.notify_path, f"{BLE}/service0001/char0001")
        self.assertEqual(
            self.bus.find(bluez.ADAPTER, ADAPTER, "SetDiscoveryFilter"),
            [(bluez.ADAPTER, ADAPTER, "SetDiscoveryFilter", {"Transport": "le"})],
        )
        self.assertEqual(len(self.bus.find(bluez.ADAPTER, ADAPTER, "StartDiscovery")), 1)
        self.assertEqual(len(self.bus.find(bluez.ADAPTER, ADAPTER, "StopDiscovery")), 1)
        self.assertTrue(self.bus.find(bluez.DEVICE, A2DP, "Connect"))
        self.assertTrue(self.bus.find(bluez.DEVICE, BLE, "Connect"))
        self.assertIn("LE scan", err.getvalue())
        self.assertIn(BLE, err.getvalue())

    def test_le_scan_retries_previously_attempted_same_path(self):
        self._add(device(A2DP, connected=True))
        self.bus.on_start_discovery = lambda: self._add(
            characteristic(A2DP, 0, AE01, ["write"])
        )
        dev = ble.Device()
        dev.open()
        try:
            self.assertEqual(dev.device_path, A2DP)
            self.assertEqual(dev.write_path, f"{A2DP}/service0000/char0000")
            self.assertEqual(len(self.bus.find(bluez.DEVICE, A2DP, "Connect")), 2)
            self.assertEqual(len(self.bus.find(bluez.ADAPTER, ADAPTER, "StopDiscovery")), 1)
        finally:
            dev.close()
        self.assertFalse(dev._connected_by_us)
        self.assertEqual(self.bus.find(bluez.DEVICE, A2DP, "Disconnect"), [])

    def test_connect_error_other_than_already_connected_fails_candidate(self):
        self._add(
            device(A2DP, connected=True),
            device(BLE, connected=False),
            characteristic(BLE, 0, AE01, ["write"]),
        )
        self.bus.connect_errors[A2DP] = FakeDBusException(
            "org.bluez.Error.Failed: no reply", name="org.bluez.Error.Failed"
        )
        dev = ble.Device()
        dev.open()
        try:
            self.assertEqual(dev.device_path, BLE)
            self.assertEqual(dev.write_path, f"{BLE}/service0000/char0000")
        finally:
            dev.close()
        self.assertEqual(self.bus.find(bluez.DEVICE, A2DP, "Disconnect"), [])
        self.assertEqual(len(self.bus.find(bluez.DEVICE, BLE, "Disconnect")), 1)

    def test_no_matching_device(self):
        self._add(
            device(A2DP, name="JBL Speaker"),
        )
        err = io.StringIO()
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(err):
            with self.assertRaises(ble.BleError) as raised:
                dev.open()
        self.assertIn("no Spigen SA-HP P10 found", str(raised.exception))
        self.assertIn("no Device1 matched", err.getvalue())

    def test_debug_report_lists_unmatched_devices(self):
        self._add(
            device(A2DP, name="JBL Speaker", address="11:22:33:44:55:66"),
        )
        err = io.StringIO()
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(err):
            with self.assertRaises(ble.BleError) as raised:
                dev.open()
        report = err.getvalue()
        self.assertIn("no Spigen SA-HP P10 found", str(raised.exception))
        self.assertIn("no Device1 matched", report)
        self.assertIn("Device1 objects present:", report)
        self.assertIn(A2DP, report)
        self.assertIn("JBL Speaker", report)
        self.assertIn("11:22:33:44:55:66", report)
        self.assertIn("Connected=True", report)
        self.assertIn("ServicesResolved=True", report)

    def test_debug_report_property_query_error_does_not_mask_ble_error(self):
        self._add(
            device(A2DP, connected=True, resolved=False),
            characteristic(A2DP, 0, AE01, ["write", "notify"]),
        )
        self.bus.services[A2DP] = [False]

        def break_property_queries():
            def raise_error(path, interface, prop):
                raise FakeDBusException(
                    "org.freedesktop.DBus.Error.Failed: property query broken",
                    name="org.freedesktop.DBus.Error.Failed",
                )

            self.bus.get_hook = raise_error

        self.bus.on_start_discovery = break_property_queries
        err = io.StringIO()
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(err):
            with self.assertRaises(ble.BleError) as raised:
                dev.open()
        self.assertIn("RCSP write characteristic (ae01) was not found", str(raised.exception))
        report = err.getvalue()
        self.assertIn(A2DP, report)
        self.assertIn("property query failed", report)
        self.assertIn(AE01, report)
        self.assertIn("write", report)
        self.assertNotIn("property query broken", str(raised.exception))

    def test_debug_report_dbus_interface_error_does_not_raise(self):
        self._add(
            device(A2DP, connected=True),
            characteristic(A2DP, 0, AE01, ["write"]),
        )
        dev = ble.Device(debug=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(
            ble.dbus, "Interface", side_effect=RuntimeError("interface broken")
        ):
            dev._print_debug_report(self.objects)
        report = err.getvalue()
        self.assertIn(A2DP, report)
        self.assertIn("property query failed", report)
        self.assertIn(AE01, report)

    def test_disconnected_device_is_disconnected_on_close(self):
        self._add(
            device(A2DP, connected=False),
            characteristic(A2DP, 0, AE01, ["write"]),
        )
        dev = ble.Device()
        dev.open()
        self.assertTrue(dev._connected_by_us)
        dev.close()
        self.assertEqual(len(self.bus.find(bluez.DEVICE, A2DP, "Disconnect")), 1)

    def test_debug_output_includes_gatt_tree_and_chosen_characteristics(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        err = io.StringIO()
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(err):
            dev.open()
        try:
            report = err.getvalue()
            self.assertIn(f"GATT tree under {A2DP}:", report)
            self.assertIn(
                f"  service {A2DP}/service0000: UUID={SERVICE_JIELI_UUID}", report
            )
            self.assertIn(
                f"    characteristic {A2DP}/service0000/char0000: UUID={AE01} "
                "Flags=['write']",
                report,
            )
            self.assertIn(f"write characteristic {dev.write_path}", report)
            self.assertIn(f"notify characteristic {dev.notify_path}", report)
        finally:
            dev.close()

    def test_debug_output_reports_notify_none(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
        )
        err = io.StringIO()
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(err):
            dev.open()
        try:
            self.assertIn("notify characteristic none", err.getvalue())
        finally:
            dev.close()

    def test_debug_gatt_tree_marks_orphan_characteristic(self):
        orphan_path = f"{A2DP}/service0009/char0009"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            {orphan_path: {bluez.CHARACTERISTIC: {"UUID": AE02, "Flags": ["notify"]}}},
        )
        err = io.StringIO()
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(err):
            dev._debug_gatt_tree(self.objects, A2DP)
        report = err.getvalue()
        self.assertIn(
            f"  characteristic {orphan_path}: UUID={AE02} Flags=['notify'] "
            "(no GattService1 object)",
            report,
        )

    def test_app_endpoint_chosen_before_classic(self):
        app = "/org/bluez/hci0/dev_22_22_22_22_22_22"
        self._add(
            device(
                A2DP,
                connected=True,
                name="Spigen SA-HP P10",
                address="AA:BB:CC:DD:EE:FF",
            ),
            device(
                app,
                connected=False,
                name="SA-HP P10-APP",
                address="11:22:33:44:55:66",
            ),
            characteristic(app, 0, RCSP_WRITE, ["write"]),
            characteristic(app, 1, RCSP_NOTIFY, ["notify"]),
        )
        dev = ble.Device()
        dev.open()
        try:
            self.assertEqual(dev.device_path, app)
            self.assertEqual(dev.write_path, f"{app}/service0000/char0000")
            self.assertEqual(
                len(self.bus.find(bluez.DEVICE, app, "Connect")), 1
            )
            self.assertEqual(self.bus.find(bluez.DEVICE, A2DP, "Connect"), [])
        finally:
            dev.close()

    def test_address_filters_app_and_classic(self):
        app = "/org/bluez/hci0/dev_22_22_22_22_22_22"
        self._add(
            device(
                A2DP,
                connected=True,
                name="Spigen SA-HP P10",
                address="AA:BB:CC:DD:EE:FF",
            ),
            device(
                app,
                connected=False,
                name="SA-HP P10-APP",
                address="11:22:33:44:55:66",
            ),
            characteristic(app, 0, RCSP_WRITE, ["write"]),
            characteristic(app, 1, RCSP_NOTIFY, ["notify"]),
        )
        dev = ble.Device(address="11:22:33:44:55:66")
        dev.open()
        try:
            self.assertEqual(dev.device_path, app)
            self.assertTrue(self.bus.find(bluez.DEVICE, app, "Connect"))
        finally:
            dev.close()
        self.bus.calls.clear()
        classic = ble.Device(address="AA:BB:CC:DD:EE:FF")
        with self.assertRaises(ble.BleError):
            classic.open()
        self.assertEqual(self.bus.find(bluez.DEVICE, app, "Connect"), [])
        self.assertTrue(self.bus.find(bluez.DEVICE, A2DP, "Connect"))

    def test_debug_logs_bearer_state(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
        )
        self.objects[A2DP][bluez.BEARER_LE] = {
            "Connected": False,
            "Path": "/org/bluez/hci0",
        }
        err = io.StringIO()
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(err):
            dev.open()
        try:
            report = err.getvalue()
            self.assertIn(f"{A2DP}: {bluez.BEARER_LE} ", report)
            self.assertIn("Connected", report)
        finally:
            dev.close()

    def test_write_refuses_forbidden_frames_with_no_dbus_calls(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
        )
        dev = ble.Device()
        dev.open()
        try:
            self.bus.calls.clear()
            forbidden = [
                ble.protocol.pack_rcsp(0xE1, b"", 1),
                ble.protocol.pack_rcsp(0xC5, b"\x01", 1),
                ble.protocol.pack_rcsp(0xE7, b"", 1),
                ble.protocol.pack_rcsp(0x06, b"", 1),
                ble.protocol.pack_rcsp(0x01, b"", 1),
                ble.protocol.pack_rcsp(0x30, b"", 1),
                b"arbitrary bytes",
                ble.protocol.encode_gaming(True)[:-2],
            ]
            for packet in forbidden:
                with self.subTest(packet=packet.hex()):
                    with self.assertRaises(ble.BleError):
                        dev._write(packet)
                    self.assertEqual(self.bus.calls, [])
        finally:
            dev.close()

    def test_write_sends_documented_frames_with_request_type(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            self.sleep_mock.reset_mock()
            frames = [
                ble.protocol.encode_adv_info_request(1),
                ble.protocol.encode_gaming(True, 1),
                ble.protocol.encode_gaming(False, 1),
                ble.protocol.encode_anc("deep", 1),
            ]
            for frame in frames:
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    dev._write(frame)
                self.assertIn(
                    f"write: path={dev.write_path} type=request hex={frame.hex()}",
                    err.getvalue(),
                )
            calls = self.bus.find(bluez.CHARACTERISTIC, dev.write_path, "WriteValue")
            self.assertEqual(len(calls), len(frames))
            self.assertEqual([call[3] for call in calls], frames)
        finally:
            dev.close()

    def test_write_logs_writevalue_return(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            self.bus.write_return = "ok"
            frame = ble.protocol.encode_gaming(True, 1)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                dev._write(frame)
            self.assertIn("write: WriteValue returned 'ok'", err.getvalue())
        finally:
            dev.close()

    def test_write_uses_command_type_for_write_without_response(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write-without-response"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            frame = ble.protocol.encode_gaming(True, 1)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                dev._write(frame)
            self.assertIn(
                f"write: path={dev.write_path} type=command hex={frame.hex()}",
                err.getvalue(),
            )
            calls = self.bus.find(bluez.CHARACTERISTIC, dev.write_path, "WriteValue")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][4], {"type": "command"})
        finally:
            dev.close()

    def test_write_rate_limit(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
        )
        dev = ble.Device()
        dev.open()
        try:
            self.sleep_mock.reset_mock()
            dev._write(ble.protocol.encode_gaming(True, 1))
            dev._write(ble.protocol.encode_gaming(False, 2))
            self.assertTrue(self.sleep_mock.called)
            self.assertGreaterEqual(self.sleep_mock.call_args[0][0], 0.049)
        finally:
            dev.close()

    def test_write_serializes_and_holds_lock_during_dbus_write(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
        )
        dev = ble.Device()
        dev.open()
        try:
            entered = threading.Event()
            release = threading.Event()
            lock_held = []
            errors = []

            def on_write(path, value, options):
                acquired = dev._write_lock.acquire(blocking=False)
                lock_held.append(not acquired)
                if acquired:
                    dev._write_lock.release()
                entered.set()
                release.wait(2)

            self.bus.on_write = on_write

            def first():
                try:
                    dev._write(ble.protocol.encode_gaming(True, 1))
                except Exception as error:  # pragma: no cover - diagnostic
                    errors.append(error)

            finished_second = threading.Event()

            def second():
                try:
                    dev._write(ble.protocol.encode_gaming(False, 2))
                except Exception as error:  # pragma: no cover - diagnostic
                    errors.append(error)
                finally:
                    finished_second.set()

            t1 = threading.Thread(target=first)
            t1.start()
            self.assertTrue(entered.wait(2))
            self.assertEqual(lock_held, [True])
            t2 = threading.Thread(target=second)
            t2.start()
            self.assertFalse(finished_second.wait(0.1))
            calls = self.bus.find(bluez.CHARACTERISTIC, dev.write_path, "WriteValue")
            self.assertEqual(calls, [])
            release.set()
            t1.join(2)
            t2.join(2)
            self.assertFalse(t1.is_alive())
            self.assertFalse(t2.is_alive())
            self.assertEqual(errors, [])
            calls = self.bus.find(bluez.CHARACTERISTIC, dev.write_path, "WriteValue")
            self.assertEqual(len(calls), 2)
        finally:
            dev.close()

    def test_write_with_no_write_path_refuses_without_dbus_call(self):
        dev = ble.Device()
        dev.bus = self.bus
        dev.write_flags = ("write",)
        self.bus.calls.clear()
        with self.assertRaises(ble.BleError):
            dev._write(ble.protocol.encode_gaming(True, 1))
        self.assertEqual(self.bus.calls, [])

    def test_battery_and_hardware_matchers(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device()
        dev.open()
        try:
            captured = {}

            def fake_query(
                packet, matcher, timeout=None, follow_up=None, collect_all=False
            ):
                captured["packet"] = packet
                captured["matcher"] = matcher
                captured["follow_up"] = follow_up
                captured["collect_all"] = collect_all
                return [] if collect_all else None

            with mock.patch.object(dev, "_query", side_effect=fake_query):
                dev.battery()
            self.assertTrue(captured["collect_all"])
            self.assertEqual(
                captured["packet"],
                ble.protocol.encode_target_info_request(1),
            )
            self.assertEqual(
                captured["packet"],
                bytes.fromhex("FEDCBAC003000601FFFFFFFF00EF"),
            )
            self.assertEqual(
                captured["follow_up"],
                ble.protocol.encode_adv_info_request(2),
            )
            self.assertEqual(
                captured["follow_up"],
                bytes.fromhex("FEDCBAC0C1000502FFFFFFFFEF"),
            )
            matcher = captured["matcher"]
            adv = matcher(bytes.fromhex("FEDCBA00C100050001020049EF"))
            self.assertEqual(adv[0], "adv")
            self.assertIsInstance(adv[1], ble.protocol.AdvInfo)
            self.assertEqual(adv[1].battery_level, 73)
            self.assertFalse(adv[1].charging)
            target = matcher(bytes.fromhex("FEDCBA000300050001020149EF"))
            self.assertEqual(target, ("target", 73))
            self.assertIsNone(
                matcher(bytes.fromhex("FEDCBAC0C1000401020049EF"))
            )
            self.assertIsNone(
                matcher(bytes.fromhex("FEDCBA00C000050001020049EF"))
            )
            self.assertIsNone(
                matcher(bytes.fromhex("FEDCBA00C100050101020049EF"))
            )

            captured.clear()
            with mock.patch.object(dev, "_query", side_effect=fake_query):
                info = dev.hardware()
            self.assertIsInstance(info, ble.protocol.AdvInfo)
            self.assertFalse(captured["collect_all"])
            self.assertIsNone(captured["follow_up"])
            self.assertEqual(
                captured["packet"],
                ble.protocol.encode_adv_info_request(3),
            )
            self.assertEqual(
                captured["packet"],
                bytes.fromhex("FEDCBAC0C1000503FFFFFFFFEF"),
            )
            matcher = captured["matcher"]
            info = matcher(bytes.fromhex("FEDCBA00C1000500010200C9EF"))
            self.assertEqual(info.battery_level, 73)
            self.assertTrue(info.charging)
            self.assertIsNone(
                matcher(bytes.fromhex("FEDCBAC0C1000401020049EF"))
            )
            self.assertIsNone(
                matcher(bytes.fromhex("FEDCBA00C000050001020049EF"))
            )
            self.assertIsNone(
                matcher(bytes.fromhex("FEDCBA00C100050101020049EF"))
            )
            self.assertIsNone(
                matcher(bytes.fromhex("FEDCBA000300050001020149EF"))
            )
        finally:
            dev.close()

    def test_notification_debug_and_pending_match(self):
        notify_path = f"{A2DP}/service0001/char0001"
        other_path = f"{A2DP}/service0000/char0000"
        dev = ble.Device(debug=True)
        dev.notify_path = notify_path
        loop = mock.Mock()
        dev._loop = loop
        response = bytes.fromhex("FEDCBA00C100050001020049EF")
        dev._pending = (ble.protocol.parse_battery, None)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            dev._on_properties_changed(
                bluez.CHARACTERISTIC, {"Value": b"\x01\x02"}, [], path=other_path
            )
            dev._on_properties_changed(
                bluez.CHARACTERISTIC, {"Value": response}, [], path=notify_path
            )
        report = err.getvalue()
        self.assertIn(f"notification: {notify_path} hex={response.hex()}", report)
        self.assertIn(f"notification: {other_path} hex=0102", report)
        self.assertEqual(dev._pending[1], 73)
        self.assertTrue(loop.quit.called)

    def test_notification_ignores_command_layout_and_wrong_opcode(self):
        notify_path = f"{A2DP}/service0001/char0001"
        dev = ble.Device(debug=True)
        dev.notify_path = notify_path
        loop = mock.Mock()
        dev._loop = loop
        dev._pending = (ble.protocol.parse_battery, None)
        rejected = [
            # 0xC1 command layout, not a response
            bytes.fromhex("FEDCBAC0C1000401020049EF"),
            # response with the wrong opcode
            bytes.fromhex("FEDCBA00C000050001020049EF"),
            # response with nonzero status
            bytes.fromhex("FEDCBA00C100050101020049EF"),
        ]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for data in rejected:
                dev._on_properties_changed(
                    bluez.CHARACTERISTIC, {"Value": data}, [], path=notify_path
                )
        self.assertIsNone(dev._pending[1])
        self.assertFalse(loop.quit.called)
        self.assertIn(
            f"notification: {notify_path} hex={rejected[1].hex()}",
            err.getvalue(),
        )

    def test_queries_write_0xc1_all_types_request(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            self.bus.calls.clear()
            self.sleep_mock.reset_mock()
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                dev.battery()
            report = err.getvalue()
            self.assertIn("query: attempt 1/2, waiting up to 7.0s", report)
            self.assertIn("query: attempt 2/2, waiting up to 7.0s", report)
            self.assertIn(
                "query: no matching notification before timeout", report
            )
            self.assertTrue(
                any(
                    call == mock.call(ble.FOLLOW_UP_DELAY)
                    for call in self.sleep_mock.call_args_list
                )
            )
            calls = self.bus.find(
                bluez.CHARACTERISTIC, dev.write_path, "WriteValue"
            )
            self.assertEqual(len(calls), 4)
            self.assertEqual(
                calls[0][3],
                bytes.fromhex("FEDCBAC003000601FFFFFFFF00EF"),
            )
            self.assertEqual(
                calls[1][3],
                bytes.fromhex("FEDCBAC0C1000502FFFFFFFFEF"),
            )
            self.assertEqual(
                calls[2][3],
                ble.protocol.encode_target_info_request(3),
            )
            self.assertEqual(
                calls[3][3],
                ble.protocol.encode_adv_info_request(4),
            )
            with contextlib.redirect_stderr(io.StringIO()):
                info = dev.hardware()
            self.assertIsInstance(info, ble.protocol.AdvInfo)
            calls = self.bus.find(
                bluez.CHARACTERISTIC, dev.write_path, "WriteValue"
            )
            self.assertEqual(len(calls), 6)
            self.assertEqual(
                calls[4][3],
                ble.protocol.encode_adv_info_request(5),
            )
            self.assertEqual(calls[4][3], calls[5][3])
        finally:
            dev.close()

    def test_battery_without_notify_writes_only_under_debug(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
        )
        dev_debug = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev_debug.open()
        try:
            self.bus.calls.clear()
            with contextlib.redirect_stderr(io.StringIO()):
                dev_debug.battery()
            calls = self.bus.find(
                bluez.CHARACTERISTIC, dev_debug.write_path, "WriteValue"
            )
            self.assertEqual(len(calls), 4)
            self.assertEqual(
                calls[0][3],
                ble.protocol.encode_target_info_request(1),
            )
            self.assertEqual(
                calls[1][3],
                ble.protocol.encode_adv_info_request(2),
            )
            self.assertEqual(
                calls[2][3],
                ble.protocol.encode_target_info_request(3),
            )
            self.assertEqual(
                calls[3][3],
                ble.protocol.encode_adv_info_request(4),
            )
        finally:
            dev_debug.close()

        self.bus.calls.clear()
        dev_quiet = ble.Device(debug=False)
        dev_quiet.open()
        try:
            self.bus.calls.clear()
            dev_quiet.battery()
            self.assertEqual(
                self.bus.find(
                    bluez.CHARACTERISTIC, dev_quiet.write_path, "WriteValue"
                ),
                [],
            )
        finally:
            dev_quiet.close()

    def test_battery_collects_0xc1_after_0x03_reply(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            target_reply = response_frame(
                ble.protocol.OPCODE_GET_TARGET_INFO,
                tlv(0, b"\x14") + tlv(1, b"\x00\x00\x00\x01"),
            )
            adv_reply = bytes.fromhex(
                "FEDCBA00C1000E000102005A050150313000020502EF"
            )
            writes = []

            def on_write(path, value, options):
                writes.append(value)
                if len(writes) == 1:
                    reply = target_reply
                elif len(writes) == 2:
                    reply = adv_reply
                else:
                    return
                dev._on_properties_changed(
                    bluez.CHARACTERISTIC,
                    {"Value": reply},
                    [],
                    path=notify_path,
                )

            self.bus.on_write = on_write
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                result = dev.battery()
            report = err.getvalue()
            self.assertEqual(result, 90)
            self.assertEqual(len(writes), 2)
            self.assertIn(
                f"notification: {notify_path} hex={target_reply.hex()}",
                report,
            )
            self.assertIn(
                f"notification: {notify_path} hex={adv_reply.hex()}",
                report,
            )
            self.assertIn(
                "battery: 0x03 reply parsed battery=0 "
                "(not a battery source, ignored)",
                report,
            )
            self.assertIn(
                "battery: 0xC1 reply battery=90 charging=False "
                "name='P10' language=None gaming=True",
                report,
            )
        finally:
            dev.close()

    def test_battery_0x03_reply_only_is_ignored(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            target_reply = response_frame(
                ble.protocol.OPCODE_GET_TARGET_INFO,
                tlv(0, b"\x14") + tlv(1, b"\x00\x00\x00\x01"),
            )
            writes = []

            def on_write(path, value, options):
                writes.append(value)
                if len(writes) == 1:
                    dev._on_properties_changed(
                        bluez.CHARACTERISTIC,
                        {"Value": target_reply},
                        [],
                        path=notify_path,
                    )

            self.bus.on_write = on_write
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                result = dev.battery()
            report = err.getvalue()
            self.assertIsNone(result)
            self.assertIn(
                "battery: 0x03 reply parsed battery=0 "
                "(not a battery source, ignored)",
                report,
            )
            self.assertNotIn("battery: 0xC1 reply", report)
        finally:
            dev.close()

    def test_battery_collect_all_retries_only_when_nothing_collected(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                result = dev.battery()
            report = err.getvalue()
            self.assertIsNone(result)
            self.assertIn("query: attempt 1/2", report)
            self.assertIn("query: attempt 2/2", report)
            self.assertIn(
                "query: no matching notification before timeout", report
            )
            calls = self.bus.find(
                bluez.CHARACTERISTIC, dev.write_path, "WriteValue"
            )
            self.assertEqual(len(calls), 4)
            self.assertEqual(
                [call[3] for call in calls],
                [
                    ble.protocol.encode_target_info_request(1),
                    ble.protocol.encode_adv_info_request(2),
                    ble.protocol.encode_target_info_request(3),
                    ble.protocol.encode_adv_info_request(4),
                ],
            )
        finally:
            dev.close()

    def test_start_notify_logs_and_enabled_cccd_skips_acquire(self):
        notify_path = f"{A2DP}/service0001/char0001"
        cccd_path = f"{notify_path}/desc0000"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
            cccd(notify_path, b"\x01\x00"),
        )
        dev = ble.Device(debug=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            dev.open()
        try:
            report = err.getvalue()
            self.assertIn("notify: StartNotify() -> None", report)
            self.assertIn(
                f"notify: CCCD {cccd_path} = 01 00 (enabled)",
                report,
            )
            self.assertEqual(
                self.bus.find(bluez.GATT_DESCRIPTOR, cccd_path, "ReadValue"),
                [
                    (
                        bluez.GATT_DESCRIPTOR,
                        cccd_path,
                        "ReadValue",
                        {},
                    )
                ],
            )
            self.assertEqual(
                self.bus.find(bluez.CHARACTERISTIC, notify_path, "AcquireNotify"),
                [],
            )
            self.sleep_mock.assert_any_call(ble.NOTIFY_SETTLE)
        finally:
            dev.close()

    def test_already_notifying_is_subscribed_and_skips_acquire(self):
        notify_path = f"{A2DP}/service0001/char0001"
        cccd_path = f"{notify_path}/desc0000"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
            cccd(notify_path, b"\x01\x00"),
        )
        self.bus.start_notify_errors[notify_path] = FakeDBusException(
            "org.bluez.Error.AlreadyNotifying: Operation already in progress",
            name="org.bluez.Error.AlreadyNotifying",
        )
        dev = ble.Device(debug=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            dev.open()
        try:
            report = err.getvalue()
            self.assertIn("notify: StartNotify() AlreadyNotifying", report)
            self.assertIn(
                f"notify: CCCD {cccd_path} = 01 00 (enabled)",
                report,
            )
            self.assertEqual(
                len(
                    self.bus.find(
                        bluez.GATT_DESCRIPTOR, cccd_path, "ReadValue"
                    )
                ),
                1,
            )
            self.assertEqual(
                self.bus.find(bluez.CHARACTERISTIC, notify_path, "AcquireNotify"),
                [],
            )
        finally:
            dev.close()

    def test_disabled_cccd_still_subscribed_via_start_notify(self):
        notify_path = f"{A2DP}/service0001/char0001"
        cccd_path = f"{notify_path}/desc0000"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
            cccd(notify_path, b"\x00\x00"),
        )
        dev = ble.Device(debug=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            dev.open()
        try:
            report = err.getvalue()
            self.assertIn(
                f"notify: CCCD {cccd_path} = 00 00 (DISABLED)",
                report,
            )
            self.assertIn(
                "notify: subscription active via StartNotify", report
            )
            self.assertEqual(
                self.bus.find(bluez.CHARACTERISTIC, notify_path, "AcquireNotify"),
                [],
            )
            self.assertNotIn("notify: no subscription", report)
        finally:
            dev.close()

    def test_missing_cccd_with_start_notify_success(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            dev.open()
        try:
            report = err.getvalue()
            self.assertIn(f"notify: CCCD not found for {notify_path}", report)
            self.assertIn(
                "notify: subscription active via StartNotify", report
            )
            self.assertEqual(
                self.bus.find(bluez.CHARACTERISTIC, notify_path, "AcquireNotify"),
                [],
            )
            self.assertNotIn("notify: no subscription", report)
        finally:
            dev.close()

    def test_start_notify_and_acquire_both_fail(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        self.bus.start_notify_errors[notify_path] = FakeDBusException(
            "org.bluez.Error.NotSupported: Operation is not supported",
            name="org.bluez.Error.NotSupported",
        )
        dev = ble.Device(debug=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            dev.open()
        try:
            report = err.getvalue()
            self.assertIn("notify: AcquireNotify failed:", report)
            self.assertIn(
                "notify: no subscription (StartNotify and AcquireNotify both failed)",
                report,
            )
        finally:
            dev.close()

    def test_cccd_poll_waits_for_enabled(self):
        notify_path = f"{A2DP}/service0001/char0001"
        cccd_path = f"{notify_path}/desc0000"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
            cccd(notify_path, b"\x01\x00"),
        )
        self.bus.descriptor_values[cccd_path] = [
            b"\x00\x00",
            b"\x00\x00",
            b"\x01\x00",
        ]
        dev = ble.Device(debug=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            dev.open()
        try:
            report = err.getvalue()
            self.assertIn(
                f"notify: CCCD {cccd_path} = 01 00 (enabled)",
                report,
            )
            self.assertEqual(
                len(
                    self.bus.find(
                        bluez.GATT_DESCRIPTOR, cccd_path, "ReadValue"
                    )
                ),
                3,
            )
            poll_calls = [
                call
                for call in self.sleep_mock.call_args_list
                if call == mock.call(ble.CCCD_POLL_INTERVAL)
            ]
            self.assertGreaterEqual(len(poll_calls), 2)
            self.sleep_mock.assert_any_call(ble.NOTIFY_SETTLE)
        finally:
            dev.close()

    def test_acquire_notify_inprogress_means_subscribed(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        self.bus.start_notify_errors[notify_path] = FakeDBusException(
            "org.bluez.Error.NotSupported: Operation is not supported",
            name="org.bluez.Error.NotSupported",
        )
        self.bus.acquire_notify = FakeDBusException(
            "org.bluez.Error.InProgress: In Progress",
            name="org.bluez.Error.InProgress",
        )
        dev = ble.Device(debug=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            dev.open()
        try:
            report = err.getvalue()
            self.assertIn("notify: AcquireNotify InProgress", report)
            self.assertNotIn("notify: no subscription", report)
            self.sleep_mock.assert_any_call(ble.NOTIFY_SETTLE)
        finally:
            dev.close()

    def test_mtu_is_logged(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        self.objects[notify_path][bluez.CHARACTERISTIC]["MTU"] = 23
        dev = ble.Device(debug=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            dev.open()
        try:
            report = err.getvalue()
            self.assertIn(f"notify: MTU {notify_path} = 23", report)
            self.assertIn("small:", report)
        finally:
            dev.close()

        self.objects = tree(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        self.bus = FakeBus(self.objects)
        self.objects[notify_path][bluez.CHARACTERISTIC]["MTU"] = 247
        _state["bus"] = self.bus
        dev = ble.Device(debug=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            dev.open()
        try:
            report = err.getvalue()
            self.assertIn(f"notify: MTU {notify_path} = 247", report)
            self.assertNotIn("small:", report)
        finally:
            dev.close()

    def test_first_sequence_is_one(self):
        dev = ble.Device()
        self.assertEqual(dev._next_sequence(), 1)
        self.assertEqual(dev._next_sequence(), 2)

    def test_start_notify_failure_uses_acquire_notify_pipe_for_query(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        read_fd, write_fd = os.pipe()

        class FakeUnixFd:
            def take(self):
                return read_fd

        self.bus.start_notify_errors[notify_path] = FakeDBusException(
            "org.bluez.Error.NotSupported: Operation is not supported",
            name="org.bluez.Error.NotSupported",
        )
        self.bus.acquire_notify = lambda path: (FakeUnixFd(), 23)
        response = bytes.fromhex("FEDCBA00C100050001020049EF")

        sent = []

        def on_write(path, value, options):
            if not sent:
                sent.append(True)
                os.write(write_fd, response)

        self.bus.on_write = on_write

        class BlockingMainLoop:
            def __init__(self):
                self._event = threading.Event()

            def run(self):
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    if dev._collected:
                        self._event.set()
                        break
                    time.sleep(0.005)

            def quit(self):
                self._event.set()

        orig_glib = ble.GLib
        fake_glib = types.SimpleNamespace(
            MainLoop=BlockingMainLoop,
            timeout_add=orig_glib.timeout_add,
            source_remove=orig_glib.source_remove,
        )
        dev = ble.Device(debug=True)
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                dev.open()
                with mock.patch.object(ble, "GLib", fake_glib):
                    result = dev.battery()
            report = err.getvalue()
            self.assertEqual(result, 73)
            self.assertIn(
                f"notify: AcquireNotify ok fd={read_fd} mtu=23", report
            )
            self.assertIn("notify: StartNotify() failed:", report)
            self.assertIn(
                f"notification: {notify_path} hex={response.hex()}", report
            )
            self.assertNotIn("notify: no subscription", report)
            calls = self.bus.find(
                bluez.CHARACTERISTIC, dev.write_path, "WriteValue"
            )
            self.assertEqual(len(calls), 2)
            self.assertEqual(
                calls[0][3],
                ble.protocol.encode_target_info_request(1),
            )
            self.assertEqual(
                calls[1][3],
                ble.protocol.encode_adv_info_request(2),
            )
        finally:
            dev.close()
            os.close(write_fd)

    def test_query_stops_at_one_write_when_response_arrives(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            response = bytes.fromhex("FEDCBA00C100050001020049EF")

            def on_write(path, value, options):
                dev._on_properties_changed(
                    bluez.CHARACTERISTIC,
                    {"Value": response},
                    [],
                    path=notify_path,
                )

            self.bus.on_write = on_write
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                result = dev.battery()
            self.assertEqual(result, 73)
            calls = self.bus.find(
                bluez.CHARACTERISTIC, dev.write_path, "WriteValue"
            )
            self.assertEqual(len(calls), 2)
            self.assertEqual(
                calls[0][3],
                ble.protocol.encode_target_info_request(1),
            )
            self.assertEqual(
                calls[1][3],
                ble.protocol.encode_adv_info_request(2),
            )
            report = err.getvalue()
            self.assertIn("query: attempt 1/2, waiting up to 7.0s", report)
            self.assertIn(f"(notify={notify_path})", report)
            self.assertNotIn("query: attempt 2/2", report)
            self.assertNotIn(
                "query: no matching notification before timeout", report
            )
        finally:
            dev.close()

    def test_auth_probe_writes_reset_frame_and_logs_reply(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        dev.listen_mode = True
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        reply = bytes.fromhex("0111111111111111111111111111111111")

        def on_write(path, value, options):
            if value == ble.protocol.AUTH_RESET_FRAME:
                dev._on_properties_changed(
                    bluez.CHARACTERISTIC,
                    {"Value": reply},
                    [],
                    path=notify_path,
                )

        self.bus.on_write = on_write
        orig_glib = ble.GLib
        fake_glib = types.SimpleNamespace(
            MainLoop=orig_glib.MainLoop,
            timeout_add=orig_glib.timeout_add,
            source_remove=orig_glib.source_remove,
        )
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                with mock.patch.object(ble, "GLib", fake_glib):
                    count = dev.auth_probe()
            report = err.getvalue()
            self.assertEqual(count, 1)
            self.assertIn(
                "auth: writing reset frame fedcbac00600020001ef", report
            )
            self.assertIn(
                f"notification: {notify_path} hex={reply.hex()}", report
            )
            self.assertIn("auth: 1 reply(ies) in 2.0s", report)
            self.assertIn("auth: 17-byte reply seen", report)
            calls = self.bus.find(
                bluez.CHARACTERISTIC, dev.write_path, "WriteValue"
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][3], ble.protocol.AUTH_RESET_FRAME)
        finally:
            dev.close()

    def test_auth_probe_no_reply(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        dev.listen_mode = True
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        orig_glib = ble.GLib
        fake_glib = types.SimpleNamespace(
            MainLoop=orig_glib.MainLoop,
            timeout_add=orig_glib.timeout_add,
            source_remove=orig_glib.source_remove,
        )
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                with mock.patch.object(ble, "GLib", fake_glib):
                    count = dev.auth_probe()
            report = err.getvalue()
            self.assertEqual(count, 0)
            self.assertIn("auth: no reply in 2.0s", report)
        finally:
            dev.close()

    def test_listen_mode_counts_all_characteristic_notifications_without_writes(self):
        notify_path = f"{A2DP}/service0001/char0001"
        other_path = f"{A2DP}/service0000/char0000"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        dev.listen_mode = True
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            self.bus.calls.clear()

            class EmittingMainLoop:
                def run(self):
                    dev._on_properties_changed(
                        bluez.CHARACTERISTIC,
                        {"Value": b"\x01\x02"},
                        [],
                        path=notify_path,
                    )
                    dev._on_properties_changed(
                        bluez.CHARACTERISTIC,
                        {"Value": b"\x03"},
                        [],
                        path=other_path,
                    )
                    dev._on_properties_changed(
                        bluez.DEVICE,
                        {
                            "Connected": False,
                            "ServicesResolved": True,
                            "Name": "ignored",
                        },
                        [],
                        path=A2DP,
                    )

                def quit(self):
                    pass

            orig_glib = ble.GLib
            fake_glib = types.SimpleNamespace(
                MainLoop=EmittingMainLoop,
                timeout_add=orig_glib.timeout_add,
                source_remove=orig_glib.source_remove,
            )
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                with mock.patch.object(ble, "GLib", fake_glib):
                    count = dev.listen(1.5)
            report = err.getvalue()
            self.assertEqual(count, 2)
            self.assertIn(f"notification: {notify_path} hex=0102", report)
            self.assertIn(f"notification: {other_path} hex=03", report)
            self.assertIn("device property: Connected=False", report)
            self.assertIn("device property: ServicesResolved=True", report)
            self.assertNotIn("device property: Name=", report)
            self.assertIn("listen: 2 notification(s) in 1.5s", report)
            self.assertEqual(
                self.bus.find(
                    bluez.CHARACTERISTIC, dev.write_path, "WriteValue"
                ),
                [],
            )
        finally:
            dev.close()

    def test_listen_logs_without_debug_but_debug_lines_stay_quiet(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=False)
        dev.listen_mode = True

        class EmittingMainLoop:
            def run(self):
                dev._on_properties_changed(
                    bluez.CHARACTERISTIC,
                    {"Value": b"\x01\x02"},
                    [],
                    path=notify_path,
                )
                dev._on_properties_changed(
                    bluez.DEVICE,
                    {"Connected": False, "ServicesResolved": True},
                    [],
                    path=A2DP,
                )

            def quit(self):
                pass

        orig_glib = ble.GLib
        fake_glib = types.SimpleNamespace(
            MainLoop=EmittingMainLoop,
            timeout_add=orig_glib.timeout_add,
            source_remove=orig_glib.source_remove,
        )
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                dev.open()
                with mock.patch.object(ble, "GLib", fake_glib):
                    count = dev.listen(1.5)
            report = err.getvalue()
            self.assertEqual(count, 1)
            self.assertIn(f"notification: {notify_path} hex=0102", report)
            self.assertIn("device property: Connected=False", report)
            self.assertIn("device property: ServicesResolved=True", report)
            self.assertIn("listen: 1 notification(s) in 1.5s", report)
            self.assertNotIn("notify: CCCD", report)
            self.assertNotIn("notify: StartNotify", report)
        finally:
            dev.close()


    def test_anc_with_level_writes_golden_frame(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
        )
        dev = ble.Device()
        dev.open()
        try:
            dev._sequence = 1
            packet = dev.anc("deep", 3)
            expected = bytes.fromhex("FEDCBAC0FF0006021703010103EF")
            self.assertEqual(packet, expected)
            self.assertTrue(ble.protocol.is_allowed_frame(packet))
            calls = self.bus.find(
                bluez.CHARACTERISTIC, dev.write_path, "WriteValue"
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][3], expected)
        finally:
            dev.close()

    def test_refused_anc_level_logs_and_writes_nothing(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            self.bus.calls.clear()
            packet = ble.protocol.pack_rcsp(
                0xFF, bytes.fromhex("1703010105"), 2
            )
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                with self.assertRaises(ble.BleError):
                    dev._write(packet)
            report = err.getvalue()
            self.assertIn("write: refused", report)
            self.assertIn(packet.hex(), report)
            self.assertEqual(
                self.bus.find(
                    bluez.CHARACTERISTIC, dev.write_path, "WriteValue"
                ),
                [],
            )
        finally:
            dev.close()

    def test_anc_read_writes_golden_request_and_parses_reply(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            dev._sequence = 0x3D
            reply = bytes.fromhex("FEDCBA00FF0007003E1703010102EF")
            writes = []

            def on_write(path, value, options):
                writes.append(value)
                dev._on_properties_changed(
                    bluez.CHARACTERISTIC,
                    {"Value": reply},
                    [],
                    path=notify_path,
                )

            self.bus.on_write = on_write
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                result = dev.anc_read()
            self.assertEqual(result, (1, 1, 2))
            self.assertEqual(len(writes), 1)
            self.assertEqual(
                writes[0], bytes.fromhex("FEDCBAC0FF00043EFE0117EF")
            )
            self.assertTrue(ble.protocol.is_allowed_frame(writes[0]))
            self.assertIn(
                "anc: read reply mode/scene/level=(1, 1, 2)", err.getvalue()
            )
        finally:
            dev.close()

    def test_anc_read_ignores_other_custom_replies(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            writes = []
            wrong_type = bytes.fromhex("FEDCBA00FF0007003E2003010102EF")
            command = ble.protocol.pack_rcsp(
                0xFF, bytes.fromhex("1703010102"), 1
            )

            def on_write(path, value, options):
                writes.append(value)
                reply = wrong_type if len(writes) == 1 else command
                dev._on_properties_changed(
                    bluez.CHARACTERISTIC,
                    {"Value": reply},
                    [],
                    path=notify_path,
                )

            self.bus.on_write = on_write
            with contextlib.redirect_stderr(io.StringIO()):
                result = dev.anc_read()
            self.assertIsNone(result)
            self.assertEqual(len(writes), 2)
        finally:
            dev.close()

    def test_anc_read_without_notify_or_write_returns_none(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
        )
        dev_debug = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev_debug.open()
        try:
            self.bus.calls.clear()
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertIsNone(dev_debug.anc_read())
            calls = self.bus.find(
                bluez.CHARACTERISTIC, dev_debug.write_path, "WriteValue"
            )
            self.assertEqual(len(calls), 2)
            self.assertEqual(
                calls[0][3], ble.protocol.encode_anc_read(1)
            )
            self.assertEqual(
                calls[1][3], ble.protocol.encode_anc_read(1)
            )
        finally:
            dev_debug.close()

        self.bus.calls.clear()
        dev_quiet = ble.Device(debug=False)
        dev_quiet.open()
        try:
            self.bus.calls.clear()
            self.assertIsNone(dev_quiet.anc_read())
            self.assertEqual(
                self.bus.find(
                    bluez.CHARACTERISTIC, dev_quiet.write_path, "WriteValue"
                ),
                [],
            )
        finally:
            dev_quiet.close()

    V2_SYNTHETIC_REPLY = bytes.fromhex(
        "FEDCBA00FF004D00362249FFDAFD3C0090012800"
        "02DC0018FC780002F4016400960002E8039CFF96"
        "0002D007C800780002C4095E0150000288130000"
        "7800024C1D2C01780002E02E0000780002803E00"
        "00780002EF"
    )
    V1_GOLDEN_REPLY = bytes.fromhex(
        "FEDCBA00FF00430036203F7EA2FE3C005E0132"
        "00DC0006FF7800F4016AFF8C00E80300008C00"
        "D00796008200C4092C0178008813C80082004C"
        "1D6AFFB400E02E2C017800803EC8006400EF"
    )

    def test_eq_apply_v2_writes_golden_frame_and_ack(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            dev._sequence = 0x35
            stock = ble.protocol.EQ_PRESETS["Spigen Default (stock)"]
            ack = bytes.fromhex("FEDCBA00FF00020036EF")
            writes = []

            def on_write(path, value, options):
                writes.append(value)
                dev._on_properties_changed(
                    bluez.CHARACTERISTIC,
                    {"Value": ack},
                    [],
                    path=notify_path,
                )

            self.bus.on_write = on_write
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                result = dev.eq_apply(stock)
            self.assertEqual(
                writes,
                [ble.protocol.encode_eq_v2(stock, -5.5, 0x36)],
            )
            self.assertTrue(result.ok)
            self.assertEqual(result.version, "v2")
            self.assertEqual(result.status, 0)
            self.assertEqual(result.master, -5.5)
            self.assertEqual(result.tried, ("v2",))
            self.assertEqual(result.payload, b"")
            self.assertIn("eq: apply v2 seq=54 status=0", err.getvalue())
        finally:
            dev.close()

    def test_eq_apply_falls_back_to_v1_when_v2_silent(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            dev._sequence = 0x35
            stock = ble.protocol.EQ_PRESETS["Spigen Default (stock)"]
            writes = []

            def on_write(path, value, options):
                writes.append(value)
                if value[8:11] == b"\x20\x3f\xff":
                    dev._on_properties_changed(
                        bluez.CHARACTERISTIC,
                        {
                            "Value": response_frame(
                                ble.protocol.OPCODE_CUSTOM,
                                b"",
                                sequence=value[7],
                            )
                        },
                        [],
                        path=notify_path,
                    )

            self.bus.on_write = on_write
            with contextlib.redirect_stderr(io.StringIO()):
                result = dev.eq_apply(stock)
            self.assertEqual(len(writes), 4)
            self.assertEqual(
                writes[0], ble.protocol.encode_eq_v2(stock, -5.5, 0x36)
            )
            self.assertEqual(writes[1], ble.protocol.encode_eq_read_v2(0x37))
            self.assertEqual(writes[2], ble.protocol.encode_eq_read(0x38))
            self.assertEqual(
                writes[3], ble.protocol.encode_eq_v1(stock, -5.5, 0x39)
            )
            self.assertTrue(writes[0].hex().upper().startswith("FEDCBAC0FF"))
            self.assertEqual(writes[0][8], 0x22)
            self.assertEqual(writes[0][10], 0xFF)
            self.assertEqual(writes[3][8], 0x20)
            self.assertEqual(writes[3][10], 0xFF)
            self.assertTrue(result.ok)
            self.assertEqual(result.version, "v1")
            self.assertEqual(result.status, 0)
            self.assertEqual(result.tried, ("v2", "v1"))
            self.assertFalse(result.readback_confirmed)
        finally:
            dev.close()

    def test_eq_apply_silent_returns_none_version(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            stock = ble.protocol.EQ_PRESETS["Spigen Default (stock)"]
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                result = dev.eq_apply(stock)
            self.assertFalse(result.ok)
            self.assertEqual(result.version, "none")
            self.assertIsNone(result.status)
            self.assertEqual(result.tried, ("v2", "v1"))
            self.assertEqual(result.master, -5.5)
            self.assertIsNone(result.payload)
            self.assertFalse(result.readback_confirmed)
            calls = self.bus.find(
                bluez.CHARACTERISTIC, dev.write_path, "WriteValue"
            )
            self.assertEqual(len(calls), 6)
            self.assertEqual(
                [call[3] for call in calls],
                [
                    ble.protocol.encode_eq_v2(stock, -5.5, 1),
                    ble.protocol.encode_eq_read_v2(2),
                    ble.protocol.encode_eq_read(3),
                    ble.protocol.encode_eq_v1(stock, -5.5, 4),
                    ble.protocol.encode_eq_read_v2(5),
                    ble.protocol.encode_eq_read(6),
                ],
            )
            self.assertIn(
                "eq: apply: no reply to v2 (0x22) or v1 (0x20) write",
                err.getvalue(),
            )
        finally:
            dev.close()

    def test_eq_apply_no_reply_confirmed_by_read_back(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            stock = ble.protocol.EQ_PRESETS["Spigen Default (stock)"]
            reply = bytes.fromhex(
                "fedcba00ff00380001223401dafd3c009001280002dc0018fc780002"
                "f4016400960002e8039cff960002d007c800780002c4095e015000024c1d"
                "2c01780002ef"
            )
            expected_payload = ble.protocol.parse_frame(reply).payload
            writes = []

            def on_write(path, value, options):
                writes.append(value)
                if value[8:11] == b"\xfe\x01\x22":
                    dev._on_properties_changed(
                        bluez.CHARACTERISTIC,
                        {"Value": reply},
                        [],
                        path=notify_path,
                    )

            self.bus.on_write = on_write
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                result = dev.eq_apply(stock)
            self.assertEqual(
                writes,
                [
                    ble.protocol.encode_eq_v2(stock, -5.5, 1),
                    ble.protocol.encode_eq_read_v2(2),
                ],
            )
            self.assertTrue(result.ok)
            self.assertEqual(result.version, "v2")
            self.assertIsNone(result.status)
            self.assertTrue(result.readback_confirmed)
            self.assertEqual(result.tried, ("v2",))
            self.assertEqual(result.payload, expected_payload)
            self.assertFalse(any(write[8:10] == b"\x20\x3f" for write in writes))
            report = err.getvalue()
            self.assertIn(
                "eq: apply v2 seq=1 no reply — reading back", report
            )
            self.assertIn("eq: apply v2 confirmed by read-back:", report)
        finally:
            dev.close()

    def test_eq_apply_no_reply_mismatch_falls_back_to_v1(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            stock = ble.protocol.EQ_PRESETS["Spigen Default (stock)"]
            original = ble.protocol.parse_frame(bytes.fromhex(
                "fedcba00ff00380001223401dafd3c009001280002dc0018fc780002"
                "f4016400960002e8039cff960002d007c800780002c4095e015000024c1d"
                "2c01780002ef"
            )).payload
            value = bytearray(original[2:])
            struct_offset = 3 + 6 * 7 + 2
            value[struct_offset:struct_offset + 2] = (200).to_bytes(
                2, "little", signed=True
            )
            mismatch_payload = bytes((0x22, len(value))) + bytes(value)
            mismatch_reply = response_frame(
                ble.protocol.OPCODE_CUSTOM, mismatch_payload, sequence=1
            )
            writes = []

            def on_write(path, value, options):
                writes.append(value)
                if value[8:11] == b"\xfe\x01\x22":
                    dev._on_properties_changed(
                        bluez.CHARACTERISTIC,
                        {"Value": mismatch_reply},
                        [],
                        path=notify_path,
                    )
                elif value[8:11] == b"\x20\x3f\xff":
                    dev._on_properties_changed(
                        bluez.CHARACTERISTIC,
                        {
                            "Value": response_frame(
                                ble.protocol.OPCODE_CUSTOM,
                                b"",
                                sequence=value[7],
                            )
                        },
                        [],
                        path=notify_path,
                    )

            self.bus.on_write = on_write
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                result = dev.eq_apply(stock)
            self.assertEqual(
                writes,
                [
                    ble.protocol.encode_eq_v2(stock, -5.5, 1),
                    ble.protocol.encode_eq_read_v2(2),
                    ble.protocol.encode_eq_v1(stock, -5.5, 3),
                ],
            )
            self.assertTrue(result.ok)
            self.assertEqual(result.version, "v1")
            self.assertEqual(result.status, 0)
            self.assertFalse(result.readback_confirmed)
            self.assertEqual(result.tried, ("v2", "v1"))
            self.assertIn(
                "eq: apply v2 read-back does not match (or failed)",
                err.getvalue(),
            )
        finally:
            dev.close()

    def test_eq_apply_refused_status_does_not_fall_back(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            stock = ble.protocol.EQ_PRESETS["Spigen Default (stock)"]
            writes = []

            def on_write(path, value, options):
                writes.append(value)
                dev._on_properties_changed(
                    bluez.CHARACTERISTIC,
                    {
                        "Value": response_frame(
                            ble.protocol.OPCODE_CUSTOM,
                            b"",
                            sequence=value[7],
                            status=3,
                        )
                    },
                    [],
                    path=notify_path,
                )

            self.bus.on_write = on_write
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                result = dev.eq_apply(stock)
            self.assertEqual(len(writes), 1)
            self.assertFalse(result.ok)
            self.assertEqual(result.version, "v2")
            self.assertEqual(result.status, 3)
            self.assertEqual(result.tried, ("v2",))
            self.assertIn("status=3", err.getvalue())
        finally:
            dev.close()

    def test_eq_apply_ignores_mismatched_sequence_and_command_frames(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            stock = ble.protocol.EQ_PRESETS["Spigen Default (stock)"]
            writes = []

            def on_write(path, value, options):
                writes.append(value)
                seq = value[7]
                if len(writes) == 1:
                    dev._on_properties_changed(
                        bluez.CHARACTERISTIC,
                        {
                            "Value": response_frame(
                                ble.protocol.OPCODE_CUSTOM,
                                b"",
                                sequence=(seq + 1) & 0xFF,
                            )
                        },
                        [],
                        path=notify_path,
                    )
                    dev._on_properties_changed(
                        bluez.CHARACTERISTIC,
                        {
                            "Value": ble.protocol.pack_rcsp(
                                ble.protocol.OPCODE_CUSTOM, b"", seq
                            )
                        },
                        [],
                        path=notify_path,
                    )
                elif value[8:11] == b"\x20\x3f\xff":
                    dev._on_properties_changed(
                        bluez.CHARACTERISTIC,
                        {
                            "Value": response_frame(
                                ble.protocol.OPCODE_CUSTOM,
                                b"",
                                sequence=seq,
                            )
                        },
                        [],
                        path=notify_path,
                    )

            self.bus.on_write = on_write
            with contextlib.redirect_stderr(io.StringIO()):
                result = dev.eq_apply(stock)
            self.assertEqual(len(writes), 4)
            self.assertEqual(
                writes,
                [
                    ble.protocol.encode_eq_v2(stock, -5.5, 1),
                    ble.protocol.encode_eq_read_v2(2),
                    ble.protocol.encode_eq_read(3),
                    ble.protocol.encode_eq_v1(stock, -5.5, 4),
                ],
            )
            self.assertTrue(result.ok)
            self.assertEqual(result.version, "v1")
            self.assertEqual(result.tried, ("v2", "v1"))
            self.assertFalse(result.readback_confirmed)
        finally:
            dev.close()

    def test_eq_apply_refuses_when_frame_exceeds_mtu(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        self.objects[notify_path][bluez.CHARACTERISTIC]["MTU"] = 23
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            self.assertEqual(dev.notify_mtu, 23)
            stock = ble.protocol.EQ_PRESETS["Spigen Default (stock)"]
            with self.assertRaises(ble.BleError) as raised:
                dev.eq_apply(stock)
            self.assertIn("MTU is 23", str(raised.exception))
            self.assertIn("84", str(raised.exception))
            self.assertEqual(
                self.bus.find(
                    bluez.CHARACTERISTIC, dev.write_path, "WriteValue"
                ),
                [],
            )
        finally:
            dev.close()

        self.objects = tree(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        self.objects[notify_path][bluez.CHARACTERISTIC]["MTU"] = 247
        self.bus = FakeBus(self.objects)
        _state["bus"] = self.bus
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            self.assertEqual(dev.notify_mtu, 247)
            stock = ble.protocol.EQ_PRESETS["Spigen Default (stock)"]
            writes = []

            def on_write(path, value, options):
                writes.append(value)
                dev._on_properties_changed(
                    bluez.CHARACTERISTIC,
                    {
                        "Value": response_frame(
                            ble.protocol.OPCODE_CUSTOM,
                            b"",
                            sequence=value[7],
                        )
                    },
                    [],
                    path=notify_path,
                )

            self.bus.on_write = on_write
            with contextlib.redirect_stderr(io.StringIO()):
                result = dev.eq_apply(stock)
            self.assertTrue(result.ok)
            self.assertEqual(len(writes), 1)
            self.assertEqual(len(writes[0]), 84)
            calls = self.bus.find(
                bluez.CHARACTERISTIC, dev.write_path, "WriteValue"
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][3], writes[0])
        finally:
            dev.close()

    def test_refused_eq_v2_frame_logs_and_writes_nothing(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            stock = ble.protocol.EQ_PRESETS["Spigen Default (stock)"]
            payload = bytearray(
                ble.protocol.encode_eq_v2(stock, -5.5, 1)[8:-1]
            )
            payload[7:9] = (801).to_bytes(2, "little", signed=True)
            packet = ble.protocol.pack_rcsp(0xFF, bytes(payload), 1)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                with self.assertRaises(ble.BleError):
                    dev._write(packet)
            report = err.getvalue()
            self.assertIn("write: refused", report)
            self.assertIn("EQ", report)
            self.assertEqual(
                self.bus.find(
                    bluez.CHARACTERISTIC, dev.write_path, "WriteValue"
                ),
                [],
            )
        finally:
            dev.close()

    def test_eq_read_v2_parses_reply(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            dev._sequence = 0x35
            writes = []

            def on_write(path, value, options):
                writes.append(value)
                dev._on_properties_changed(
                    bluez.CHARACTERISTIC,
                    {"Value": self.V2_SYNTHETIC_REPLY},
                    [],
                    path=notify_path,
                )

            self.bus.on_write = on_write
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                result = dev.eq_read()
            self.assertEqual(result.version, "v2")
            self.assertIsNotNone(result.profile)
            profile = result.profile
            self.assertEqual(
                profile.gains,
                (4.0, -10.0, 1.0, -1.0, 2.0, 3.5, 0.0, 3.0, 0.0, 0.0),
            )
            self.assertEqual(profile.frequencies, ble.protocol.EQ_FREQUENCIES)
            self.assertEqual(profile.q_values, ble.protocol.EQ_Q_VALUES)
            self.assertEqual(profile.mode, 0xFF)
            self.assertEqual(profile.master_gain, -5.5)
            self.assertEqual(profile.types, (2,) * 10)
            self.assertTrue(result.raw.startswith(bytes.fromhex("2249FF")))
            self.assertEqual(len(writes), 1)
            self.assertEqual(
                writes[0], ble.protocol.encode_eq_read_v2(0x36)
            )
            self.assertTrue(ble.protocol.is_allowed_frame(writes[0]))
            self.assertIn("eq: read v2 reply", err.getvalue())
        finally:
            dev.close()

    def test_eq_read_falls_back_to_v1_probe(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            dev._sequence = 0x35
            writes = []

            def on_write(path, value, options):
                writes.append(value)
                if len(writes) == 2:
                    dev._on_properties_changed(
                        bluez.CHARACTERISTIC,
                        {"Value": self.V1_GOLDEN_REPLY},
                        [],
                        path=notify_path,
                    )

            self.bus.on_write = on_write
            with contextlib.redirect_stderr(io.StringIO()):
                result = dev.eq_read()
            self.assertEqual(result.version, "v1")
            self.assertEqual(result.profile.master_gain, -3.5)
            self.assertEqual(len(writes), 2)
            self.assertEqual(
                writes[0], ble.protocol.encode_eq_read_v2(0x36)
            )
            self.assertEqual(
                writes[1], ble.protocol.encode_eq_read(0x37)
            )
            self.assertEqual(writes[0][10], 0x22)
            self.assertEqual(writes[1][10], 0x20)
        finally:
            dev.close()

    def test_eq_read_v2_unparsable_reply_is_preserved(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            dev._sequence = 0x35
            payload = bytes.fromhex("2205FF00000102")
            reply = response_frame(
                ble.protocol.OPCODE_CUSTOM,
                payload,
                sequence=0x36,
                status=0,
            )
            writes = []

            def on_write(path, value, options):
                writes.append(value)
                dev._on_properties_changed(
                    bluez.CHARACTERISTIC,
                    {"Value": reply},
                    [],
                    path=notify_path,
                )

            self.bus.on_write = on_write
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                result = dev.eq_read()
            self.assertEqual(result.version, "v2")
            self.assertIsNone(result.profile)
            self.assertEqual(result.raw, payload)
            self.assertEqual(len(writes), 1)
            self.assertEqual(
                writes[0], ble.protocol.encode_eq_read_v2(0x36)
            )
            self.assertIn(
                "eq: read v2 unparsable reply=2205ff00000102",
                err.getvalue(),
            )
        finally:
            dev.close()

    def test_eq_read_probes_both_versions_when_silent(self):
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                result = dev.eq_read()
            self.assertIsNone(result)
            calls = self.bus.find(
                bluez.CHARACTERISTIC, dev.write_path, "WriteValue"
            )
            self.assertEqual(len(calls), 2)
            self.assertEqual(
                calls[0][3], ble.protocol.encode_eq_read_v2(1)
            )
            self.assertEqual(
                calls[1][3], ble.protocol.encode_eq_read(2)
            )
            self.assertIn(
                "eq: read probe FE 01 22 and FE 01 20 got no reply",
                err.getvalue(),
            )
        finally:
            dev.close()

    def test_eq_read_v2_reassembles_split_reply(self):
        notify_path = f"{A2DP}/service0001/char0001"
        self._add(
            device(A2DP),
            characteristic(A2DP, 0, AE01, ["write"]),
            characteristic(A2DP, 1, AE02, ["notify"]),
        )
        dev = ble.Device(debug=True)
        with contextlib.redirect_stderr(io.StringIO()):
            dev.open()
        try:
            dev._sequence = 0x35
            writes = []

            def on_write(path, value, options):
                writes.append(value)
                for offset in range(0, len(self.V2_SYNTHETIC_REPLY), 20):
                    dev._on_properties_changed(
                        bluez.CHARACTERISTIC,
                        {
                            "Value": self.V2_SYNTHETIC_REPLY[
                                offset:offset + 20
                            ]
                        },
                        [],
                        path=notify_path,
                    )

            self.bus.on_write = on_write
            with contextlib.redirect_stderr(io.StringIO()):
                result = dev.eq_read()
            self.assertEqual(result.version, "v2")
            self.assertEqual(
                result.profile.gains,
                (4.0, -10.0, 1.0, -1.0, 2.0, 3.5, 0.0, 3.0, 0.0, 0.0),
            )
            self.assertEqual(len(writes), 1)
            self.assertEqual(
                writes[0], ble.protocol.encode_eq_read_v2(0x36)
            )
        finally:
            dev.close()

    def test_handle_notification_partial_frame_waits_for_remainder(self):
        notify_path = f"{A2DP}/service0001/char0001"
        dev = ble.Device()
        dev.notify_path = notify_path
        dev._loop = mock.Mock()
        dev._pending = (ble.protocol.parse_battery, None)
        response = bytes.fromhex("FEDCBA00C100050001020049EF")
        dev._handle_notification(notify_path, response[:10])
        self.assertIsNone(dev._pending[1])
        self.assertFalse(dev._loop.quit.called)
        dev._handle_notification(notify_path, response[10:])
        self.assertEqual(dev._pending[1], 73)
        self.assertTrue(dev._loop.quit.called)


if __name__ == "__main__":
    unittest.main()
