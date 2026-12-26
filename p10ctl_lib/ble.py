"""BlueZ D-Bus BLE transport for the Spigen SA-HP P10."""

import os
import select
import sys
import threading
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
    GATT_DESCRIPTOR,
    OBJECT_MANAGER,
    PROPERTIES,
    WRITE_FLAGS,
    bearer_info,
    cccd_enabled,
    discover_characteristics,
    find_adapter,
    find_cccd_path,
    find_device_candidates,
    has_write_char,
    list_characteristics,
    list_services,
    name_matches,
    uuid_matches,
)

SERVICES_TIMEOUT = 15.0
SCAN_TIMEOUT = 10.0
POLL_INTERVAL = 0.25
MIN_WRITE_INTERVAL = 0.05
QUERY_RETRY_DELAY = 0.2
DEFAULT_TIMEOUT = 7.0
DEFAULT_QUERY_ATTEMPTS = 2
CCCD_POLL_TIMEOUT = 2.0
CCCD_POLL_INTERVAL = 0.05
NOTIFY_SETTLE = 0.2
FOLLOW_UP_DELAY = 0.08
AUTH_PROBE_SECONDS = 2.0
EQ_REPLY_TIMEOUT = 3.0


class BleError(RuntimeError):
    pass


class Device:
    def __init__(
        self,
        address: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        debug: bool = False,
    ):
        self.address = address
        self.timeout = timeout
        self.debug = debug
        self.listen_mode = False
        self.bus = None
        self.manager = None
        self.device_path = None
        self.device_props = None
        self.write_path = None
        self.notify_path = None
        self.battery_path = None
        self.notify_mtu: int | None = None
        self._frame_stream = protocol.FrameStream()
        self.write_flags: tuple[str, ...] = ()
        self._write_lock = threading.Lock()
        self._last_write_at: float | None = None
        self.loop = None
        self._loop = None
        self._pending = None
        self._collected: list | None = None
        self._sequence = 0
        self._probe_replies: list[bytes] = []
        self._probe_active = False
        self._connected_by_us = False
        self._signal = None
        self._notify_fd: int | None = None
        self._notify_thread: threading.Thread | None = None
        self._notify_stop = threading.Event()
        self._notification_count = 0

    def _debug(self, message: str) -> None:
        if self.debug:
            print(f"p10ctl: {message}", file=sys.stderr)

    def _log(self, message: str) -> None:
        if self.debug or self.listen_mode:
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

    def _debug_gatt_tree(self, objects, path: str) -> None:
        if not self.debug:
            return
        self._debug(f"GATT tree under {path}:")
        services = list_services(objects, path)
        service_paths = {svc_path for svc_path, _svc_uuid in services}
        grouped: dict[str, list[tuple[str, str, list[str]]]] = {
            svc_path: [] for svc_path in service_paths
        }
        ungrouped: list[tuple[str, str, list[str]]] = []
        for char_path, uuid, flags in list_characteristics(objects, path):
            parent = char_path.rsplit("/", 1)[0]
            if parent in service_paths:
                grouped[parent].append((char_path, uuid, flags))
            else:
                ungrouped.append((char_path, uuid, flags))
        for svc_path, svc_uuid in services:
            self._debug(f"  service {svc_path}: UUID={svc_uuid}")
            for char_path, uuid, flags in grouped.get(svc_path, []):
                self._debug(
                    f"    characteristic {char_path}: UUID={uuid} Flags={flags}"
                )
        for char_path, uuid, flags in ungrouped:
            self._debug(
                f"  characteristic {char_path}: UUID={uuid} Flags={flags} "
                "(no GattService1 object)"
            )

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
            self.write_flags = ()

            try:
                for iface, bearer_props in bearer_info(objects.get(path, {})):
                    self._debug(
                        f"{path}: {iface} {dict(sorted(bearer_props.items()))}"
                    )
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
                    self.write_flags = ()
                    continue

                fresh_objects = self.manager.GetManagedObjects()
                chars = discover_characteristics(fresh_objects, path)
                self._debug_gatt_tree(fresh_objects, path)
                for iface, bearer_props in bearer_info(fresh_objects.get(path, {})):
                    self._debug(
                        f"{path}: {iface} {dict(sorted(bearer_props.items()))}"
                    )
                self.write_path = chars.write_path
                self.notify_path = chars.notify_path
                self.battery_path = chars.battery_path
                self.write_flags = chars.write_flags
                self._debug(
                    f"{path}: write candidates={chars.write_candidates} "
                    f"notify candidates={chars.notify_candidates}"
                )
                self._debug(
                    f"{path}: write characteristic {self.write_path or 'none'}"
                )
                self._debug(
                    f"{path}: notify characteristic {self.notify_path or 'none'}"
                )
                if not self.write_path:
                    self._debug(f"{path}: no writable RCSP characteristic found")
                    self._connected_by_us = False
                    self.write_flags = ()
                    continue

                self._signal = self.bus.add_signal_receiver(
                    self._on_properties_changed,
                    signal_name="PropertiesChanged",
                    dbus_interface=PROPERTIES,
                    path_keyword="path",
                )
                if self.notify_path:
                    self._start_notify()
                self._pending = None
                return True
            except dbus.DBusException as error:
                self._debug(f"{path}: attempt failed: {error}")
                self._connected_by_us = False
                self.write_path = None
                self.notify_path = None
                self.battery_path = None
                self.write_flags = ()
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
                        (str(path), interfaces)
                        for path, interfaces in objects.items()
                        if DEVICE in interfaces
                    ),
                    key=lambda item: item[0],
                )
                if not devices:
                    self._debug("  (none)")
                for path, interfaces in devices:
                    props = interfaces.get(DEVICE, {})
                    name = props.get("Name") or props.get("Alias") or ""
                    address = props.get("Address", "")
                    self._debug(
                        f"  device {path}: Name/Alias={name} Address={address} "
                        f"Connected={props.get('Connected')} "
                        f"ServicesResolved={props.get('ServicesResolved')}"
                    )
                    for iface, bearer_props in bearer_info(interfaces):
                        self._debug(
                            f"  bearer {iface}: {dict(sorted(bearer_props.items()))}"
                        )
                    for svc_path, svc_uuid in list_services(objects, path):
                        self._debug(f"  service {svc_path}: UUID={svc_uuid}")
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
                for iface, bearer_props in bearer_info(objects.get(path, {})):
                    self._debug(
                        f"  bearer {iface}: {dict(sorted(bearer_props.items()))}"
                    )
                for svc_path, svc_uuid in list_services(objects, path):
                    self._debug(f"  service {svc_path}: UUID={svc_uuid}")
                for char_path, uuid, flags in list_characteristics(objects, path):
                    self._debug(
                        f"  characteristic {char_path}: UUID={uuid} Flags={flags}"
                    )
        except Exception as error:
            self._debug(f"diagnostic report failed: {error}")

    def _poll_cccd(self, timeout: float | None = None) -> bool | None:
        timeout = CCCD_POLL_TIMEOUT if timeout is None else timeout
        try:
            objects = self.manager.GetManagedObjects()
        except Exception as error:
            self._debug(f"notify: CCCD lookup failed: {error}")
            return None
        cccd_path = find_cccd_path(objects, self.notify_path)
        if cccd_path is None:
            self._debug(f"notify: CCCD not found for {self.notify_path}")
            return None
        polls = max(1, int(timeout / CCCD_POLL_INTERVAL))
        raw = b""
        enabled = None
        for attempt in range(polls):
            try:
                iface = dbus.Interface(
                    self.bus.get_object(BLUEZ, cccd_path), GATT_DESCRIPTOR
                )
                raw = bytes(iface.ReadValue({}))
            except Exception as error:
                self._debug(f"notify: CCCD {cccd_path} ReadValue failed: {error}")
                return None
            enabled = cccd_enabled(raw)
            if enabled is True:
                self._debug(f"notify: CCCD {cccd_path} = 01 00 (enabled)")
                return True
            if attempt + 1 < polls:
                time.sleep(CCCD_POLL_INTERVAL)
        if enabled is False:
            self._debug(f"notify: CCCD {cccd_path} = 00 00 (DISABLED)")
            return False
        self._debug(f"notify: CCCD {cccd_path} = {raw.hex(' ')} (unknown)")
        return None

    def _notify_fd_reader(self, fd: int, path: str | None) -> None:
        while not self._notify_stop.is_set():
            try:
                readable, _, _ = select.select([fd], [], [], 0.1)
            except (OSError, ValueError):
                break
            if not readable:
                continue
            try:
                data = os.read(fd, 512)
            except OSError:
                break
            if not data:
                break
            self._handle_notification(path, data)

    def _acquire_notify(self) -> bool:
        try:
            notify_iface = dbus.Interface(
                self.bus.get_object(BLUEZ, self.notify_path), CHARACTERISTIC
            )
            fd, mtu = notify_iface.AcquireNotify({})
            fd_num = getattr(fd, "take", lambda: fd)()
            self._debug(f"notify: AcquireNotify ok fd={fd_num} mtu={mtu}")
        except Exception as error:
            if (
                self._is_dbus_error(error, "InProgress")
                or "InProgress" in str(error)
            ):
                self._debug(
                    "notify: AcquireNotify InProgress (notify already active, "
                    f"treated as subscribed): {error}"
                )
                return True
            self._debug(f"notify: AcquireNotify failed: {error}")
            return False
        self._notify_fd = fd_num
        self._notify_stop.clear()
        thread = threading.Thread(
            target=self._notify_fd_reader,
            args=(fd_num, self.notify_path),
            name="p10ctl-notify",
            daemon=True,
        )
        self._notify_thread = thread
        thread.start()
        return True

    def _log_notify_mtu(self) -> None:
        if not self.notify_path:
            return
        try:
            props = dbus.Interface(
                self.bus.get_object(BLUEZ, self.notify_path), PROPERTIES
            )
            mtu = props.Get(CHARACTERISTIC, "MTU")
        except Exception as error:
            self._debug(f"notify: MTU {self.notify_path} = unknown ({error})")
            return
        try:
            value = int(mtu)
        except (TypeError, ValueError) as error:
            self._debug(f"notify: MTU {self.notify_path} = unknown ({error})")
            return
        self.notify_mtu = value
        if value <= 23:
            self._debug(
                f"notify: MTU {self.notify_path} = {value} "
                f"(small: replies > {value - 3} bytes cannot fit in one notification)"
            )
        else:
            self._debug(f"notify: MTU {self.notify_path} = {value}")

    def _start_notify(self) -> bool:
        started = False
        try:
            notify_iface = dbus.Interface(
                self.bus.get_object(BLUEZ, self.notify_path), CHARACTERISTIC
            )
            result = notify_iface.StartNotify()
            self._debug(f"notify: StartNotify() -> {result!r}")
            started = True
        except dbus.DBusException as error:
            if (
                self._is_dbus_error(error, "AlreadyNotifying")
                or "Already notifying" in str(error)
            ):
                self._debug(
                    "notify: StartNotify() AlreadyNotifying "
                    f"(treated as subscribed): {error}"
                )
                started = True
            else:
                self._debug(f"notify: StartNotify() failed: {error}")
                started = False

        self._log_notify_mtu()
        if started:
            cccd = self._poll_cccd()
            if cccd is not True:
                self._debug(
                    "notify: subscription active via StartNotify "
                    f"(CCCD not confirmed: {cccd!r})"
                )
            time.sleep(NOTIFY_SETTLE)
            return True
        if self._acquire_notify():
            time.sleep(NOTIFY_SETTLE)
            return True
        self._debug(
            "notify: no subscription (StartNotify and AcquireNotify both failed)"
        )
        return False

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
            "headphones connected but the RCSP write characteristic (ae01) was not found "
            "(the SA-HP P10-APP control endpoint only advertises while classic audio is "
            "disconnected; see README)"
        )

    def listen(self, seconds: float) -> int:
        self._notification_count = 0
        loop = GLib.MainLoop()
        self._loop = loop

        def on_timeout():
            if self._loop is not None:
                self._loop.quit()
            return False

        source_id = GLib.timeout_add(max(1, int(seconds * 1000)), on_timeout)
        try:
            loop.run()
        finally:
            try:
                GLib.source_remove(source_id)
            except Exception:
                pass
            self._loop = None
        count = self._notification_count
        self._log(f"listen: {count} notification(s) in {seconds}s")
        return count

    def _handle_notification(self, path: str | None, data: bytes) -> None:
        self._log(f"notification: {path} hex={data.hex()}")
        if self._probe_active:
            self._probe_replies.append(bytes(data))
        if self.listen_mode:
            self._notification_count += 1
        if self.notify_path is not None and path != self.notify_path:
            return
        for frame in self._frame_stream.feed(data):
            self._dispatch_frame(frame)

    def _dispatch_frame(self, data: bytes) -> None:
        if self._collected is not None:
            matcher, _ = self._pending
            value = matcher(data)
            if value is not None:
                self._collected.append(value)
            return
        if self._pending is None:
            return
        matcher, _ = self._pending
        value = matcher(data)
        if value is not None:
            self._pending = (matcher, value)
            if self._loop is not None:
                loop = self._loop
                if threading.current_thread() is threading.main_thread():
                    loop.quit()
                else:
                    idle_add = getattr(GLib, "idle_add", None)
                    if callable(idle_add):
                        idle_add(loop.quit)
                    else:
                        loop.quit()

    def _on_properties_changed(self, interface, changed, invalidated, path=None):
        if interface == DEVICE:
            if self.listen_mode:
                for key in ("Connected", "ServicesResolved"):
                    if key in changed:
                        self._log(
                            f"device property: {key}={bool(changed[key])}"
                        )
            return
        if interface != CHARACTERISTIC or "Value" not in changed:
            return
        data = bytes(changed["Value"])
        self._handle_notification(path, data)

    def _next_sequence(self) -> int:
        self._sequence = (self._sequence % 255) + 1
        return self._sequence

    def _wait_for_write_slot(self) -> None:
        if self._last_write_at is None:
            return
        remaining = MIN_WRITE_INTERVAL - (time.monotonic() - self._last_write_at)
        if remaining > 0:
            self._debug(f"rate limit: waiting {remaining:.3f}s before next write")
            time.sleep(remaining)

    def _write(self, packet: bytes) -> None:
        try:
            protocol.validate_write_frame(packet)
        except protocol.FrameRefused as error:
            self._log(f"write: refused {packet.hex()}: {error}")
            raise BleError(f"refusing to write: {error}") from error
        if self.write_path is None:
            raise BleError("refusing to write: no RCSP write characteristic")
        if not (set(self.write_flags) & WRITE_FLAGS):
            raise BleError(
                "refusing to write: RCSP write characteristic flags do not allow writing"
            )
        if self.bus is None:
            raise BleError("refusing to write: not connected")
        with self._write_lock:
            self._wait_for_write_slot()
            try:
                obj = self.bus.get_object(BLUEZ, self.write_path)
                props = dbus.Interface(obj, PROPERTIES)
                flags = {str(v) for v in props.Get(CHARACTERISTIC, "Flags")}
                if not (flags & WRITE_FLAGS):
                    raise BleError(
                        "refusing to write: RCSP write characteristic is not writable"
                    )
                if self.notify_mtu is not None and len(packet) > self.notify_mtu - 3:
                    raise BleError(
                        f"refusing to write: frame is {len(packet)} bytes but the MTU is "
                        f"{self.notify_mtu} ({self.notify_mtu - 3} bytes usable) — no chunking implemented"
                    )
                write_type = "command" if "write-without-response" in flags else "request"
                self._debug(
                    f"write: path={self.write_path} type={write_type} hex={packet.hex()}"
                )
                characteristic = dbus.Interface(obj, CHARACTERISTIC)
                self._last_write_at = time.monotonic()
                result = characteristic.WriteValue(
                    dbus.ByteArray(packet), {"type": dbus.String(write_type)}
                )
                self._debug(f"write: WriteValue returned {result!r}")
            except dbus.DBusException as error:
                raise BleError(f"write failed: {error}") from error

    def _query(
        self,
        packet: bytes,
        matcher,
        timeout: float | None = None,
        attempts: int = DEFAULT_QUERY_ATTEMPTS,
        follow_up=None,
        collect_all=False,
    ):
        if self.write_path is None:
            return [] if collect_all else None
        if self.notify_path is None and not self.debug:
            return [] if collect_all else None
        wait = timeout if timeout is not None else self.timeout
        result = [] if collect_all else None
        current_packet = packet
        current_follow_up = follow_up
        for attempt in range(1, attempts + 1):
            self._frame_stream.reset()
            collected = [] if collect_all else None
            self._pending = (matcher, None)
            if collect_all:
                self._collected = collected
            loop = GLib.MainLoop()
            self._loop = loop
            timed_out = [False]

            def on_timeout():
                timed_out[0] = True
                if self._loop is not None:
                    self._loop.quit()
                return False

            self._debug(
                f"query: attempt {attempt}/{attempts}, waiting up to {wait:.1f}s "
                f"(notify={self.notify_path or 'none'})"
            )
            source_id = GLib.timeout_add(int(wait * 1000), on_timeout)
            try:
                self._write(current_packet)
                if current_follow_up is not None:
                    time.sleep(FOLLOW_UP_DELAY)
                    self._write(current_follow_up)
                if collect_all:
                    loop.run()
                elif self._pending[1] is None:
                    loop.run()
            finally:
                if collect_all:
                    self._collected = None
                if not timed_out[0]:
                    try:
                        GLib.source_remove(source_id)
                    except Exception:
                        pass
                self._loop = None
            result = collected if collect_all else self._pending[1]
            if collect_all:
                if collected:
                    break
            elif result is not None:
                break
            if attempt < attempts:
                time.sleep(QUERY_RETRY_DELAY)
                if follow_up is not None:
                    current_packet = self._with_sequence(
                        packet, self._next_sequence()
                    )
                    current_follow_up = self._with_sequence(
                        follow_up, self._next_sequence()
                    )
        if collect_all:
            if not result:
                self._debug("query: no matching notification before timeout")
            return result
        if result is None:
            self._debug("query: no matching notification before timeout")
        return result

    @staticmethod
    def _with_sequence(frame: bytes, sequence: int) -> bytes:
        updated = bytearray(frame)
        updated[7] = sequence & 0xFF
        return bytes(updated)

    def anc(self, profile: str, level: int | None = None) -> bytes:
        packet = protocol.encode_anc(profile, self._next_sequence(), level)
        self._write(packet)
        return packet

    def anc_read(self, timeout: float | None = None) -> tuple[int, int, int] | None:
        def matcher(data: bytes):
            return protocol.parse_anc_read(data)

        reading = self._query(
            protocol.encode_anc_read(self._next_sequence()), matcher, timeout
        )
        self._log(f"anc: read reply mode/scene/level={reading!r}")
        return reading

    def eq_apply(self, gains, master=None, timeout=None) -> protocol.EqApplyResult:
        normalized = protocol.normalize_eq_gains(gains)
        master_db = (
            protocol.eq_headroom_master(normalized)
            if master is None
            else protocol.normalize_eq_master(master)
        )
        wait = timeout if timeout is not None else EQ_REPLY_TIMEOUT
        tried = []
        for version in ("v2", "v1"):
            sequence = self._next_sequence()
            if version == "v2":
                packet = protocol.encode_eq_v2(normalized, master_db, sequence)
            else:
                packet = protocol.encode_eq_v1(normalized, master_db, sequence)

            def matcher(data: bytes, sequence=sequence):
                frame = protocol.parse_frame(data)
                if (
                    frame is None
                    or frame.is_command
                    or frame.opcode != protocol.OPCODE_CUSTOM
                    or frame.sequence != sequence
                ):
                    return None
                return (frame.status, frame.payload)

            reply = self._query(packet, matcher, wait, attempts=1)
            tried.append(version)
            if reply is not None:
                status, payload = reply
                self._log(
                    f"eq: apply {version} seq={sequence} status={status} "
                    f"master={master_db} reply={payload.hex()}"
                )
                return protocol.EqApplyResult(
                    ok=status == 0,
                    version=version,
                    status=status,
                    master=master_db,
                    payload=payload,
                    tried=tuple(tried),
                )
            self._log(
                f"eq: apply {version} seq={sequence} no reply — reading back"
            )
            readback = self.eq_read(wait)
            if (
                readback is not None
                and readback.profile is not None
                and protocol.eq_curve_matches(normalized, readback.profile)
            ):
                self._log(
                    f"eq: apply {version} confirmed by read-back: "
                    f"{readback.raw.hex()}"
                )
                return protocol.EqApplyResult(
                    ok=True,
                    version=version,
                    status=None,
                    master=master_db,
                    payload=readback.raw,
                    tried=tuple(tried),
                    readback_confirmed=True,
                )
            self._log(f"eq: apply {version} read-back does not match (or failed)")
        self._log("eq: apply: no reply to v2 (0x22) or v1 (0x20) write")
        return protocol.EqApplyResult(
            ok=False,
            version="none",
            status=None,
            master=master_db,
            payload=None,
            tried=tuple(tried),
        )

    def eq_read(self, timeout: float | None = None) -> protocol.EqReadResult | None:
        for version, attr, encoder in (
            ("v2", 0x22, protocol.encode_eq_read_v2),
            ("v1", 0x20, protocol.encode_eq_read),
        ):
            sequence = self._next_sequence()

            def matcher(data: bytes, attr=attr, version=version):
                reply = protocol.parse_custom_reply(data)
                if reply is None or reply[0] != attr:
                    return None
                frame = protocol.parse_frame(data)
                profile = protocol.parse_eq_reply(data)
                return protocol.EqReadResult(
                    version=version,
                    profile=profile,
                    raw=frame.payload if frame else b"",
                )

            result = self._query(encoder(sequence), matcher, timeout, attempts=1)
            if result is not None:
                if result.profile is not None:
                    self._log(
                        f"eq: read {version} reply mode={result.profile.mode} "
                        f"master={result.profile.master_gain} "
                        f"gains={result.profile.gains}"
                    )
                else:
                    self._log(
                        f"eq: read {version} unparsable "
                        f"reply={result.raw.hex()}"
                    )
                return result
            self._log(f"eq: read {version} probe no reply")
        self._log("eq: read probe FE 01 22 and FE 01 20 got no reply")
        return None

    def gaming(self, enabled: bool) -> bytes:
        packet = protocol.encode_gaming(enabled, self._next_sequence())
        self._write(packet)
        return packet

    def battery(self, timeout: float | None = None) -> int | None:
        """Return the battery percent (0..100), or None.

        Sends GetTargetInfo (0x03) then GetAdvInfo (0xC1) 80 ms later, and
        collects every notification for the whole query window (the 0x03 reply
        does not end the wait). The battery number comes only from TLV type 0
        of the 0xC1 reply. Falls back to standard Battery 2a19 and BlueZ
        Battery1.Percentage when no 0xC1 battery value is seen.
        """

        def matcher(data: bytes):
            frame = protocol.parse_frame(data)
            if frame is None or frame.is_command or frame.status != 0:
                return None
            if frame.opcode == protocol.OPCODE_GET_ADV_INFO:
                info = protocol.parse_adv_info(data)
                return ("adv", info) if info is not None else None
            if frame.opcode == protocol.OPCODE_GET_TARGET_INFO:
                return ("target", protocol.parse_target_battery(data))
            return None

        result = None
        if self.write_path:
            first = protocol.encode_target_info_request(self._next_sequence())
            follow = protocol.encode_adv_info_request(self._next_sequence())
            replies = self._query(
                first,
                matcher,
                timeout,
                follow_up=follow,
                collect_all=True,
            ) or []
            adv_logged = False
            for kind, value in replies:
                if kind == "target":
                    self._log(
                        f"battery: 0x03 reply parsed battery={value!r} "
                        "(not a battery source, ignored)"
                    )
                elif kind == "adv":
                    if not adv_logged:
                        adv_logged = True
                        self._log(
                            f"battery: 0xC1 reply battery={value.battery_level!r} "
                            f"charging={value.charging!r} "
                            f"name={value.device_name!r} "
                            f"language={value.language!r} "
                            f"gaming={value.gaming_mode!r}"
                        )
                    if result is None and value.battery_level is not None:
                        result = value.battery_level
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

    def hardware(self, timeout: float | None = None) -> protocol.AdvInfo:
        def matcher(data: bytes):
            frame = protocol.parse_frame(data)
            if frame is None or frame.is_command:
                return None
            if (
                frame.opcode != protocol.OPCODE_GET_ADV_INFO
                or frame.status != 0
            ):
                return None
            return protocol.parse_adv_info(data)

        result = self._query(
            protocol.encode_adv_info_request(self._next_sequence()),
            matcher,
            timeout,
        )
        return result if result is not None else protocol.AdvInfo()

    def auth_probe(self, seconds: float = AUTH_PROBE_SECONDS) -> int:
        self._probe_replies = []
        self._probe_active = True
        try:
            self._debug(
                f"auth: writing reset frame {protocol.AUTH_RESET_FRAME.hex()}"
            )
            self._write(protocol.AUTH_RESET_FRAME)
            self.listen(seconds)
        finally:
            self._probe_active = False
        replies = self._probe_replies
        if replies:
            sizes = ", ".join(str(len(r)) for r in replies)
            self._log(
                f"auth: {len(replies)} reply(ies) in {seconds:.1f}s (bytes: {sizes})"
            )
            if any(len(r) == 17 for r in replies):
                self._log(
                    "auth: 17-byte reply seen — RcspAuth gate likely present"
                )
            else:
                self._log(
                    "auth: no 17-byte reply — no challenge/response answer"
                )
        else:
            self._log(f"auth: no reply in {seconds:.1f}s")
        return len(replies)

    def close(self) -> None:
        self._probe_replies = []
        self._probe_active = False
        self._frame_stream.reset()
        self.notify_mtu = None
        self._notify_stop.set()
        thread = self._notify_thread
        self._notify_thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        fd = self._notify_fd
        self._notify_fd = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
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
        self.write_flags = ()
        self._last_write_at = None
        self.device_path = None
        self.device_props = None
        self._pending = None
        self._collected = None
        self._loop = None
        self._connected_by_us = False
        self._signal = None
        self._notification_count = 0
        self.listen_mode = False
        self.bus = None
        self.manager = None
