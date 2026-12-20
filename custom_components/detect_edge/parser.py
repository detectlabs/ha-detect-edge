"""Pure-Python BLE advertisement parser for Detect Edge v1.

Zero Home Assistant imports: this module is safe to import and test under plain
pytest and serves as the reference decoder for SPEC.md and the Thingy:53
firmware golden vectors.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import IntEnum, StrEnum
import re
import struct
import unicodedata

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESCCM

from .const import (
    AES_CCM_KEY_LEN,
    AES_CCM_TAG_LEN,
    CLASS_ID_NONE,
    COUNTER_LEN,
    DETECTION_BODY_LEN,
    FRESHNESS_WINDOW_S,
    HEADER_LEN,
    INFO_ENCRYPTED_BIT,
    INFO_TRIGGER_BIT,
    INFO_VERSION_MASK,
    INFO_VERSION_SHIFT,
    LABEL_BODY_HEADER_LEN,
    MANUFACTURER_ID_NORDIC,
    MAX_BATTERY,
    MAX_CONFIDENCE,
    MAX_LABEL_LEN,
    MAX_RECENT_SEQUENCES,
    PACKET_TYPE_DETECTION,
    PACKET_TYPE_HEARTBEAT,
    PACKET_TYPE_LABEL,
    PROTOCOL_MAGIC,
    PROTOCOL_VERSION_V1,
)

_DETECTION_STRUCT = struct.Struct("<BHBBBHHBH")
_LABEL_HEADER_STRUCT = struct.Struct("<BHBBBB")
_COUNTER_STRUCT = struct.Struct("<I")
_NONCE_TAIL_STRUCT = struct.Struct("<HBI")
_SLUG_INVALID_RE = re.compile(r"[^a-z0-9]+")


class PacketType(IntEnum):
    """Known Detect Edge v1 packet types."""

    DETECTION = PACKET_TYPE_DETECTION
    HEARTBEAT = PACKET_TYPE_HEARTBEAT
    LABEL = PACKET_TYPE_LABEL


class ParseErrorCode(StrEnum):
    """Typed failure codes returned by parse_advertisement."""

    TRUNCATED = "truncated"
    INVALID_MAGIC = "invalid_magic"
    UNSUPPORTED_VERSION = "unsupported_version"
    INVALID_ADDRESS = "invalid_address"
    INVALID_COMPANY_ID = "invalid_company_id"
    INVALID_BIND_KEY = "invalid_bind_key"
    BIND_KEY_REQUIRED = "bind_key_required"
    CLEARTEXT_REJECTED = "cleartext_rejected"
    REPLAY = "replay"
    MIC_FAILED = "mic_failed"
    INVALID_LABEL = "invalid_label"


@dataclass(frozen=True, slots=True)
class ParseError:
    """Typed parse rejection."""

    code: ParseErrorCode
    message: str


@dataclass(frozen=True, slots=True)
class DetectionPacket:
    """Decoded detection (0x01) or heartbeat (0x02) packet."""

    packet_type: PacketType
    version: int
    trigger: bool
    encrypted: bool
    counter: int | None
    model_id: int
    model_version: int
    class_id: int | None
    confidence: int | None
    sequence: int
    age_s: int
    battery_pct: int | None
    fw_build: int


@dataclass(frozen=True, slots=True)
class LabelChunkPacket:
    """Decoded label fragment (0x03) packet."""

    version: int
    trigger: bool
    encrypted: bool
    counter: int | None
    model_id: int
    model_version: int
    class_id: int
    offset: int
    total_len: int
    chunk: bytes


@dataclass(frozen=True, slots=True)
class UnknownPacket:
    """Known protocol version with an unrecognized packet type (soft ignore)."""

    packet_type: int
    version: int
    trigger: bool
    encrypted: bool
    counter: int | None


ParsedPacket = DetectionPacket | LabelChunkPacket | UnknownPacket
ParseResult = ParsedPacket | ParseError


def mac_str_to_on_air_bytes(address: str) -> bytes:
    """Convert a displayed MAC string ('AA:BB:CC:DD:EE:FF') to on-air byte order.

    Per SPEC.md, the 13-byte AES-CCM nonce uses on-air address byte order,
    which is the reverse of the displayed colon/dash-separated MAC string.
    """
    cleaned = address.strip().replace(":", "").replace("-", "")
    if len(cleaned) != 12:
        raise ValueError(f"Expected 6-byte MAC address, got {address!r}")
    try:
        displayed = bytes.fromhex(cleaned)
    except ValueError as err:
        raise ValueError(f"Invalid hex in MAC address {address!r}") from err
    return displayed[::-1]


def normalize_address_on_air(address: str | bytes) -> bytes:
    """Return 6-byte on-air address bytes from a MAC string or raw on-air bytes."""
    if isinstance(address, bytes):
        if len(address) != 6:
            raise ValueError(f"Expected 6 address bytes, got {len(address)}")
        return address
    return mac_str_to_on_air_bytes(address)


def build_nonce(
    address: str | bytes,
    company_id: int,
    info: int,
    counter: int,
) -> bytes:
    """Build the 13-byte AES-CCM nonce: address_on_air || company_id_le || info || counter_le."""
    if not 0 <= company_id <= 0xFFFF:
        raise ValueError(f"company_id out of uint16 range: {company_id}")
    if not 0 <= info <= 0xFF:
        raise ValueError(f"info byte out of uint8 range: {info}")
    if not 0 <= counter <= 0xFFFFFFFF:
        raise ValueError(f"counter out of uint32 range: {counter}")
    addr_bytes = normalize_address_on_air(address)
    return addr_bytes + _NONCE_TAIL_STRUCT.pack(company_id, info, counter)


def validate_label_text(raw: bytes) -> str | None:
    """Decode and validate a complete UTF-8 label per SPEC.md.

    Rejects empty strings, invalid/truncated UTF-8, labels over 32 bytes, and
    Unicode control characters (category 'Cc'; regular ASCII space is allowed).
    """
    if not raw or len(raw) > MAX_LABEL_LEN:
        return None
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return None
    if not text:
        return None
    if any(unicodedata.category(ch) == "Cc" for ch in text):
        return None
    return text


def slugify_label(
    label: str,
    class_id: int,
    existing_slugs: Mapping[int, str] | None = None,
) -> str:
    """Convert a display label into a Home Assistant event_type slug.

    Rules (SPEC.md):
    - ASCII lowercase, every non-[a-z0-9] run collapsed to '_', trimmed, max 32 chars.
    - Empty slug falls back to f"class_{class_id}".
    - If another class_id already uses the same slug, append f"_{class_id}"
      (truncating the base if needed to stay within 32 chars).
    """
    ascii_lower = label.encode("ascii", errors="ignore").decode("ascii").lower()
    slug = _SLUG_INVALID_RE.sub("_", ascii_lower).strip("_")[:MAX_LABEL_LEN]
    if not slug:
        slug = f"class_{class_id}"

    if existing_slugs:
        in_use = {
            other_slug
            for other_id, other_slug in existing_slugs.items()
            if other_id != class_id
        }
        if slug in in_use:
            suffix = f"_{class_id}"
            slug = f"{slug[: MAX_LABEL_LEN - len(suffix)]}{suffix}"

    return slug


def extract_manufacturer_payload(
    raw_adv: bytes,
) -> tuple[int, bytes, str | None]:
    """Parse a raw legacy BLE AD structure buffer into (company_id, mfg_payload, local_name).

    Intended for validating full on-air BLE frames in golden test vectors.
    """
    pos = 0
    found_company_id: int | None = None
    found_payload: bytes | None = None
    local_name: str | None = None

    while pos < len(raw_adv):
        ad_len = raw_adv[pos]
        if ad_len == 0:
            break
        end = pos + 1 + ad_len
        if end > len(raw_adv):
            raise ValueError("Truncated AD element in raw advertisement")
        ad_type = raw_adv[pos + 1]
        ad_data = raw_adv[pos + 2 : end]
        if ad_type == 0xFF and len(ad_data) >= 2:
            found_company_id = int.from_bytes(ad_data[:2], "little")
            found_payload = ad_data[2:]
        elif ad_type in (0x08, 0x09):
            local_name = ad_data.decode("utf-8", errors="strict")
        pos = end

    if found_company_id is None or found_payload is None:
        raise ValueError("No manufacturer-specific AD element (0xFF) found")

    return found_company_id, found_payload, local_name


def parse_advertisement(
    payload: bytes,
    address: str | bytes,
    *,
    company_id: int = MANUFACTURER_ID_NORDIC,
    bind_key: bytes | None = None,
    last_counter: int | None = None,
) -> ParseResult:
    """Parse a Detect Edge manufacturer data payload (bytes after company_id).

    Args:
        payload: Manufacturer data starting at the 0xDE magic byte.
        address: Device MAC string ('AA:BB:CC:DD:EE:FF') or 6-byte on-air address.
        company_id: 16-bit Bluetooth Company Identifier from the AD wrapper.
        bind_key: Optional 32-byte AES-256-CCM bind key. When set, cleartext packets
            are rejected to prevent downgrade/forgery attacks.
        last_counter: Highest previously accepted uint32 AES-CCM counter.
            Encrypted packets with counter <= last_counter are rejected as replays.
    """
    if not 0 <= company_id <= 0xFFFF:
        return ParseError(
            ParseErrorCode.INVALID_COMPANY_ID,
            f"Company id out of uint16 range: {company_id}",
        )

    try:
        addr_on_air = normalize_address_on_air(address)
    except ValueError as err:
        return ParseError(ParseErrorCode.INVALID_ADDRESS, str(err))

    if len(payload) < HEADER_LEN:
        return ParseError(
            ParseErrorCode.TRUNCATED,
            f"Payload too short ({len(payload)} bytes; need at least {HEADER_LEN})",
        )

    if payload[0] != PROTOCOL_MAGIC:
        return ParseError(
            ParseErrorCode.INVALID_MAGIC,
            f"Unexpected magic byte 0x{payload[0]:02x} (expected 0x{PROTOCOL_MAGIC:02x})",
        )

    info = payload[1]
    version = (info & INFO_VERSION_MASK) >> INFO_VERSION_SHIFT
    if version != PROTOCOL_VERSION_V1:
        return ParseError(
            ParseErrorCode.UNSUPPORTED_VERSION,
            f"Unsupported protocol version {version}",
        )

    trigger = bool(info & INFO_TRIGGER_BIT)
    encrypted = bool(info & INFO_ENCRYPTED_BIT)

    counter: int | None = None
    if encrypted:
        if bind_key is None:
            return ParseError(
                ParseErrorCode.BIND_KEY_REQUIRED,
                "Encrypted packet received without a configured bind key",
            )
        if len(bind_key) != AES_CCM_KEY_LEN:
            return ParseError(
                ParseErrorCode.INVALID_BIND_KEY,
                f"Bind key must be {AES_CCM_KEY_LEN} bytes, got {len(bind_key)}",
            )
        if not any(bind_key):
            return ParseError(
                ParseErrorCode.INVALID_BIND_KEY,
                "Bind key must not be all zeros",
            )
        min_encrypted_len = HEADER_LEN + COUNTER_LEN + 1 + AES_CCM_TAG_LEN
        if len(payload) < min_encrypted_len:
            return ParseError(
                ParseErrorCode.TRUNCATED,
                f"Encrypted payload too short ({len(payload)} bytes)",
            )
        (counter,) = _COUNTER_STRUCT.unpack_from(payload, HEADER_LEN)
        if last_counter is not None and counter <= last_counter:
            return ParseError(
                ParseErrorCode.REPLAY,
                f"Counter {counter} is not greater than last accepted {last_counter}",
            )
        nonce = build_nonce(addr_on_air, company_id, info, counter)
        ciphertext_and_mic = payload[HEADER_LEN + COUNTER_LEN :]
        try:
            body = AESCCM(bind_key, tag_length=AES_CCM_TAG_LEN).decrypt(
                nonce, ciphertext_and_mic, None
            )
        except InvalidTag:
            return ParseError(
                ParseErrorCode.MIC_FAILED,
                "AES-CCM authentication failed (bad key, nonce, or ciphertext)",
            )
    else:
        if bind_key is not None:
            return ParseError(
                ParseErrorCode.CLEARTEXT_REJECTED,
                "Cleartext packet ignored because a bind key is configured",
            )
        body = payload[HEADER_LEN:]

    if not body:
        return ParseError(ParseErrorCode.TRUNCATED, "Empty packet body")

    pkt_type = body[0]

    if pkt_type in (PACKET_TYPE_DETECTION, PACKET_TYPE_HEARTBEAT):
        if len(body) < DETECTION_BODY_LEN:
            return ParseError(
                ParseErrorCode.TRUNCATED,
                f"Detection/heartbeat body too short ({len(body)} bytes; need {DETECTION_BODY_LEN})",
            )
        (
            raw_type,
            model_id,
            model_version,
            raw_class_id,
            raw_confidence,
            sequence,
            age_s,
            raw_battery,
            fw_build,
        ) = _DETECTION_STRUCT.unpack_from(body, 0)

        class_id = None if raw_class_id == CLASS_ID_NONE else raw_class_id
        confidence = raw_confidence if raw_confidence <= MAX_CONFIDENCE else None
        battery_pct = raw_battery if raw_battery <= MAX_BATTERY else None

        return DetectionPacket(
            packet_type=PacketType(raw_type),
            version=version,
            trigger=trigger,
            encrypted=encrypted,
            counter=counter,
            model_id=model_id,
            model_version=model_version,
            class_id=class_id,
            confidence=confidence,
            sequence=sequence,
            age_s=age_s,
            battery_pct=battery_pct,
            fw_build=fw_build,
        )

    if pkt_type == PACKET_TYPE_LABEL:
        if len(body) < LABEL_BODY_HEADER_LEN:
            return ParseError(
                ParseErrorCode.TRUNCATED,
                f"Label body too short ({len(body)} bytes; need at least {LABEL_BODY_HEADER_LEN})",
            )
        (
            _,
            model_id,
            model_version,
            class_id,
            offset,
            total_len,
        ) = _LABEL_HEADER_STRUCT.unpack_from(body, 0)

        if total_len == 0 or total_len > MAX_LABEL_LEN:
            return ParseError(
                ParseErrorCode.INVALID_LABEL,
                f"Label total_len {total_len} out of range 1..{MAX_LABEL_LEN}",
            )
        if offset >= total_len:
            return ParseError(
                ParseErrorCode.INVALID_LABEL,
                f"Label offset {offset} >= total_len {total_len}",
            )

        chunk = body[LABEL_BODY_HEADER_LEN:]
        if not chunk or offset + len(chunk) > total_len:
            return ParseError(
                ParseErrorCode.INVALID_LABEL,
                f"Invalid label chunk length {len(chunk)} for offset {offset}, total_len {total_len}",
            )

        # If the entire label arrives in one packet, validate UTF-8 and control chars now.
        if (
            offset == 0
            and len(chunk) == total_len
            and validate_label_text(chunk) is None
        ):
            return ParseError(
                ParseErrorCode.INVALID_LABEL,
                "Label failed UTF-8 or control-character validation",
            )

        return LabelChunkPacket(
            version=version,
            trigger=trigger,
            encrypted=encrypted,
            counter=counter,
            model_id=model_id,
            model_version=model_version,
            class_id=class_id,
            offset=offset,
            total_len=total_len,
            chunk=chunk,
        )

    return UnknownPacket(
        packet_type=pkt_type,
        version=version,
        trigger=trigger,
        encrypted=encrypted,
        counter=counter,
    )


class SequenceDeduper:
    """Bounded FIFO dedupe set for (sequence, class_id) pairs plus freshness gate."""

    def __init__(
        self,
        initial: Iterable[tuple[int, int]] = (),
        *,
        maxlen: int = MAX_RECENT_SEQUENCES,
        freshness_window_s: int = FRESHNESS_WINDOW_S,
    ) -> None:
        self._maxlen = maxlen
        self._freshness_window_s = freshness_window_s
        self._order: deque[tuple[int, int]] = deque()
        self._seen: set[tuple[int, int]] = set()
        for pair in initial:
            self._record(pair)

    def _record(self, pair: tuple[int, int]) -> None:
        if pair in self._seen:
            return
        if len(self._order) >= self._maxlen:
            evicted = self._order.popleft()
            self._seen.discard(evicted)
        self._order.append(pair)
        self._seen.add(pair)

    def should_fire(
        self,
        packet: DetectionPacket,
        *,
        min_confidence: int = 0,
    ) -> bool:
        """Return True and record the event iff the packet should fire a HA event."""
        if packet.class_id is None:
            return False
        if packet.age_s > self._freshness_window_s:
            return False
        if packet.confidence is not None and packet.confidence < min_confidence:
            return False
        key = (packet.sequence, packet.class_id)
        if key in self._seen:
            return False
        self._record(key)
        return True

    def clear(self) -> bool:
        """Clear recorded recent sequences (e.g., on device reboot or model change).

        Returns True if any sequences were cleared.
        """
        if not self._order:
            return False
        self._order.clear()
        self._seen.clear()
        return True

    def to_list(self) -> list[list[int]]:
        """Serialize recent (sequence, class_id) pairs for HA storage."""
        return [[seq, cid] for seq, cid in self._order]

    @classmethod
    def from_list(
        cls,
        data: Iterable[Iterable[int]],
        *,
        maxlen: int = MAX_RECENT_SEQUENCES,
        freshness_window_s: int = FRESHNESS_WINDOW_S,
    ) -> SequenceDeduper:
        """Restore dedupe state from serialized storage."""
        pairs: list[tuple[int, int]] = []
        for item in data:
            seq, cid = item
            pairs.append((int(seq), int(cid)))
        return cls(pairs, maxlen=maxlen, freshness_window_s=freshness_window_s)


@dataclass(slots=True)
class _PartialLabel:
    total_len: int
    buf: bytearray
    present: list[bool]


LabelKey = tuple[int, int, int]  # (model_id, model_version, class_id)


class LabelAssembler:
    """Reassembles fragmented type 0x03 label chunks keyed by (model_id, model_version, class_id)."""

    def __init__(self) -> None:
        self._partials: dict[LabelKey, _PartialLabel] = {}
        self._completed: dict[LabelKey, str] = {}

    def get_label(self, key: LabelKey) -> str | None:
        """Return an already-assembled label for key, if available."""
        return self._completed.get(key)

    def add_chunk(self, packet: LabelChunkPacket) -> str | None:
        """Ingest one LabelChunkPacket; return validated label text when complete.

        Per SPEC.md:
        - A chunk that disagrees with previously accepted bytes at any overlapping
          offset (or disagrees on total_len) is dropped and marks the label
          incomplete until a consistent set arrives.
        - Completed labels failing UTF-8 or control-character validation are
          discarded.
        """
        if packet.total_len == 0 or packet.total_len > MAX_LABEL_LEN:
            return None
        if packet.offset + len(packet.chunk) > packet.total_len:
            return None

        key: LabelKey = (packet.model_id, packet.model_version, packet.class_id)
        partial = self._partials.get(key)

        if partial is None:
            partial = _PartialLabel(
                total_len=packet.total_len,
                buf=bytearray(packet.total_len),
                present=[False] * packet.total_len,
            )
            self._partials[key] = partial
        elif partial.total_len != packet.total_len:
            # Disagreement on total_len: drop conflicting chunk and mark incomplete.
            self._partials.pop(key, None)
            self._completed.pop(key, None)
            return None

        for i, byte_val in enumerate(packet.chunk):
            pos = packet.offset + i
            if partial.present[pos] and partial.buf[pos] != byte_val:
                # Overlapping byte disagreement: drop and reset to incomplete.
                self._partials.pop(key, None)
                self._completed.pop(key, None)
                return None

        for i, byte_val in enumerate(packet.chunk):
            pos = packet.offset + i
            partial.buf[pos] = byte_val
            partial.present[pos] = True

        if not all(partial.present):
            return None

        text = validate_label_text(bytes(partial.buf))
        if text is None:
            self._partials.pop(key, None)
            self._completed.pop(key, None)
            return None

        self._completed[key] = text
        return text


def format_fw_version(fw_build: int) -> str | None:
    """Decode packed uint16 firmware build (major*10000 + minor*100 + patch) to semver."""
    if fw_build <= 0:
        return None
    major = fw_build // 10000
    minor = (fw_build // 100) % 100
    patch = fw_build % 100
    return f"{major}.{minor}.{patch}"
