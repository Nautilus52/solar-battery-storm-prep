"""Setup dialog for Solar Battery Manager."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from .const import (
    CONF_BATTERY_KWH,
    CONF_CAPACITY_POINTS,
    CONF_CHARGE_CURRENT,
    CONF_EXPORT_CAP,
    CONF_FORECASTS,
    CONF_GRID_CHARGE,
    CONF_GRID_POWER,
    CONF_MAX_AMPS,
    CONF_NWS,
    CONF_PV_POWER,
    CONF_SOC,
    CONF_VOLTS,
    DEFAULT_BATTERY_KWH,
    DEFAULT_EXPORT_CAP,
    DEFAULT_MAX_AMPS,
    DEFAULT_VOLTS,
    DOMAIN,
    NAME,
    SUGGESTED,
)


def _entity(domain: str, multiple: bool = False) -> selector.EntitySelector:
    return selector.EntitySelector(selector.EntitySelectorConfig(domain=domain, multiple=multiple))


def _number(minimum: float, maximum: float, step: float, unit: str) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=minimum, max=maximum, step=step, unit_of_measurement=unit,
            mode=selector.NumberSelectorMode.BOX,
        )
    )


SCHEMA = vol.Schema(
    {
        vol.Required(CONF_SOC): _entity("sensor"),
        vol.Required(CONF_GRID_POWER): _entity("sensor"),
        vol.Required(CONF_PV_POWER): _entity("sensor"),
        vol.Required(CONF_CHARGE_CURRENT): _entity("number"),
        vol.Required(CONF_CAPACITY_POINTS): _entity("number", multiple=True),
        vol.Required(CONF_FORECASTS): _entity("sensor", multiple=True),
        vol.Optional(CONF_GRID_CHARGE): _entity("select"),
        vol.Optional(CONF_NWS): _entity("sensor"),
        vol.Required(CONF_BATTERY_KWH): _number(1, 500, 0.01, "kWh"),
        vol.Required(CONF_EXPORT_CAP): _number(0, 50000, 100, "W"),
        vol.Required(CONF_MAX_AMPS): _number(1, 1000, 1, "A"),
        vol.Required(CONF_VOLTS): _number(10, 1000, 0.1, "V"),
    }
)

DEFAULTS = {
    CONF_BATTERY_KWH: DEFAULT_BATTERY_KWH,
    CONF_EXPORT_CAP: DEFAULT_EXPORT_CAP,
    CONF_MAX_AMPS: DEFAULT_MAX_AMPS,
    CONF_VOLTS: DEFAULT_VOLTS,
}


def _suggestions(hass: HomeAssistant) -> dict[str, Any]:
    """Pre-fill the original installation's entities where they exist."""
    out: dict[str, Any] = dict(DEFAULTS)
    for key, value in SUGGESTED.items():
        if isinstance(value, list):
            found = [e for e in value if hass.states.get(e) is not None]
            if found:
                out[key] = found
        elif hass.states.get(value) is not None:
            out[key] = value
    return out


def _validate(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    if not data.get(CONF_CAPACITY_POINTS):
        errors[CONF_CAPACITY_POINTS] = "need_one"
    if not data.get(CONF_FORECASTS):
        errors[CONF_FORECASTS] = "need_one"
    else:
        for ent in data[CONF_FORECASTS]:
            st = hass.states.get(ent)
            if st is not None and "forecast" not in st.attributes:
                errors[CONF_FORECASTS] = "no_forecast_attribute"
    return errors


class SolarBatteryConfigFlow(ConfigFlow, domain=DOMAIN):
    """Pick the inverter, battery, forecast and alert entities."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate(self.hass, user_input)
            if not errors:
                return self.async_create_entry(title=NAME, data=user_input)
        values = user_input or _suggestions(self.hass)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(SCHEMA, values),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SolarBatteryOptionsFlow()


class SolarBatteryOptionsFlow(OptionsFlow):
    """Change the picked entities later (Settings -> Devices & services -> Configure)."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate(self.hass, user_input)
            if not errors:
                return self.async_create_entry(data=user_input)
        current = {**self.config_entry.data, **self.config_entry.options}
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(SCHEMA, user_input or current),
            errors=errors,
        )
