"""Detect Edge Home Assistant custom integration.

Home Assistant modules are imported lazily inside setup/unload entrypoints so
importing custom_components.detect_edge.parser remains pure Python with zero
Home Assistant imports (SPEC.md).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

    from .coordinator import DetectEdgeCoordinator

    DetectEdgeConfigEntry = ConfigEntry[DetectEdgeCoordinator]


async def async_setup_entry(
    hass: HomeAssistant, entry: DetectEdgeConfigEntry
) -> bool:
    """Set up a Detect Edge device from a config entry."""
    from homeassistant.const import Platform

    from .coordinator import DetectEdgeCoordinator

    platforms = [Platform.EVENT, Platform.SENSOR]

    coordinator = DetectEdgeCoordinator(hass, entry)
    entry.runtime_data = coordinator
    await coordinator.async_load()

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, platforms)
    coordinator.async_start_bluetooth()
    return True


async def _async_update_listener(
    hass: HomeAssistant, entry: DetectEdgeConfigEntry
) -> None:
    """Refresh coordinator state when options or bind key are updated."""
    del hass
    entry.runtime_data.async_notify_options_updated()


async def async_unload_entry(
    hass: HomeAssistant, entry: DetectEdgeConfigEntry
) -> bool:
    """Unload a Detect Edge config entry."""
    from homeassistant.const import Platform

    platforms = [Platform.EVENT, Platform.SENSOR]
    unload_ok: bool = await hass.config_entries.async_unload_platforms(entry, platforms)
    if unload_ok:
        await entry.runtime_data.async_stop()
    return unload_ok


async def async_remove_entry(
    hass: HomeAssistant, entry: DetectEdgeConfigEntry
) -> None:
    """Clean up persisted coordinator storage and repairs when a device is removed."""
    from homeassistant.helpers.storage import Store

    from .const import CONF_ADDRESS, STORAGE_VERSION
    from .coordinator import coordinator_storage_key
    from .repairs import async_delete_model_changed_issue

    address = entry.data.get(CONF_ADDRESS)
    if not address:
        return
    addr_str = str(address).upper()
    store: Store[dict[str, object]] = Store(
        hass, STORAGE_VERSION, coordinator_storage_key(addr_str)
    )
    await store.async_remove()
    async_delete_model_changed_issue(hass, addr_str)
