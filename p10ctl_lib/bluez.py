"""Pure BlueZ D-Bus object-tree helpers (no dbus/gi imports, fully unit-testable)."""

from typing import NamedTuple

BLUEZ = "org.bluez"
OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"
PROPERTIES = "org.freedesktop.DBus.Properties"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
SERVICE = "org.bluez.GattService1"
CHARACTERISTIC = "org.bluez.GattCharacteristic1"
GATT_DESCRIPTOR = "org.bluez.GattDescriptor1"
BATTERY = "org.bluez.Battery1"
BEARER_LE = "org.bluez.Bearer.LE1"
BEARER_BREDR = "org.bluez.Bearer.BREDR1"

BASE_UUID_SUFFIX = "-0000-1000-8000-00805f9b34fb"

SERVICE_RCSP_UUID = "0000a002-0000-1000-8000-00805f9b34fb"
SERVICE_JIELI_UUID = "0000ae00-0000-1000-8000-00805f9b34fb"

CHAR_WRITE_UUID = "0000ae01-0000-1000-8000-00805f9b34fb"
CHAR_NOTIFY_UUID = "0000ae02-0000-1000-8000-00805f9b34fb"
CHAR_BATTERY_UUID = "00002a19-0000-1000-8000-00805f9b34fb"
CHAR_RCSP_WRITE_UUID = "00000001-0000-1000-8000-00805f9b34fb"
CHAR_RCSP_NOTIFY_UUID = "00000002-0000-1000-8000-00805f9b34fb"
CCCD_UUID = "00002902-0000-1000-8000-00805f9b34fb"

WRITE_PAIRS = (
    (SERVICE_RCSP_UUID, CHAR_RCSP_WRITE_UUID),
    (SERVICE_JIELI_UUID, CHAR_WRITE_UUID),
)
NOTIFY_PAIRS = (
    (SERVICE_RCSP_UUID, CHAR_RCSP_NOTIFY_UUID),
    (SERVICE_JIELI_UUID, CHAR_NOTIFY_UUID),
)

WRITE_FLAGS = frozenset(("write", "write-without-response"))

_HEX_DIGITS = frozenset("0123456789abcdef")


class Characteristics(NamedTuple):
    write_path: str | None
    notify_path: str | None
    battery_path: str | None
    write_candidates: list[str]
    notify_candidates: list[str]
    write_flags: tuple[str, ...] = ()


def _expand_uuid(text: str) -> str:
    text = str(text).strip().lower()
    if len(text) == 4 and all(ch in _HEX_DIGITS for ch in text):
        return "0000" + text + BASE_UUID_SUFFIX
    if len(text) == 8 and all(ch in _HEX_DIGITS for ch in text):
        return text + BASE_UUID_SUFFIX
    return text


def uuid_matches(uuid: str, short: str) -> bool:
    return _expand_uuid(uuid) == _expand_uuid(short)


def name_matches(props) -> bool:
    for key in ("Name", "Alias"):
        value = str(props.get(key, "")).upper()
        if "SPIGEN" in value or "SA-HP" in value or "P10" in value:
            return True
    return False


def is_app_endpoint(props) -> bool:
    for key in ("Name", "Alias"):
        value = str(props.get(key, "")).upper()
        if "-APP" in value and (
            "SA-HP" in value or "P10" in value or "SPIGEN" in value
        ):
            return True
    return False


def find_adapter(objects) -> str | None:
    for path, interfaces in objects.items():
        if ADAPTER in interfaces:
            return str(path)
    return None


def _service_uuid_for(objects, char_path: str) -> str | None:
    parent = char_path.rsplit("/", 1)[0]
    parent_interfaces = objects.get(parent)
    if parent_interfaces is None:
        return None
    service = parent_interfaces.get(SERVICE)
    if not service:
        return None
    uuid = service.get("UUID")
    if uuid is None:
        return None
    return str(uuid)


def _pair_match(objects, path: str, char_uuid: str, pairs) -> int | None:
    """Return rank (0 for a002, 1 for ae00) when both char and parent service match."""
    service_uuid = _service_uuid_for(objects, path)
    if service_uuid is None:
        return None
    for rank, (service_pair, char_pair) in enumerate(pairs):
        if uuid_matches(service_uuid, service_pair) and uuid_matches(char_uuid, char_pair):
            return rank
    return None


def has_write_char(objects, device_path: str) -> bool:
    prefix = device_path + "/"
    for path, interfaces in objects.items():
        path = str(path)
        if not path.startswith(prefix):
            continue
        char = interfaces.get(CHARACTERISTIC)
        if not char:
            continue
        uuid = str(char.get("UUID", ""))
        flags = {str(v) for v in char.get("Flags", [])}
        if (
            _pair_match(objects, path, uuid, WRITE_PAIRS) is not None
            and flags & WRITE_FLAGS
        ):
            return True
    return False


def find_device_candidates(objects, address: str | None = None) -> list[tuple[str, dict]]:
    """Return matching Device1 objects ranked by write char, APP endpoint, Connected."""
    candidates = []
    for path, interfaces in objects.items():
        props = interfaces.get(DEVICE)
        if not props:
            continue
        if address is not None:
            if str(props.get("Address", "")).upper() != str(address).upper():
                continue
        elif not name_matches(props):
            continue
        path = str(path)
        rank = (
            has_write_char(objects, path),
            is_app_endpoint(props),
            bool(props.get("Connected", False)),
        )
        candidates.append((rank, path, props))

    candidates.sort(key=lambda item: item[0], reverse=True)
    return [(path, props) for _rank, path, props in candidates]


def discover_characteristics(objects, device_path: str) -> Characteristics:
    """Find the RCSP write/notify and battery characteristics under a device."""
    prefix = device_path + "/"
    write_candidates: list[tuple[int, str]] = []
    notify_candidates: list[tuple[int, str]] = []
    char_flags: dict[str, tuple[str, ...]] = {}
    battery_paths: list[str] = []

    for path, interfaces in objects.items():
        path = str(path)
        if not path.startswith(prefix):
            continue
        char = interfaces.get(CHARACTERISTIC)
        if not char:
            continue
        uuid = str(char.get("UUID", ""))
        flags = {str(v) for v in char.get("Flags", [])}
        char_flags[path] = tuple(sorted(flags))

        write_rank = _pair_match(objects, path, uuid, WRITE_PAIRS)
        if write_rank is not None and flags & WRITE_FLAGS:
            write_candidates.append((write_rank, path))
        notify_rank = _pair_match(objects, path, uuid, NOTIFY_PAIRS)
        if notify_rank is not None and "notify" in flags:
            notify_candidates.append((notify_rank, path))
        if uuid_matches(uuid, CHAR_BATTERY_UUID):
            battery_paths.append(path)

    write_candidates.sort()
    notify_candidates.sort()
    battery_paths.sort()

    write_path = write_candidates[0][1] if len(write_candidates) == 1 else None
    notify_path = notify_candidates[0][1] if len(notify_candidates) == 1 else None
    return Characteristics(
        write_path=write_path,
        notify_path=notify_path,
        battery_path=battery_paths[0] if battery_paths else None,
        write_candidates=[path for _rank, path in write_candidates],
        notify_candidates=[path for _rank, path in notify_candidates],
        write_flags=char_flags[write_path] if write_path is not None else (),
    )


def list_characteristics(objects, device_path: str) -> list[tuple[str, str, list[str]]]:
    """Return (path, UUID, sorted flags) for every GattCharacteristic1 under a device."""
    prefix = device_path + "/"
    result = []
    for path, interfaces in objects.items():
        path = str(path)
        if not path.startswith(prefix):
            continue
        char = interfaces.get(CHARACTERISTIC)
        if not char:
            continue
        result.append(
            (path, str(char.get("UUID", "")), sorted(str(v) for v in char.get("Flags", [])))
        )
    result.sort(key=lambda item: item[0])
    return result


def list_services(objects, device_path: str) -> list[tuple[str, str]]:
    """Return (path, UUID) for every GattService1 under a device, sorted by path."""
    prefix = device_path + "/"
    result = []
    for path, interfaces in objects.items():
        path = str(path)
        if not path.startswith(prefix):
            continue
        service = interfaces.get(SERVICE)
        if not service:
            continue
        result.append((path, str(service.get("UUID", ""))))
    result.sort(key=lambda item: item[0])
    return result


def bearer_info(interfaces) -> list[tuple[str, dict]]:
    """Return (interface, props) for the LE and BR/EDR bearers present on a device."""
    result = []
    for iface in (BEARER_LE, BEARER_BREDR):
        props = interfaces.get(iface)
        if props is not None:
            result.append((iface, dict(props)))
    return result


def find_cccd_path(objects, char_path: str | None) -> str | None:
    """Return the CCCD descriptor path under a characteristic, if present."""
    if not char_path:
        return None
    prefix = str(char_path).rstrip("/") + "/"
    matches = []
    for path, interfaces in objects.items():
        path = str(path)
        if not path.startswith(prefix):
            continue
        descriptor = interfaces.get(GATT_DESCRIPTOR)
        if not descriptor:
            continue
        if uuid_matches(str(descriptor.get("UUID", "")), CCCD_UUID):
            matches.append(path)
    if not matches:
        return None
    matches.sort()
    return matches[0]


def cccd_enabled(value) -> bool | None:
    """Map a CCCD value to enabled/disabled/unknown (None)."""
    if value is None:
        return None
    try:
        raw = bytes(value)
    except (TypeError, ValueError):
        return None
    if raw == b"\x01\x00":
        return True
    if raw == b"\x00\x00":
        return False
    return None
