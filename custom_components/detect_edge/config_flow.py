"""Config flow and options flow for Detect Edge."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import voluptuous as vol

from .const import (
    AES_CCM_KEY_LEN,
    CONF_ADDRESS,
    CONF_BIND_KEY,
    CONF_LABEL_OVERRIDES,
    CONF_MIN_CONFIDENCE,
    CONF_RESET_COUNTER,
    DEFAULT_MIN_CONFIDENCE,
    DOMAIN,
    HEADER_LEN,
    INFO_ENCRYPTED_BIT,
    INFO_VERSION_MASK,
    INFO_VERSION_SHIFT,
    PROTOCOL_MAGIC,
    PROTOCOL_VERSION_V1,
)
from .coordinator import extract_detect_mfg_entry, fallback_device_name
from .parser import (
    DetectionPacket,
    LabelChunkPacket,
    ParseError,
    parse_advertisement,
)


@dataclass
class _DiscoveredDevice:
    """Snapshot of a discovered Detect Edge BLE advertisement."""

    address: str
    name: str
    company_id: int
    payload: bytes
    encrypted: bool
    fw_build: int = 0
    model_id: int = 0


def _display_name_for_discovery(service_info: BluetoothServiceInfoBleak) -> str:
    """Choose the advertised local name if meaningful, else 'Detect Edge XXXX'."""
    name = (service_info.name or "").strip()
    if name and name.upper().replace("-", ":") != service_info.address.upper():
        return name
    return fallback_device_name(service_info.address)


def _inspect_discovery(
    service_info: BluetoothServiceInfoBleak,
) -> _DiscoveredDevice | None:
    """Validate that a Bluetooth discovery is a Detect Edge v1 advertisement."""
    matched = extract_detect_mfg_entry(service_info)
    if matched is None:
        return None
    company_id, payload = matched
    if len(payload) < HEADER_LEN or payload[0] != PROTOCOL_MAGIC:
        return None
    info = payload[1]
    version = (info & INFO_VERSION_MASK) >> INFO_VERSION_SHIFT
    if version != PROTOCOL_VERSION_V1:
        return None
    encrypted = bool(info & INFO_ENCRYPTED_BIT)

    fw_build = 0
    model_id = 0
    if not encrypted:
        parsed = parse_advertisement(
            payload, service_info.address, company_id=company_id
        )
        if isinstance(parsed, ParseError):
            return None
        if isinstance(parsed, DetectionPacket):
            fw_build = parsed.fw_build
            model_id = parsed.model_id
        elif isinstance(parsed, LabelChunkPacket):
            model_id = parsed.model_id

    return _DiscoveredDevice(
        address=service_info.address.upper(),
        name=_display_name_for_discovery(service_info),
        company_id=company_id,
        payload=payload,
        encrypted=encrypted,
        fw_build=fw_build,
        model_id=model_id,
    )


def _parse_bindkey_hex(raw: str) -> str | None:
    """Normalize and validate a non-zero 64-character hex AES-256-CCM bind key."""
    cleaned = raw.strip().lower()
    if len(cleaned) != AES_CCM_KEY_LEN * 2:
        return None
    try:
        key_bytes = bytes.fromhex(cleaned)
    except ValueError:
        return None
    if not any(key_bytes):
        return None
    return cleaned


def _format_label_overrides(overrides: dict[str, str]) -> str:
    """Format stored label overrides dict into multiline 'model:ver:class=Label' text."""
    return "\n".join(f"{key}={value}" for key, value in sorted(overrides.items()))


def _parse_label_overrides(raw: str) -> dict[str, str] | None:
    """Parse multiline 'model_id:model_version:class_id=Label' text into a dict."""
    result: dict[str, str] = {}
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if "=" not in stripped:
            return None
        key_part, val_part = stripped.split("=", 1)
        key = key_part.strip()
        val = val_part.strip()
        parts = key.split(":")
        if len(parts) != 3 or not val:
            return None
        try:
            model_id, model_version, class_id = (int(p) for p in parts)
        except ValueError:
            return None
        if model_id < 0 or model_version < 0 or class_id < 0:
            return None
        result[f"{model_id}:{model_version}:{class_id}"] = val
    return result


class DetectEdgeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Detect Edge."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovery: _DiscoveredDevice | None = None
        self._discovered_devices: dict[str, _DiscoveredDevice] = {}
        self._bindkey_hex: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> DetectEdgeOptionsFlow:
        """Return the options flow handler."""
        del config_entry
        return DetectEdgeOptionsFlow()

    def _refresh_discovery(self, fallback: _DiscoveredDevice) -> _DiscoveredDevice:
        """Re-inspect the latest cached BLE ad so encryption toggles take effect live."""
        try:
            last_info = bluetooth.async_last_service_info(
                self.hass, fallback.address, connectable=False
            )
        except RuntimeError:
            return fallback
        if last_info is not None:
            live = _inspect_discovery(last_info)
            if live is not None:
                return live
        return fallback

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle discovery via the Home Assistant Bluetooth integration."""
        await self.async_set_unique_id(discovery_info.address.upper())
        self._abort_if_unique_id_configured()

        discovered = _inspect_discovery(discovery_info)
        if discovered is None:
            return self.async_abort(reason="not_supported")

        self._discovery = discovered
        self.context["title_placeholders"] = {"name": discovered.name}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm Bluetooth discovery and re-check live encryption mode on submit."""
        assert self._discovery is not None
        self._discovery = self._refresh_discovery(self._discovery)
        self.context["title_placeholders"] = {"name": self._discovery.name}

        if user_input is not None:
            if self._discovery.encrypted:
                return await self.async_step_bindkey()
            return self.async_create_entry(
                title=self._discovery.name,
                data={CONF_ADDRESS: self._discovery.address},
            )

        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={
                "name": self._discovery.name,
                "address": self._discovery.address,
            },
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle manual setup via 'Add integration'."""
        if user_input is not None:
            address = str(user_input[CONF_ADDRESS]).upper()
            discovered = self._refresh_discovery(self._discovered_devices[address])
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            self._discovery = discovered
            self.context["title_placeholders"] = {"name": discovered.name}
            if discovered.encrypted:
                return await self.async_step_bindkey()
            return await self.async_step_confirm()

        configured_ids = {
            uid.upper() for uid in self._async_current_ids() if uid is not None
        }
        self._discovered_devices.clear()
        for service_info in bluetooth.async_discovered_service_info(
            self.hass, connectable=False
        ):
            address = service_info.address.upper()
            if address in configured_ids or address in self._discovered_devices:
                continue
            candidate = _inspect_discovery(service_info)
            if candidate is not None:
                self._discovered_devices[address] = candidate

        if not self._discovered_devices:
            return self.async_abort(reason="no_devices_found")

        choices = {
            addr: f"{dev.name} ({addr})"
            for addr, dev in self._discovered_devices.items()
        }
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): vol.In(choices)}),
        )

    async def async_step_bindkey(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the 64-character hex bind key and verify decryption on the latest ad."""
        assert self._discovery is not None
        errors: dict[str, str] = {}

        if user_input is not None:
            normalized = _parse_bindkey_hex(str(user_input.get(CONF_BIND_KEY, "")))
            if normalized is None:
                errors[CONF_BIND_KEY] = "invalid_bindkey"
            else:
                company_id = self._discovery.company_id
                payload = self._discovery.payload
                last_info = bluetooth.async_last_service_info(
                    self.hass, self._discovery.address, connectable=False
                )
                if last_info is not None:
                    matched = extract_detect_mfg_entry(last_info)
                    if (
                        matched is not None
                        and len(matched[1]) >= HEADER_LEN
                        and matched[1][0] == PROTOCOL_MAGIC
                        and bool(matched[1][1] & INFO_ENCRYPTED_BIT)
                    ):
                        company_id, payload = matched

                parsed = parse_advertisement(
                    payload,
                    self._discovery.address,
                    company_id=company_id,
                    bind_key=bytes.fromhex(normalized),
                )
                if isinstance(parsed, ParseError):
                    errors["base"] = "decryption_failed"
                else:
                    self._bindkey_hex = normalized
                    if isinstance(parsed, DetectionPacket):
                        self._discovery.fw_build = parsed.fw_build
                        self._discovery.model_id = parsed.model_id
                    elif isinstance(parsed, LabelChunkPacket):
                        self._discovery.model_id = parsed.model_id
                    return await self.async_step_confirm()

        return self.async_show_form(
            step_id="bindkey",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_BIND_KEY): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    )
                }
            ),
            description_placeholders={
                "name": self._discovery.name,
                "address": self._discovery.address,
            },
            errors=errors,
        )

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm adding the discovered Detect Edge device."""
        assert self._discovery is not None

        if user_input is not None:
            data: dict[str, Any] = {CONF_ADDRESS: self._discovery.address}
            if self._bindkey_hex is not None:
                data[CONF_BIND_KEY] = self._bindkey_hex
            return self.async_create_entry(title=self._discovery.name, data=data)

        self._set_confirm_only()
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={
                "name": self._discovery.name,
                "address": self._discovery.address,
                "fw_build": str(self._discovery.fw_build)
                if self._discovery.fw_build > 0
                else "Unknown",
                "model_id": str(self._discovery.model_id)
                if self._discovery.model_id > 0
                else "Unset",
            },
        )


class DetectEdgeOptionsFlow(OptionsFlow):
    """Handle Detect Edge options (min confidence, label overrides, bind key, counter reset)."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage Detect Edge options."""
        errors: dict[str, str] = {}

        if user_input is not None:
            min_confidence = int(
                user_input.get(CONF_MIN_CONFIDENCE, DEFAULT_MIN_CONFIDENCE)
            )
            raw_overrides = user_input.get(CONF_LABEL_OVERRIDES, "")
            if isinstance(raw_overrides, dict):
                parsed_overrides: dict[str, str] | None = {
                    str(k): str(v) for k, v in raw_overrides.items()
                }
            else:
                parsed_overrides = _parse_label_overrides(str(raw_overrides))

            if parsed_overrides is None:
                errors[CONF_LABEL_OVERRIDES] = "invalid_label_overrides"

            raw_bindkey = str(user_input.get(CONF_BIND_KEY, "")).strip()
            normalized_key: str | None = None
            if raw_bindkey:
                normalized_key = _parse_bindkey_hex(raw_bindkey)
                if normalized_key is None:
                    errors[CONF_BIND_KEY] = "invalid_bindkey"
                else:
                    address = str(self.config_entry.data.get(CONF_ADDRESS, "")).upper()
                    last_info = (
                        bluetooth.async_last_service_info(
                            self.hass, address, connectable=False
                        )
                        if address
                        else None
                    )
                    if last_info is not None:
                        matched = extract_detect_mfg_entry(last_info)
                        if (
                            matched is not None
                            and len(matched[1]) >= HEADER_LEN
                            and matched[1][0] == PROTOCOL_MAGIC
                            and bool(matched[1][1] & INFO_ENCRYPTED_BIT)
                        ):
                            parsed = parse_advertisement(
                                matched[1],
                                address,
                                company_id=matched[0],
                                bind_key=bytes.fromhex(normalized_key),
                            )
                            if isinstance(parsed, ParseError):
                                errors["base"] = "decryption_failed"

            if not errors and parsed_overrides is not None:
                if normalized_key is not None:
                    new_data = {**self.config_entry.data, CONF_BIND_KEY: normalized_key}
                    self.hass.config_entries.async_update_entry(
                        self.config_entry, data=new_data
                    )

                if user_input.get(CONF_RESET_COUNTER):
                    runtime = getattr(self.config_entry, "runtime_data", None)
                    if runtime is not None:
                        await runtime.async_reset_counter()

                return self.async_create_entry(
                    title="",
                    data={
                        CONF_MIN_CONFIDENCE: min_confidence,
                        CONF_LABEL_OVERRIDES: parsed_overrides,
                    },
                )

        current_min = int(
            self.config_entry.options.get(CONF_MIN_CONFIDENCE, DEFAULT_MIN_CONFIDENCE)
        )
        current_overrides_raw = self.config_entry.options.get(CONF_LABEL_OVERRIDES, {})
        current_overrides_text = (
            _format_label_overrides(current_overrides_raw)
            if isinstance(current_overrides_raw, dict)
            else ""
        )

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_MIN_CONFIDENCE, default=current_min
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=0, max=100, step=1, mode=NumberSelectorMode.BOX
                        )
                    ),
                    vol.Optional(
                        CONF_LABEL_OVERRIDES, default=current_overrides_text
                    ): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.TEXT, multiline=True)
                    ),
                    vol.Optional(CONF_BIND_KEY, default=""): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                    vol.Optional(CONF_RESET_COUNTER, default=False): bool,
                }
            ),
            errors=errors,
        )
