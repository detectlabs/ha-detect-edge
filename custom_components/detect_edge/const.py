"""Constants for the Detect Edge integration and wire protocol."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "detect_edge"

# Bluetooth Company Identifier used for initial Thingy:53 HACS releases.
# Nordic Semiconductor ASA (0x0059 / 89). A future Detect Labs SIG Company ID
# can be added to SUPPORTED_MANUFACTURER_IDS without breaking existing devices.
MANUFACTURER_ID_NORDIC: Final = 0x0059
SUPPORTED_MANUFACTURER_IDS: Final[frozenset[int]] = frozenset(
    {MANUFACTURER_ID_NORDIC}
)

# Wire format v1 framing
PROTOCOL_MAGIC: Final = 0xDE
PROTOCOL_VERSION_V1: Final = 1

INFO_VERSION_SHIFT: Final = 5
INFO_VERSION_MASK: Final = 0xE0
INFO_TRIGGER_BIT: Final = 0x02
INFO_ENCRYPTED_BIT: Final = 0x01

PACKET_TYPE_DETECTION: Final = 0x01
PACKET_TYPE_HEARTBEAT: Final = 0x02
PACKET_TYPE_LABEL: Final = 0x03

# Field limits and sentinels
CLASS_ID_NONE: Final = 0xFF
CONFIDENCE_UNKNOWN: Final = 0xFF
BATTERY_UNKNOWN: Final = 0xFF
MAX_CONFIDENCE: Final = 100
MAX_BATTERY: Final = 100
MAX_LABEL_LEN: Final = 32
MAX_CLASSES: Final = 16

# Payload geometry (bytes inside manufacturer data, after the 2-byte company id)
HEADER_LEN: Final = 2  # magic (1) + info (1)
DETECTION_BODY_LEN: Final = 13  # type through fw_build
LABEL_BODY_HEADER_LEN: Final = 7  # type + model_id(2) + model_version + class_id + offset + total_len
COUNTER_LEN: Final = 4
AES_CCM_KEY_LEN: Final = 32
AES_CCM_NONCE_LEN: Final = 13
AES_CCM_TAG_LEN: Final = 4

# Integration timing and dedupe defaults
MAX_RECENT_SEQUENCES: Final = 64
FRESHNESS_WINDOW_S: Final = 90
AVAILABILITY_TIMEOUT_S: Final = 900  # 15 minutes

# Config entry data / options keys
CONF_ADDRESS: Final = "address"
CONF_BIND_KEY: Final = "bindkey"
CONF_MIN_CONFIDENCE: Final = "min_confidence"
CONF_LABEL_OVERRIDES: Final = "label_overrides"
CONF_RESET_COUNTER: Final = "reset_counter"

DEFAULT_MIN_CONFIDENCE: Final = 0
STORAGE_VERSION: Final = 1
