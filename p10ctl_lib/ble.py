"""BlueZ D-Bus BLE transport for the Spigen SA-HP P10."""

import sys
import time

import dbus
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

from . import protocol
from .bluez import (
    ADAPTER,
    BATTERY,
    BLUEZ,
    CHAR_BATTERY_UUID,
    CHAR_NOTIFY_UUID,
    CHAR_WRITE_UUID,
    CHARACTERISTIC,
    DEVICE,
    OBJECT_MANAGER,
    PROPERTIES,
    discover_characteristics,
    find_adapter,
    find_device_candidates,
    has_write_char,
    list_characteristics,
    name_matches,
    uuid_matches,
)

SERVICES_TIMEOUT = 15.0
SCAN_TIMEOUT = 10.0
POLL_INTERVAL = 0.25


class BleError(RuntimeError):
    pass


class Device:
    def __init__(self, address: str | None = None, timeout: float = 3.0, debug: bool = False):
        self.address = address
        self.timeout = timeout
        self.debug = debug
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

    def _debug(self, message: str) -> None:
        if self.debug:
            print(f"p10ctl: {message}", file=sys.stderr)

    @staticmethod
    def _is_dbus_error(error, name: str) -> bool:
        get_name = getattr(error, "get_dbus_name", None)
        dbus_name = ""
        if callable(get_name):
            try:
                dbus_name = str(get_name() or "")
            except Exception:
                dbus_name = ""
        return name in dbus_name or name in str(error)

    def _name_matches(self, props) -> bool:
        return name_matches(props)

    def _has_write_char(self, objects, device_path: str) -> bool:
        return has_write_char(objects, device_path)

    def _get_prop(self, props_iface, props: dict, key: str):
        try:
            return props_iface.Get(DEVICE, key)
        except Exception:
            return props.get(key)

    def _wait_services_resolved(self, props_iface, path: str) -> bool:
        polls = max(1, int(SERVICES_TIMEOUT / POLL_INTERVAL))
        for attempt in range(polls):
            try:
                if bool(props_iface.Get(DEVICE, "ServicesResolved")):
                    return True
            except dbus.DBusException as error:
                self._debug(f"{path}: ServicesResolved query failed: {error}")
                return False
            if attempt + 1 < polls:
                time.sleep(POLL_INTERVAL)
        return False

    def _try_candidates(self, objects, attempted: set[str]) -> bool:
        for path, props in find_device_candidates(objects, self.address):
            if path in attempted:
                continue
            attempted.add(path)
            self._debug(f"trying {path}")
            obj = self.bus.get_object(BLUEZ, path)
            device_iface = dbus.Interface(obj, DEVICE)
            props_iface = dbus.Interface(obj, PROPERTIES)

            was_connected = bool(
                self._get_prop(props_iface, props, "Connected")
            )
            self._debug(f"{path}: Connected={was_connected}")
            self.device_path = path
            self.device_props = props
            self._connected_by_us = False
            self.write_path = None
            self.notify_path = None
            self.battery_path = None

            try:
                try:
                    # Device1.Connected can reflect Classic A2DP alone. Calling
                    # Connect() anyway lets BlueZ attach the missing BLE profile.
                    device_iface.Connect()
                    self._debug(f"{path}: Connect() succeeded")
                except dbus.DBusException as error:
                    if self._is_dbus_error(error, "AlreadyConnected"):
                        self._debug(f"{path}: Connect() AlreadyConnected (ignored)")
                    else:
                        raise

                if not was_connected:
                    self._connected_by_us = True

                resolved = self._wait_services_resolved(props_iface, path)
                self._debug(f"{path}: ServicesResolved={resolved}")
                if not resolved:
                    self._connected_by_us = False
                    continue

                fresh_objects = self.manager.GetManagedObjects()
                chars = discover_characteristics(fresh_objects, path)
                self.write_path = chars.write_path
                self.notify_path = chars.notify_path
                self.battery_path = chars.battery_path
                if not self.write_path:
                    self._debug(f"{path}: no writable RCSP characteristic found")
                    self._connected_by_us = False
                    continue

                self._debug(f"{path}: write characteristic {self.write_path}")
                if self.notify_path:
                    self._start_notify()
                self._signal = self.bus.add_signal_receiver(
                    self._on_properties_changed,
                    signal_name="PropertiesChanged",
                    dbus_interface=PROPERTIES,
                    path_keyword="path",
                )
                self._pending = None
                return True
            except dbus.DBusException as error:
                self._debug(f"{path}: attempt failed: {error}")
                self._connected_by_us = False
                self.write_path = None
                self.notify_path = None
                self.battery_path = None
                continue
        return False

    def _scan_for_le_devices(self, attempted: set[str]):
        """Run a short LE discovery to expose the BLE control endpoint."""
        objects = self.manager.GetManagedObjects()
        adapter_path = find_adapter(objects)
        if adapter_path is None:
            self._debug("LE scan skipped: no Adapter1 found")
            return objects

        adapter = dbus.Interface(self.bus.get_object(BLUEZ, adapter_path), ADAPTER)
        started = False
        seen_new: set[str] = set()
        self._debug(f"LE scan started via {adapter_path} (Transport=le)")
        try:
            adapter.SetDiscoveryFilter({"Transport": dbus.String("le")})
            try:
                adapter.StartDiscovery()
                started = True
            except dbus.DBusException as error:
                if not self._is_dbus_error(error, "InProgress"):
                    raise
                self._debug("LE discovery already in progress")

            polls = max(1, int(SCAN_TIMEOUT / POLL_INTERVAL))
            for attempt in range(polls):
                time.sleep(POLL_INTERVAL)
                objects = self.manager.GetManagedObjects()
                candidates = find_device_candidates(objects, self.address)
                for path, _props in candidates:
                    if path not in attempted and path not in seen_new:
                        seen_new.add(path)
                        self._debug(f"LE scan: new candidate {path}")
                if any(path not in attempted for path, _props in candidates) or any(
                    has_write_char(objects, path) for path, _props in candidates
                ):
                    break
        finally:
            if started:
                try:
                    adapter.StopDiscovery()
                    self._debug("LE scan stopped")
                except Exception as error:
                    self._debug(f"StopDiscovery failed: {error}")
        return self.manager.GetManagedObjects()

    def _print_debug_report(self, objects) -> None:
        """Best-effort stderr dump; must never mask the BleError being raised."""
        if not self.debug:
            return
        try:
            self._debug("BlueZ diagnostic report:")
            candidates = find_device_candidates(objects, self.address)
            if not candidates:
                target = f" with address {self.address}" if self.address else ""
                self._debug(f"no Device1 matched{target}")
                self._debug("Device1 objects present:")
                devices = sorted(
                    (
                        (str(path), interfaces.get(DEVICE, {}))
                        for path, interfaces in objects.items()
                        if DEVICE in interfaces
                    ),
                    key=lambda item: item[0],
                )
                if not devices:
                    self._debug("  (none)")
                for path, props in devices:
                    name = props.get("Name") or props.get("Alias") or ""
                    address = props.get("Address", "")
                    self._debug(
                        f"  device {path}: Name/Alias={name} Address={address} "
                        f"Connected={props.get('Connected')} "
                        f"ServicesResolved={props.get('ServicesResolved')}"
                    )
                    for char_path, uuid, flags in list_characteristics(objects, path):
                        self._debug(
                            f"    characteristic {char_path}: UUID={uuid} Flags={flags}"
                        )
                return

            for path, props in candidates:
                try:
                    props_iface = dbus.Interface(
                        self.bus.get_object(BLUEZ, path), PROPERTIES
                    )
                    connected = props_iface.Get(DEVICE, "Connected")
                    resolved = props_iface.Get(DEVICE, "ServicesResolved")
                    self._debug(
                        f"device {path}: Connected={connected} ServicesResolved={resolved}"
                    )
                except Exception as error:
                    self._debug(
                        f"device {path}: property query failed ({error}); snapshot "
                        f"Connected={props.get('Connected')} "
                        f"ServicesResolved={props.get('ServicesResolved')}"
                    )
                for char_path, uuid, flags in list_characteristics(objects, path):
                    self._debug(
                        f"  characteristic {char_path}: UUID={uuid} Flags={flags}"
                    )
        except Exception as error:
            self._debug(f"diagnostic report failed: {error}")

    def _start_notify(self) -> None:
        try:
            notify_iface = dbus.Interface(
                self.bus.get_object(BLUEZ, self.notify_path), CHARACTERISTIC
            )
            notify_iface.StartNotify()
        except dbus.DBusException as error:
            if (
                not self._is_dbus_error(error, "AlreadyNotifying")
                and "Already notifying" not in str(error)
            ):
                raise

    def open(self) -> None:
        DBusGMainLoop(set_as_default=True)
        self.bus = dbus.SystemBus()
        self.manager = dbus.Interface(
            self.bus.get_object(BLUEZ, "/"), OBJECT_MANAGER
        )
        objects = self.manager.GetManagedObjects()

        attempted: set[str] = set()
        if self._try_candidates(objects, attempted):
            return

        objects = self._scan_for_le_devices(attempted)
        # An LE advertisement can make the same dual-mode Device1 connectable
        # over its BLE bearer, so previously attempted paths must be retried.
        attempted.clear()
        if self._try_candidates(objects, attempted):
            return

        self._print_debug_report(objects)
        if not find_device_candidates(objects, self.address):
            raise BleError(
                "no Spigen SA-HP P10 found — pair it once with bluetoothctl, or pass --address"
            )
        raise BleError(
            "headphones connected but the RCSP write characteristic (ae01) was not found"
        )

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
