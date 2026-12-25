"""Pure RCSP frame encoding/decoding for the Spigen SA-HP P10.

Protocol details follow the reference implementation
SurajPa05/Spigen-Audio-CTRL-Linux (MIT).
"""

from dataclasses import dataclass

FRAME_START = b"\xfe\xdc\xba"
FRAME_END = b"\xef"

OPCODE_BATTERY = 0x03
OPCODE_GAMING = 0xC0
OPCODE_HARDWARE = 0xC1
OPCODE_ANC = 0xFF

ANC_PROFILES = {
    "deep": (1, 1, 2),
    "adaptive": (1, 5, 0),
    "commuting": (1, 2, 0),
    "antiwind": (1, 4, 0),
    "transparency": (3, 1, 4),
    "off": (2, 0, 0),
}


@dataclass
class HardwareInfo:
    device_name: str | None = None
    firmware: str | None = None
    gaming_mode: bool | None = None


def pack_rcsp(opcode: int, payload: bytes, sequence: int = 1, has_response: bool = True) -> bytes:
    body = bytes((sequence & 0xFF,)) + payload
    flag = 0xC0 if has_response else 0x80
    length = len(body).to_bytes(2, "big")
    return FRAME_START + bytes((flag, opcode)) + length + body + FRAME_END


def apply_anc_quirk(b1: int, b2: int, b3: int) -> tuple[int, int, int]:
    if (b1, b2, b3) == (3, 1, 0):
        return (3, 2, 0)
    return (b1, b2, b3)


def anc_id_bytes(profile: str) -> tuple[int, int, int]:
    try:
        b1, b2, b3 = ANC_PROFILES[profile.lower()]
    except KeyError:
        valid = ", ".join(ANC_PROFILES)
        raise ValueError(f"unknown ANC profile {profile!r} (valid profiles: {valid})") from None
    return apply_anc_quirk(b1, b2, b3)


def encode_anc(profile: str, sequence: int = 1) -> bytes:
    b1, b2, b3 = anc_id_bytes(profile)
    payload = bytes((0x17, 0x03, b1, b2, b3))
    return pack_rcsp(OPCODE_ANC, payload, sequence)


def encode_gaming(enabled: bool, sequence: int = 1) -> bytes:
    payload = bytes((0x02, 0x05, 0x02 if enabled else 0x01))
    return pack_rcsp(OPCODE_GAMING, payload, sequence)


def encode_battery_request(sequence: int = 1) -> bytes:
    return pack_rcsp(OPCODE_BATTERY, b"\xff\xff\xff\xff\x00", sequence)


def encode_hardware_request(sequence: int = 1) -> bytes:
    return pack_rcsp(OPCODE_HARDWARE, b"\xff\xff\xff\xff", sequence)


def parse_battery(data: bytes) -> int | None:
    if len(data) < 10:
        return None
    if data[:3] != FRAME_START or data[4] != OPCODE_BATTERY:
        return None
    p = 8
    while p < len(data):
        tag_length = data[p]
        if tag_length <= 0 or p + tag_length >= len(data):
            break
        tag = data[p + 1]
        value_start = p + 2
        if tag == 1 and tag_length >= 2:
            level = data[value_start]
            return level if 0 <= level <= 100 else None
        p += tag_length + 1
    return None


def parse_hardware_info(data: bytes) -> HardwareInfo:
    info = HardwareInfo()
    if len(data) < 14:
        return info
    pointer = 13
    while pointer < len(data) - 2:
        tag_length = data[pointer]
        if tag_length <= 0 or pointer + 1 >= len(data):
            break
        tag = data[pointer + 1]
        value_length = tag_length - 1
        value_start = pointer + 2
        if value_start + value_length > len(data):
            break
        value = data[value_start:value_start + value_length]
        pointer += tag_length + 1
        if tag == 1:
            info.device_name = value.rstrip(b"\0").decode("utf-8", "replace")
        elif tag == 5:
            if value:
                info.gaming_mode = value[0] == 2
        elif tag == 9:
            info.firmware = value.rstrip(b"\0").decode("utf-8", "replace")
    return info
