"""Pure-Python tests for custom_components.detect_edge.parser (no Home Assistant imports)."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import struct
from typing import Any

import pytest

from custom_components.detect_edge.const import (
    FRESHNESS_WINDOW_S,
    MANUFACTURER_ID_NORDIC,
    MAX_LABEL_LEN,
)
from custom_components.detect_edge.parser import (
    DetectionPacket,
    LabelAssembler,
    LabelChunkPacket,
    PacketType,
    ParseError,
    ParseErrorCode,
    SequenceDeduper,
    UnknownPacket,
    build_nonce,
    extract_manufacturer_payload,
    format_fw_version,
    mac_str_to_on_air_bytes,
    parse_advertisement,
    slugify_label,
    validate_label_text,
)

FIXTURES_PATH = Path(__file__).parent / "fixtures" / "advertisements.json"


def _load_vectors() -> list[dict[str, Any]]:
    data = json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))
    vectors: list[dict[str, Any]] = data["vectors"]
    return vectors


VECTORS = _load_vectors()


def test_parser_has_no_homeassistant_imports() -> None:
    """Parser and constants modules must remain pure Python with zero HA imports."""
    pkg_dir = Path(__file__).parent.parent / "custom_components" / "detect_edge"
    for filename in ("const.py", "parser.py"):
        tree = ast.parse((pkg_dir / filename).read_text(encoding="utf-8"), filename)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("homeassistant")
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                assert not node.module.startswith("homeassistant")


def test_first_three_vectors_match_spec_order() -> None:
    """SPEC.md requires the first three golden fixtures to be the inline spec examples."""
    assert [v["name"] for v in VECTORS[:3]] == [
        "cleartext_detection_spec_example",
        "cleartext_label_impact_spec_example",
        "encrypted_detection_spec_example",
    ]


@pytest.mark.parametrize("vector", VECTORS, ids=lambda v: str(v["name"]))
def test_golden_vectors(vector: dict[str, Any]) -> None:
    """Validate every golden fixture via both MAC string and on-air address bytes."""
    address_str: str = vector["address"]
    address_on_air = bytes.fromhex(vector["address_on_air_hex"])
    assert mac_str_to_on_air_bytes(address_str) == address_on_air

    company_id: int = vector["company_id"]
    payload = bytes.fromhex(vector["manufacturer_data_hex"])
    bind_key = (
        bytes.fromhex(vector["bind_key_hex"])
        if vector.get("bind_key_hex") is not None
        else None
    )
    last_counter: int | None = vector.get("last_counter")

    if "raw_adv_hex" in vector:
        raw_adv = bytes.fromhex(vector["raw_adv_hex"])
        assert len(raw_adv) <= 31
        extracted_cid, extracted_payload, local_name = extract_manufacturer_payload(
            raw_adv
        )
        assert extracted_cid == company_id
        assert extracted_payload == payload
        assert local_name == vector.get("local_name")

    if "nonce_hex" in vector:
        counter = int.from_bytes(payload[2:6], "little")
        assert build_nonce(address_str, company_id, payload[1], counter) == bytes.fromhex(
            vector["nonce_hex"]
        )

    for addr_input in (address_str, address_on_air):
        result = parse_advertisement(
            payload,
            addr_input,
            company_id=company_id,
            bind_key=bind_key,
            last_counter=last_counter,
        )
        expected: dict[str, Any] = vector["expected"]
        status = expected["status"]

        if status == "error":
            assert isinstance(result, ParseError), f"Expected error, got {result!r}"
            assert result.code == ParseErrorCode(expected["error_code"])
        elif status == "unknown":
            assert isinstance(result, UnknownPacket), f"Expected UnknownPacket, got {result!r}"
            assert result.packet_type == expected["packet_type"]
            assert result.version == expected["version"]
            assert result.trigger is expected["trigger"]
            assert result.encrypted is expected["encrypted"]
            assert result.counter == expected["counter"]
        elif expected["kind"] == "detection":
            assert isinstance(result, DetectionPacket), f"Expected DetectionPacket, got {result!r}"
            assert result.packet_type == PacketType(expected["packet_type"])
            assert result.version == expected["version"]
            assert result.trigger is expected["trigger"]
            assert result.encrypted is expected["encrypted"]
            assert result.counter == expected["counter"]
            assert result.model_id == expected["model_id"]
            assert result.model_version == expected["model_version"]
            assert result.class_id == expected["class_id"]
            assert result.confidence == expected["confidence"]
            assert result.sequence == expected["sequence"]
            assert result.age_s == expected["age_s"]
            assert result.battery_pct == expected["battery_pct"]
            assert result.fw_build == expected["fw_build"]
        elif expected["kind"] == "label":
            assert isinstance(result, LabelChunkPacket), f"Expected LabelChunkPacket, got {result!r}"
            assert result.version == expected["version"]
            assert result.trigger is expected["trigger"]
            assert result.encrypted is expected["encrypted"]
            assert result.counter == expected["counter"]
            assert result.model_id == expected["model_id"]
            assert result.model_version == expected["model_version"]
            assert result.class_id == expected["class_id"]
            assert result.offset == expected["offset"]
            assert result.total_len == expected["total_len"]
            assert result.chunk == bytes.fromhex(expected["chunk_hex"])
            assert result.chunk.decode("utf-8") == expected["chunk_text"]
        else:
            pytest.fail(f"Unhandled fixture expected block: {expected!r}")


def test_parse_edge_rejections() -> None:
    """Cover malformed inputs not represented in the compact golden table."""
    valid_payload = bytes.fromhex("DE2201070003015C2C010000500401")

    assert isinstance(
        parse_advertisement(b"", "AA:BB:CC:DD:EE:FF"), ParseError
    )
    err = parse_advertisement(b"\xDE", "AA:BB:CC:DD:EE:FF")
    assert isinstance(err, ParseError) and err.code == ParseErrorCode.TRUNCATED

    err = parse_advertisement(valid_payload, "not-a-mac")
    assert isinstance(err, ParseError) and err.code == ParseErrorCode.INVALID_ADDRESS

    err = parse_advertisement(valid_payload, b"\x01\x02\x03")
    assert isinstance(err, ParseError) and err.code == ParseErrorCode.INVALID_ADDRESS

    err = parse_advertisement(valid_payload, "AA:BB:CC:DD:EE:FF", company_id=0x10000)
    assert isinstance(err, ParseError) and err.code == ParseErrorCode.INVALID_COMPANY_ID

    enc_payload = bytes.fromhex(
        "DE2301000000CA560BE5E5A31F2A86D3FC18C982F32219"
    )
    err = parse_advertisement(
        enc_payload, "AA:BB:CC:DD:EE:FF", bind_key=b"\x01" * 16
    )
    assert isinstance(err, ParseError) and err.code == ParseErrorCode.INVALID_BIND_KEY

    err = parse_advertisement(
        enc_payload, "AA:BB:CC:DD:EE:FF", bind_key=b"\x00" * 32
    )
    assert isinstance(err, ParseError) and err.code == ParseErrorCode.INVALID_BIND_KEY

    # Truncated encrypted packet (only 10 bytes, need at least 11)
    err = parse_advertisement(
        b"\xDE\x23\x01\x00\x00\x00\xAA\xBB\xCC\xDD",
        "AA:BB:CC:DD:EE:FF",
        bind_key=b"\x01" * 32,
    )
    assert isinstance(err, ParseError) and err.code == ParseErrorCode.TRUNCATED

    # Label with total_len = 0, offset >= total_len, empty chunk, chunk overflowing total_len
    for bad_label in (
        "DE220307000301000061",  # total_len == 0
        "DE220307000301050561",  # offset == total_len
        "DE2203070003010005",  # empty chunk
        "DE2203070003010305616263",  # offset(3) + len(3) > total_len(5)
    ):
        err = parse_advertisement(bytes.fromhex(bad_label), "AA:BB:CC:DD:EE:FF")
        assert isinstance(err, ParseError) and err.code == ParseErrorCode.INVALID_LABEL


def test_displayed_mac_vs_on_air_bytes_explicit() -> None:
    """Passing raw displayed MAC bytes instead of on-air reversed bytes fails decryption."""
    enc_payload = bytes.fromhex(
        "DE2301000000CA560BE5E5A31F2A86D3FC18C982F32219"
    )
    key = bytes.fromhex(
        "000102030405060708090A0B0C0D0E0F101112131415161718191A1B1C1D1E1F"
    )

    # On-air order succeeds
    ok = parse_advertisement(
        enc_payload,
        bytes.fromhex("FFEEDDCCBBAA"),
        company_id=MANUFACTURER_ID_NORDIC,
        bind_key=key,
    )
    assert isinstance(ok, DetectionPacket)

    # Wrong (displayed) raw byte order fails MIC
    bad = parse_advertisement(
        enc_payload,
        bytes.fromhex("AABBCCDDEEFF"),
        company_id=MANUFACTURER_ID_NORDIC,
        bind_key=key,
    )
    assert isinstance(bad, ParseError) and bad.code == ParseErrorCode.MIC_FAILED


def test_sequence_deduper_rules() -> None:
    """Verify burst/proxy dedupe, 90 s freshness, sentinel skip, confidence, and restart restore."""
    deduper = SequenceDeduper()

    def make_pkt(
        *,
        pkt_type: PacketType = PacketType.DETECTION,
        class_id: int | None = 1,
        confidence: int | None = 90,
        sequence: int = 10,
        age_s: int = 0,
    ) -> DetectionPacket:
        return DetectionPacket(
            packet_type=pkt_type,
            version=1,
            trigger=True,
            encrypted=False,
            counter=None,
            model_id=7,
            model_version=3,
            class_id=class_id,
            confidence=confidence,
            sequence=sequence,
            age_s=age_s,
            battery_pct=80,
            fw_build=24,
        )

    # Pre-detection sentinel never fires
    assert not deduper.should_fire(
        make_pkt(pkt_type=PacketType.HEARTBEAT, class_id=None, confidence=None, sequence=0)
    )

    # First burst copy fires; second copy (or second proxy) does not
    assert deduper.should_fire(make_pkt(sequence=10, age_s=0))
    assert not deduper.should_fire(make_pkt(sequence=10, age_s=1))

    # Heartbeat repeating already-fired sequence does not double-fire
    assert not deduper.should_fire(
        make_pkt(pkt_type=PacketType.HEARTBEAT, sequence=10, age_s=60)
    )

    # Missed burst recovered by a heartbeat within 90 s fires once
    assert deduper.should_fire(
        make_pkt(pkt_type=PacketType.HEARTBEAT, sequence=11, age_s=FRESHNESS_WINDOW_S)
    )
    assert not deduper.should_fire(
        make_pkt(pkt_type=PacketType.HEARTBEAT, sequence=11, age_s=FRESHNESS_WINDOW_S)
    )

    # Stale heartbeat (> 90 s) does not fire
    assert not deduper.should_fire(
        make_pkt(pkt_type=PacketType.HEARTBEAT, sequence=12, age_s=FRESHNESS_WINDOW_S + 1)
    )

    # Second class_id sharing the same sequence fires independently
    assert deduper.should_fire(make_pkt(sequence=10, class_id=2, age_s=0))

    # Confidence gate: below minimum does not fire; absent (None) passes
    assert not deduper.should_fire(
        make_pkt(sequence=13, confidence=40), min_confidence=50
    )
    assert deduper.should_fire(
        make_pkt(sequence=14, confidence=None), min_confidence=50
    )

    # Persistence round-trip across Home Assistant restart prevents replay
    restored = SequenceDeduper.from_list(deduper.to_list())
    assert not restored.should_fire(
        make_pkt(pkt_type=PacketType.HEARTBEAT, sequence=11, age_s=65)
    )
    assert restored.should_fire(make_pkt(sequence=15, age_s=0))

    # Clearing dedupe allows post-reboot sequences (e.g., seq=10) to fire again
    assert restored.clear() is True
    assert restored.clear() is False
    assert restored.should_fire(make_pkt(sequence=10, age_s=0))


def test_sequence_deduper_evicts_oldest_past_cap() -> None:
    """Dedupe set is capped at maxlen (64) and evicts FIFO."""
    deduper = SequenceDeduper(maxlen=3)
    for seq in (1, 2, 3, 4):
        pkt = DetectionPacket(
            packet_type=PacketType.DETECTION,
            version=1,
            trigger=True,
            encrypted=False,
            counter=None,
            model_id=7,
            model_version=3,
            class_id=1,
            confidence=90,
            sequence=seq,
            age_s=0,
            battery_pct=80,
            fw_build=24,
        )
        assert deduper.should_fire(pkt)

    assert deduper.to_list() == [[2, 1], [3, 1], [4, 1]]


def test_label_assembler_encrypted_multi_chunk_from_fixtures() -> None:
    """Reassemble the two encrypted fixture chunks into 'glass_break'."""
    key = bytes.fromhex(
        "000102030405060708090A0B0C0D0E0F101112131415161718191A1B1C1D1E1F"
    )
    by_name = {v["name"]: v for v in VECTORS}

    assembler = LabelAssembler()
    p1 = parse_advertisement(
        bytes.fromhex(by_name["encrypted_label_chunk_1_of_2"]["manufacturer_data_hex"]),
        "AA:BB:CC:DD:EE:FF",
        company_id=MANUFACTURER_ID_NORDIC,
        bind_key=key,
        last_counter=1,
    )
    assert isinstance(p1, LabelChunkPacket)
    assert assembler.add_chunk(p1) is None

    p2 = parse_advertisement(
        bytes.fromhex(by_name["encrypted_label_chunk_2_of_2"]["manufacturer_data_hex"]),
        "AA:BB:CC:DD:EE:FF",
        company_id=MANUFACTURER_ID_NORDIC,
        bind_key=key,
        last_counter=p1.counter,
    )
    assert isinstance(p2, LabelChunkPacket)
    assert assembler.add_chunk(p2) == "glass_break"
    assert assembler.get_label((7, 3, 2)) == "glass_break"


def test_label_assembler_disagreement_utf8_and_32_byte_cap() -> None:
    """Cover overlapping disagreement, multi-byte UTF-8 split, bad UTF-8, and 32-byte cap."""
    assembler = LabelAssembler()

    def chunk(
        offset: int, total_len: int, data: bytes, class_id: int = 1
    ) -> LabelChunkPacket:
        return LabelChunkPacket(
            version=1,
            trigger=True,
            encrypted=False,
            counter=None,
            model_id=7,
            model_version=3,
            class_id=class_id,
            offset=offset,
            total_len=total_len,
            chunk=data,
        )

    # Consistent overlap succeeds
    assert assembler.add_chunk(chunk(0, 6, b"impa")) is None
    assert assembler.add_chunk(chunk(2, 6, b"pact")) == "impact"

    # Overlapping disagreement drops & resets to incomplete until consistent set arrives
    assert assembler.add_chunk(chunk(0, 6, b"impa", class_id=2)) is None
    assert assembler.add_chunk(chunk(2, 6, b"XXXX", class_id=2)) is None
    assert assembler.get_label((7, 3, 2)) is None
    assert assembler.add_chunk(chunk(0, 6, b"impa", class_id=2)) is None
    assert assembler.add_chunk(chunk(4, 6, b"ct", class_id=2)) == "impact"

    # Multi-byte UTF-8 character split across chunks ('café' = 5 UTF-8 bytes)
    cafe = "café".encode()
    assert len(cafe) == 5
    assert assembler.add_chunk(chunk(0, 5, cafe[:4], class_id=3)) is None
    assert assembler.add_chunk(chunk(4, 5, cafe[4:], class_id=3)) == "café"

    # Invalid UTF-8 across chunks is discarded
    assert assembler.add_chunk(chunk(0, 4, b"ab", class_id=4)) is None
    assert assembler.add_chunk(chunk(2, 4, b"\xff\xfe", class_id=4)) is None
    assert assembler.get_label((7, 3, 4)) is None

    # Exact 32-byte label with spaces succeeds
    label_32 = b"front door glass break sensor 01"
    assert len(label_32) == MAX_LABEL_LEN
    assert assembler.add_chunk(chunk(0, 32, label_32[:15], class_id=5)) is None
    assert assembler.add_chunk(chunk(15, 32, label_32[15:30], class_id=5)) is None
    assert assembler.add_chunk(chunk(30, 32, label_32[30:], class_id=5)) == label_32.decode("ascii")

    # Control characters rejected, regular spaces allowed
    assert validate_label_text(b"Glass break") == "Glass break"
    assert validate_label_text(b"bad\x00null") is None
    assert validate_label_text(b"bad\x7fdel") is None
    assert validate_label_text(b"") is None
    assert validate_label_text(b"a" * 33) is None


def test_slugify_label_rules() -> None:
    """Verify SPEC.md slugification, empty fallback, collision suffix, and 32-char cap."""
    assert slugify_label("Glass break", 1) == "glass_break"
    assert slugify_label("  Door -- Open! ", 2) == "door_open"
    assert slugify_label("!!!", 3) == "class_3"
    assert slugify_label("🔥", 4) == "class_4"

    # Collision with another class appends _<class_id>
    existing = {1: "impact"}
    assert slugify_label("Impact", 1, existing) == "impact"
    assert slugify_label("Impact!", 2, existing) == "impact_2"

    # Collision stays within 32 characters
    long_base = "a" * 32
    collided = slugify_label(long_base, 12, {1: long_base})
    assert len(collided) == MAX_LABEL_LEN
    assert collided.endswith("_12")


def test_brand_assets_present_and_valid() -> None:
    """Verify HA 2026.3+ local brand icons and logos exist with valid PNG dimensions."""
    brand_dir = Path(__file__).resolve().parent.parent / "custom_components" / "detect_edge" / "brand"
    png_sig = b"\x89PNG\r\n\x1a\n"

    for name, expected_size in [
        ("icon.png", (256, 256)),
        ("icon@2x.png", (512, 512)),
        ("dark_icon.png", (256, 256)),
        ("dark_icon@2x.png", (512, 512)),
    ]:
        data = (brand_dir / name).read_bytes()
        assert data.startswith(png_sig), f"{name} is not a valid PNG"
        width, height = struct.unpack(">II", data[16:24])
        assert (width, height) == expected_size, f"{name}: got {width}x{height}"

    for name, min_short, max_short in [
        ("logo.png", 128, 256),
        ("logo@2x.png", 256, 512),
        ("dark_logo.png", 128, 256),
        ("dark_logo@2x.png", 256, 512),
    ]:
        data = (brand_dir / name).read_bytes()
        assert data.startswith(png_sig), f"{name} is not a valid PNG"
        width, height = struct.unpack(">II", data[16:24])
        assert width > height, f"{name} should be landscape, got {width}x{height}"
        assert min_short <= height <= max_short, f"{name}: height {height} out of range"


def test_format_fw_version() -> None:
    """Verify packed uint16 firmware build decodes to major.minor.patch semver."""
    assert format_fw_version(0) is None
    assert format_fw_version(-1) is None
    assert format_fw_version(25) == "0.0.25"
    assert format_fw_version(260) == "0.2.60"
    assert format_fw_version(10000) == "1.0.0"
    assert format_fw_version(10203) == "1.2.3"
    assert format_fw_version(65535) == "6.55.35"
