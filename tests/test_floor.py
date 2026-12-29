"""The discharge floor must reach every time slot, not just the first."""

from datetime import timedelta

from pytest_homeassistant_custom_component.common import async_fire_time_changed

from .test_integration import POINTS, SW_AUTO, _prepare, _setup, _switch


async def _wait(hass, freezer, minutes):
    for _ in range(minutes):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


def _install(hass, lose):
    async def handle(call):
        ids = call.data["entity_id"]
        for e in [ids] if isinstance(ids, str) else ids:
            if e in lose and lose[e] > 0:
                lose[e] -= 1                                 # command never arrives
                continue
            hass.states.async_set(e, str(call.data["value"]))

    hass.services.async_register("number", "set_value", handle)


def _floors(hass):
    return [float(hass.states.get(p).state) for p in POINTS]


async def test_slots_left_behind_are_corrected(hass, freezer):
    await _prepare(hass, freezer, "2026-12-07 22:50:00-05:00")
    entry = await _setup(hass)
    _install(hass, {})
    await _switch(hass, SW_AUTO, True)
    floor = entry.runtime_data.planned_floor
    assert floor < 100 and set(_floors(hass)) == {floor}
    hass.states.async_set(POINTS[-1], "100")                 # first slot right, last one not
    await entry.runtime_data.async_recalculate("button")
    await hass.async_block_till_done()
    assert set(_floors(hass)) == {floor}


async def test_lost_write_is_sent_again(hass, freezer):
    await _prepare(hass, freezer, "2026-12-07 20:00:00-05:00")
    entry = await _setup(hass)
    _install(hass, {POINTS[-1]: 1})
    await _switch(hass, SW_AUTO, True)
    floor = entry.runtime_data.planned_floor
    assert _floors(hass)[-1] != floor
    await _wait(hass, freezer, 11)
    assert set(_floors(hass)) == {floor}
    await _wait(hass, freezer, 40)
    hass.states.async_set(POINTS[0], "60")                   # later changes are the user's
    await _wait(hass, freezer, 15)
    assert _floors(hass)[0] == 60
