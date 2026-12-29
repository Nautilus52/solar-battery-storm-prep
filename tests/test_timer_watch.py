"""The battery should run the house at night. If the inverter ignores its timer, reset it."""

from datetime import timedelta

from pytest_homeassistant_custom_component.common import async_fire_time_changed

from .test_integration import GRID, SOC, SW_AUTO, SW_STORM
from .test_outage import BATT, VOLT, _start

TIMER = "switch.use_timer"


async def _night(hass, freezer):
    h = await _start(hass, freezer, when="2026-12-07 20:00:00-05:00", soc=99, data={"timer_entity": TIMER})
    await h.set(TIMER, "on")
    await h.switch(SW_AUTO, True)
    await h.set(GRID, 1400)
    h.log.clear()
    h.notes.clear()
    return h


async def _minutes(h, n):
    for _ in range(n):
        h.freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(h.hass)
        await h.hass.async_block_till_done()


def _timer_calls(h):
    return [x[1] for x in h.log if x[2] == TIMER]


async def test_resets_once_then_gives_up(hass, freezer):
    h = await _night(hass, freezer)
    await _minutes(h, 13)
    assert _timer_calls(h) == []
    await _minutes(h, 8)
    assert _timer_calls(h) == ["turn_off", "turn_on"] and h.state(TIMER) == "on"
    assert h.notes == ["Inverter timer was reset"]
    await _minutes(h, 120)                                   # still idle: told once, not reset again
    assert _timer_calls(h) == ["turn_off", "turn_on"]
    assert h.notes == ["Inverter timer was reset", "Battery still isn't discharging"]


async def test_quiet_when_it_works_or_should_not_discharge(hass, freezer):
    h = await _night(hass, freezer)
    await h.set(BATT, -1400)
    await h.set(GRID, 20)
    await _minutes(h, 40)
    await h.set(BATT, 0)
    await h.set(GRID, 1400)
    await h.set(SOC, h.entry.runtime_data.planned_floor)     # at the floor
    await _minutes(h, 40)
    await h.set(SOC, "unavailable")
    await _minutes(h, 40)
    await h.set(SOC, 99)
    await h.switch(SW_AUTO, False)
    await _minutes(h, 40)
    await h.switch(SW_STORM, True)
    await _minutes(h, 40)
    assert _timer_calls(h) == [] and h.notes == []


async def test_not_in_an_outage_or_by_day(hass, freezer):
    h = await _night(hass, freezer)
    await h.set(VOLT, 0)
    await _minutes(h, 40)
    assert _timer_calls(h) == []
    await h.set(VOLT, 243)
    freezer.move_to("2026-12-08 12:00:00-05:00")
    await _minutes(h, 40)
    assert _timer_calls(h) == []


async def test_restart_never_leaves_the_timer_off(hass, freezer):
    h = await _night(hass, freezer)
    while h.state(TIMER) == "on":
        await _minutes(h, 1)
    assert await hass.config_entries.async_reload(h.entry.entry_id)
    await hass.async_block_till_done()
    h.install()
    await _minutes(h, 3)
    assert h.state(TIMER) == "on"


async def test_timer_switched_off_by_the_user_is_left_off(hass, freezer):
    h = await _night(hass, freezer)
    await h.set(TIMER, "off")
    await _minutes(h, 60)
    assert _timer_calls(h) == [] and h.notes == ["Battery isn't discharging"]
