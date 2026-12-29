"""Notices when the battery should be running the house at night but isn't.

After a hard shutdown an inverter can ignore its time-of-use table while still
reporting it as on. Switching the timer off and on again makes it take notice.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING

from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.helpers.sun import is_up
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    IDLE_BATTERY_W,
    IDLE_CONFIRM_S,
    IDLE_IMPORT_W,
    IDLE_SOC_ABOVE_FLOOR,
    TIMER_OFF_S,
    TIMER_STUCK_S,
)

if TYPE_CHECKING:
    from .manager import SolarBatteryManager

_LOGGER = logging.getLogger(__name__)
N_TIMER = f"{DOMAIN}_timer"


class TimerWatch:
    """Checked once a minute. Resets the timer at most once a night."""

    def __init__(self, manager: SolarBatteryManager, timer: str | None, battery: str | None) -> None:
        self.manager = manager
        self.timer = timer
        self.battery = battery
        self._idle_since: float | None = None
        self._stuck_told = False

    @property
    def _saved(self) -> dict:
        return self.manager.persist.setdefault("timer", {})

    async def _save(self, **changes) -> None:
        """Written straight away, so a restart can't leave the timer off."""
        self._saved.update(changes)
        await self.manager.async_save_now()

    def _timer_is(self, state: str) -> bool:
        st = self.manager._state(self.timer) if self.timer else None
        return st is not None and st.state == state

    def _idle(self) -> bool:
        """Above the floor after dark, yet the grid is running the house."""
        m = self.manager
        if not m.automation_on or m.storm_prep_on or m.outage.active or is_up(m.hass):
            return False
        soc, grid, battery = m._num(m.soc_entity), m._num(m.grid_entity), m._num(self.battery)
        floors = [m._num(e) for e in m.capacity_points]
        if None in (soc, grid, battery, *floors) or not floors:
            return False
        return (
            soc >= max(floors) + IDLE_SOC_ABOVE_FLOOR
            and grid >= IDLE_IMPORT_W
            and abs(battery) <= IDLE_BATTERY_W
        )

    async def async_check(self) -> None:
        if not self.battery:
            return
        now = dt_util.utcnow().timestamp()
        if self.timer and (off_at := self._saved.get("off_at")) is not None:
            await self._turn_back_on(now, off_at)
            return
        if not self._idle():
            self._idle_since = None
            return
        if self._idle_since is None:
            self._idle_since = now
        if now - self._idle_since < IDLE_CONFIRM_S:
            return
        self._idle_since = None
        night = (dt_util.now() - timedelta(hours=12)).date().isoformat()  # same all night
        if self._saved.get("night") == night:
            if not self._saved.get("told"):
                await self._save(told=True)
                await self._tell(
                    "Battery still isn't discharging",
                    "It is above tonight's floor, but the grid is running the house. Resetting "
                    "the timer didn't help, so check the inverter. It won't be reset again tonight.",
                )
            return
        if not self._timer_is(STATE_ON):
            await self._save(night=night, told=True)
            await self._tell(
                "Battery isn't discharging",
                "It is above tonight's floor, but the grid is running the house. "
                "Check that the inverter's timer (time of use) is on.",
            )
            return
        _LOGGER.warning("Battery is idle above its floor; resetting the inverter's timer")
        self._stuck_told = False
        await self._save(night=night, told=False, off_at=now)
        await self.manager._call("switch", "turn_off", {"entity_id": self.timer})

    async def _turn_back_on(self, now: float, off_at: float) -> None:
        if now - off_at < TIMER_OFF_S:
            return
        # Counts only once the timer has had time to report being off, and is on again
        if self._timer_is(STATE_ON) and self._saved.get("on_sent"):
            await self._save(off_at=None, on_sent=False)
            await self._tell(
                "Inverter timer was reset",
                "The battery was above tonight's floor but idle, so the timer was switched "
                "off and on again. The battery should be running the house now.",
            )
            return
        if not self._saved.get("on_sent"):
            await self._save(on_sent=True)
        await self.manager._call("switch", "turn_on", {"entity_id": self.timer})
        if now - off_at >= TIMER_STUCK_S and not self._stuck_told:
            self._stuck_told = True
            await self._tell(
                "Turn the inverter's timer on",
                "It was switched off to reset it and hasn't come back on. Still trying, but "
                "please check the timer (time of use) on the inverter.",
            )

    async def _tell(self, title: str, message: str) -> None:
        await self.manager.outage._tell(N_TIMER, title, message)
