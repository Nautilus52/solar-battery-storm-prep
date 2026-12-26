"""Settings as number entities (restored across restarts)."""

from __future__ import annotations

from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SolarBatteryConfigEntry
from .const import SETTINGS
from .entity import SolarBatteryEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SolarBatteryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    manager = entry.runtime_data
    async_add_entities(SettingNumber(manager, key) for key in SETTINGS)


class SettingNumber(SolarBatteryEntity, RestoreNumber):
    """One tunable setting."""

    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, manager, key: str) -> None:
        spec = SETTINGS[key]
        super().__init__(manager, key, spec["name"])
        self._key = key
        self._attr_native_min_value = spec["min"]
        self._attr_native_max_value = spec["max"]
        self._attr_native_step = spec["step"]
        self._attr_native_unit_of_measurement = spec["unit"]
        self._attr_icon = spec["icon"]

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            self.manager.settings[self._key] = float(last.native_value)

    @property
    def native_value(self) -> float:
        return self.manager.setting(self._key)

    async def async_set_native_value(self, value: float) -> None:
        self.manager.settings[self._key] = float(value)
        self.async_write_ha_state()
