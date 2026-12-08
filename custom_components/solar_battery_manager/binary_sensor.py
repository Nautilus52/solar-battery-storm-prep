"""Storm alert binary sensor."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SolarBatteryConfigEntry
from .entity import SolarBatteryEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SolarBatteryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([StormAlertSensor(entry.runtime_data, "storm_alert", "Storm alert")])


class StormAlertSensor(SolarBatteryEntity, BinarySensorEntity):
    """On while an NWS alert that starts storm prep is active."""

    _attr_device_class = BinarySensorDeviceClass.SAFETY
    _attr_icon = "mdi:alert"

    @property
    def is_on(self) -> bool:
        return self.manager.alert_active

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "alerts": ", ".join(self.manager.alert_names),
            "nws_alert_count": self.manager.nws_alert_count,
        }
