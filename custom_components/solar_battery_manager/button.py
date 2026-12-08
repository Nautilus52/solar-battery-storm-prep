"""Recalculate floor button."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SolarBatteryConfigEntry
from .entity import SolarBatteryEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SolarBatteryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([RecalculateButton(entry.runtime_data, "recalculate_floor", "Recalculate floor")])


class RecalculateButton(SolarBatteryEntity, ButtonEntity):
    """Re-plan the discharge floor now."""

    _attr_icon = "mdi:calculator-variant"

    async def async_press(self) -> None:
        await self.manager.async_recalculate("button")
