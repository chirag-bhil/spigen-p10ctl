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

ALLOWED_FLAGS = (0xC0, 0x80)
REMAP_KEYS = frozenset((3, 5, 7))
REMAP_ACTIONS = frozenset((1, 2, 3, 5))
REMAP_FUNCTION_MAX = 127


class FrameRefused(ValueError):
    """Outgoing frame is not on the documented allowlist (docs/PROTOCOL.md)."""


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


def validate_write_frame(frame) -> None:
    """Refuse any frame not on the docs/PROTOCOL.md allowlist; raise FrameRefused."""
    if not isinstance(frame, (bytes, bytearray)):
        raise FrameRefused("frame must be bytes")
    frame = bytes(frame)
    if len(frame) < 8:
        raise FrameRefused("frame too short (minimum 8 bytes)")
    if frame[:3] != FRAME_START:
        raise FrameRefused("frame does not start with FE DC BA")
    if frame[-1] != 0xEF:
        raise FrameRefused("frame does not end with EF")

    flags = frame[3]
    opcode = frame[4]
    length = int.from_bytes(frame[5:7], "big")
    sequence = frame[7]
    body = frame[7:-1]
    payload = body[1:]

    if length != len(body):
        raise FrameRefused(
            f"length field {length} does not match body length {len(body)}"
        )
    if flags not in ALLOWED_FLAGS:
        raise FrameRefused(
            f"flags 0x{flags:02x} is not an allowed command flag "
            f"({'/'.join(f'0x{f:02x}' for f in ALLOWED_FLAGS)})"
        )
    if sequence == 0:
        raise FrameRefused("sequence 0 is reserved")

    if opcode == OPCODE_BATTERY:
        if payload != b"\xff\xff\xff\xff\x00":
            raise FrameRefused(
                f"opcode 0x03 payload {payload.hex()} is not the allowed battery request"
            )
    elif opcode == OPCODE_HARDWARE:
        if payload != b"\xff\xff\xff\xff":
            raise FrameRefused(
                f"opcode 0xC1 payload {payload.hex()} is not the allowed hardware request"
            )
    elif opcode == OPCODE_GAMING:
        allowed_gaming = (b"\x02\x05\x02", b"\x02\x05\x01")
        is_remap = (
            len(payload) == 5
            and payload[0] == 0x04
            and payload[1] == 0x02
            and payload[2] in REMAP_KEYS
            and payload[3] in REMAP_ACTIONS
            and payload[4] <= REMAP_FUNCTION_MAX
        )
        if payload not in allowed_gaming and not is_remap:
            raise FrameRefused(
                f"opcode 0xC0 payload {payload.hex()} is not an allowed gaming or remap frame"
            )
    elif opcode == OPCODE_ANC:
        if payload[:1] == b"\x20":
            raise FrameRefused("opcode 0xFF EQ frames are not exposed by this tool")
        allowed_anc = frozenset(ANC_PROFILES.values())
        if (
            len(payload) != 5
            or payload[0] != 0x17
            or payload[1] != 0x03
            or tuple(payload[2:5]) not in allowed_anc
        ):
            raise FrameRefused(
                f"opcode 0xFF payload {payload.hex()} is not a documented ANC frame"
            )
    else:
        raise FrameRefused(f"opcode 0x{opcode:02x} is not on the allowlist")


def is_allowed_frame(frame) -> bool:
    """True only if validate_write_frame(frame) does not raise."""
    try:
        validate_write_frame(frame)
    except FrameRefused:
        return False
    return True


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
