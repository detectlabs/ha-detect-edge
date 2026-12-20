"""Bluetooth passive coordinator and persistent state for a Detect Edge device."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothChange,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    AVAILABILITY_TIMEOUT_S,
    CONF_ADDRESS,
    CONF_BIND_KEY,
    CONF_LABEL_OVERRIDES,
    CONF_MIN_CONFIDENCE,
    DEFAULT_MIN_CONFIDENCE,
    DOMAIN,
    PROTOCOL_MAGIC,
    STORAGE_VERSION,
    SUPPORTED_MANUFACTURER_IDS,
)
from .parser import (
    LabelAssembler,
    LabelChunkPacket,
    PacketType,
    ParseError,
    ParseErrorCode,
    SequenceDeduper,
    UnknownPacket,
    format_fw_version,
    parse_advertisement,
    slugify_label,
)
from .repairs import async_create_model_changed_issue

if TYPE_CHECKING:
    from . import DetectEdgeConfigEntry

_LOGGER = logging.getLogger(__name__)


def coordinator_storage_key(address: str) -> str:
    """Return the Home Assistant Store key for a Detect Edge Bluetooth address."""
    address_slug = address.replace(":", "").replace("-", "").lower()
    return f"{DOMAIN}.{address_slug}"


def fallback_device_name(address: str) -> str:
    """Return 'Detect Edge XXXX' using the last two bytes of the Bluetooth address."""
    cleaned = address.replace(":", "").replace("-", "").upper()
    return f"Detect Edge {cleaned[-4:]}"


def extract_detect_mfg_entry(
    service_info: BluetoothServiceInfoBleak,
) -> tuple[int, bytes] | None:
    """Return the first matching (manufacturer_id, payload) starting with 0xDE."""
    for company_id in SUPPORTED_MANUFACTURER_IDS:
        payload = service_info.manufacturer_data.get(company_id)
        if payload and payload[0] == PROTOCOL_MAGIC:
            return company_id, bytes(payload)
    return None


class DetectEdgeCoordinator:
    """Manages passive Bluetooth updates, persistence, dedupe, and labels for one device."""

    def __init__(self, hass: HomeAssistant, entry: DetectEdgeConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.address: str = str(entry.data[CONF_ADDRESS]).upper()
        self.device_name: str = entry.title or fallback_device_name(self.address)

        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, coordinator_storage_key(self.address)
        )

        self._deduper = SequenceDeduper()
        self._label_assembler = LabelAssembler()
        self._labels: dict[str, dict[str, str]] = {}
        self._live_model: tuple[int, int] | None = None
        self._live_seen_classes: set[int] = set()

        self.detection_count: int = 0
        self.last_counter: int | None = None
        self.battery_pct: int | None = None
        self.rssi: int | None = None
        self.source_adapter: str | None = None
        self.fw_build: int = 0
        self.model_id: int = 0
        self.model_version: int = 0
        self.last_seen: datetime | None = None
        self.available: bool = False

        self.last_detection_slug: str | None = None
        self.last_detection_attrs: dict[str, Any] = {}
        self._last_packet_summary: dict[str, Any] | None = None

        self.parse_failures: int = 0
        self.mic_failures: int = 0
        self._logged_unknown_types: set[int] = set()

        self._state_listeners: list[Callable[[], None]] = []
        self._event_listeners: list[Callable[[str, dict[str, Any]], None]] = []
        self._unsub_bluetooth: list[CALLBACK_TYPE] = []
        self._unsub_availability: CALLBACK_TYPE | None = None

    @property
    def bind_key(self) -> bytes | None:
        """Return the configured 32-byte AES-256-CCM bind key, or None if unencrypted."""
        raw = self.entry.data.get(CONF_BIND_KEY)
        if not raw:
            return None
        return bytes.fromhex(str(raw))

    @property
    def encrypted(self) -> bool:
        """Return True when encryption is enabled for this device."""
        return self.bind_key is not None

    @property
    def min_confidence(self) -> int:
        """Return the configured minimum confidence threshold (0..100)."""
        return int(self.entry.options.get(CONF_MIN_CONFIDENCE, DEFAULT_MIN_CONFIDENCE))

    @property
    def label_overrides(self) -> dict[str, str]:
        """Return configured user label overrides keyed by 'model_id:model_version:class_id'."""
        raw = self.entry.options.get(CONF_LABEL_OVERRIDES)
        if not isinstance(raw, dict):
            return {}
        return {str(k): str(v) for k, v in raw.items()}

    async def async_load(self) -> None:
        """Load persisted dedupe, counter, count, and label state from storage."""
        await self._async_load_state()

    @callback
    def async_start_bluetooth(self) -> None:
        """Register passive Bluetooth callbacks and process any cached last advertisement."""
        for company_id in SUPPORTED_MANUFACTURER_IDS:
            unsub = bluetooth.async_register_callback(
                self.hass,
                self._async_handle_bluetooth_event,
                BluetoothCallbackMatcher(
                    address=self.address,
                    manufacturer_id=company_id,
                    manufacturer_data_start=[PROTOCOL_MAGIC],
                    connectable=False,
                ),
                BluetoothScanningMode.PASSIVE,
            )
            self._unsub_bluetooth.append(unsub)

        # Process the most recent cached advertisement immediately if present.
        last_info = bluetooth.async_last_service_info(
            self.hass, self.address, connectable=False
        )
        if last_info is not None and extract_detect_mfg_entry(last_info) is not None:
            self._async_handle_bluetooth_event(last_info, BluetoothChange.ADVERTISEMENT)

    async def async_stop(self) -> None:
        """Unregister callbacks, cancel availability timer, and flush storage."""
        for unsub in self._unsub_bluetooth:
            unsub()
        self._unsub_bluetooth.clear()

        if self._unsub_availability is not None:
            self._unsub_availability()
            self._unsub_availability = None

        await self.async_save_state()

    @callback
    def async_add_state_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Subscribe an entity to coordinator state updates."""
        self._state_listeners.append(listener)

        @callback
        def _remove() -> None:
            if listener in self._state_listeners:
                self._state_listeners.remove(listener)

        return _remove

    @callback
    def async_add_event_listener(
        self, listener: Callable[[str, dict[str, Any]], None]
    ) -> CALLBACK_TYPE:
        """Subscribe the event entity to fired detection events."""
        self._event_listeners.append(listener)

        @callback
        def _remove() -> None:
            if listener in self._event_listeners:
                self._event_listeners.remove(listener)

        return _remove

    @callback
    def async_notify_options_updated(self) -> None:
        """Refresh entity state after options or bind key changes."""
        self._notify_state_listeners()

    async def async_reset_counter(self) -> None:
        """Reset stored AES-CCM replay counter (used after device re-flash)."""
        self.last_counter = None
        await self.async_save_state()
        self._notify_state_listeners()

    async def _async_load_state(self) -> None:
        data = await self._store.async_load()
        if not isinstance(data, dict):
            return

        if isinstance(data.get("recent_sequences"), list):
            self._deduper = SequenceDeduper.from_list(data["recent_sequences"])
        if isinstance(data.get("last_counter"), int):
            self.last_counter = data["last_counter"]
        if isinstance(data.get("detection_count"), int):
            self.detection_count = data["detection_count"]

        raw_labels = data.get("labels")
        if isinstance(raw_labels, dict):
            self._labels = {
                str(model_key): {str(cid): str(label) for cid, label in table.items()}
                for model_key, table in raw_labels.items()
                if isinstance(table, dict)
            }

        raw_live = data.get("live_model")
        if isinstance(raw_live, list) and len(raw_live) == 2:
            self._live_model = (int(raw_live[0]), int(raw_live[1]))
            self.model_id, self.model_version = self._live_model

        raw_battery = data.get("battery_pct")
        if isinstance(raw_battery, int) and not isinstance(raw_battery, bool):
            self.battery_pct = raw_battery

        raw_fw_build = data.get("fw_build")
        if isinstance(raw_fw_build, int) and not isinstance(raw_fw_build, bool):
            self.fw_build = raw_fw_build

        raw_last_slug = data.get("last_detection_slug")
        if isinstance(raw_last_slug, str) and raw_last_slug:
            self.last_detection_slug = raw_last_slug

        raw_last_attrs = data.get("last_detection_attrs")
        if isinstance(raw_last_attrs, dict):
            self.last_detection_attrs = dict(raw_last_attrs)

    def _serialize_state(self) -> dict[str, Any]:
        return {
            "recent_sequences": self._deduper.to_list(),
            "last_counter": self.last_counter,
            "detection_count": self.detection_count,
            "labels": self._labels,
            "live_model": list(self._live_model) if self._live_model is not None else None,
            "battery_pct": self.battery_pct,
            "fw_build": self.fw_build,
            "last_detection_slug": self.last_detection_slug,
            "last_detection_attrs": self.last_detection_attrs,
        }

    async def async_save_state(self) -> None:
        """Persist dedupe set, counter, detection count, and label tables."""
        await self._store.async_save(self._serialize_state())

    def _schedule_save(self, *, immediate: bool = False) -> None:
        """Debounce storage writes so 30-packet encrypted bursts do not thrash flash."""
        self._store.async_delay_save(
            self._serialize_state,
            delay=1.0 if immediate else 5.0,
        )

    def _model_key(self, model_id: int, model_version: int) -> str:
        return f"{model_id}:{model_version}"

    def _resolve_label_text(
        self, model_id: int, model_version: int, class_id: int
    ) -> str:
        """Resolve display label: user override -> broadcast label -> class_<id>."""
        override_key = f"{model_id}:{model_version}:{class_id}"
        if override := self.label_overrides.get(override_key):
            return override

        table = self._labels.get(self._model_key(model_id, model_version), {})
        if label := table.get(str(class_id)):
            return label

        return f"class_{class_id}"

    def _live_slug_map(self) -> dict[int, str]:
        """Compute deterministic collision-free class_id -> slug map for the live model."""
        model_id, model_version = (
            self._live_model if self._live_model is not None else (self.model_id, self.model_version)
        )
        mkey = self._model_key(model_id, model_version)

        class_ids: set[int] = set(self._live_seen_classes)
        for cid_str in self._labels.get(mkey, {}):
            class_ids.add(int(cid_str))
        prefix = f"{mkey}:"
        for ov_key in self.label_overrides:
            if ov_key.startswith(prefix):
                try:
                    class_ids.add(int(ov_key[len(prefix) :]))
                except ValueError:
                    continue

        slugs: dict[int, str] = {}
        for cid in sorted(class_ids):
            label = self._resolve_label_text(model_id, model_version, cid)
            slugs[cid] = slugify_label(label, cid, slugs)
        return slugs

    @property
    def live_event_types(self) -> list[str]:
        """Return event_types currently advertised by the Detection event entity."""
        slugs = list(self._live_slug_map().values())
        return slugs if slugs else ["detection"]

    def _get_device_entry(self) -> dr.DeviceEntry | None:
        """Look up this entry's device without deprecated DeviceRegistry APIs."""
        dev_reg = dr.async_get(self.hass)
        identifier = (DOMAIN, self.address)
        for device in dr.async_entries_for_config_entry(dev_reg, self.entry.entry_id):
            if identifier in device.identifiers:
                return device
        return None

    def _current_device_name(self) -> str:
        """Return the user's current device name in Home Assistant, falling back to title."""
        device = self._get_device_entry()
        if device is not None:
            if device.name_by_user:
                return device.name_by_user
            if device.name:
                return device.name
        return self.device_name

    def _check_model_change(self, model_id: int, model_version: int) -> bool:
        """Track live (model_id, model_version) and create a repair on change."""
        if model_id == 0 and model_version == 0:
            return False

        new_model = (model_id, model_version)
        self.model_id = model_id
        self.model_version = model_version

        if self._live_model is None:
            self._live_model = new_model
            return True

        if self._live_model != new_model:
            old_model = self._live_model
            self._live_model = new_model
            self._live_seen_classes.clear()
            self._deduper.clear()
            async_create_model_changed_issue(
                self.hass,
                address=self.address,
                device_name=self._current_device_name(),
                old_model=old_model,
                new_model=new_model,
            )
            return True

        return False

    def _update_device_sw_version(self, fw_build: int) -> None:
        fw_version = format_fw_version(fw_build)
        if fw_version is None:
            return
        device = self._get_device_entry()
        if device is not None and device.sw_version != fw_version:
            dr.async_get(self.hass).async_update_device(
                device.id, sw_version=fw_version
            )

    def _touch_availability(self) -> None:
        self.last_seen = dt_util.utcnow()
        self.available = True
        if self._unsub_availability is not None:
            self._unsub_availability()
        self._unsub_availability = async_call_later(
            self.hass, AVAILABILITY_TIMEOUT_S, self._handle_availability_timeout
        )

    @callback
    def _handle_availability_timeout(self, _now: datetime) -> None:
        self._unsub_availability = None
        self.available = False
        self._notify_state_listeners()

    @callback
    def _notify_state_listeners(self) -> None:
        for listener in list(self._state_listeners):
            listener()

    @callback
    def _notify_event_listeners(
        self, event_type: str, attributes: dict[str, Any]
    ) -> None:
        for listener in list(self._event_listeners):
            listener(event_type, attributes)

    @callback
    def _async_handle_bluetooth_event(
        self,
        service_info: BluetoothServiceInfoBleak,
        change: BluetoothChange,
    ) -> None:
        """Handle one passive BLE advertisement for this device."""
        del change
        matched = extract_detect_mfg_entry(service_info)
        if matched is None:
            return
        company_id, payload = matched

        result = parse_advertisement(
            payload,
            service_info.address,
            company_id=company_id,
            bind_key=self.bind_key,
            last_counter=self.last_counter,
        )

        if isinstance(result, ParseError):
            if result.code == ParseErrorCode.MIC_FAILED:
                self.mic_failures += 1
            else:
                self.parse_failures += 1
            _LOGGER.debug(
                "Dropped Detect Edge packet from %s (%s): %s",
                self.address,
                result.code.value,
                result.message,
            )
            return

        state_dirty = False
        if result.counter is not None:
            self.last_counter = result.counter
            state_dirty = True

        self.rssi = service_info.rssi
        self.source_adapter = service_info.source
        self._touch_availability()

        if isinstance(result, UnknownPacket):
            if result.packet_type not in self._logged_unknown_types:
                self._logged_unknown_types.add(result.packet_type)
                _LOGGER.warning(
                    "Ignoring unknown Detect Edge packet type 0x%02x from %s",
                    result.packet_type,
                    self.address,
                )
            if state_dirty:
                self._schedule_save()
            self._notify_state_listeners()
            return

        if isinstance(result, LabelChunkPacket):
            if self._check_model_change(result.model_id, result.model_version):
                state_dirty = True
            assembled = self._label_assembler.add_chunk(result)
            if assembled is not None:
                mkey = self._model_key(result.model_id, result.model_version)
                table = self._labels.setdefault(mkey, {})
                if table.get(str(result.class_id)) != assembled:
                    table[str(result.class_id)] = assembled
                    state_dirty = True
            self._last_packet_summary = {
                "type": "label",
                "model_id": result.model_id,
                "model_version": result.model_version,
                "class_id": result.class_id,
                "offset": result.offset,
                "total_len": result.total_len,
                "encrypted": result.encrypted,
            }
            if state_dirty:
                self._schedule_save()
            self._notify_state_listeners()
            return

        # DetectionPacket (0x01 detection or 0x02 heartbeat)
        if result.battery_pct is not None and result.battery_pct != self.battery_pct:
            self.battery_pct = result.battery_pct
            state_dirty = True
        if result.fw_build > 0:
            if result.fw_build != self.fw_build:
                self.fw_build = result.fw_build
                state_dirty = True
            self._update_device_sw_version(result.fw_build)
        if self._check_model_change(result.model_id, result.model_version):
            state_dirty = True

        # A pre-detection heartbeat (class_id=None, sequence=0) is only sent after
        # device boot or hot config/model reload; clear recent sequences so events
        # from a restarted device are never dropped as duplicates.
        if (
            result.packet_type == PacketType.HEARTBEAT
            and result.class_id is None
            and result.sequence == 0
            and self._deduper.clear()
        ):
            state_dirty = True

        self._last_packet_summary = {
            "type": result.packet_type.name.lower(),
            "model_id": result.model_id,
            "model_version": result.model_version,
            "class_id": result.class_id,
            "confidence": result.confidence,
            "sequence": result.sequence,
            "age_s": result.age_s,
            "battery_pct": result.battery_pct,
            "fw_build": result.fw_build,
            "encrypted": result.encrypted,
        }

        fired_event: tuple[str, dict[str, Any]] | None = None
        if self._deduper.should_fire(result, min_confidence=self.min_confidence):
            assert result.class_id is not None
            self.detection_count += 1
            self._live_seen_classes.add(result.class_id)

            label = self._resolve_label_text(
                result.model_id, result.model_version, result.class_id
            )
            slug_map = self._live_slug_map()
            event_type = slug_map.get(
                result.class_id, slugify_label(label, result.class_id, slug_map)
            )
            attrs: dict[str, Any] = {
                "class_id": result.class_id,
                "confidence": result.confidence,
                "label": label,
                "model_id": result.model_id,
                "model_version": result.model_version,
                "sequence": result.sequence,
                "age_seconds": result.age_s,
            }
            self.last_detection_slug = event_type
            self.last_detection_attrs = attrs
            fired_event = (event_type, attrs)
            state_dirty = True

        if state_dirty:
            self._schedule_save(immediate=fired_event is not None)

        self._notify_state_listeners()
        if fired_event is not None:
            self._notify_event_listeners(fired_event[0], fired_event[1])

    def diagnostics_data(self) -> dict[str, Any]:
        """Return redacted runtime diagnostics (cleartext fields only; no key or ciphertext)."""
        return {
            "address": self.address,
            "available": self.available,
            "last_seen": self.last_seen.isoformat() if self.last_seen else None,
            "rssi": self.rssi,
            "source_adapter": self.source_adapter,
            "last_packet": self._last_packet_summary,
            "labels": self._labels,
            "label_overrides": self.label_overrides,
            "recent_sequences": self._deduper.to_list(),
            "last_counter": self.last_counter,
            "encrypted": self.encrypted,
            "fw_build": self.fw_build,
            "fw_version": format_fw_version(self.fw_build),
            "model_id": self.model_id,
            "model_version": self.model_version,
            "detection_count": self.detection_count,
            "parse_failures": self.parse_failures,
            "mic_failures": self.mic_failures,
        }
