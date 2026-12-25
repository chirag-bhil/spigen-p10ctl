"""BlueZ D-Bus BLE transport for the Spigen SA-HP P10."""

import dbus
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

from . import protocol

BLUEZ = "org.bluez"
OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"
PROPERTIES = "org.freedesktop.DBus.Properties"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
CHARACTERISTIC = "org.bluez.GattCharacteristic1"
BATTERY = "org.bluez.Battery1"

CHAR_WRITE_UUID = "0000ae01-0000-1000-8000-00805f9b34fb"
CHAR_NOTIFY_UUID = "0000ae02-0000-1000-8000-00805f9b34fb"
CHAR_BATTERY_UUID = "00002a19-0000-1000-8000-00805f9b34fb"


def uuid_matches(uuid: str, short: str) -> bool:
    uuid = uuid.lower()
    return uuid.startswith(f"0000{short}-") or uuid == short or short in uuid.split("-")[0]


class BleError(RuntimeError):
    pass


class Device:
    def __init__(self, address: str | None = None, timeout: float = 3.0):
        self.address = address
        self.timeout = timeout
        self.bus = None
        self.manager = None
        self.device_path = None
        self.device_props = None
        self.write_path = None
        self.notify_path = None
        self.battery_path = None
        self.loop = None
        self._loop = None
        self._pending = None
        self._sequence = 1
        self._connected_by_us = False
        self._signal = None

    def _name_matches(self, props) -> bool:
        for key in ("Name", "Alias"):
            value = str(props.get(key, "")).upper()
            if "SPIGEN" in value or "SA-HP" in value or "P10" in value:
                return True
        return False

    def _has_write_char(self, objects, device_path: str) -> bool:
        prefix = device_path + "/"
        for path, interfaces in objects.items():
            if not str(path).startswith(prefix):
                continue
            char = interfaces.get(CHARACTERISTIC)
            if not char:
                continue
            uuid = str(char.get("UUID", ""))
            flags = {str(v) for v in char.get("Flags", [])}
            if (uuid_matches(uuid, "ae01") or uuid_matches(uuid, "0001")) and (
                "write" in flags or "write-without-response" in flags
            ):
                return True
        return False

    def open(self) -> None:
        DBusGMainLoop(set_as_default=True)
        self.bus = dbus.SystemBus()
        self.manager = dbus.Interface(
            self.bus.get_object(BLUEZ, "/"), OBJECT_MANAGER
        )
        objects = self.manager.GetManagedObjects()

        candidates = []
        for path, interfaces in objects.items():
            props = interfaces.get(DEVICE)
            if not props:
                continue
            if self.address is not None:
                if str(props.get("Address", "")).upper() != self.address.upper():
                    continue
            elif not self._name_matches(props):
                continue
            has_write = self._has_write_char(objects, str(path))
            connected = bool(props.get("Connected", False))
            candidates.append(((has_write, connected), str(path), props))

        if not candidates:
            raise BleError(
                "no Spigen SA-HP P10 found — pair it once with bluetoothctl, or pass --address"
            )

        candidates.sort(key=lambda item: item[0], reverse=True)
        _rank, self.device_path, self.device_props = candidates[0]

        if not self.device_props.get("Connected"):
            try:
                device_iface = dbus.Interface(
                    self.bus.get_object(BLUEZ, self.device_path), DEVICE
                )
                device_iface.Connect()
                self._connected_by_us = True
            except dbus.DBusException as error:
                raise BleError(f"could not connect to the headphones: {error}") from error

        objects = self.manager.GetManagedObjects()
        prefix = self.device_path + "/"
        write_candidates = []
        notify_candidates = []
        for path, interfaces in objects.items():
            path = str(path)
            if not path.startswith(prefix):
                continue
            char = interfaces.get(CHARACTERISTIC)
            if not char:
                continue
            uuid = str(char.get("UUID", ""))
            flags = {str(v) for v in char.get("Flags", [])}

            if uuid_matches(uuid, "ae01") or uuid_matches(uuid, "0001"):
                if ("write" in flags or "write-without-response" in flags) and self.write_path is None:
                    write_candidates.append((0 if uuid_matches(uuid, "ae01") else 1, path))
            if uuid_matches(uuid, "ae02") or uuid_matches(uuid, "0002"):
                if "notify" in flags:
                    notify_candidates.append((0 if uuid_matches(uuid, "ae02") else 1, path))
            if uuid_matches(uuid, "2a19") and self.battery_path is None:
                self.battery_path = path

        if write_candidates:
            write_candidates.sort()
            self.write_path = write_candidates[0][1]
        if notify_candidates:
            notify_candidates.sort()
            self.notify_path = notify_candidates[0][1]

        if not self.write_path:
            raise BleError(
                "headphones connected but the RCSP write characteristic (ae01) was not found"
            )

        if self.notify_path:
            try:
                notify_iface = dbus.Interface(
                    self.bus.get_object(BLUEZ, self.notify_path), CHARACTERISTIC
                )
                notify_iface.StartNotify()
            except dbus.DBusException as error:
                if "AlreadyNotifying" not in str(error) and "Already notifying" not in str(error):
                    raise

        self._signal = self.bus.add_signal_receiver(
            self._on_properties_changed,
            signal_name="PropertiesChanged",
            dbus_interface=PROPERTIES,
            path_keyword="path",
        )
        self._pending = None

    def _on_properties_changed(self, interface, changed, invalidated, path=None):
        if interface == CHARACTERISTIC and path == self.notify_path and "Value" in changed:
            data = bytes(changed["Value"])
            if self._pending is not None:
                matcher, _ = self._pending
                value = matcher(data)
                if value is not None:
                    self._pending = (matcher, value)
                    if self._loop is not None:
                        self._loop.quit()

    def _next_sequence(self) -> int:
        self._sequence = (self._sequence % 255) + 1
        return self._sequence

    def _write(self, packet: bytes) -> None:
        try:
            obj = self.bus.get_object(BLUEZ, self.write_path)
            props = dbus.Interface(obj, PROPERTIES)
            flags = {str(v) for v in props.Get(CHARACTERISTIC, "Flags")}
            write_type = "command" if "write-without-response" in flags else "request"
            characteristic = dbus.Interface(obj, CHARACTERISTIC)
            characteristic.WriteValue(
                dbus.ByteArray(packet), {"type": dbus.String(write_type)}
            )
        except dbus.DBusException as error:
            raise BleError(f"write failed: {error}") from error

    def _query(self, packet: bytes, matcher, timeout: float | None = None):
        if self.notify_path is None:
            return None
        self._pending = (matcher, None)
        loop = GLib.MainLoop()
        self._loop = loop
        timed_out = [False]

        def on_timeout():
            timed_out[0] = True
            if self._loop is not None:
                self._loop.quit()
            return False

        wait = timeout if timeout is not None else self.timeout
        source_id = GLib.timeout_add(int(wait * 1000), on_timeout)
        try:
            self._write(packet)
            if self._pending[1] is None:
                loop.run()
        finally:
            if not timed_out[0]:
                try:
                    GLib.source_remove(source_id)
                except Exception:
                    pass
            self._loop = None
        return self._pending[1]

    def anc(self, profile: str) -> bytes:
        packet = protocol.encode_anc(profile, self._next_sequence())
        self._write(packet)
        return packet

    def gaming(self, enabled: bool) -> bytes:
        packet = protocol.encode_gaming(enabled, self._next_sequence())
        self._write(packet)
        return packet

    def battery(self, timeout: float | None = None) -> int | None:
        result = None
        if self.notify_path:
            result = self._query(
                protocol.encode_battery_request(self._next_sequence()),
                protocol.parse_battery,
                timeout,
            )
        if result is None and self.battery_path:
            try:
                char = dbus.Interface(
                    self.bus.get_object(BLUEZ, self.battery_path), CHARACTERISTIC
                )
                value = char.ReadValue({})
                if len(value) > 0:
                    level = int(value[0])
                    if 0 <= level <= 100:
                        result = level
            except (dbus.DBusException, ValueError, TypeError, IndexError):
                result = None
        if result is None and self.device_path:
            try:
                props = dbus.Interface(
                    self.bus.get_object(BLUEZ, self.device_path), PROPERTIES
                )
                percentage = int(props.Get(BATTERY, "Percentage"))
                if 0 <= percentage <= 100:
                    result = percentage
            except (dbus.DBusException, ValueError, TypeError):
                result = None
        return result

    def hardware(self, timeout: float | None = None) -> protocol.HardwareInfo:
        def matcher(data: bytes):
            if len(data) > 4 and data[:3] == protocol.FRAME_START and data[4] == 0xC1:
                return protocol.parse_hardware_info(data)
            return None

        result = self._query(
            protocol.encode_hardware_request(self._next_sequence()),
            matcher,
            timeout,
        )
        return result or protocol.HardwareInfo()

    def close(self) -> None:
        if self.bus is None and self.device_path is None:
            return
        if self.bus is not None and self.notify_path:
            try:
                notify_iface = dbus.Interface(
                    self.bus.get_object(BLUEZ, self.notify_path), CHARACTERISTIC
                )
                notify_iface.StopNotify()
            except Exception:
                pass
        if self.bus is not None and self.device_path and self._connected_by_us:
            try:
                device_iface = dbus.Interface(
                    self.bus.get_object(BLUEZ, self.device_path), DEVICE
                )
                device_iface.Disconnect()
            except Exception:
                pass
        if self._signal is not None:
            try:
                self.bus.remove_signal_receiver(self._signal)
            except Exception:
                pass
        self.notify_path = None
        self.write_path = None
        self.battery_path = None
        self.device_path = None
        self.device_props = None
        self._pending = None
        self._loop = None
        self._connected_by_us = False
        self._signal = None
        self.bus = None
        self.manager = None
