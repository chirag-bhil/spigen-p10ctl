"""Pure RCSP frame encoding/decoding for the Spigen SA-HP P10.

Protocol details confirmed against Depth118/Spigen-Audio-CTRL (official app HCI
log + decompiled RCSP library) and the SurajPa05/Spigen-Audio-CTRL-Linux reference
(MIT).
"""

import math
import re
import struct
from dataclasses import dataclass

FRAME_START = b"\xfe\xdc\xba"
FRAME_END = b"\xef"
MAX_FRAME_BODY = 4096

OPCODE_GET_TARGET_INFO = 0x03
OPCODE_SET_ADV_INFO = 0xC0
OPCODE_GET_ADV_INFO = 0xC1
OPCODE_SYSTEM_OPERATION = 0xC5
OPCODE_CUSTOM = 0xFF

AUTH_RESET_FRAME = bytes.fromhex("fedcbac00600020001ef")

ANC_READ_PAYLOAD = bytes((0xFE, 0x01, 0x17))
EQ_ATTR_V1 = 0x20
EQ_ATTR_V2 = 0x22
EQ_READ_V1 = bytes((0xFE, 0x01, 0x20))
EQ_READ_V2 = bytes((0xFE, 0x01, 0x22))
EQ_READ_PAYLOAD = EQ_READ_V1

EQ_FREQUENCIES = (60, 220, 500, 1000, 2000, 2500, 5000, 7500, 12000, 16000)
EQ_Q_VALUES = (0.4, 1.2, 1.5, 1.5, 1.2, 0.8, 1.2, 1.2, 1.2, 1.2)
EQ_Q_CENTIS = tuple(round(q * 100) for q in EQ_Q_VALUES)
EQ_BAND_COUNT = 10
EQ_GAIN_MIN = -10.0
EQ_GAIN_MAX = 8.0
EQ_MIN_CENTIS = -1000
EQ_MAX_CENTIS = 800
EQ_MODE_CUSTOM = 126
EQ_MODE_V2 = 0xFF
EQ_TYPE_PEAKING = 0x02
EQ_SUBTYPE = 0x3F
EQ_PAYLOAD_LENGTH = 65
EQ_V2_PAYLOAD_LENGTH = 75
EQ_V2_LEN_BYTE = 73
EQ_MASTER_MIN = -12.0
EQ_MASTER_MAX = 0.0
EQ_MASTER_MIN_CENTIS = -1200

VENDOR_EQ_PRESETS = {
    "Harman Audiophile Target": (4.0, 2.0, 0.0, 0.0, 1.0, 3.0, 4.0, 2.0, 1.0, 0.0),
    "Default Flat": (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    "Bass Boost": (6.0, 4.0, 2.0, 0.0, -1.0, -2.0, -1.0, 0.0, 2.0, 3.0),
    "Pop": (-1.0, 1.0, 2.0, 3.0, 2.0, 0.0, 1.0, 2.0, 3.0, 2.0),
    "Rock": (4.0, 2.0, -1.0, -2.0, 0.0, 1.0, 2.0, 3.0, 4.0, 4.0),
    "Classical": (3.0, 2.0, 1.0, 0.0, 0.0, 1.0, 2.0, 3.0, 2.0, 1.0),
    "Vocal Enhance": (-2.0, -1.0, 0.0, 2.0, 4.0, 4.0, 3.0, 1.0, 0.0, -1.0),
    "Gaming Footstep & Spatial": (2.0, 0.0, -2.0, 1.0, 3.0, 4.0, 4.0, 3.0, 2.0, 3.0),
    "Spigen Default (stock)": (4.0, -10.0, 1.0, -1.0, 2.0, 3.5, 0.0, 3.0, 0.0, 0.0),
}
COMMUNITY_EQ_PRESETS = {
    "community-krishiii": (3.0, -2.0, 1.0, 2.0, 4.0, 4.0, 3.0, 2.0, 3.0, 2.0),
    "community-perfect": (2.0, -4.0, 1.0, 6.0, 7.0, 2.0, 7.0, 2.0, 3.0, 1.0),
    "community-daily": (-2.0, -3.0, 1.0, 3.0, 3.0, 2.0, 2.0, 1.0, 0.0, 0.0),
    "community-highs": (4.0, -7.0, 1.0, 0.0, 2.0, 1.0, 4.0, 2.0, 2.0, 3.0),
    "community-bass": (6.0, 4.0, 2.0, 0.0, -1.0, 0.0, 1.0, 0.0, 2.0, 1.0),
    "community-vocal": (-2.0, -3.0, 1.0, 3.0, 2.0, 2.0, 2.0, 1.0, 0.0, 0.0),
    "community-alt": (3.0, -1.0, -3.0, -1.0, 2.0, 3.0, 2.0, 2.0, 2.0, 1.0),
}
EQ_PRESETS = {**VENDOR_EQ_PRESETS, **COMMUNITY_EQ_PRESETS}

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


@dataclass
class EqProfile:
    gains: tuple[float, ...]
    frequencies: tuple[int, ...] = EQ_FREQUENCIES
    q_values: tuple[float, ...] = EQ_Q_VALUES
    mode: int = EQ_MODE_CUSTOM
    master_gain: float = 0.0
    types: tuple[int, ...] | None = None


@dataclass
class EqReadResult:
    version: str
    profile: EqProfile | None
    raw: bytes


@dataclass
class EqApplyResult:
    ok: bool
    version: str
    status: int | None
    master: float
    payload: bytes | None
    tried: tuple[str, ...]
    readback_confirmed: bool = False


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


class FrameStream:
    """Reassemble RCSP frames split across or coalesced into notifications."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def reset(self) -> None:
        self._buffer.clear()

    def feed(self, data) -> list[bytes]:
        if not isinstance(data, (bytes, bytearray)):
            return []
        self._buffer.extend(data)
        frames: list[bytes] = []
        while True:
            start = self._buffer.find(FRAME_START)
            if start < 0:
                if len(self._buffer) > 2:
                    del self._buffer[:-2]
                break
            if start > 0:
                del self._buffer[:start]
            if len(self._buffer) < 7:
                break
            length = int.from_bytes(self._buffer[5:7], "big")
            total = 8 + length
            if length > MAX_FRAME_BODY:
                del self._buffer[:3]
                continue
            if len(self._buffer) < total:
                break
            if self._buffer[total - 1] != 0xEF:
                del self._buffer[:3]
                continue
            frames.append(bytes(self._buffer[:total]))
            del self._buffer[:total]
        return frames


def _eq_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")


def _normalize_band_gains(gains) -> tuple[float, ...]:
    if isinstance(gains, (str, bytes, bytearray)):
        raise ValueError("EQ gains must be a sequence of numbers, not a string")
    try:
        values = tuple(gains)
    except TypeError:
        raise ValueError("EQ gains must be a sequence of numbers") from None
    normalized = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"EQ gains must be numbers (got {value!r})")
        try:
            finite = math.isfinite(value)
        except OverflowError:
            finite = False
        if not finite:
            raise ValueError(f"EQ gains must be finite (got {value!r})")
        clamped = max(EQ_GAIN_MIN, min(EQ_GAIN_MAX, float(value)))
        normalized.append(round(clamped, 2))
    return tuple(normalized)


def normalize_eq_gains(gains) -> tuple[float, ...]:
    if isinstance(gains, (str, bytes, bytearray)):
        raise ValueError("EQ gains must be a sequence of 10 numbers, not a string")
    try:
        values = tuple(gains)
    except TypeError:
        raise ValueError(
            "EQ gains must be a sequence of exactly 10 numbers"
        ) from None
    if len(values) != EQ_BAND_COUNT:
        raise ValueError(
            f"EQ gains must contain exactly {EQ_BAND_COUNT} values "
            f"(got {len(values)})"
        )
    return _normalize_band_gains(values)


def eq_headroom_master(gains) -> float:
    normalized = normalize_eq_gains(gains)
    fs = 44100.0
    peak = 0.0
    f = 20.0
    while f <= 20000.0:
        w = 2 * math.pi * f / fs
        c1 = math.cos(w)
        s1 = math.sin(w)
        c2 = math.cos(2 * w)
        s2 = math.sin(2 * w)
        total = 0.0
        for i, gain in enumerate(normalized):
            freq = EQ_FREQUENCIES[i]
            if gain == 0 or freq <= 0:
                continue
            q = EQ_Q_VALUES[i]
            a = 10 ** (gain / 40)
            w0 = 2 * math.pi * freq / fs
            alpha = math.sin(w0) / (2 * q)
            b0 = 1 + alpha * a
            b1 = -2 * math.cos(w0)
            b2 = 1 - alpha * a
            a0 = 1 + alpha / a
            a1 = -2 * math.cos(w0)
            a2 = 1 - alpha / a
            nr = b0 + b1 * c1 + b2 * c2
            ni = -(b1 * s1 + b2 * s2)
            dr = a0 + a1 * c1 + a2 * c2
            di = -(a1 * s1 + a2 * s2)
            magnitude = math.sqrt((nr * nr + ni * ni) / (dr * dr + di * di))
            total += 20 * math.log10(magnitude)
        peak = max(peak, total)
        f *= 1.03
    if peak > 0:
        master = -math.ceil(peak * 2) / 2
    else:
        master = 0.0
    master = max(EQ_MASTER_MIN, min(EQ_MASTER_MAX, master))
    return round(master, 1)


def normalize_eq_master(master) -> float:
    if isinstance(master, bool) or not isinstance(master, (int, float)):
        raise ValueError(f"EQ master gain must be a number (got {master!r})")
    try:
        finite = math.isfinite(master)
    except OverflowError:
        finite = False
    if not finite:
        raise ValueError(f"EQ master gain must be finite (got {master!r})")
    value = float(master)
    if value < EQ_MASTER_MIN or value > EQ_MASTER_MAX:
        raise ValueError(
            f"EQ master gain {value} dB is out of range: must be between -12 and 0 dB"
        )
    return round(value, 2)


def resolve_eq_preset(name) -> tuple[str, tuple[float, ...]]:
    if not isinstance(name, str):
        name = str(name)
    if name in EQ_PRESETS:
        canonical = name
    else:
        lowered = name.lower()
        canonical = next(
            (key for key in EQ_PRESETS if key.lower() == lowered),
            None,
        )
        if canonical is None:
            slug = _eq_slug(name)
            canonical = next(
                (key for key in EQ_PRESETS if _eq_slug(key) == slug),
                None,
            )
    if canonical is None:
        available = ", ".join(sorted(EQ_PRESETS))
        raise ValueError(
            f"unknown preset {name!r} for the EQ (available presets: {available})"
        )
    return canonical, EQ_PRESETS[canonical]


def encode_eq_v2(
    gains,
    master=None,
    sequence: int = 1,
    frequencies=EQ_FREQUENCIES,
    q_values=EQ_Q_VALUES,
) -> bytes:
    if isinstance(gains, (str, bytes, bytearray)):
        raise ValueError("EQ gains must be a sequence of numbers, not a string")
    try:
        frequencies = tuple(frequencies)
        q_values = tuple(q_values)
        values = tuple(gains)
    except TypeError:
        raise ValueError("EQ gains must be a sequence of numbers") from None
    if len(values) != len(frequencies) or len(values) != len(q_values):
        raise ValueError(
            "EQ gains, frequencies and Q values must have the same length"
        )
    if not 1 <= len(values) <= EQ_BAND_COUNT:
        raise ValueError(
            f"EQ must have 1..{EQ_BAND_COUNT} bands (got {len(values)})"
        )
    normalized = _normalize_band_gains(values)
    master_db = (
        eq_headroom_master(normalized)
        if master is None
        else normalize_eq_master(master)
    )
    payload = bytearray(
        (EQ_ATTR_V2, len(frequencies) * 7 + 3, EQ_MODE_V2)
    )
    payload.extend(struct.pack("<h", round(master_db * 100)))
    for i, gain in enumerate(normalized):
        payload.extend(
            struct.pack(
                "<Hhh",
                frequencies[i],
                round(gain * 100),
                round(q_values[i] * 100),
            )
        )
        payload.append(EQ_TYPE_PEAKING)
    return pack_rcsp(OPCODE_CUSTOM, bytes(payload), sequence)


def encode_eq_v1(gains, master=None, sequence: int = 1) -> bytes:
    normalized = normalize_eq_gains(gains)
    master_db = (
        eq_headroom_master(normalized)
        if master is None
        else normalize_eq_master(master)
    )
    payload = bytearray((EQ_ATTR_V1, EQ_SUBTYPE, EQ_MODE_V2))
    payload.extend(struct.pack("<h", round(master_db * 100)))
    for i, gain in enumerate(normalized):
        payload.extend(
            struct.pack(
                "<Hhh",
                EQ_FREQUENCIES[i],
                round(gain * 100),
                EQ_Q_CENTIS[i],
            )
        )
    return pack_rcsp(OPCODE_CUSTOM, bytes(payload), sequence)


def encode_eq(gains, sequence: int = 1) -> bytes:
    normalized = normalize_eq_gains(gains)
    payload = bytearray((0x20, EQ_SUBTYPE, EQ_MODE_CUSTOM))
    payload.extend(struct.pack("<h", 0))
    for i, gain in enumerate(normalized):
        payload.extend(
            struct.pack(
                "<Hhh",
                EQ_FREQUENCIES[i],
                round(gain * 100),
                EQ_Q_CENTIS[i],
            )
        )
    return pack_rcsp(OPCODE_CUSTOM, bytes(payload), sequence)


def encode_eq_read(sequence: int = 1) -> bytes:
    return pack_rcsp(OPCODE_CUSTOM, EQ_READ_PAYLOAD, sequence)


def encode_eq_read_v2(sequence: int = 1) -> bytes:
    return pack_rcsp(OPCODE_CUSTOM, EQ_READ_V2, sequence)


def validate_eq_payload(payload) -> None:
    if not payload:
        raise FrameRefused("EQ payload is empty")
    attr = payload[0]
    if attr == EQ_ATTR_V2:
        if len(payload) != EQ_V2_PAYLOAD_LENGTH:
            raise FrameRefused(
                f"EQ v2 payload must be {EQ_V2_PAYLOAD_LENGTH} bytes "
                f"(got {len(payload)})"
            )
        if payload[1] != EQ_V2_LEN_BYTE:
            raise FrameRefused(
                f"EQ v2 length byte must be {EQ_V2_LEN_BYTE} (0x49) "
                f"(got {payload[1]})"
            )
        if payload[2] != EQ_MODE_V2:
            raise FrameRefused(
                f"EQ v2 mode must be 0xFF (got 0x{payload[2]:02x})"
            )
        master = struct.unpack_from("<h", payload, 3)[0]
        if not 0 >= master >= EQ_MASTER_MIN_CENTIS:
            raise FrameRefused(
                f"EQ v2 master gain {master / 100:.2f} dB is out of range "
                f"(-12..0 dB)"
            )
        for i in range(EQ_BAND_COUNT):
            offset = 5 + i * 7
            frequency, gain, q, band_type = struct.unpack_from(
                "<HhhB", payload, offset
            )
            if frequency != EQ_FREQUENCIES[i]:
                raise FrameRefused(
                    f"EQ band {i} frequency {frequency} does not match the "
                    f"fixed table ({EQ_FREQUENCIES[i]} Hz)"
                )
            if not EQ_MIN_CENTIS <= gain <= EQ_MAX_CENTIS:
                raise FrameRefused(
                    f"EQ band {i} gain {gain / 100:.2f} dB is out of range "
                    f"(-10..+8 dB)"
                )
            if q != EQ_Q_CENTIS[i]:
                raise FrameRefused(
                    f"EQ band {i} Q {q / 100:.2f} does not match the fixed "
                    f"table ({EQ_Q_VALUES[i]})"
                )
            if band_type != EQ_TYPE_PEAKING:
                raise FrameRefused(
                    f"EQ band {i} type 0x{band_type:02x} is not peaking "
                    f"(0x{EQ_TYPE_PEAKING:02x})"
                )
        return
    if attr == EQ_ATTR_V1:
        if len(payload) != EQ_PAYLOAD_LENGTH:
            raise FrameRefused(
                f"EQ v1 payload must be {EQ_PAYLOAD_LENGTH} bytes "
                f"(got {len(payload)})"
            )
        if payload[1] != EQ_SUBTYPE:
            raise FrameRefused(
                f"EQ v1 length/subtype byte must be 0x3F (got 0x{payload[1]:02x})"
            )
        mode = payload[2]
        if mode not in (EQ_MODE_CUSTOM, EQ_MODE_V2):
            raise FrameRefused(
                f"EQ v1 mode must be 0x7E or 0xFF (got 0x{mode:02x})"
            )
        master = struct.unpack_from("<h", payload, 3)[0]
        if mode == EQ_MODE_CUSTOM:
            if master != 0:
                raise FrameRefused(
                    "EQ v1 legacy 0x7E master gain must be 0"
                )
        elif not 0 >= master >= EQ_MASTER_MIN_CENTIS:
            raise FrameRefused(
                f"EQ v1 master gain {master / 100:.2f} dB is out of range "
                f"(-12..0 dB)"
            )
        for i in range(EQ_BAND_COUNT):
            offset = 5 + i * 6
            frequency, gain, q = struct.unpack_from("<Hhh", payload, offset)
            if frequency != EQ_FREQUENCIES[i]:
                raise FrameRefused(
                    f"EQ band {i} frequency {frequency} does not match the "
                    f"fixed table ({EQ_FREQUENCIES[i]} Hz)"
                )
            if not EQ_MIN_CENTIS <= gain <= EQ_MAX_CENTIS:
                raise FrameRefused(
                    f"EQ band {i} gain {gain / 100:.2f} dB is out of range "
                    f"(-10..+8 dB)"
                )
            if q != EQ_Q_CENTIS[i]:
                raise FrameRefused(
                    f"EQ band {i} Q {q / 100:.2f} does not match the fixed "
                    f"table ({EQ_Q_VALUES[i]})"
                )
        return
    raise FrameRefused(
        f"EQ attr 0x{attr:02x} is not a documented EQ attribute (0x20/0x22)"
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
        if payload[:1] in (b"\x20", b"\x22"):
            validate_eq_payload(payload)
            return
        if payload[:1] == b"\x23":
            raise FrameRefused(
                "EQ attr 0x23 is not a documented EQ attribute (0x20/0x22)"
            )
        if payload in (ANC_READ_PAYLOAD, EQ_READ_V1, EQ_READ_V2):
            return
        if payload[:1] == b"\xfe":
            raise FrameRefused(
                f"opcode 0xFF payload {payload.hex()} is not a documented "
                "EQ/ANC read frame"
            )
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


def parse_eq_read(data) -> EqProfile | None:
    """Parse a 10-band EQ read reply into EqProfile; None if not one."""
    reply = parse_custom_reply(data)
    if reply is None or reply[0] != 0x20:
        return None
    value = reply[1]
    if len(value) != 3 + 6 * EQ_BAND_COUNT:
        return None
    mode = value[0]
    master_gain = round(struct.unpack_from("<h", value, 1)[0] / 100, 2)
    gains = []
    frequencies = []
    q_values = []
    for i in range(EQ_BAND_COUNT):
        frequency, gain_raw, q_raw = struct.unpack_from(
            "<HhH", value, 3 + i * 6
        )
        frequencies.append(frequency)
        gains.append(round(gain_raw / 100, 2))
        q_values.append(round(q_raw / 100, 2))
    return EqProfile(
        gains=tuple(gains),
        frequencies=tuple(frequencies),
        q_values=tuple(q_values),
        mode=mode,
        master_gain=master_gain,
    )


def parse_eq_read_v2(data) -> EqProfile | None:
    """Parse a v2 EQ read reply into EqProfile; None if not one."""
    reply = parse_custom_reply(data)
    if reply is None or reply[0] != EQ_ATTR_V2:
        return None
    value = reply[1]
    if len(value) < 3 + 7 or (len(value) - 3) % 7 != 0:
        return None
    mode = value[0]
    master_gain = round(struct.unpack_from("<h", value, 1)[0] / 100, 2)
    gains = []
    frequencies = []
    q_values = []
    types = []
    for offset in range(3, len(value), 7):
        frequency, gain_raw, q_raw, band_type = struct.unpack_from(
            "<HhhB", value, offset
        )
        if frequency == 0:
            continue
        frequencies.append(frequency)
        gains.append(round(gain_raw / 100, 2))
        q_values.append(round(q_raw / 100, 2))
        types.append(band_type)
    if not gains:
        return None
    return EqProfile(
        gains=tuple(gains),
        frequencies=tuple(frequencies),
        q_values=tuple(q_values),
        mode=mode,
        master_gain=master_gain,
        types=tuple(types),
    )


def eq_curve_matches(gains, profile) -> bool:
    """True when a read-back EqProfile has the same curve as the requested gains."""
    if profile is None or not isinstance(profile, EqProfile):
        return False
    requested = normalize_eq_gains(gains)
    actual = {
        int(freq): int(round(gain * 100))
        for freq, gain in zip(profile.frequencies, profile.gains)
    }
    for freq, gain in zip(EQ_FREQUENCIES, requested):
        if actual.get(freq, 0) != int(round(gain * 100)):
            return False
    for freq, gain_centis in actual.items():
        if freq not in EQ_FREQUENCIES and gain_centis != 0:
            return False
    return True


def parse_eq_reply(data) -> EqProfile | None:
    reply = parse_custom_reply(data)
    if reply is None:
        return None
    if reply[0] == EQ_ATTR_V2:
        return parse_eq_read_v2(data)
    if reply[0] == EQ_ATTR_V1:
        return parse_eq_read(data)
    return None


def parse_anc_read(data) -> tuple[int, int, int] | None:
    """Parse an ANC readback reply as (mode, scene, level); None if not one."""
    reply = parse_custom_reply(data)
    if reply is None or reply[0] != 0x17:
        return None
    value = reply[1]
    if len(value) < 3:
        return None
    return (value[0], value[1], value[2])
