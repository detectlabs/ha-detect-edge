"""Sensor entity platform for Detect Edge."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import DetectEdgeCoordinator
from .entity import DetectEdgeEntity
from .parser import format_fw_version

if TYPE_CHECKING:
    from . import DetectEdgeConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DetectEdgeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Detect Edge sensor entities."""
    del hass
    coordinator = entry.runtime_data
    async_add_entities(
        [
            DetectEdgeLastDetectionSensor(coordinator),
            DetectEdgeDetectionCountSensor(coordinator),
            DetectEdgeBatterySensor(coordinator),
            DetectEdgeRssiSensor(coordinator),
            DetectEdgeFirmwareSensor(coordinator),
            DetectEdgeModelVersionSensor(coordinator),
        ]
    )


class DetectEdgeLastDetectionSensor(DetectEdgeEntity, SensorEntity):
    """Displays the slug and attributes of the most recent fired detection."""

    _attr_translation_key = "last_detection"

    def __init__(self, coordinator: DetectEdgeCoordinator) -> None:
        super().__init__(coordinator, "last_detection")

    @property
    def native_value(self) -> str | None:
        return self.coordinator.last_detection_slug

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return dict(self.coordinator.last_detection_attrs)


class DetectEdgeDetectionCountSensor(DetectEdgeEntity, SensorEntity):
    """Total number of deduplicated detections heard by Home Assistant."""

    _attr_translation_key = "detection_count"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator: DetectEdgeCoordinator) -> None:
        super().__init__(coordinator, "detection_count")

    @property
    def native_value(self) -> int:
        return self.coordinator.detection_count


class DetectEdgeBatterySensor(DetectEdgeEntity, SensorEntity):
    """Battery percentage reported by the Thingy:53."""

    _attr_translation_key = "battery"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: DetectEdgeCoordinator) -> None:
        super().__init__(coordinator, "battery")

    @property
    def native_value(self) -> int | None:
        return self.coordinator.battery_pct


class DetectEdgeRssiSensor(DetectEdgeEntity, SensorEntity):
    """RSSI of the most recent advertisement (diagnostic)."""

    _attr_translation_key = "rssi"
    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: DetectEdgeCoordinator) -> None:
        super().__init__(coordinator, "rssi")

    @property
    def native_value(self) -> int | None:
        return self.coordinator.rssi


class DetectEdgeFirmwareSensor(DetectEdgeEntity, SensorEntity):
    """Decoded firmware version (diagnostic)."""

    _attr_translation_key = "firmware"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: DetectEdgeCoordinator) -> None:
        super().__init__(coordinator, "firmware")

    @property
    def native_value(self) -> str | None:
        return format_fw_version(self.coordinator.fw_build)


class DetectEdgeModelVersionSensor(DetectEdgeEntity, SensorEntity):
    """Deployed model version integer with model_id attribute (diagnostic)."""

    _attr_translation_key = "model_version"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: DetectEdgeCoordinator) -> None:
        super().__init__(coordinator, "model_version")

    @property
    def native_value(self) -> int | None:
        return (
            self.coordinator.model_version
            if self.coordinator.model_version > 0
            else None
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"model_id": self.coordinator.model_id}
