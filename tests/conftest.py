"""Pytest fixtures for Detect Edge tests.

No top-level Home Assistant imports so `pytest tests/test_parser.py` runs in
plain Python environments without Home Assistant installed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


@pytest.fixture
def mock_bluetooth(hass: HomeAssistant) -> None:
    """Mark bluetooth and bluetooth_adapters as already loaded for unit tests."""
    hass.config.components.add("bluetooth")
    hass.config.components.add("bluetooth_adapters")
