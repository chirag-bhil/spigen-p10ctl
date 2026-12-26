"""Pure RCSP frame encoding/decoding for the Spigen SA-HP P10.

Protocol details confirmed against Depth118/Spigen-Audio-CTRL (official app HCI
log + decompiled RCSP library) and the SurajPa05/Spigen-Audio-CTRL-Linux reference
(MIT).
"""

from dataclasses import dataclass

FRAME_START = b"\xfe\xdc\xba"
FRAME_END = b"\xef"

OPCODE_GET_TARGET_INFO = 0x03
OPCODE_SET_ADV_INFO = 0xC0
OPCODE_GET_ADV_INFO = 0xC1
OPCODE_SYSTEM_OPERATION = 0xC5
OPCODE_CUSTOM = 0xFF

AUTH_RESET_FRAME = bytes.fromhex("fedcbac00600020001ef")

ANC_READ_PAYLOAD = bytes((0xFE, 0x01, 0x17))

ANC_PROFILES = {
    "deep": (1, 1, 2),
    "adaptive": (1, 5, 0),
    "commuting": (1, 2, 0),
    "antiwind": (1, 4, 0),
    "transparency": (3, 1, 4),
    "off": (2, 0, 0),
}

ANC_LEVEL_MIN = 0
ANC_LEVEL_MAX = 4
ANC_LEVELS = tuple(range(ANC_LEVEL_MIN, ANC_LEVEL_MAX + 1))
ANC_SCENES = frozenset(
    (mode, scene) for mode, scene, _level in ANC_PROFILES.values()
)

ANC_SCENE_NAMES = {
    (mode, scene): name
    for name, (mode, scene, _level) in ANC_PROFILES.items()
}
ANC_SCENE_NAMES[(3, 2)] = "transparency"

ALLOWED_FLAGS = (0xC0, 0x80)
REMAP_KEYS = frozenset((3, 5, 7))
REMAP_ACTIONS = frozenset((1, 2, 3, 5))
REMAP_FUNCTION_MAX = 127


class FrameRefused(ValueError):
    """Outgoing frame is not on the documented allowlist (docs/PROTOCOL.md)."""


@dataclass
class Frame:
    flags: int
    opcode: int
    status: int | None = None
    sequence: int | None = None
    payload: bytes = b""

    @property
    def is_command(self) -> bool:
        return bool(self.flags & 0x80)


@dataclass
class AdvInfo:
    battery_level: int | None = None
    charging: bool | None = None
    device_name: str | None = None
    language: str | None = None
    gaming_mode: bool | None = None


HardwareInfo = AdvInfo


def pack_rcsp(opcode: int, payload: bytes, sequence: int = 1, has_response: bool = True) -> bytes:
    body = bytes((sequence & 0xFF,)) + payload
    flag = 0xC0 if has_response else 0x80
    length = len(body).to_bytes(2, "big")
    return FRAME_START + bytes((flag, opcode)) + length + body + FRAME_END


def parse_frame(data) -> Frame | None:
    """Parse one complete RCSP frame; return None if malformed or truncated."""
    if not isinstance(data, (bytes, bytearray)):
        return None
    data = bytes(data)
    if len(data) < 8:
        return None
    if data[:3] != FRAME_START or data[-1:] != FRAME_END:
        return None

    flags = data[3]
    opcode = data[4]
    length = int.from_bytes(data[5:7], "big")
    body = data[7:-1]
    if length != len(body):
        return None

    if flags & 0x80:
        # Command body: [sequence][payload...]
        if len(body) < 1:
            return None
        return Frame(
            flags=flags,
            opcode=opcode,
            status=None,
            sequence=body[0],
            payload=body[1:],
        )

    # Response body: [status][sequence][payload...]
    if len(body) < 2:
        return None
    return Frame(
        flags=flags,
        opcode=opcode,
        status=body[0],
        sequence=body[1],
        payload=body[2:],
    )


def apply_anc_quirk(b1: int, b2: int, b3: int) -> tuple[int, int, int]:
    if (b1, b2, b3) == (3, 1, 0):
        return (3, 2, 0)
    return (b1, b2, b3)


def anc_id_bytes(profile: str, level: int | None = None) -> tuple[int, int, int]:
    try:
        b1, b2, b3 = ANC_PROFILES[profile.lower()]
    except KeyError:
        valid = ", ".join(ANC_PROFILES)
        raise ValueError(f"unknown ANC profile {profile!r} (valid profiles: {valid})") from None
    if level is None:
        return apply_anc_quirk(b1, b2, b3)
    if (
        isinstance(level, bool)
        or not isinstance(level, int)
        or not ANC_LEVEL_MIN <= level <= ANC_LEVEL_MAX
    ):
        raise ValueError(
            f"invalid ANC level {level!r}: must be an integer from "
            f"{ANC_LEVEL_MIN} to {ANC_LEVEL_MAX} (0..4)"
        )
    return (b1, b2, level)


def encode_anc(
    profile: str, sequence: int = 1, level: int | None = None
) -> bytes:
    b1, b2, b3 = anc_id_bytes(profile, level)
    payload = bytes((0x17, 0x03, b1, b2, b3))
    return pack_rcsp(OPCODE_CUSTOM, payload, sequence)


def encode_anc_read(sequence: int = 1) -> bytes:
    return pack_rcsp(OPCODE_CUSTOM, ANC_READ_PAYLOAD, sequence)


def anc_scene_name(mode, scene=None) -> str | None:
    if scene is None:
        if not isinstance(mode, (tuple, list)) or len(mode) != 2:
            return None
        mode, scene = mode
    if isinstance(mode, bool) or isinstance(scene, bool):
        return None
    if not isinstance(mode, int) or not isinstance(scene, int):
        return None
    return ANC_SCENE_NAMES.get((mode, scene))


def anc_profile_name(ids) -> str | None:
    try:
        values = tuple(ids)
    except TypeError:
        return None
    if len(values) < 2:
        return None
    return anc_scene_name(values[0], values[1])


def encode_gaming(enabled: bool, sequence: int = 1) -> bytes:
    payload = bytes((0x02, 0x05, 0x02 if enabled else 0x01))
    return pack_rcsp(OPCODE_SET_ADV_INFO, payload, sequence)


def encode_adv_info_request(sequence: int = 1, mask: int = 0xFFFFFFFF) -> bytes:
    return pack_rcsp(
        OPCODE_GET_ADV_INFO,
        mask.to_bytes(4, "big"),
        sequence,
    )


def encode_target_info_request(sequence: int = 1) -> bytes:
    return pack_rcsp(OPCODE_GET_TARGET_INFO, b"\xff\xff\xff\xff\x00", sequence)


def validate_write_frame(frame) -> None:
    """Refuse any frame not on the docs/PROTOCOL.md allowlist; raise FrameRefused."""
    if not isinstance(frame, (bytes, bytearray)):
        raise FrameRefused("frame must be bytes")
    frame = bytes(frame)
    if frame == AUTH_RESET_FRAME:
        return
    if len(frame) < 8:
        raise FrameRefused("frame too short (minimum 8 bytes)")
    if frame[:3] != FRAME_START:
        raise FrameRefused("frame does not start with FE DC BA")
    if frame[-1] != 0xEF:
        raise FrameRefused("frame does not end with EF")

    flags = frame[3]
    opcode = frame[4]
    length = int.from_bytes(frame[5:7], "big")
    body = frame[7:-1]
    if len(body) < 1:
        raise FrameRefused("frame body is too short (missing sequence)")
    sequence = body[0]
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

    if opcode == OPCODE_GET_ADV_INFO:
        if payload != b"\xff\xff\xff\xff":
            raise FrameRefused(
                f"opcode 0xC1 payload {payload.hex()} is not the allowed GetAdvInfo request"
            )
    elif opcode == OPCODE_SET_ADV_INFO:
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
    elif opcode == OPCODE_CUSTOM:
        if payload[:1] == b"\x14":
            raise FrameRefused(
                "opcode 0xFF SleepTimer frames are forbidden (timer 0 powers the "
                "headphones off)"
            )
        if payload[:1] == b"\x20":
            raise FrameRefused("opcode 0xFF EQ frames are not exposed by this tool")
        if payload == ANC_READ_PAYLOAD:
            return
        if len(payload) != 5 or payload[0] != 0x17 or payload[1] != 0x03:
            raise FrameRefused(
                f"opcode 0xFF payload {payload.hex()} is not a documented ANC frame"
            )
        pair = (payload[2], payload[3])
        if pair not in ANC_SCENES:
            raise FrameRefused(
                f"opcode 0xFF ANC (mode, scene) pair "
                f"{payload[2]:02x} {payload[3]:02x} is not one of the six "
                "documented ANC scenes"
            )
        level = payload[4]
        if level not in ANC_LEVELS:
            raise FrameRefused(
                f"opcode 0xFF ANC level {level} (0x{level:02x}) is out of "
                "range (0..4)"
            )
    elif opcode == OPCODE_SYSTEM_OPERATION:
        raise FrameRefused(
            "opcode 0xC5 SystemOperation frames are forbidden (includes "
            "RestoreSettings 01 and ClearPairedRecords 02)"
        )
    elif opcode == OPCODE_GET_TARGET_INFO:
        if payload != b"\xff\xff\xff\xff\x00":
            raise FrameRefused(
                f"opcode 0x03 payload {payload.hex()} is not the allowed GetTargetInfo request"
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


def parse_adv_info(data) -> AdvInfo | None:
    """Parse a 0xC1 GetAdvInfo response frame into AdvInfo; None if not one."""
    frame = parse_frame(data)
    if (
        frame is None
        or frame.is_command
        or frame.opcode != OPCODE_GET_ADV_INFO
        or frame.status != 0
    ):
        return None

    info = AdvInfo()
    payload = frame.payload
    pointer = 0
    while pointer < len(payload):
        tag_length = payload[pointer]
        if tag_length < 1:
            break
        end = pointer + 1 + tag_length
        if end > len(payload):
            break
        tag = payload[pointer + 1]
        value = payload[pointer + 2:end]
        pointer = end

        if tag == 0:
            if value:
                raw = value[0]
                level = raw & 0x7F
                if 0 <= level <= 100:
                    info.battery_level = level
                    info.charging = bool(raw & 0x80)
        elif tag == 1:
            info.device_name = value.rstrip(b"\0").decode("utf-8", "replace")
        elif tag == 5:
            if value:
                info.gaming_mode = value[0] == 2
        elif tag == 9:
            info.language = value.rstrip(b"\0").decode("utf-8", "replace")
    return info


def parse_battery(data) -> int | None:
    info = parse_adv_info(data)
    if info is None:
        return None
    return info.battery_level


def parse_target_battery(data) -> int | None:
    """Read battery TLV (tag 1) from an opcode 0x03 reply; None if not one."""
    frame = parse_frame(data)
    if frame is None or frame.opcode != OPCODE_GET_TARGET_INFO:
        return None
    if not frame.is_command and frame.status != 0:
        return None
    payload = frame.payload
    pointer = 0
    while pointer < len(payload):
        tag_length = payload[pointer]
        if tag_length < 1:
            break
        end = pointer + 1 + tag_length
        if end > len(payload):
            break
        tag = payload[pointer + 1]
        value = payload[pointer + 2:end]
        pointer = end
        if tag == 1:
            if value:
                level = value[0]
                return level if 0 <= level <= 100 else None
            return None
    return None


def parse_custom_reply(data) -> tuple[int, bytes] | None:
    """Parse a Custom 0xFF reply payload as [type][len][data...]."""
    frame = parse_frame(data)
    if (
        frame is None
        or frame.is_command
        or frame.opcode != OPCODE_CUSTOM
        or frame.status != 0
    ):
        return None
    payload = frame.payload
    if len(payload) < 2 or len(payload) != payload[1] + 2:
        return None
    return (payload[0], payload[2:2 + payload[1]])


def parse_anc_read(data) -> tuple[int, int, int] | None:
    """Parse an ANC readback reply as (mode, scene, level); None if not one."""
    reply = parse_custom_reply(data)
    if reply is None or reply[0] != 0x17:
        return None
    value = reply[1]
    if len(value) < 3:
        return None
    return (value[0], value[1], value[2])
