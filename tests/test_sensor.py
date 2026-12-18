"""Integration tests for Detect Edge sensors, device registry, and restart persistence."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

from homeassistant.components.bluetooth import BluetoothChange, BluetoothServiceInfoBleak
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.detect_edge.const import CONF_ADDRESS, DOMAIN
from tests.ha_helpers import (
    TEST_ADDRESS,
    make_detection_payload,
    make_heartbeat_payload,
    make_service_info,
)

pytestmark = pytest.mark.usefixtures("enable_custom_integrations", "mock_bluetooth")


async def test_sensors_device_registry_and_restart_persistence(
    hass: HomeAssistant,
) -> None:
    """Verify all 6 sensors, sw_version update, battery sentinel, and count/dedupe persistence."""
    callbacks: list[Callable[[BluetoothServiceInfoBleak, BluetoothChange], None]] = []

    def _register(
        _hass: HomeAssistant,
        cb: Callable[[BluetoothServiceInfoBleak, BluetoothChange], None],
        _matcher: Any,
        _mode: Any,
    ) -> Callable[[], None]:
        callbacks.append(cb)
        return lambda: callbacks.remove(cb) if cb in callbacks else None

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Workshop",
        unique_id=TEST_ADDRESS,
        data={CONF_ADDRESS: TEST_ADDRESS},
    )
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

        # Inject detection packet
        callbacks[0](
            make_service_info(
                make_detection_payload(
                    model_id=7,
                    model_version=3,
                    class_id=1,
                    confidence=88,
                    sequence=42,
                    battery_pct=84,
                    fw_build=260,
                ),
                rssi=-58,
            ),
            BluetoothChange.ADVERTISEMENT,
        )
        await hass.async_block_till_done()

        assert hass.states.get("sensor.workshop_last_detection").state == "class_1"  # type: ignore[union-attr]
        assert hass.states.get("sensor.workshop_detection_count").state == "1"  # type: ignore[union-attr]
        assert hass.states.get("sensor.workshop_battery").state == "84"  # type: ignore[union-attr]
        assert hass.states.get("sensor.workshop_signal_strength").state == "-58"  # type: ignore[union-attr]
        assert hass.states.get("sensor.workshop_firmware").state == "260"  # type: ignore[union-attr]
        mv_state = hass.states.get("sensor.workshop_model_version")
        assert mv_state is not None
        assert mv_state.state == "3"
        assert mv_state.attributes["model_id"] == 7

        # Device registry metadata & sw_version updated
        dev_reg = dr.async_get(hass)
        device = dev_reg.async_get_device(identifiers={(DOMAIN, TEST_ADDRESS)})
        assert device is not None
        assert device.manufacturer == "Detect Labs"
        assert device.model == "Thingy:53"
        assert device.sw_version == "260"

        # Battery sentinel 0xFF keeps previous reading (84); fw_build 0 keeps sw_version (260)
        callbacks[0](
            make_service_info(
                make_heartbeat_payload(
                    class_id=1,
                    confidence=88,
                    sequence=42,
                    age_s=30,
                    battery_pct=0xFF,
                    fw_build=0,
                )
            ),
            BluetoothChange.ADVERTISEMENT,
        )
        await hass.async_block_till_done()
        assert hass.states.get("sensor.workshop_battery").state == "84"  # type: ignore[union-attr]
        assert hass.states.get("sensor.workshop_firmware").state == "260"  # type: ignore[union-attr]
        assert dev_reg.async_get_device(identifiers={(DOMAIN, TEST_ADDRESS)}).sw_version == "260"  # type: ignore[union-attr]

        # Simulate Home Assistant restart: unload + reload same entry
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        # Restored state survives restart immediately before the next heartbeat arrives;
        # heartbeat of seq 42 does NOT double-fire.
        assert entry.runtime_data.detection_count == 1
        assert entry.runtime_data.last_detection_slug == "class_1"
        assert entry.runtime_data.last_detection_attrs["sequence"] == 42
        assert entry.runtime_data.battery_pct == 84
        assert entry.runtime_data.fw_build == 260
        callbacks[0](
            make_service_info(
                make_heartbeat_payload(
                    model_id=7,
                    model_version=3,
                    class_id=1,
                    confidence=88,
                    sequence=42,
                    age_s=60,
                    battery_pct=83,
                    fw_build=260,
                )
            ),
            BluetoothChange.ADVERTISEMENT,
        )
        await hass.async_block_till_done()
        assert hass.states.get("sensor.workshop_detection_count").state == "1"  # type: ignore[union-attr]
        assert hass.states.get("sensor.workshop_battery").state == "83"  # type: ignore[union-attr]

        assert await hass.config_entries.async_unload(entry.entry_id)
