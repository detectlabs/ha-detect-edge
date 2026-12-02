"""Shared base entity for Detect Edge."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .coordinator import DetectEdgeCoordinator


class DetectEdgeEntity(Entity):
    """Base class for Detect Edge event and sensor entities."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, coordinator: DetectEdgeCoordinator, key: str) -> None:
        self.coordinator = coordinator
        self._attr_unique_id = f"{coordinator.address}_{key}"

    @property
    def available(self) -> bool:
        """Return True while an advertisement has been seen within the availability window."""
        return self.coordinator.available

    @property
    def device_info(self) -> DeviceInfo:
        """Return device registry metadata for this Thingy:53."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.address)},
            connections={(dr.CONNECTION_BLUETOOTH, self.coordinator.address)},
            manufacturer="Detect Labs",
            model="Thingy:53",
            name=self.coordinator.device_name,
            sw_version=str(self.coordinator.fw_build)
            if self.coordinator.fw_build > 0
            else None,
        )

    async def async_added_to_hass(self) -> None:
        """Subscribe to coordinator updates when added to Home Assistant."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_state_listener(self._handle_coordinator_update)
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Write updated state to Home Assistant."""
        self.async_write_ha_state()
