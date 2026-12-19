"""Repair issues for Detect Edge."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN


def model_change_issue_id(address: str) -> str:
    """Return a stable repair issue id for a device's model-changed notification."""
    slug = address.replace(":", "").replace("-", "").lower()
    return f"model_changed_{slug}"


def async_create_model_changed_issue(
    hass: HomeAssistant,
    *,
    address: str,
    device_name: str,
    old_model: tuple[int, int],
    new_model: tuple[int, int],
) -> None:
    """Record a repair issue when the live (model_id, model_version) changes."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        model_change_issue_id(address),
        is_fixable=False,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="model_changed",
        translation_placeholders={
            "device_name": device_name,
            "old_model": f"{old_model[0]} (v{old_model[1]})",
            "new_model": f"{new_model[0]} (v{new_model[1]})",
        },
    )


def async_delete_model_changed_issue(hass: HomeAssistant, address: str) -> None:
    """Remove any persisted model-changed repair issue for a removed device."""
    ir.async_delete_issue(hass, DOMAIN, model_change_issue_id(address))
