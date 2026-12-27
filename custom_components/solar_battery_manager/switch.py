"""Switches: Battery automation, Storm prep, Storm prep on advisories, Outage test."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import SolarBatteryConfigEntry
from .entity import SolarBatteryEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SolarBatteryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    manager = entry.runtime_data
    async_add_entities(
        [
            AutomationSwitch(manager, "battery_automation", "Battery automation"),
            StormPrepSwitch(manager, "storm_prep", "Storm prep"),
            AdvisoriesSwitch(manager, "storm_prep_on_advisories", "Storm prep on advisories"),
            OutageTestSwitch(manager, "outage_test", "Outage test"),
        ]
    )


class _RestoringSwitch(SolarBatteryEntity, SwitchEntity, RestoreEntity):
    """Restores its last state into the manager without acting on it."""

    def _restore(self, on: bool) -> None:
        raise NotImplementedError

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None:
            self._restore(last.state == STATE_ON)


class AutomationSwitch(_RestoringSwitch):
    """Off = backup mode (hold the battery full); on = automatic management."""

    _attr_icon = "mdi:battery-sync"

    def _restore(self, on: bool) -> None:
        self.manager.automation_on = on

    @property
    def is_on(self) -> bool:
        return self.manager.automation_on

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.manager.async_set_automation(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.manager.async_set_automation(False)


class StormPrepSwitch(_RestoringSwitch):
    """Charge to 100% from the grid and hold it full until the weather passes."""

    _attr_icon = "mdi:weather-lightning-rainy"

    def _restore(self, on: bool) -> None:
        self.manager.storm_prep_on = on

    @property
    def is_on(self) -> bool:
        return self.manager.storm_prep_on

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"started_by_alert": bool(self.manager.persist.get("storm_auto_started"))}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.manager.async_set_storm_prep(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.manager.async_set_storm_prep(False)


class AdvisoriesSwitch(_RestoringSwitch):
    """Also start storm prep on Wind / Winter Weather Advisories."""

    _attr_icon = "mdi:weather-windy"

    def _restore(self, on: bool) -> None:
        self.manager.storm_on_advisories = on

    @property
    def is_on(self) -> bool:
        return self.manager.storm_on_advisories

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.manager.async_set_advisories(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.manager.async_set_advisories(False)


class OutageTestSwitch(SolarBatteryEntity, SwitchEntity):
    """Simulate an outage with the grid up. Always off after a restart."""

    _attr_icon = "mdi:test-tube"

    @property
    def is_on(self) -> bool:
        return self.manager.outage.test_on

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.manager.outage.async_set_test(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.manager.outage.async_set_test(False)
        self.async_write_ha_state()
