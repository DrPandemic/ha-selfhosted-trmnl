"""Setup and options: which dashboard a device shows."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)

from .const import (
    CONF_DATE_FORMAT,
    CONF_LOW_BATTERY,
    CONF_SERVER,
    CONF_SHOW_TIME,
    CONF_VIEW,
    DOMAIN,
)
from .dashboards import async_list
from .home import DATE_FORMATS

EXAMPLE_SERVER = "https://home.example.com"


async def _async_schema(hass: HomeAssistant) -> dict[vol.Marker, Any]:
    choices = [
        SelectOptionDict(value=choice.key, label=choice.label) for choice in await async_list(hass)
    ]
    views = SelectSelectorConfig(options=choices, mode=SelectSelectorMode.DROPDOWN)
    dates = SelectSelectorConfig(
        options=["automatic", *DATE_FORMATS],
        mode=SelectSelectorMode.DROPDOWN,
        translation_key="date_format",
    )
    volts = NumberSelectorConfig(
        min=2.5, max=4.5, step=0.05, unit_of_measurement="V", mode=NumberSelectorMode.BOX
    )
    return {
        vol.Required(CONF_VIEW): SelectSelector(views),
        vol.Required(CONF_SHOW_TIME, default=True): BooleanSelector(),
        vol.Required(CONF_DATE_FORMAT, default="automatic"): SelectSelector(dates),
        vol.Optional(CONF_LOW_BATTERY): NumberSelector(volts),
        vol.Optional(CONF_SERVER): TextSelector(),
    }


def _check(user_input: dict[str, Any]) -> dict[str, str]:
    """Normalize the server address. Returns errors by field."""
    if not (server := (user_input.pop(CONF_SERVER, None) or "").strip().rstrip("/")):
        return {}
    user_input[CONF_SERVER] = server
    try:
        parts = urlsplit(server)
        valid = parts.scheme in ("http", "https") and parts.hostname and not parts.path
    except ValueError:
        valid = False
    return {} if valid else {CONF_SERVER: "invalid_server"}


class TrmnlConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> TrmnlOptionsFlow:
        return TrmnlOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None and not (errors := _check(user_input)):
            title = user_input.pop(CONF_NAME).strip() or "TRMNL"
            return self.async_create_entry(title=title, data={}, options=user_input)
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default="TRMNL"): TextSelector(),
                **await _async_schema(self.hass),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
            description_placeholders={"example": EXAMPLE_SERVER},
        )


class TrmnlOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None and not (errors := _check(user_input)):
            return self.async_create_entry(data=user_input)
        schema = vol.Schema(await _async_schema(self.hass))
        current = self.config_entry.options if user_input is None else user_input
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, current),
            errors=errors,
            description_placeholders={"example": EXAMPLE_SERVER},
        )
