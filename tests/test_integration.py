"""End-to-end tests inside a real (test) Home Assistant instance."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util

from custom_components.solar_battery_manager.const import (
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
    CONF_VOLTS,
    DOMAIN,
    SUGGESTED,
)
from custom_components.solar_battery_manager.logic import floor_pct, overflow_kwh

TZ_NAME = "America/New_York"
SOC = SUGGESTED[CONF_SOC]
GRID = SUGGESTED[CONF_GRID_POWER]
PV = SUGGESTED[CONF_PV_POWER]
CHARGE = SUGGESTED[CONF_CHARGE_CURRENT]
POINTS = SUGGESTED[CONF_CAPACITY_POINTS]
FORECASTS = SUGGESTED[CONF_FORECASTS]
GC = SUGGESTED[CONF_GRID_CHARGE]
NWS = SUGGESTED[CONF_NWS]

SW_AUTO = "switch.solar_battery_manager_battery_automation"
SW_STORM = "switch.solar_battery_manager_storm_prep"
SW_ADV = "switch.solar_battery_manager_storm_prep_on_advisories"
SENSOR_OVERFLOW = "sensor.solar_battery_manager_overflow_forecast"

ENTRY_DATA = {
    CONF_SOC: SOC, CONF_GRID_POWER: GRID, CONF_PV_POWER: PV, CONF_CHARGE_CURRENT: CHARGE,
    CONF_CAPACITY_POINTS: POINTS, CONF_FORECASTS: FORECASTS, CONF_GRID_CHARGE: GC,
    CONF_NWS: NWS, CONF_BATTERY_KWH: 61.44, CONF_EXPORT_CAP: 10000, CONF_MAX_AMPS: 275,
    CONF_VOLTS: 53,
}


def _forecast(day: date, peak: float) -> list[dict]:
    import math

    tz = dt_util.get_time_zone(TZ_NAME)
    out = []
    for i in range(96):
        t = datetime(day.year, day.month, day.day, tzinfo=tz) + timedelta(minutes=15 * i)
        h = t.hour + t.minute / 60
        w = peak * math.sin(math.pi * (h - 7.25) / 10.9) ** 1.3 if 7.25 < h < 18.15 else 0
        out.append({"datetime": t.isoformat(), "watts": round(w, 1)})
    return out


async def _prepare(hass: HomeAssistant, freezer, when: str, *, peak=16000, soc=60, gc="Disabled"):
    await hass.config.async_set_time_zone(TZ_NAME)
    hass.config.latitude, hass.config.longitude = 41.39, -72.52
    freezer.move_to(when)
    today = dt_util.now().date()
    days = [today, today + timedelta(days=1)]
    fc = [b for d in days for b in _forecast(d, peak)]
    hass.states.async_set(SOC, str(soc), {"unit_of_measurement": "%"})
    hass.states.async_set(GRID, "0", {"unit_of_measurement": "W"})
    hass.states.async_set(PV, "0", {"unit_of_measurement": "W"})
    hass.states.async_set(CHARGE, "1")
    for p in POINTS:
        hass.states.async_set(p, "35")
    hass.states.async_set(FORECASTS[0], "0", {"forecast": [dict(b, watts=b["watts"] * 0.7) for b in fc]})
    hass.states.async_set(FORECASTS[1], "0", {"forecast": [dict(b, watts=b["watts"] * 0.3) for b in fc]})
    hass.states.async_set(GC, gc, {"options": ["Enabled", "Disabled"]})
    hass.states.async_set(NWS, "0", {"Alerts": []})
    return CALLS


# Service mocks are registered after setup: loading the integration's own number/select
# platforms brings in the real services, which would replace mocks registered earlier.
CALLS: dict[str, list] = {}


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    await async_setup_component_quiet(hass)
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    CALLS["number"] = async_mock_service(hass, "number", "set_value")
    CALLS["select"] = async_mock_service(hass, "select", "select_option")
    return entry


async def async_setup_component_quiet(hass: HomeAssistant) -> None:
    """Load the number and select integrations first so the mocks below stick."""
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "number", {})
    assert await async_setup_component(hass, "select", {})
    await hass.async_block_till_done()


def _sets(calls, entity) -> list[float]:
    out = []
    for c in calls:
        ids = c.data["entity_id"]
        ids = ids if isinstance(ids, list) else [ids]
        if entity in ids:
            out.append(c.data.get("value", c.data.get("option")))
    return out


async def _switch(hass, entity, on: bool):
    await hass.services.async_call("switch", "turn_on" if on else "turn_off",
                                   {"entity_id": entity}, blocking=True)
    await hass.async_block_till_done()


# ---------------------------------------------------------------------------
async def test_config_flow(hass: HomeAssistant, freezer) -> None:
    await _prepare(hass, freezer, "2026-12-07 22:00:00-05:00")
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ENTRY_DATA)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "outage"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    again = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert again["type"] is FlowResultType.ABORT


async def test_config_flow_rejects_sensor_without_forecast(hass: HomeAssistant, freezer) -> None:
    await _prepare(hass, freezer, "2026-12-07 22:00:00-05:00")
    hass.states.async_set("sensor.not_a_forecast", "5")
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**ENTRY_DATA, CONF_FORECASTS: ["sensor.not_a_forecast"]}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_FORECASTS: "no_forecast_attribute"}


async def test_entities_created(hass: HomeAssistant, freezer) -> None:
    await _prepare(hass, freezer, "2026-12-07 22:00:00-05:00")
    await _setup(hass)
    for ent in (
        SW_AUTO, SW_STORM, SW_ADV,
        "number.solar_battery_manager_export_target",
        "number.solar_battery_manager_daytime_load_estimate",
        "number.solar_battery_manager_forecast_correction",
        "number.solar_battery_manager_overflow_safety_factor",
        "number.solar_battery_manager_backup_reserve",
        "button.solar_battery_manager_recalculate_floor",
        SENSOR_OVERFLOW,
        "sensor.solar_battery_manager_grid_power_2_min_average",
        "sensor.solar_battery_manager_charge_limit_changes_today",
        "sensor.solar_battery_manager_status",
        "binary_sensor.solar_battery_manager_storm_alert",
    ):
        assert hass.states.get(ent) is not None, ent
    assert hass.states.get(SW_AUTO).state == "off"          # starts off, like the package
    assert hass.states.get("number.solar_battery_manager_overflow_safety_factor").state == "2.0"


async def test_resume_plans_tomorrows_floor_at_night(hass: HomeAssistant, freezer) -> None:
    calls = await _prepare(hass, freezer, "2026-12-07 22:00:00-05:00", peak=18000)
    await _setup(hass)
    await _switch(hass, SW_AUTO, True)
    tomorrow = date(2026, 12, 8)
    fc = hass.states.get(FORECASTS[0]).attributes["forecast"], hass.states.get(FORECASTS[1]).attributes["forecast"]
    ov = overflow_kwh(list(fc), tomorrow, 11000, 1.0, dt_util.get_time_zone(TZ_NAME))
    expected = floor_pct(ov, 2.0, 61.44, 20)
    assert ov > 0 and expected < 100
    assert _sets(calls["number"], POINTS[0])[-1] == expected
    assert all(_sets(calls["number"], p)[-1] == expected for p in POINTS)
    assert _sets(calls["number"], CHARGE)[-1] == 1            # parked at night
    st = hass.states.get(SENSOR_OVERFLOW)
    assert float(st.state) == ov and st.attributes["floor"] == expected
    assert st.attributes["planned_for"] == "2026-12-08"


async def test_recalculate_button_and_small_overflow_holds(hass: HomeAssistant, freezer) -> None:
    calls = await _prepare(hass, freezer, "2026-12-07 22:00:00-05:00", peak=11500)
    await _setup(hass)
    await _switch(hass, SW_AUTO, True)
    await hass.services.async_call("button", "press",
                                   {"entity_id": "button.solar_battery_manager_recalculate_floor"}, blocking=True)
    await hass.async_block_till_done()
    assert _sets(calls["number"], POINTS[0])[-1] == 100       # tiny overflow: hold charge


async def test_missing_forecast_keeps_floor(hass: HomeAssistant, freezer) -> None:
    calls = await _prepare(hass, freezer, "2026-12-07 22:00:00-05:00")
    for f in FORECASTS:
        hass.states.async_set(f, "0", {"forecast": []})
    await _setup(hass)
    await _switch(hass, SW_AUTO, True)
    assert _sets(calls["number"], POINTS[0]) == []            # floor left alone


async def test_backup_mode_when_switched_off(hass: HomeAssistant, freezer) -> None:
    calls = await _prepare(hass, freezer, "2026-12-07 22:00:00-05:00")
    await _setup(hass)
    await _switch(hass, SW_AUTO, True)
    calls["number"].clear()
    await _switch(hass, SW_AUTO, False)
    assert _sets(calls["number"], POINTS[0]) == [100]
    assert _sets(calls["number"], CHARGE) == [275]


async def test_daytime_pinned_export_raises_charging(hass: HomeAssistant, freezer) -> None:
    calls = await _prepare(hass, freezer, "2026-12-07 12:00:00-05:00")
    await _setup(hass)
    await _switch(hass, SW_AUTO, True)
    calls["number"].clear()
    hass.states.async_set(GRID, "-10000")
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _sets(calls["number"], CHARGE)[:1] == [41]
    assert hass.states.get("sensor.solar_battery_manager_charge_limit_changes_today").state == "1"


async def test_daytime_quiet_inside_band(hass: HomeAssistant, freezer) -> None:
    calls = await _prepare(hass, freezer, "2026-12-07 12:00:00-05:00")
    await _setup(hass)
    await _switch(hass, SW_AUTO, True)
    calls["number"].clear()
    hass.states.async_set(GRID, "-9100")
    for _ in range(5):
        freezer.tick(timedelta(seconds=60))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert _sets(calls["number"], CHARGE) == []


async def test_storm_prep_manual_cycle(hass: HomeAssistant, freezer) -> None:
    calls = await _prepare(hass, freezer, "2026-12-07 20:00:00-05:00", soc=60)
    await _setup(hass)
    await _switch(hass, SW_AUTO, True)
    calls["number"].clear()
    await _switch(hass, SW_STORM, True)
    assert hass.states.get(SW_AUTO).state == "off"           # manager paused
    assert 100 in _sets(calls["number"], POINTS[0])
    assert _sets(calls["number"], CHARGE)[-1] == 275
    assert _sets(calls["select"], GC) == ["Enabled"]
    # The inverter reports it, the battery fills, the 5-minute check turns grid charging off
    hass.states.async_set(GC, "Enabled", {"options": ["Enabled", "Disabled"]})
    hass.states.async_set(SOC, "100")
    await hass.async_block_till_done()
    assert _sets(calls["select"], GC)[-1] == "Disabled"
    # Turning storm prep off resumes the manager
    hass.states.async_set(GC, "Disabled", {"options": ["Enabled", "Disabled"]})
    await _switch(hass, SW_STORM, False)
    assert hass.states.get(SW_AUTO).state == "on"
    assert _sets(calls["select"], GC)[-1] == "Disabled"


async def test_storm_check_retries_grid_charging(hass: HomeAssistant, freezer) -> None:
    calls = await _prepare(hass, freezer, "2026-12-07 20:00:00-05:00", soc=60)
    await _setup(hass)
    await _switch(hass, SW_STORM, True)
    first = len(_sets(calls["select"], GC))
    # The select never changes (the write didn't stick): the check keeps retrying
    for _ in range(2):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert len(_sets(calls["select"], GC)) >= first + 2


async def test_resume_refused_during_storm_prep(hass: HomeAssistant, freezer) -> None:
    await _prepare(hass, freezer, "2026-12-07 20:00:00-05:00")
    await _setup(hass)
    await _switch(hass, SW_STORM, True)
    await _switch(hass, SW_AUTO, True)
    assert hass.states.get(SW_AUTO).state == "off"


async def test_nws_alert_starts_and_ends_storm_prep(hass: HomeAssistant, freezer) -> None:
    calls = await _prepare(hass, freezer, "2026-12-07 20:00:00-05:00", soc=80)
    await _setup(hass)
    await _switch(hass, SW_AUTO, True)
    # A Wind Advisory is ignored until advisories are switched on
    hass.states.async_set(NWS, "1", {"Alerts": [{"Event": "Wind Advisory"}]})
    await hass.async_block_till_done()
    assert hass.states.get(SW_STORM).state == "off"
    hass.states.async_set(NWS, "1", {"Alerts": [{"Event": "High Wind Warning", "Headline": "x"}]})
    await hass.async_block_till_done()
    assert hass.states.get(SW_STORM).state == "on"
    assert hass.states.get(SW_STORM).attributes["started_by_alert"] is True
    assert hass.states.get("binary_sensor.solar_battery_manager_storm_alert").state == "on"
    assert _sets(calls["select"], GC)[-1] == "Enabled"
    # Alert clears; 3 hours later the 5-minute check ends storm prep
    hass.states.async_set(NWS, "0", {"Alerts": []})
    await hass.async_block_till_done()
    for _ in range(37):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert hass.states.get(SW_STORM).state == "off"
    assert hass.states.get(SW_AUTO).state == "on"


async def test_advisories_switch(hass: HomeAssistant, freezer) -> None:
    await _prepare(hass, freezer, "2026-12-07 20:00:00-05:00")
    await _setup(hass)
    await _switch(hass, SW_ADV, True)
    hass.states.async_set(NWS, "1", {"Alerts": [{"Event": "Wind Advisory"}]})
    await hass.async_block_till_done()
    assert hass.states.get(SW_STORM).state == "on"


async def test_watchdog_turns_stray_grid_charging_off(hass: HomeAssistant, freezer) -> None:
    calls = await _prepare(hass, freezer, "2026-12-07 20:00:00-05:00", gc="Enabled")
    await _setup(hass)
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert _sets(calls["select"], GC)[-1] == "Disabled"


async def test_unload(hass: HomeAssistant, freezer) -> None:
    await _prepare(hass, freezer, "2026-12-07 20:00:00-05:00")
    entry = await _setup(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_restart_restores_without_acting(hass: HomeAssistant, freezer) -> None:
    """After a restart the switches and settings come back as they were, and
    restoring the automation switch does not re-run backup/resume actions."""
    from homeassistant.core import State
    from pytest_homeassistant_custom_component.common import mock_restore_cache_with_extra_data

    await _prepare(hass, freezer, "2026-12-07 22:00:00-05:00")
    # One call: a second restore-cache helper call would replace the first
    mock_restore_cache_with_extra_data(
        hass,
        [
            (State(SW_AUTO, "on"), {}),
            (State(SW_ADV, "on"), {}),
            (
                State("number.solar_battery_manager_backup_reserve", "25"),
                {"native_value": 25, "native_min_value": 10, "native_max_value": 80,
                 "native_step": 5, "native_unit_of_measurement": "%"},
            ),
        ],
    )
    await _setup(hass)
    assert hass.states.get(SW_AUTO).state == "on"
    assert hass.states.get(SW_ADV).state == "on"
    assert hass.states.get("number.solar_battery_manager_backup_reserve").state == "25.0"
    assert CALLS["number"] == []
