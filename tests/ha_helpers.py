"""Shared test helpers for Home Assistant integration tests."""

from __future__ import annotations

import struct
from typing import Any

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak

from custom_components.detect_edge.const import (
    AES_CCM_TAG_LEN,
    MANUFACTURER_ID_NORDIC,
    PACKET_TYPE_DETECTION,
    PACKET_TYPE_HEARTBEAT,
    PACKET_TYPE_LABEL,
)
from custom_components.detect_edge.parser import build_nonce

TEST_ADDRESS = "AA:BB:CC:DD:EE:FF"
TEST_BIND_KEY_HEX = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"
TEST_BIND_KEY = bytes.fromhex(TEST_BIND_KEY_HEX)


def make_detection_payload(
    *,
    packet_type: int = PACKET_TYPE_DETECTION,
    model_id: int = 7,
    model_version: int = 3,
    class_id: int = 1,
    confidence: int = 92,
    sequence: int = 300,
    age_s: int = 0,
    battery_pct: int = 80,
    fw_build: int = 260,
    bind_key: bytes | None = None,
    counter: int = 1,
    address: str = TEST_ADDRESS,
    company_id: int = MANUFACTURER_ID_NORDIC,
) -> bytes:
    """Build a cleartext or AES-CCM encrypted detection/heartbeat manufacturer payload."""
    body = struct.pack(
        "<BHBBBHHBH",
        packet_type,
        model_id,
        model_version,
        class_id,
        confidence,
        sequence,
        age_s,
        battery_pct,
        fw_build,
    )
    if bind_key is None:
        return bytes([0xDE, 0x22]) + body

    info = 0x23
    nonce = build_nonce(address, company_id, info, counter)
    ct_and_mic = AESCCM(bind_key, tag_length=AES_CCM_TAG_LEN).encrypt(nonce, body, None)
    return bytes([0xDE, info]) + struct.pack("<I", counter) + ct_and_mic


def make_label_payload(
    *,
    model_id: int = 7,
    model_version: int = 3,
    class_id: int = 1,
    offset: int = 0,
    total_len: int | None = None,
    chunk: bytes = b"impact",
    bind_key: bytes | None = None,
    counter: int = 2,
    address: str = TEST_ADDRESS,
    company_id: int = MANUFACTURER_ID_NORDIC,
) -> bytes:
    """Build a cleartext or AES-CCM encrypted label chunk manufacturer payload."""
    actual_total = len(chunk) if total_len is None else total_len
    body = (
        struct.pack(
            "<BHBBBB",
            PACKET_TYPE_LABEL,
            model_id,
            model_version,
            class_id,
            offset,
            actual_total,
        )
        + chunk
    )
    if bind_key is None:
        return bytes([0xDE, 0x22]) + body

    info = 0x23
    nonce = build_nonce(address, company_id, info, counter)
    ct_and_mic = AESCCM(bind_key, tag_length=AES_CCM_TAG_LEN).encrypt(nonce, body, None)
    return bytes([0xDE, info]) + struct.pack("<I", counter) + ct_and_mic


def make_service_info(
    payload: bytes,
    *,
    address: str = TEST_ADDRESS,
    name: str = "DE-EEFF",
    company_id: int = MANUFACTURER_ID_NORDIC,
    rssi: int = -62,
    source: str = "esphome_proxy_1",
    connectable: bool = False,
    time: float = 100.0,
) -> BluetoothServiceInfoBleak:
    """Create a BluetoothServiceInfoBleak matching a passive Detect Edge advertisement."""
    mfg: dict[int, bytes] = {company_id: payload}
    device = BLEDevice(address=address, name=name, details={})
    adv = AdvertisementData(
        local_name=name or None,
        manufacturer_data=mfg,
        service_data={},
        service_uuids=[],
        rssi=rssi,
        tx_power=0,
        platform_data=(),
    )
    return BluetoothServiceInfoBleak(
        name=name,
        address=address,
        rssi=rssi,
        manufacturer_data=mfg,
        service_data={},
        service_uuids=[],
        source=source,
        device=device,
        advertisement=adv,
        connectable=connectable,
        time=time,
        tx_power=0,
    )


def make_heartbeat_payload(**kwargs: Any) -> bytes:
    """Build a type 0x02 heartbeat payload."""
    return make_detection_payload(packet_type=PACKET_TYPE_HEARTBEAT, **kwargs)
