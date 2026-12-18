"""Integration tests for Detect Edge event entity, labels, repairs, and encryption."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from homeassistant.components.bluetooth import BluetoothChange, BluetoothServiceInfoBleak
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.detect_edge.const import (
    AVAILABILITY_TIMEOUT_S,
    CONF_ADDRESS,
    CONF_BIND_KEY,
    CONF_LABEL_OVERRIDES,
    CONF_MIN_CONFIDENCE,
    DOMAIN,
)
from custom_components.detect_edge.diagnostics import async_get_config_entry_diagnostics
from custom_components.detect_edge.repairs import model_change_issue_id
from tests.ha_helpers import (
    TEST_ADDRESS,
    TEST_BIND_KEY,
    TEST_BIND_KEY_HEX,
    make_detection_payload,
    make_heartbeat_payload,
    make_label_payload,
    make_service_info,
)

pytestmark = pytest.mark.usefixtures("enable_custom_integrations", "mock_bluetooth")


async def _setup_with_bt_capture(
    hass: HomeAssistant,
    entry: MockConfigEntry,
) -> Callable[[BluetoothServiceInfoBleak], None]:
    """Set up entry and return a helper that injects passive BLE advertisements."""
    callbacks: list[Callable[[BluetoothServiceInfoBleak, BluetoothChange], None]] = []

    def _register(
        _hass: HomeAssistant,
        cb: Callable[[BluetoothServiceInfoBleak, BluetoothChange], None],
        _matcher: Any,
        _mode: Any,
    ) -> Callable[[], None]:
        callbacks.append(cb)
        return lambda: callbacks.remove(cb) if cb in callbacks else None

    entry.add_to_hass(hass)
    with (
        patch(
            "custom_components.detect_edge.coordinator.bluetooth.async_register_callback",
            side_effect=_register,
        ),
        patch(
            "custom_components.detect_edge.coordinator.bluetooth.async_last_service_info",
            return_value=None,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert len(callbacks) == 1

    def _inject(info: BluetoothServiceInfoBleak) -> None:
        callbacks[0](info, BluetoothChange.ADVERTISEMENT)

    return _inject


async def test_event_fires_dedupes_labels_and_availability_timeout(
    hass: HomeAssistant,
) -> None:
    """Events fire once per sequence, adopt broadcast labels, and go unavailable after 15 min."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Workshop",
        unique_id=TEST_ADDRESS,
        data={CONF_ADDRESS: TEST_ADDRESS},
    )
    inject = await _setup_with_bt_capture(hass, entry)

    # Label broadcast arrives for (7, 3, class 1) -> 'impact'
    inject(make_service_info(make_label_payload(chunk=b"impact")))
    await hass.async_block_till_done()

    # First detection fires event with slug 'impact' and full attributes
    inject(make_service_info(make_detection_payload(sequence=10, confidence=92)))
    await hass.async_block_till_done()

    ev_state = hass.states.get("event.workshop_detection")
    assert ev_state is not None
    assert ev_state.attributes["event_type"] == "impact"
    assert ev_state.attributes["class_id"] == 1
    assert ev_state.attributes["confidence"] == 92
    assert ev_state.attributes["label"] == "impact"
    assert ev_state.attributes["model_id"] == 7
    assert ev_state.attributes["model_version"] == 3
    assert ev_state.attributes["sequence"] == 10
    assert ev_state.attributes["age_seconds"] == 0
    assert "impact" in ev_state.attributes["event_types"]

    count_state = hass.states.get("sensor.workshop_detection_count")
    assert count_state is not None
    assert count_state.state == "1"

    # Burst repeat and second-proxy copy do NOT increment detection_count
    inject(
        make_service_info(
            make_detection_payload(sequence=10, confidence=92, age_s=1),
            source="esphome_proxy_2",
        )
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.workshop_detection_count").state == "1"  # type: ignore[union-attr]

    # Heartbeat recovering a missed burst (seq 11, age 62 s <= 90 s) fires once
    inject(make_service_info(make_heartbeat_payload(sequence=11, age_s=62)))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.workshop_detection_count").state == "2"  # type: ignore[union-attr]

    # Stale heartbeat (seq 12, age 120 s > 90 s) does NOT fire
    inject(make_service_info(make_heartbeat_payload(sequence=12, age_s=120)))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.workshop_detection_count").state == "2"  # type: ignore[union-attr]

    # After 15 minutes with no packet, device entities become unavailable
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=AVAILABILITY_TIMEOUT_S + 1)
    )
    await hass.async_block_till_done()
    assert hass.states.get("event.workshop_detection").state == STATE_UNAVAILABLE  # type: ignore[union-attr]

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_model_change_creates_repair_and_swaps_label_map(
    hass: HomeAssistant,
) -> None:
    """Changing (model_id, model_version) preserves old table, swaps live event_types, and creates a repair."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Workshop",
        unique_id=TEST_ADDRESS,
        data={CONF_ADDRESS: TEST_ADDRESS},
    )
    inject = await _setup_with_bt_capture(hass, entry)

    inject(make_service_info(make_label_payload(model_id=7, model_version=3, class_id=1, chunk=b"impact")))
    inject(make_service_info(make_detection_payload(model_id=7, model_version=3, class_id=1, sequence=1)))
    await hass.async_block_till_done()

    issue_reg = ir.async_get(hass)
    assert issue_reg.async_get_issue(DOMAIN, model_change_issue_id(TEST_ADDRESS)) is None
    assert "impact" in hass.states.get("event.workshop_detection").attributes["event_types"]  # type: ignore[union-attr]

    # Rename device in UI; repair should reference the user-assigned name
    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_device(identifiers={(DOMAIN, TEST_ADDRESS)})
    assert device is not None
    dev_reg.async_update_device(device.id, name_by_user="Garage Door")

    # New model version deployed (7, 4) with label 'vibration'
    inject(make_service_info(make_label_payload(model_id=7, model_version=4, class_id=1, chunk=b"vibration")))
    inject(make_service_info(make_detection_payload(model_id=7, model_version=4, class_id=1, sequence=2)))
    await hass.async_block_till_done()

    issue = issue_reg.async_get_issue(DOMAIN, model_change_issue_id(TEST_ADDRESS))
    assert issue is not None
    assert issue.translation_key == "model_changed"
    assert issue.translation_placeholders is not None
    assert issue.translation_placeholders["device_name"] == "Garage Door"

    # Old event type stopped being advertised; new event type active
    ev_types = hass.states.get("event.workshop_detection").attributes["event_types"]  # type: ignore[union-attr]
    assert "vibration" in ev_types
    assert "impact" not in ev_types

    # Diagnostics still retains old label table under '7:3' alongside '7:4'
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["device"]["labels"]["7:3"] == {"1": "impact"}
    assert diag["device"]["labels"]["7:4"] == {"1": "vibration"}

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_encrypted_replay_cleartext_drop_and_redacted_diagnostics(
    hass: HomeAssistant,
) -> None:
    """Encrypted device accepts valid CCM, drops replays/cleartext, and redacts diagnostics."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Workshop",
        unique_id=TEST_ADDRESS,
        data={CONF_ADDRESS: TEST_ADDRESS, CONF_BIND_KEY: TEST_BIND_KEY_HEX},
        options={
            CONF_MIN_CONFIDENCE: 50,
            CONF_LABEL_OVERRIDES: {"7:3:1": "Glass Break"},
        },
    )
    inject = await _setup_with_bt_capture(hass, entry)

    # Cleartext packet ignored when bind key is configured
    inject(make_service_info(make_detection_payload(sequence=1)))
    await hass.async_block_till_done()
    assert entry.runtime_data.detection_count == 0
    assert entry.runtime_data.parse_failures == 1

    # Valid encrypted detection (counter 1, confidence 92 >= 50) uses user override 'glass_break'
    enc_pkt = make_detection_payload(
        bind_key=TEST_BIND_KEY, counter=1, sequence=100, confidence=92
    )
    inject(make_service_info(enc_pkt, name=""))
    await hass.async_block_till_done()
    assert entry.runtime_data.detection_count == 1
    assert entry.runtime_data.last_counter == 1
    assert hass.states.get("sensor.workshop_last_detection").state == "glass_break"  # type: ignore[union-attr]

    # Replayed packet (same counter=1) rejected
    inject(make_service_info(enc_pkt, name=""))
    await hass.async_block_till_done()
    assert entry.runtime_data.detection_count == 1
    assert entry.runtime_data.parse_failures == 2

    # Bad MIC rejected and does NOT advance counter
    bad_mic = bytearray(enc_pkt)
    bad_mic[2] = 5  # counter = 5
    bad_mic[-1] ^= 0x01
    inject(make_service_info(bytes(bad_mic), name=""))
    await hass.async_block_till_done()
    assert entry.runtime_data.mic_failures == 1
    assert entry.runtime_data.last_counter == 1

    # Low confidence (40 < 50) updates battery/counter but does NOT fire event
    low_conf = make_detection_payload(
        bind_key=TEST_BIND_KEY, counter=2, sequence=101, confidence=40, battery_pct=77
    )
    inject(make_service_info(low_conf, name=""))
    await hass.async_block_till_done()
    assert entry.runtime_data.detection_count == 1
    assert entry.runtime_data.last_counter == 2
    assert hass.states.get("sensor.workshop_battery").state == "77"  # type: ignore[union-attr]

    # Diagnostics redacts bind key and omits raw ciphertext
    diag = await async_get_config_entry_diagnostics(hass, entry)
    diag_str = str(diag).lower()
    assert diag["entry"]["data"][CONF_BIND_KEY] == "**REDACTED**"
    assert TEST_BIND_KEY_HEX not in diag_str
    assert enc_pkt.hex().lower() not in diag_str
    assert diag["device"]["encrypted"] is True
    assert diag["device"]["mic_failures"] == 1
    assert diag["device"]["parse_failures"] == 2
    assert diag["device"]["last_counter"] == 2

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_boot_heartbeat_and_model_change_reset_sequence_dedupe(
    hass: HomeAssistant,
) -> None:
    """Pre-detection boot heartbeat and model changes clear dedupe so seq=1 fires again."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Workshop",
        unique_id=TEST_ADDRESS,
        data={CONF_ADDRESS: TEST_ADDRESS},
    )
    inject = await _setup_with_bt_capture(hass, entry)

    # Initial detection seq=1 fires once
    inject(make_service_info(make_detection_payload(sequence=1, confidence=95)))
    await hass.async_block_till_done()
    assert entry.runtime_data.detection_count == 1

    # Duplicate seq=1 before reboot is dropped
    inject(make_service_info(make_detection_payload(sequence=1, confidence=95)))
    await hass.async_block_till_done()
    assert entry.runtime_data.detection_count == 1

    # Pre-detection boot heartbeat (class_id=0xFF, sequence=0) clears dedupe without firing
    inject(
        make_service_info(
            make_heartbeat_payload(
                class_id=0xFF, confidence=0xFF, sequence=0, age_s=0, battery_pct=84
            )
        )
    )
    await hass.async_block_till_done()
    assert entry.runtime_data.detection_count == 1
    assert entry.runtime_data.battery_pct == 84

    # Post-reboot detection seq=1 now fires cleanly
    inject(make_service_info(make_detection_payload(sequence=1, confidence=96)))
    await hass.async_block_till_done()
    assert entry.runtime_data.detection_count == 2

    # Hot model change (model_version 3 -> 4) also clears dedupe so seq=1 fires cleanly
    inject(
        make_service_info(
            make_detection_payload(model_id=7, model_version=4, sequence=1, confidence=97)
        )
    )
    await hass.async_block_till_done()
    assert entry.runtime_data.detection_count == 3

    assert await hass.config_entries.async_unload(entry.entry_id)
