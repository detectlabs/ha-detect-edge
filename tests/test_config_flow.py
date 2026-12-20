"""Integration tests for Detect Edge config flow and options flow."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.detect_edge.const import (
    CONF_ADDRESS,
    CONF_BIND_KEY,
    CONF_LABEL_OVERRIDES,
    CONF_MIN_CONFIDENCE,
    CONF_RESET_COUNTER,
    DOMAIN,
)
from tests.ha_helpers import (
    TEST_ADDRESS,
    TEST_BIND_KEY,
    TEST_BIND_KEY_HEX,
    make_detection_payload,
    make_service_info,
)

pytestmark = pytest.mark.usefixtures("enable_custom_integrations", "mock_bluetooth")


async def test_bluetooth_discovery_unencrypted_confirm(hass: HomeAssistant) -> None:
    """Passive (connectable=False) cleartext discovery prompts confirm and creates one entry."""
    info = make_service_info(make_detection_payload(), connectable=False)

    with (
        patch(
            "custom_components.detect_edge.config_flow.bluetooth.async_last_service_info",
            return_value=info,
        ),
        patch("custom_components.detect_edge.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=info
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "bluetooth_confirm"
        assert result["description_placeholders"] == {
            "name": "DE-EEFF",
            "address": TEST_ADDRESS,
        }

        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )
        assert result2["type"] is FlowResultType.CREATE_ENTRY
        assert result2["title"] == "DE-EEFF"
        assert result2["data"] == {CONF_ADDRESS: TEST_ADDRESS}

    # Second discovery of the same address aborts as already_configured.
    dup = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=info
    )
    assert dup["type"] is FlowResultType.ABORT
    assert dup["reason"] == "already_configured"


async def test_bluetooth_discovery_rejects_unsupported_payload(
    hass: HomeAssistant,
) -> None:
    """Non-v1 or phone-app 0xD0 packets abort with not_supported."""
    phone_app_info = make_service_info(bytes.fromhex("D0AABBCCDDEEFF"))
    res = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=phone_app_info
    )
    assert res["type"] is FlowResultType.ABORT
    assert res["reason"] == "not_supported"

    v2_info = make_service_info(bytes.fromhex("DE4201070003015C2C010000500401"))
    res2 = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=v2_info
    )
    assert res2["type"] is FlowResultType.ABORT
    assert res2["reason"] == "not_supported"


async def test_bluetooth_discovery_encrypted_bindkey_flow(
    hass: HomeAssistant,
) -> None:
    """Encrypted discovery validates bind key: bad key stays on form, good key creates entry."""
    enc_payload = make_detection_payload(bind_key=TEST_BIND_KEY, counter=1)
    # Encrypted ads omit local name -> fallback name 'Detect Edge EEFF'.
    info = make_service_info(enc_payload, name="", connectable=False)

    with (
        patch(
            "custom_components.detect_edge.config_flow.bluetooth.async_last_service_info",
            return_value=info,
        ),
        patch("custom_components.detect_edge.async_setup_entry", return_value=True),
    ):
        init = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=info
        )
        assert init["type"] is FlowResultType.FORM
        assert init["step_id"] == "bluetooth_confirm"

        result = await hass.config_entries.flow.async_configure(
            init["flow_id"], user_input={}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "bindkey"

        # Invalid hex length (old 32-char AES-128 key also rejected)
        bad_len = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_BIND_KEY: "abcd"}
        )
        assert bad_len["type"] is FlowResultType.FORM
        assert bad_len["step_id"] == "bindkey"
        assert bad_len["errors"] == {CONF_BIND_KEY: "invalid_bindkey"}

        # All-zero 64-hex key rejected
        zero_key = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_BIND_KEY: "00" * 32}
        )
        assert zero_key["type"] is FlowResultType.FORM
        assert zero_key["step_id"] == "bindkey"
        assert zero_key["errors"] == {CONF_BIND_KEY: "invalid_bindkey"}

        # Wrong 64-hex key -> decryption_failed, no entry created
        wrong_key = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_BIND_KEY: "ff" * 32}
        )
        assert wrong_key["type"] is FlowResultType.FORM
        assert wrong_key["step_id"] == "bindkey"
        assert wrong_key["errors"] == {"base": "decryption_failed"}
        assert len(hass.config_entries.async_entries(DOMAIN)) == 0

        # Good key (uppercase accepted, normalized to lowercase) -> confirm -> create entry
        good_key = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_BIND_KEY: TEST_BIND_KEY_HEX.upper()}
        )
        assert good_key["type"] is FlowResultType.FORM
        assert good_key["step_id"] == "confirm"
        assert good_key["description_placeholders"] == {
            "name": "Detect Edge EEFF",
            "address": TEST_ADDRESS,
            "fw_build": "0.2.60",
            "model_id": "7",
        }

        created = await hass.config_entries.flow.async_configure(
            good_key["flow_id"], user_input={}
        )
        assert created["type"] is FlowResultType.CREATE_ENTRY
        assert created["title"] == "Detect Edge EEFF"
        assert created["data"] == {
            CONF_ADDRESS: TEST_ADDRESS,
            CONF_BIND_KEY: TEST_BIND_KEY_HEX,
        }

    # Duplicate address cannot create a second entry.
    dup = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=info
    )
    assert dup["type"] is FlowResultType.ABORT
    assert dup["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_bindkey_step_ignores_stale_cleartext_cached_ad(
    hass: HomeAssistant,
) -> None:
    """Bindkey validation falls back to discovered encrypted ad if cached ad is cleartext."""
    enc_info = make_service_info(
        make_detection_payload(bind_key=TEST_BIND_KEY, counter=1),
        name="",
        connectable=False,
    )
    stale_clear_info = make_service_info(
        make_detection_payload(sequence=1),
        name="DE-EEFF",
        connectable=False,
    )

    with (
        patch(
            "custom_components.detect_edge.config_flow.bluetooth.async_last_service_info",
            side_effect=[enc_info, enc_info, stale_clear_info],
        ),
        patch("custom_components.detect_edge.async_setup_entry", return_value=True),
    ):
        init = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=enc_info
        )
        assert init["type"] is FlowResultType.FORM
        assert init["step_id"] == "bluetooth_confirm"

        bind_step = await hass.config_entries.flow.async_configure(
            init["flow_id"], user_input={}
        )
        assert bind_step["type"] is FlowResultType.FORM
        assert bind_step["step_id"] == "bindkey"

        ok = await hass.config_entries.flow.async_configure(
            bind_step["flow_id"], user_input={CONF_BIND_KEY: TEST_BIND_KEY_HEX}
        )
        assert ok["type"] is FlowResultType.FORM
        assert ok["step_id"] == "confirm"


async def test_bluetooth_discovery_encrypted_then_switched_to_cleartext(
    hass: HomeAssistant,
) -> None:
    """If a device disables encryption after discovery, confirming adds it without a bind key."""
    enc_info = make_service_info(
        make_detection_payload(bind_key=TEST_BIND_KEY, counter=1),
        name="",
        connectable=False,
    )
    clear_info = make_service_info(
        make_detection_payload(sequence=2),
        name="DE-EEFF",
        connectable=False,
    )

    with (
        patch(
            "custom_components.detect_edge.config_flow.bluetooth.async_last_service_info",
            side_effect=[enc_info, clear_info],
        ),
        patch("custom_components.detect_edge.async_setup_entry", return_value=True),
    ):
        init = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=enc_info
        )
        assert init["type"] is FlowResultType.FORM
        assert init["step_id"] == "bluetooth_confirm"

        # Device switched to cleartext before user clicked Submit -> no bindkey prompt!
        created = await hass.config_entries.flow.async_configure(
            init["flow_id"], user_input={}
        )
        assert created["type"] is FlowResultType.CREATE_ENTRY
        assert created["title"] == "DE-EEFF"
        assert created["data"] == {CONF_ADDRESS: TEST_ADDRESS}


async def test_bluetooth_discovery_cleartext_then_switched_to_encrypted(
    hass: HomeAssistant,
) -> None:
    """If a device enables encryption after discovery, confirming prompts for the bind key."""
    clear_info = make_service_info(
        make_detection_payload(sequence=1),
        name="DE-EEFF",
        connectable=False,
    )
    enc_info = make_service_info(
        make_detection_payload(bind_key=TEST_BIND_KEY, counter=1),
        name="",
        connectable=False,
    )

    with (
        patch(
            "custom_components.detect_edge.config_flow.bluetooth.async_last_service_info",
            side_effect=[clear_info, enc_info, enc_info],
        ),
        patch("custom_components.detect_edge.async_setup_entry", return_value=True),
    ):
        init = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=clear_info
        )
        assert init["type"] is FlowResultType.FORM
        assert init["step_id"] == "bluetooth_confirm"

        # Device switched to encrypted before user clicked Submit -> routes to bindkey!
        bind_step = await hass.config_entries.flow.async_configure(
            init["flow_id"], user_input={}
        )
        assert bind_step["type"] is FlowResultType.FORM
        assert bind_step["step_id"] == "bindkey"

        ok = await hass.config_entries.flow.async_configure(
            bind_step["flow_id"], user_input={CONF_BIND_KEY: TEST_BIND_KEY_HEX}
        )
        assert ok["type"] is FlowResultType.FORM
        assert ok["step_id"] == "confirm"


async def test_user_flow_no_devices_and_manual_select(hass: HomeAssistant) -> None:
    """Manual Add Integration aborts when empty and lists unconfigured devices when present."""
    with patch(
        "custom_components.detect_edge.config_flow.bluetooth.async_discovered_service_info",
        return_value=[],
    ):
        empty = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        assert empty["type"] is FlowResultType.ABORT
        assert empty["reason"] == "no_devices_found"

    info = make_service_info(make_detection_payload(), connectable=False)
    with (
        patch(
            "custom_components.detect_edge.config_flow.bluetooth.async_discovered_service_info",
            return_value=[info],
        ),
        patch(
            "custom_components.detect_edge.config_flow.bluetooth.async_last_service_info",
            return_value=info,
        ),
        patch("custom_components.detect_edge.async_setup_entry", return_value=True),
    ):
        step = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        assert step["type"] is FlowResultType.FORM
        assert step["step_id"] == "user"

        chosen = await hass.config_entries.flow.async_configure(
            step["flow_id"], user_input={CONF_ADDRESS: TEST_ADDRESS}
        )
        assert chosen["type"] is FlowResultType.FORM
        assert chosen["step_id"] == "confirm"

        done = await hass.config_entries.flow.async_configure(
            chosen["flow_id"], user_input={}
        )
        assert done["type"] is FlowResultType.CREATE_ENTRY
        assert done["data"] == {CONF_ADDRESS: TEST_ADDRESS}


async def test_options_flow_confidence_overrides_bindkey_and_counter_reset(
    hass: HomeAssistant,
) -> None:
    """Options flow stores threshold/overrides in options, rotates bindkey in data, resets counter."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="DE-EEFF",
        unique_id=TEST_ADDRESS,
        data={CONF_ADDRESS: TEST_ADDRESS, CONF_BIND_KEY: TEST_BIND_KEY_HEX},
    )
    entry.add_to_hass(hass)

    new_key = "11" * 32
    new_key_info = make_service_info(
        make_detection_payload(bind_key=bytes.fromhex(new_key), counter=1),
        name="",
        connectable=False,
    )

    with (
        patch(
            "custom_components.detect_edge.coordinator.bluetooth.async_register_callback",
            return_value=lambda: None,
        ),
        patch(
            "custom_components.detect_edge.coordinator.bluetooth.async_last_service_info",
            return_value=None,
        ),
        patch(
            "custom_components.detect_edge.config_flow.bluetooth.async_last_service_info",
            return_value=new_key_info,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        entry.runtime_data.last_counter = 42

        init = await hass.config_entries.options.async_init(entry.entry_id)
        assert init["type"] is FlowResultType.FORM
        assert init["step_id"] == "init"

        # Invalid override syntax rejected
        bad_ov = await hass.config_entries.options.async_configure(
            init["flow_id"],
            user_input={
                CONF_MIN_CONFIDENCE: 60,
                CONF_LABEL_OVERRIDES: "not-valid-line",
                CONF_BIND_KEY: "",
                CONF_RESET_COUNTER: False,
            },
        )
        assert bad_ov["type"] is FlowResultType.FORM
        assert bad_ov["errors"] == {CONF_LABEL_OVERRIDES: "invalid_label_overrides"}

        # Invalid replacement bind key rejected
        bad_key = await hass.config_entries.options.async_configure(
            init["flow_id"],
            user_input={
                CONF_MIN_CONFIDENCE: 60,
                CONF_LABEL_OVERRIDES: "7:3:1=Front Door Impact",
                CONF_BIND_KEY: "1234",
                CONF_RESET_COUNTER: False,
            },
        )
        assert bad_key["type"] is FlowResultType.FORM
        assert bad_key["errors"] == {CONF_BIND_KEY: "invalid_bindkey"}

        # Wrong replacement bind key fails verification against cached encrypted ad
        wrong_key = await hass.config_entries.options.async_configure(
            init["flow_id"],
            user_input={
                CONF_MIN_CONFIDENCE: 60,
                CONF_LABEL_OVERRIDES: "7:3:1=Front Door Impact",
                CONF_BIND_KEY: "22" * 32,
                CONF_RESET_COUNTER: False,
            },
        )
        assert wrong_key["type"] is FlowResultType.FORM
        assert wrong_key["errors"] == {"base": "decryption_failed"}
        assert entry.data[CONF_BIND_KEY] == TEST_BIND_KEY_HEX

        saved = await hass.config_entries.options.async_configure(
            init["flow_id"],
            user_input={
                CONF_MIN_CONFIDENCE: 75,
                CONF_LABEL_OVERRIDES: "7:3:1=Front Door Impact\n7:3:2=Knock",
                CONF_BIND_KEY: new_key,
                CONF_RESET_COUNTER: True,
            },
        )
        assert saved["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options == {
            CONF_MIN_CONFIDENCE: 75,
            CONF_LABEL_OVERRIDES: {
                "7:3:1": "Front Door Impact",
                "7:3:2": "Knock",
            },
        }
        assert entry.data[CONF_BIND_KEY] == new_key
        assert entry.runtime_data.last_counter is None

        assert await hass.config_entries.async_unload(entry.entry_id)
