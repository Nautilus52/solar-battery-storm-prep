"""Base entity for Solar Battery Manager."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, NAME
from .manager import SolarBatteryManager


class SolarBatteryEntity(Entity):
    """Common device, naming and update wiring."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, manager: SolarBatteryManager, key: str, name: str) -> None:
        self.manager = manager
        self._attr_unique_id = f"{manager.entry.entry_id}_{key}"
        self._attr_name = name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, manager.entry.entry_id)},
            name=NAME,
            manufacturer="Solar Battery Manager",
            model="Battery & storm prep controller",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.manager.async_add_listener(self.async_write_ha_state))
