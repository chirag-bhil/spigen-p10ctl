"""Pure BlueZ D-Bus object-tree helpers (no dbus/gi imports, fully unit-testable)."""

from typing import NamedTuple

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

WRITE_FLAGS = frozenset(("write", "write-without-response"))


class Characteristics(NamedTuple):
    write_path: str | None
    notify_path: str | None
    battery_path: str | None
    write_candidates: list[str]
    notify_candidates: list[str]


def uuid_matches(uuid: str, short: str) -> bool:
    uuid = str(uuid).lower()
    short = str(short).lower()
    return uuid.startswith(f"0000{short}-") or uuid == short or short in uuid.split("-")[0]


def name_matches(props) -> bool:
    for key in ("Name", "Alias"):
        value = str(props.get(key, "")).upper()
        if "SPIGEN" in value or "SA-HP" in value or "P10" in value:
            return True
    return False


def find_adapter(objects) -> str | None:
    for path, interfaces in objects.items():
        if ADAPTER in interfaces:
            return str(path)
    return None


def has_write_char(objects, device_path: str) -> bool:
    prefix = device_path + "/"
    for path, interfaces in objects.items():
        if not str(path).startswith(prefix):
            continue
        char = interfaces.get(CHARACTERISTIC)
        if not char:
            continue
        uuid = str(char.get("UUID", ""))
        flags = {str(v) for v in char.get("Flags", [])}
        if (uuid_matches(uuid, "ae01") or uuid_matches(uuid, "0001")) and flags & WRITE_FLAGS:
            return True
    return False


def find_device_candidates(objects, address: str | None = None) -> list[tuple[str, dict]]:
    """Return matching Device1 objects ranked by (has write char, Connected)."""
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
        rank = (has_write_char(objects, path), bool(props.get("Connected", False)))
        candidates.append((rank, path, props))

    candidates.sort(key=lambda item: item[0], reverse=True)
    return [(path, props) for _rank, path, props in candidates]


def discover_characteristics(objects, device_path: str) -> Characteristics:
    """Find the RCSP write/notify and battery characteristics under a device."""
    prefix = device_path + "/"
    write_candidates: list[tuple[int, str]] = []
    notify_candidates: list[tuple[int, str]] = []
    battery_path = None

    for path, interfaces in objects.items():
        path = str(path)
        if not path.startswith(prefix):
            continue
        char = interfaces.get(CHARACTERISTIC)
        if not char:
            continue
        uuid = str(char.get("UUID", "")).lower()
        flags = {str(v) for v in char.get("Flags", [])}

        if (uuid_matches(uuid, "ae01") or uuid_matches(uuid, "0001")) and flags & WRITE_FLAGS:
            write_candidates.append((0 if uuid_matches(uuid, "ae01") else 1, path))
        if (uuid_matches(uuid, "ae02") or uuid_matches(uuid, "0002")) and "notify" in flags:
            notify_candidates.append((0 if uuid_matches(uuid, "ae02") else 1, path))
        if uuid_matches(uuid, "2a19") and battery_path is None:
            battery_path = path

    write_candidates.sort()
    notify_candidates.sort()
    return Characteristics(
        write_path=write_candidates[0][1] if write_candidates else None,
        notify_path=notify_candidates[0][1] if notify_candidates else None,
        battery_path=battery_path,
        write_candidates=[path for _rank, path in write_candidates],
        notify_candidates=[path for _rank, path in notify_candidates],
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
