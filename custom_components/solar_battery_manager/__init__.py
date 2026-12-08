"""Solar Battery Manager: export-cap aware battery control with storm prep."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .manager import SolarBatteryManager

PLATFORMS = [
    Platform.SWITCH,
    Platform.NUMBER,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
]

type SolarBatteryConfigEntry = ConfigEntry[SolarBatteryManager]


async def async_setup_entry(hass: HomeAssistant, entry: SolarBatteryConfigEntry) -> bool:
    """Set up from a config entry."""
    manager = SolarBatteryManager(hass, entry)
    await manager.async_load()
    entry.runtime_data = manager
    # Entities restore their last values into the manager first ...
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # ... then the timers and listeners start.
    await manager.async_start()
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SolarBatteryConfigEntry) -> bool:
    """Unload a config entry."""
    await entry.runtime_data.async_stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_update_listener(hass: HomeAssistant, entry: SolarBatteryConfigEntry) -> None:
    """Reload when the options change."""
    await hass.config_entries.async_reload(entry.entry_id)
