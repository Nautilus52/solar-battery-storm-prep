"""Outage mode: keep the house running on battery while the grid is down.

While an outage lasts this pauses the automations the user picked, keeps battery
charging at full rate, limits heat increases, backs the heat off before the
inverter overloads, and holds back loads that can wait. What it changed is saved,
so it is put back afterwards even if Home Assistant restarted in between.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components import persistent_notification
from homeassistant.const import STATE_OFF, STATE_ON, UnitOfTemperature
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, callback
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .const import (
    AUX_HEAT_ON_W,
    CONF_AUX_POWER,
    CONF_BATTERY_POWER,
    CONF_CAR_CHARGER,
    CONF_GRID_VOLTAGE,
    CONF_HUMIDIFIER,
    CONF_LOAD_POWER,
    CONF_LOW_BATTERY_SWITCHES,
    CONF_NOTIFY_SCRIPT,
    CONF_PAUSE_AUTOMATIONS,
    CONF_THERMOSTATS,
    DOMAIN,
    HUMIDIFIER_FALLBACK_MIN,
    OUTAGE_CAR_INTERVAL_S,
    OUTAGE_NOTIFY_GAP_S,
    OUTAGE_RETRY_S,
    OUTAGE_TICK_S,
    OVERLOAD_CONFIRM_S,
    SETTING_OUTAGE_HEAT_STEP,
    SETTING_OUTAGE_LOW_BATTERY,
    SETTING_OUTAGE_MAX_BATTERY,
    SETTING_OUTAGE_MAX_LOAD,
    SETTING_OUTAGE_WARN,
    SHED_HEAT_DROP,
    SHED_HEAT_MIN_C,
    SHED_HEAT_MIN_F,
)
from .outage_logic import GridWatch, car_charging, heat_cap, shed_target

if TYPE_CHECKING:
    from .manager import SolarBatteryManager

_LOGGER = logging.getLogger(__name__)

N_OUTAGE = f"{DOMAIN}_outage"
N_SHED = f"{DOMAIN}_outage_shed"
N_WARN = f"{DOMAIN}_outage_warning"


class OutageController:
    """Detects outages and manages the picked loads while one lasts."""

    def __init__(self, manager: SolarBatteryManager, cfg: dict[str, Any]) -> None:
        self.manager = manager
        self.hass = manager.hass
        self.voltage_entity: str | None = cfg.get(CONF_GRID_VOLTAGE) or None
        self.load_entity: str | None = cfg.get(CONF_LOAD_POWER) or None
        self.battery_entity: str | None = cfg.get(CONF_BATTERY_POWER) or None
        self.aux_entities: list[str] = list(cfg.get(CONF_AUX_POWER) or [])
        self.pause_automations: list[str] = list(cfg.get(CONF_PAUSE_AUTOMATIONS) or [])
        self.thermostats: list[str] = list(cfg.get(CONF_THERMOSTATS) or [])
        self.humidifier: str | None = cfg.get(CONF_HUMIDIFIER) or None
        self.car_charger: str | None = cfg.get(CONF_CAR_CHARGER) or None
        self.low_battery_switches: list[str] = list(cfg.get(CONF_LOW_BATTERY_SWITCHES) or [])
        self.notify_script: str | None = cfg.get(CONF_NOTIFY_SCRIPT) or None

        self.test_on = False
        self._watch = GridWatch()
        self._unsubs: list[CALLBACK_TYPE] = []
        self._lock = asyncio.Lock()
        self._started = False
        self._overload_timer: CALLBACK_TYPE | None = None
        self._warn_timer: CALLBACK_TYPE | None = None
        self._last_note: dict[str, float] = {}
        self._last_car_check = 0.0
        self._last_shed = 0.0
        self._last_write: dict[str, float] = {}

    # ------------------------------------------------------------- saved state
    @property
    def _saved(self) -> dict[str, Any]:
        return self.manager.persist.setdefault("outage", {})

    def _save(self, **changes: Any) -> None:
        self._saved.update(changes)
        self.manager._save()

    async def _save_now(self, **changes: Any) -> None:
        """Written straight away: an overload can cut the power at any moment."""
        self._saved.update(changes)
        await self.manager.async_save_now()

    @property
    def active(self) -> bool:
        return bool(self._saved.get("active"))

    @property
    def paused_automations(self) -> list[str]:
        return list(self._saved.get("automations") or [])

    @property
    def started_at(self) -> str | None:
        return self._saved.get("started_at")

    # ------------------------------------------------------------------- setup
    async def async_start(self) -> None:
        """Called once Home Assistant is fully started."""
        self._started = True
        watched = [e for e in (self.voltage_entity, self.load_entity, self.battery_entity) if e]
        watched += self.aux_entities
        if watched:
            self._unsubs.append(
                async_track_state_change_event(self.hass, watched, self._on_reading)
            )
        if self.thermostats:
            self._unsubs.append(
                async_track_state_change_event(self.hass, self.thermostats, self._on_thermostat)
            )
        self._unsubs.append(
            async_track_time_interval(
                self.hass, self._on_tick, timedelta(seconds=OUTAGE_TICK_S)
            )
        )
        self._read_voltage()
        if self.active:
            # Restarted mid-outage: make sure everything is still as it should be
            await self._turn("automation", self.paused_automations, False)
            await self.async_check()

    async def async_stop(self) -> None:
        self._started = False
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._cancel_timers()

    def _cancel_timers(self) -> None:
        for timer in (self._overload_timer, self._warn_timer):
            if timer:
                timer()
        self._overload_timer = self._warn_timer = None

    # --------------------------------------------------------------- detection
    @staticmethod
    def _now() -> float:
        return dt_util.utcnow().timestamp()

    def _read_voltage(self) -> None:
        if self.voltage_entity:
            self._watch.update(self._now(), self.manager._num(self.voltage_entity))

    @callback
    def _on_reading(self, event: Event[EventStateChangedData]) -> None:
        entity = event.data["entity_id"]
        if entity == self.voltage_entity:
            self._read_voltage()
            return
        if self.active:
            if entity in self.aux_entities and self._aux_running():
                self.hass.async_create_task(self.async_shed())
            self._check_limits()

    @callback
    def _on_tick(self, _now: datetime) -> None:
        self.hass.async_create_task(self.async_check())

    async def async_set_test(self, on: bool) -> None:
        """Simulate an outage with the grid up."""
        self.test_on = on
        await self.async_check()

    async def async_check(self) -> None:
        """Start or end outage mode, and keep things right while it lasts."""
        if not self._started:
            return
        async with self._lock:
            self._read_voltage()
            now = self._now()
            if not self.active:
                if self.test_on or self._watch.is_down(now):
                    await self._begin()
            elif not self.test_on and (self.voltage_entity is None or self._watch.is_back(now)):
                await self._end()
                return
            if self.active:
                await self._enforce(now)

    # ------------------------------------------------------------- begin / end
    def _state_is(self, entity_id: str, state: str) -> bool:
        st = self.manager._state(entity_id)
        return st is not None and st.state == state

    async def _turn(self, domain: str, entity_ids: list[str], on: bool) -> list[str]:
        """Switch each entity on its own, so one failure doesn't stop the rest.

        Returns the ones that failed.
        """
        want = STATE_ON if on else STATE_OFF
        failed = []
        for entity_id in entity_ids:
            if self._state_is(entity_id, want):
                continue
            if not await self.manager._call(
                domain, "turn_on" if on else "turn_off", {"entity_id": entity_id}
            ):
                failed.append(entity_id)
        return failed

    async def _begin(self) -> None:
        manager = self.manager
        humidity = None
        if self.humidifier and (st := manager._state(self.humidifier)):
            humidity = st.attributes.get("humidity")
        # Saved before anything is changed, so a power cut can't lose it
        await self._save_now(
            active=True,
            started_at=dt_util.now().isoformat(timespec="seconds"),
            automations=[e for e in self.pause_automations if self._state_is(e, STATE_ON)],
            humidity=humidity,
            car_was_on=bool(self.car_charger and self._state_is(self.car_charger, STATE_ON)),
            low_battery_off=[],
        )
        _LOGGER.info("Outage mode on%s", " (test)" if self.test_on else "")
        manager._notify()
        await self._turn("automation", self.paused_automations, False)
        if self.car_charger:
            await self._turn("switch", [self.car_charger], False)
        self._last_car_check = self._now()
        self._last_write.clear()
        self._last_shed = 0.0
        for entity_id in self.thermostats:
            await self._limit_heat(entity_id)
        await self._tell(
            N_OUTAGE,
            "Outage mode test" if self.test_on else "Outage mode on",
            "Loads that can wait are held back and the battery charges at full rate. "
            f"Raise the heat about {self.manager.setting(SETTING_OUTAGE_HEAT_STEP):g} degrees "
            "at a time, and use one large appliance at a time.",
        )

    async def _end(self) -> None:
        saved = dict(self._saved)
        self._cancel_timers()
        failed = await self._turn("automation", saved.get("automations") or [], True)
        await self._turn("switch", saved.get("low_battery_off") or [], True)
        if self.car_charger and saved.get("car_was_on"):
            await self._turn("switch", [self.car_charger], True)
        if self.humidifier and saved.get("humidity") is not None:
            await self.manager._call(
                "humidifier", "set_humidity",
                {"entity_id": self.humidifier, "humidity": saved["humidity"]},
            )
        await self._save_now(
            active=False, started_at=None, automations=[], low_battery_off=[],
            humidity=None, car_was_on=False,
        )
        _LOGGER.info("Outage mode off")
        self.manager._notify()
        message = "Paused automations and loads are back as they were."
        if failed:
            message += f" These could not be turned back on: {', '.join(failed)}."
        await self._tell(N_OUTAGE, "Outage mode off", message)
        await self.manager.async_after_outage()

    # -------------------------------------------------------- while it lasts
    async def _enforce(self, now: float) -> None:
        manager = self.manager
        amps = manager._num(manager.charge_entity)
        if amps is not None and amps != manager.max_amps:
            if self._write_due("charge", now):
                await manager._set_charge(manager.max_amps)

        if self.humidifier and (st := manager._state(self.humidifier)):
            low = st.attributes.get("min_humidity", HUMIDIFIER_FALLBACK_MIN)
            current = st.attributes.get("humidity")
            if current is not None and current > low and self._write_due("humidity", now):
                await manager._call(
                    "humidifier", "set_humidity", {"entity_id": self.humidifier, "humidity": low}
                )

        await self._low_battery()
        if self.car_charger and now - self._last_car_check >= OUTAGE_CAR_INTERVAL_S:
            self._last_car_check = now
            await self._car()

        if self._aux_running():
            await self.async_shed()
        self._check_limits()

    def _write_due(self, key: str, now: float) -> bool:
        """Give the device a minute to report a change before sending it again."""
        if now - self._last_write.get(key, 0.0) < OUTAGE_RETRY_S:
            return False
        self._last_write[key] = now
        return True

    async def _low_battery(self) -> None:
        soc = self.manager._num(self.manager.soc_entity)
        if soc is None or not self.low_battery_switches:
            return
        off = list(self._saved.get("low_battery_off") or [])
        low = self.manager.setting(SETTING_OUTAGE_LOW_BATTERY)
        if soc < low and not off:
            turn_off = [e for e in self.low_battery_switches if self._state_is(e, STATE_ON)]
            if turn_off:
                await self._save_now(low_battery_off=turn_off)
                await self._turn("switch", turn_off, False)
        elif off and soc >= min(low + 30, 95):
            self._save(low_battery_off=[])
            await self._turn("switch", off, True)

    async def _car(self) -> None:
        manager = self.manager
        soc = manager._num(manager.soc_entity)
        battery = manager._num(self.battery_entity)
        load = manager._num(self.load_entity)
        sun = manager._state("sun.sun")
        want = car_charging(
            is_on=self._state_is(self.car_charger, STATE_ON),
            soc=soc, battery_w=battery, load_w=load,
            sun_elevation=(sun.attributes.get("elevation") if sun else None),
        )
        if want is not None:
            await self._turn("switch", [self.car_charger], want)

    # ----------------------------------------------------------------- heating
    @staticmethod
    def _heat_key(st: Any) -> str:
        """Where the heating setpoint is. Some thermostats use a pair even in heat mode."""
        if st.state == "heat" and isinstance(st.attributes.get("temperature"), (int, float)):
            return "temperature"
        return "target_temp_low"

    def _heat_target(self, entity_id: str) -> tuple[str, float, Any] | None:
        """(attribute to set, heat target, state) for a thermostat that is heating."""
        st = self.manager._state(entity_id)
        if st is None or st.state not in ("heat", "heat_cool", "auto"):
            return None
        key = self._heat_key(st)
        target = st.attributes.get(key)
        return (key, float(target), st) if isinstance(target, (int, float)) else None

    async def _set_heat(self, entity_id: str, key: str, value: float, st: Any) -> bool:
        data: dict[str, Any] = {"entity_id": entity_id, key: value}
        if key == "target_temp_low":
            data["target_temp_high"] = st.attributes.get("target_temp_high")
        return await self.manager._call("climate", "set_temperature", data)

    async def _limit_heat(self, entity_id: str, previous: float | None = None) -> None:
        found = self._heat_target(entity_id)
        if found is None:
            return
        key, target, st = found
        cap = heat_cap(
            st.attributes.get("current_temperature"), previous,
            self.manager.setting(SETTING_OUTAGE_HEAT_STEP),
        )
        if cap is not None and target > cap:
            await self._set_heat(entity_id, key, cap, st)

    @callback
    def _on_thermostat(self, event: Event[EventStateChangedData]) -> None:
        if not self.active:
            return
        old, new = event.data["old_state"], event.data["new_state"]
        if new is None or old is None:
            return
        key = self._heat_key(new)
        before, after = old.attributes.get(key), new.attributes.get(key)
        if before == after and old.state == new.state:
            return
        self.hass.async_create_task(
            self._limit_heat(
                event.data["entity_id"], before if isinstance(before, (int, float)) else None
            )
        )

    # ---------------------------------------------------------------- overload
    def _aux_running(self) -> bool:
        return any((self.manager._num(e, 0.0) or 0.0) > AUX_HEAT_ON_W for e in self.aux_entities)

    def _battery_out_w(self) -> float:
        return max(0.0, -(self.manager._num(self.battery_entity, 0.0) or 0.0))

    def _near_limit(self) -> bool:
        setting = self.manager.setting
        load = self.manager._num(self.load_entity, 0.0) or 0.0
        return (
            self._battery_out_w() > setting(SETTING_OUTAGE_MAX_BATTERY)
            or load > setting(SETTING_OUTAGE_MAX_LOAD)
        )

    @callback
    def _check_limits(self) -> None:
        if self._near_limit():
            if self._overload_timer is None:
                self._overload_timer = async_call_later(
                    self.hass, OVERLOAD_CONFIRM_S, self._on_overload
                )
        elif self._overload_timer:
            self._overload_timer()
            self._overload_timer = None
        if self._battery_out_w() > self.manager.setting(SETTING_OUTAGE_WARN):
            if self._warn_timer is None:
                self._warn_timer = async_call_later(
                    self.hass, OVERLOAD_CONFIRM_S * 2, self._on_warn
                )
        elif self._warn_timer:
            self._warn_timer()
            self._warn_timer = None

    @callback
    def _on_overload(self, _now: datetime) -> None:
        self._overload_timer = None
        if self.active:
            self.hass.async_create_task(self.async_shed())

    @callback
    def _on_warn(self, _now: datetime) -> None:
        self._warn_timer = None
        if self.active and self._note_due(N_WARN):
            kw = self._battery_out_w() / 1000
            self.hass.async_create_task(
                self._tell(
                    N_WARN, "High load on battery",
                    f"The battery is supplying {kw:.1f} kW. Don't start another large appliance.",
                )
            )

    async def async_shed(self) -> None:
        """Turn the heat down below room temperature so the heating stops."""
        now = self._now()
        if now - self._last_shed < OUTAGE_RETRY_S:
            return
        self._last_shed = now
        fahrenheit = self.hass.config.units.temperature_unit == UnitOfTemperature.FAHRENHEIT
        lowest = SHED_HEAT_MIN_F if fahrenheit else SHED_HEAT_MIN_C
        changed = False
        for entity_id in self.thermostats:
            found = self._heat_target(entity_id)
            if found is None:
                continue
            key, target, st = found
            new = shed_target(st.attributes.get("current_temperature"), target, SHED_HEAT_DROP, lowest)
            if new < target and await self._set_heat(entity_id, key, new, st):
                changed = True
        if self.car_charger and self._state_is(self.car_charger, STATE_ON):
            await self._turn("switch", [self.car_charger], False)
        if self._note_due(N_SHED):
            await self._tell(
                N_SHED,
                "Heat turned down to prevent an overload" if changed else "Close to the power limit",
                "Backup heat started, or the house is close to the inverter's limit. Turn off "
                "large appliances."
                + (" The heat stays down until someone raises it." if changed else ""),
            )

    # ----------------------------------------------------------- notifications
    def _note_due(self, key: str) -> bool:
        now = self._now()
        if now - self._last_note.get(key, 0.0) < OUTAGE_NOTIFY_GAP_S:
            return False
        self._last_note[key] = now
        return True

    async def _tell(self, key: str, title: str, message: str) -> None:
        persistent_notification.async_create(self.hass, message, title=title, notification_id=key)
        if self.notify_script:
            await self.manager._call(
                "script", "turn_on",
                {"entity_id": self.notify_script,
                 "variables": {"title": title, "message": message}},
            )
