"""Diagnostics support for Detect Edge."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_BIND_KEY

if TYPE_CHECKING:
    from . import DetectEdgeConfigEntry

TO_REDACT: set[str] = {CONF_BIND_KEY}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: DetectEdgeConfigEntry,
) -> dict[str, Any]:
    """Return diagnostics for a Detect Edge config entry (no bind key or ciphertext)."""
    coordinator = entry.runtime_data
    return {
        "entry": {
            "entry_id": entry.entry_id,
            "title": entry.title,
            "unique_id": entry.unique_id,
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "device": coordinator.diagnostics_data(),
    }
