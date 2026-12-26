"""Sensors: overflow forecast, 2-minute grid average, changes today, status."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import SolarBatteryConfigEntry
from .entity import SolarBatteryEntity

SCAN_INTERVAL = timedelta(seconds=30)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SolarBatteryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    m = entry.runtime_data
    async_add_entities(
        [
            OverflowSensor(m, "overflow_forecast", "Overflow forecast"),
            GridAverageSensor(m, "grid_power_2_min_average", "Grid power 2 min average"),
            WritesSensor(m, "charge_limit_changes_today", "Charge-limit changes today"),
            StatusSensor(m, "status", "Status"),
        ]
    )


class OverflowSensor(SolarBatteryEntity, RestoreSensor):
    """Last planned overflow (kWh above export target + load) and its floor."""

    _attr_icon = "mdi:solar-power-variant"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 1

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_sensor_data()
        state = await self.async_get_last_state()
        if last is not None and last.native_value is not None and self.manager.overflow is None:
            self.manager.overflow = float(last.native_value)
            if state is not None:
                self.manager.planned_floor = state.attributes.get("floor")
                self.manager.planned_for = state.attributes.get("planned_for")
                self.manager.last_plan = state.attributes.get("last_calculated")

    @property
    def native_value(self) -> float | None:
        return self.manager.overflow

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "floor": self.manager.planned_floor,
            "planned_for": self.manager.planned_for,
            "last_calculated": self.manager.last_plan,
        }


class GridAverageSensor(SolarBatteryEntity, SensorEntity):
    """Grid power averaged over 2 minutes (what the daytime control sees)."""

    _attr_should_poll = True
    _attr_icon = "mdi:transmission-tower"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT

    @property
    def native_value(self) -> float | None:
        return self.manager.grid_avg_w


class WritesSensor(SolarBatteryEntity, RestoreSensor):
    """How many times today the charge limit was changed."""

    _attr_icon = "mdi:counter"
    _attr_state_class = SensorStateClass.TOTAL

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        state = await self.async_get_last_state()
        last = await self.async_get_last_sensor_data()
        if (
            state is not None
            and last is not None
            and last.native_value is not None
            and dt_util.as_local(state.last_updated).date() == dt_util.now().date()
        ):
            self.manager.writes_today = int(float(last.native_value))

    @property
    def native_value(self) -> int:
        return self.manager.writes_today


class StatusSensor(SolarBatteryEntity, SensorEntity):
    """Plain-language status."""

    _attr_should_poll = True
    _attr_icon = "mdi:battery-sync"

    @property
    def native_value(self) -> str:
        return self.manager.status
