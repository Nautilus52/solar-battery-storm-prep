"""The Solar Battery Manager: listeners, timers and inverter commands."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_sunset,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.sun import is_up
from homeassistant.util import dt as dt_util

from .const import (
    AVERAGE_WINDOW_S,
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
    CONF_TIMER,
    CONF_VOLTS,
    DAYTIME_INTERVAL_S,
    DEFAULT_BATTERY_KWH,
    DEFAULT_EXPORT_CAP,
    DEFAULT_MAX_AMPS,
    DEFAULT_VOLTS,
    DOMAIN,
    MIN_AMPS,
    PINNED_CONFIRM_S,
    SETTING_CORRECTION,
    SETTING_EXPORT_TARGET,
    SETTING_LOAD_ESTIMATE,
    SETTING_RESERVE,
    SETTING_SAFETY_FACTOR,
    SETTINGS,
    FLOOR_CONFIRM_S,
    STORM_ALERT_CLEAR_H,
    STORM_CHECK_INTERVAL_S,
    STORM_FULL_PCT,
    STORM_MAX_H,
)
from .logic import (
    StormInputs,
    TimeWeightedAverage,
    daytime_step,
    floor_pct,
    grid_charge_options,
    is_cloudy,
    matching_alerts,
    next_solar_day,
    overflow_kwh,
    storm_check,
)
from .outage import OutageController
from .timer_watch import TimerWatch

_LOGGER = logging.getLogger(__name__)
STORAGE_VERSION = 1

# Notification ids
N_FORECAST = f"{DOMAIN}_forecast"
N_STORM = f"{DOMAIN}_storm_prep"
N_STORM_ALERT = f"{DOMAIN}_storm_alert"
N_STORM_PROBLEM = f"{DOMAIN}_storm_problem"
N_WATCHDOG = f"{DOMAIN}_grid_charge_watchdog"
N_MANAGER = f"{DOMAIN}_manager"


def _float(value: Any, default: float | None = None) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class SolarBatteryManager:
    """Runs the battery manager and storm prep for one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        cfg = {**entry.data, **entry.options}
        self.soc_entity: str = cfg[CONF_SOC]
        self.grid_entity: str = cfg[CONF_GRID_POWER]
        self.pv_entity: str = cfg[CONF_PV_POWER]
        self.charge_entity: str = cfg[CONF_CHARGE_CURRENT]
        self.capacity_points: list[str] = list(cfg[CONF_CAPACITY_POINTS])
        self.forecast_entities: list[str] = list(cfg.get(CONF_FORECASTS) or [])
        self.grid_charge_entity: str | None = cfg.get(CONF_GRID_CHARGE) or None
        self.nws_entity: str | None = cfg.get(CONF_NWS) or None
        self.battery_kwh = float(cfg.get(CONF_BATTERY_KWH, DEFAULT_BATTERY_KWH))
        self.export_cap = float(cfg.get(CONF_EXPORT_CAP, DEFAULT_EXPORT_CAP))
        self.max_amps = int(cfg.get(CONF_MAX_AMPS, DEFAULT_MAX_AMPS))
        self.volts = float(cfg.get(CONF_VOLTS, DEFAULT_VOLTS))
        # Pinned-at-cap threshold sits 500 W under the export cap (9500 W for 10 kW)
        self.cap_detect_w = max(self.export_cap - 500, 0)

        # Settings (number entities push restored values in here)
        self.settings: dict[str, float] = {k: v["default"] for k, v in SETTINGS.items()}

        # Switch states (restored by the switch entities)
        self.automation_on = False
        self.storm_prep_on = False
        self.storm_on_advisories = False
        self._floor_sent: float | None = None

        # Outputs shown by sensors
        self.overflow: float | None = None
        self.planned_floor: int | None = None
        self.planned_for: str | None = None
        self.last_plan: str | None = None
        self.writes_today = 0
        self.alert_active = False
        self.alert_names: list[str] = []
        self.nws_alert_count: str | None = None

        # Persisted across restarts
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self.persist: dict[str, Any] = {
            "storm_started_at": None,
            "alert_last_seen": None,
            "storm_auto_started": False,
            "automation_before_storm": True,
        }
        self.outage = OutageController(self, cfg)
        self.timer_watch = TimerWatch(self, cfg.get(CONF_TIMER) or None, self.outage.battery_entity)

        self._avg = TimeWeightedAverage(AVERAGE_WINDOW_S)
        self._unsubs: list[CALLBACK_TYPE] = []
        self._listeners: list[Callable[[], None]] = []
        self._pinned_timer: CALLBACK_TYPE | None = None
        self._pinned_fired = False
        self._daytime_lock = asyncio.Lock()
        self._storm_lock = asyncio.Lock()
        self._started = False

    # ------------------------------------------------------------------ setup
    async def async_load(self) -> None:
        data = await self._store.async_load()
        if isinstance(data, dict):
            self.persist.update(data)

    def _save(self) -> None:
        self._store.async_delay_save(lambda: dict(self.persist), 1)

    async def async_save_now(self) -> None:
        await self._store.async_save(dict(self.persist))

    async def async_start(self) -> None:
        """Start listeners and timers (called after the entities have restored)."""
        hass = self.hass
        self._seed_average()
        self._update_alert(initial=True)

        self._unsubs += [
            async_track_state_change_event(hass, [self.grid_entity], self._on_grid_change),
            async_track_state_change_event(hass, [self.soc_entity], self._on_soc_change),
            async_track_time_interval(
                hass, self._on_daytime_tick, timedelta(seconds=DAYTIME_INTERVAL_S)
            ),
            async_track_time_interval(
                hass, self._on_storm_tick, timedelta(seconds=STORM_CHECK_INTERVAL_S)
            ),
            async_track_sunset(hass, self._on_sunset),
            async_track_time_change(hass, self._on_23h, hour=23, minute=0, second=0),
            async_track_time_change(hass, self._on_midnight, hour=0, minute=0, second=0),
        ]
        if self.nws_entity:
            self._unsubs.append(
                async_track_state_change_event(hass, [self.nws_entity], self._on_nws_change)
            )

        @callback
        def _at_started(_hass: HomeAssistant) -> None:
            self._started = True
            hass.async_create_task(self._async_after_start())

        self._unsubs.append(async_at_started(hass, _at_started))

    async def _async_after_start(self) -> None:
        await self.outage.async_start()
        await self.async_storm_check()

    async def async_stop(self) -> None:
        await self.outage.async_stop()
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._pinned_timer:
            self._pinned_timer()
            self._pinned_timer = None
        await self._store.async_save(dict(self.persist))

    # ---------------------------------------------------------- entity hooks
    @callback
    def async_add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(cb)

        def _remove() -> None:
            if cb in self._listeners:
                self._listeners.remove(cb)

        return _remove

    @callback
    def _notify(self) -> None:
        for cb in list(self._listeners):
            cb()

    # ------------------------------------------------------------ state reads
    def _state(self, entity_id: str | None):
        return self.hass.states.get(entity_id) if entity_id else None

    def _num(self, entity_id: str | None, default: float | None = None) -> float | None:
        st = self._state(entity_id)
        if st is None or st.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return default
        return _float(st.state, default)

    def _minutes_since_change(self, entity_id: str | None) -> float:
        st = self._state(entity_id)
        if st is None:
            return 0.0
        return (dt_util.utcnow() - st.last_changed).total_seconds() / 60

    @property
    def soc(self) -> float:
        return self._num(self.soc_entity, 0.0) or 0.0

    @property
    def current_floor(self) -> float | None:
        values = [self._num(e) for e in self.capacity_points]
        values = [v for v in values if v is not None]
        return min(values) if values else None

    @property
    def grid_charge_on_off(self) -> tuple[str, str]:
        st = self._state(self.grid_charge_entity)
        return grid_charge_options(st.attributes.get("options") if st else None)

    @property
    def grid_charge_enabled(self) -> bool:
        st = self._state(self.grid_charge_entity)
        return bool(st) and st.state == self.grid_charge_on_off[0]

    @property
    def export_avg_w(self) -> float | None:
        avg = self._avg.average(dt_util.utcnow().timestamp())
        return None if avg is None else max(0.0, -avg)

    @property
    def grid_avg_w(self) -> float | None:
        avg = self._avg.average(dt_util.utcnow().timestamp())
        return None if avg is None else round(avg)

    def setting(self, key: str) -> float:
        return float(self.settings.get(key, SETTINGS[key]["default"]))

    # ---------------------------------------------------------- inverter I/O
    async def _call(self, domain: str, service: str, data: dict[str, Any]) -> bool:
        try:
            await self.hass.services.async_call(domain, service, data, blocking=True)
        except Exception as err:  # noqa: BLE001 - never let one failed write stop the run
            _LOGGER.warning("%s.%s %s failed: %s", domain, service, data, err)
            return False
        return True

    async def _set_number(self, entity_ids: str | list[str], value: float) -> bool:
        return await self._call("number", "set_value", {"entity_id": entity_ids, "value": value})

    async def _set_floor(self, pct: int) -> None:
        await self._set_number(self.capacity_points, pct)

    def _floor_wrong(self, floor: int) -> bool:
        """True if any time slot is known to have a different floor."""
        values = [self._num(e) for e in self.capacity_points]
        return any(v is not None and int(v) != floor for v in values)

    async def _confirm_floor(self) -> None:
        """Send tonight's floor again if a time slot didn't take it."""
        if (
            self._floor_sent is None or self.planned_floor is None or not self.automation_on
            or self.storm_prep_on or self.outage.active
            or dt_util.utcnow().timestamp() - self._floor_sent > FLOOR_CONFIRM_S
        ):
            return
        if self._floor_wrong(self.planned_floor):
            _LOGGER.warning("Not every time slot has the %s%% floor; sending it again", self.planned_floor)
            await self._set_floor(self.planned_floor)

    async def _set_charge(self, amps: int) -> bool:
        return await self._set_number(self.charge_entity, amps)

    async def _set_grid_charge(self, enable: bool) -> None:
        if not self.grid_charge_entity:
            return
        on, off = self.grid_charge_on_off
        await self._call(
            "select", "select_option",
            {"entity_id": self.grid_charge_entity, "option": on if enable else off},
        )

    def _notify_user(self, notification_id: str, title: str, message: str) -> None:
        persistent_notification.async_create(
            self.hass, message, title=title, notification_id=notification_id
        )

    # -------------------------------------------------------- master switch
    async def async_set_automation(self, on: bool) -> None:
        """Battery automation switch. Off = backup mode, on = resume."""
        if on:
            if self.storm_prep_on:
                self._notify_user(
                    N_MANAGER, "Solar battery manager",
                    "Storm prep is on, so the battery manager stays paused. "
                    "Turn Storm prep off to hand control back.",
                )
                self._notify()
                return
            self.automation_on = True
            self._notify()
            if self.outage.active:
                return                                  # takes over when the grid is back
            await self._set_charge(MIN_AMPS)
            await self.async_recalculate("resume")
        else:
            self.automation_on = False
            self._notify()
            # Backup mode: hold the battery, fill from solar at full rate
            await self._set_floor(100)
            await self._set_charge(self.max_amps)

    # ---------------------------------------------------------- nightly plan
    async def async_recalculate(self, trigger: str) -> None:
        """Plan the discharge floor for the next solar day.

        trigger: "sunset" or "time" (scheduled runs), "button" or "resume".
        """
        if not self.automation_on or self.storm_prep_on or self.outage.active:
            return
        now_local = dt_util.now()
        day = next_solar_day(now_local)
        forecasts = []
        for ent in self.forecast_entities:
            st = self._state(ent)
            forecasts.append(st.attributes.get("forecast") if st else None)
        ceiling = self.setting(SETTING_EXPORT_TARGET) + self.setting(SETTING_LOAD_ESTIMATE)
        overflow = overflow_kwh(
            forecasts, day, ceiling, self.setting(SETTING_CORRECTION),
            dt_util.get_default_time_zone(),
        )
        # Park the charge limit on scheduled runs, and on other runs only after dark
        park = trigger in ("sunset", "time") or not is_up(self.hass)
        current_amps = self._num(self.charge_entity)

        if overflow is None:
            if park and current_amps != MIN_AMPS:
                await self._set_charge(MIN_AMPS)
            floor_now = self.current_floor
            self._notify_user(
                N_FORECAST, "Solar battery manager",
                f"{now_local:%H:%M}: couldn't read the forecast curve, so the floor was left "
                f"at {int(floor_now) if floor_now is not None else '?'}%. "
                "The 23:00 run retries, or press Recalculate floor.",
            )
            return

        floor = floor_pct(
            overflow, self.setting(SETTING_SAFETY_FACTOR), self.battery_kwh,
            self.setting(SETTING_RESERVE),
        )
        self.overflow = overflow
        self.planned_floor = floor
        self.planned_for = day.isoformat()
        self.last_plan = dt_util.now().isoformat(timespec="seconds")
        if self._num(self.capacity_points[0]) is None or self._floor_wrong(floor):
            await self._set_floor(floor)
        self._floor_sent = dt_util.utcnow().timestamp()
        if park and current_amps != MIN_AMPS:
            await self._set_charge(MIN_AMPS)
        self._notify()

    @callback
    def _on_sunset(self) -> None:
        self.hass.async_create_task(self.async_recalculate("sunset"))

    @callback
    def _on_23h(self, _now: datetime) -> None:
        self.hass.async_create_task(self.async_recalculate("time"))

    @callback
    def _on_midnight(self, _now: datetime) -> None:
        self.writes_today = 0
        self._notify()

    # ------------------------------------------------------- daytime control
    def _seed_average(self) -> None:
        value = self._num(self.grid_entity)
        if value is not None:
            self._avg.add(dt_util.utcnow().timestamp(), value)

    @callback
    def _on_grid_change(self, event: Event[EventStateChangedData]) -> None:
        new = event.data["new_state"]
        value = _float(new.state) if new else None
        if value is None:
            return
        self._avg.add(dt_util.utcnow().timestamp(), value)
        # React fast only where energy is lost: export pinned at the cap for 30 s
        if -value >= self.cap_detect_w:
            if self._pinned_timer is None and not self._pinned_fired:
                self._pinned_timer = async_call_later(
                    self.hass, PINNED_CONFIRM_S, self._on_pinned_confirmed
                )
        else:
            self._pinned_fired = False
            if self._pinned_timer:
                self._pinned_timer()
                self._pinned_timer = None

    @callback
    def _on_pinned_confirmed(self, _now: datetime) -> None:
        self._pinned_timer = None
        self._pinned_fired = True
        self.hass.async_create_task(self.async_daytime_step())

    @callback
    def _on_daytime_tick(self, _now: datetime) -> None:
        self.hass.async_create_task(self.async_daytime_step())
        self.hass.async_create_task(self.timer_watch.async_check())

    async def async_daytime_step(self) -> None:
        if not self.automation_on or self.storm_prep_on or not is_up(self.hass):
            return
        if self.outage.active or self._num(self.grid_entity) is None:
            return                                      # zero export means nothing here
        if self._daytime_lock.locked():
            return
        async with self._daytime_lock:
            grid = self._num(self.grid_entity, 0.0) or 0.0
            raw_export = max(0.0, -grid)
            avg = self.export_avg_w
            avg_export = raw_export if avg is None else avg
            current = self._num(self.charge_entity, 1.0) or 1.0
            st = self._state(self.charge_entity)
            secs = (dt_util.utcnow() - st.last_changed).total_seconds() if st else 99999
            correction = self.setting(SETTING_CORRECTION)
            expected = sum((self._num(e, 0.0) or 0.0) for e in self.forecast_entities) * correction
            cloudy = is_cloudy(expected, self._num(self.pv_entity, 0.0) or 0.0)
            result = daytime_step(
                target_w=self.setting(SETTING_EXPORT_TARGET),
                raw_export_w=raw_export,
                avg_export_w=avg_export,
                current_amps=current,
                secs_since_change=secs,
                cloudy=cloudy,
                volts=self.volts,
                max_amps=self.max_amps,
                cap_detect_w=self.cap_detect_w,
            )
            if result.write and await self._set_charge(result.new_amps):
                self.writes_today += 1
                self._notify()

    # ------------------------------------------------------------ storm prep
    async def async_set_storm_prep(self, on: bool, *, auto: bool = False) -> None:
        if on == self.storm_prep_on:
            return
        now_ts = dt_util.utcnow().timestamp()
        if on:
            self.storm_prep_on = True
            self.persist["storm_started_at"] = now_ts
            self.persist["storm_auto_started"] = auto
            self.persist["automation_before_storm"] = self.automation_on
            self._save()
            self._notify()
            await self._storm_start()
        else:
            self.storm_prep_on = False
            self.persist["storm_auto_started"] = False
            self.persist["storm_started_at"] = None
            self._save()
            self._notify()
            await self._storm_stop()

    async def _storm_start(self) -> None:
        if self.automation_on:
            await self.async_set_automation(False)      # backup: floor 100 %, max amps
        else:
            await self._set_floor(100)
        soc = self.soc
        if soc < 100:
            await self._set_charge(self.max_amps)
            if not self.outage.active:                  # else the 5-minute check does it later
                await self._set_grid_charge(True)
            msg = (
                f"Charging the battery to 100% at full rate, solar first and the grid for "
                f"the rest (now {int(soc)}%), then holding it full."
            )
        else:
            msg = f"Battery already full ({int(soc)}%); holding it there."
        self._notify_user(
            N_STORM, "Storm prep on",
            f"{msg} It re-checks every 5 minutes and switches itself off after "
            f"{STORM_MAX_H} hours.",
        )

    async def _storm_stop(self) -> None:
        await self._set_grid_charge(False)
        if self.persist.get("automation_before_storm", True):
            await self.async_set_automation(True)       # resume: re-plans the floor
            state = "the Solar battery manager is back in charge"
        else:
            state = "the Solar battery manager stays off, as it was before"
        self._notify_user(N_STORM, "Storm prep off", f"Grid charging is off and {state}.")

    async def async_after_outage(self) -> None:
        """Grid is back for good: pick up where things were left."""
        if self.storm_prep_on:
            await self.async_storm_check()
        elif self.automation_on:
            await self.async_recalculate("resume")

    @callback
    def _on_soc_change(self, event: Event[EventStateChangedData]) -> None:
        new, old = event.data["new_state"], event.data["old_state"]
        new_v = _float(new.state) if new else None
        old_v = _float(old.state) if old else None
        if new_v is not None and new_v >= STORM_FULL_PCT and (old_v is None or old_v < STORM_FULL_PCT):
            self.hass.async_create_task(self.async_storm_check())

    @callback
    def _on_storm_tick(self, _now: datetime) -> None:
        self.hass.async_create_task(self._confirm_floor())
        self.hass.async_create_task(self.async_storm_check())

    async def async_storm_check(self) -> None:
        """Every 5 minutes: correct anything that isn't as storm prep wants it."""
        if self._storm_lock.locked():
            return
        async with self._storm_lock:
            now_ts = dt_util.utcnow().timestamp()
            if self.alert_active:
                self.persist["alert_last_seen"] = now_ts
                self._save()
            if self.outage.active:
                return                                  # nothing to charge from
            gc_enabled = self.grid_charge_enabled
            act = storm_check(
                StormInputs(
                    storm_on=self.storm_prep_on,
                    auto_started=bool(self.persist.get("storm_auto_started")),
                    alert_active=self.alert_active,
                    now_ts=now_ts,
                    started_ts=self.persist.get("storm_started_at"),
                    alert_last_seen_ts=self.persist.get("alert_last_seen"),
                    soc=self.soc,
                    automation_on=self.automation_on,
                    floor_min=self.current_floor,
                    has_grid_charge=bool(self.grid_charge_entity),
                    grid_charge_enabled=gc_enabled,
                    grid_charge_enabled_min=self._minutes_since_change(self.grid_charge_entity),
                    soc_unchanged_min=self._minutes_since_change(self.soc_entity),
                )
            )
        await self._apply_storm_actions(act, now_ts)

    async def _apply_storm_actions(self, act, now_ts: float) -> None:
        if act.watchdog_off:
            await self._set_grid_charge(False)
            self._notify_user(
                N_WATCHDOG, "Grid charging turned off",
                "Sol-Ark grid charging was on outside Storm prep, which would top the "
                "battery up from the grid every night. It has been turned off.",
            )
            return
        if act.record_start:
            self.persist["storm_started_at"] = now_ts
            self._save()
        if act.finish:
            await self.async_set_storm_prep(False)
            return
        if act.pause_manager:
            await self.async_set_automation(False)
        if act.set_floor_100:
            await self._set_floor(100)
        if act.grid_charge == "off":
            await self._set_grid_charge(False)
            await self._set_charge(self.max_amps)
            if act.full_notice:
                self._notify_user(
                    N_STORM, "Storm prep - battery full",
                    f"Battery at {int(self.soc)}%. Grid charging is off; the battery is "
                    "holding full until Storm prep ends.",
                )
        elif act.grid_charge == "on":
            await self._set_charge(self.max_amps)
            await self._set_grid_charge(True)
        if act.warn == "not_enabled":
            st = self._state(self.grid_charge_entity)
            self._notify_user(
                N_STORM_PROBLEM, "Storm prep - grid charging won't turn on",
                f"Battery at {int(self.soc)}%, but the grid charge setting is "
                f"\"{st.state if st else 'missing'}\" after repeated attempts to set "
                f"\"{self.grid_charge_on_off[0]}\". Check Solar Assistant's connection "
                "to the inverter.",
            )
        elif act.warn == "not_charging":
            self._notify_user(
                N_STORM_PROBLEM, "Storm prep - not charging",
                f"Grid charging has been on for "
                f"{int(self._minutes_since_change(self.grid_charge_entity))} minutes but "
                f"the battery has stayed at {int(self.soc)}%. The Sol-Ark may have its own "
                "grid-charge current or start setting that is holding it back.",
            )

    # ------------------------------------------------------------- NWS alerts
    @callback
    def _on_nws_change(self, _event: Event[EventStateChangedData]) -> None:
        self._update_alert()

    @callback
    def async_set_advisories(self, on: bool) -> None:
        self.storm_on_advisories = on
        self._update_alert()

    @callback
    def _update_alert(self, initial: bool = False) -> None:
        st = self._state(self.nws_entity)
        names = matching_alerts(
            st.attributes.get("Alerts") if st else None, self.storm_on_advisories
        )
        self.nws_alert_count = st.state if st else None
        was_active = self.alert_active
        self.alert_active = bool(names)
        self.alert_names = names
        if self.alert_active:
            self.persist["alert_last_seen"] = dt_util.utcnow().timestamp()
            self._save()
        if self.alert_active and not was_active and not initial and not self.storm_prep_on:
            self._notify_user(
                N_STORM_ALERT, "Storm prep started by weather alert",
                f"{', '.join(names)}. It ends {STORM_ALERT_CLEAR_H} hours after the alert "
                "clears, or turn it off yourself.",
            )
            self.hass.async_create_task(self.async_set_storm_prep(True, auto=True))
        self._notify()

    # ------------------------------------------------------------------ status
    @property
    def status(self) -> str:
        if self.outage.active:
            return "Outage mode (test)" if self.outage.test_on else "Outage mode"
        if self.storm_prep_on:
            return "Storm prep: charging from grid" if self.grid_charge_enabled else "Storm prep: holding full"
        if not self.automation_on:
            return "Backup mode"
        if is_up(self.hass):
            amps = self._num(self.charge_entity, 0.0) or 0.0
            return "Soaking up overflow" if amps > MIN_AMPS else "Exporting"
        floor = self.current_floor
        if floor is None:
            return "Unknown"
        if floor >= 100:
            return "Holding charge tonight"
        return "Running on battery" if self.soc > floor + 1 else "At the floor"
