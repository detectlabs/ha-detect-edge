"""Event entity platform for Detect Edge."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import DetectEdgeCoordinator
from .entity import DetectEdgeEntity

if TYPE_CHECKING:
    from . import DetectEdgeConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DetectEdgeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Detect Edge detection event entity."""
    del hass
    async_add_entities([DetectEdgeDetectionEventEntity(entry.runtime_data)])


class DetectEdgeDetectionEventEntity(DetectEdgeEntity, EventEntity):
    """Fires once for each fresh, deduplicated Detect Edge detection."""

    _attr_translation_key = "detection"

    def __init__(self, coordinator: DetectEdgeCoordinator) -> None:
        super().__init__(coordinator, "detection")

    @property
    def event_types(self) -> list[str]:
        """Return the active model's class slugs."""
        return self.coordinator.live_event_types

    async def async_added_to_hass(self) -> None:
        """Subscribe to fired detection events in addition to state updates."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_event_listener(self._handle_detection_event)
        )

    @callback
    def _handle_detection_event(
        self, event_type: str, attributes: dict[str, Any]
    ) -> None:
        """Fire a Home Assistant event entity state transition."""
        self._trigger_event(event_type, attributes)
        self.async_write_ha_state()
