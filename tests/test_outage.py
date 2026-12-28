"""Outage mode, end to end."""

from __future__ import annotations

from datetime import timedelta

from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component

from custom_components.solar_battery_manager.const import DOMAIN
from custom_components.solar_battery_manager.outage_logic import GridWatch, car_charging, heat_cap, shed_target

from .test_integration import CHARGE, ENTRY_DATA, GC, GRID, SOC, SW_AUTO, SW_STORM, _prepare

VOLT, LOAD, BATT, AUX = "sensor.volts", "sensor.load", "sensor.batt", "sensor.aux"
ZONE1, ZONE2, HUM = "climate.up", "climate.down", "humidifier.house"
CAR, FAN, FAN2 = "switch.car", "switch.fan", "switch.fan2"
AUTO_ON, AUTO_OFF = "automation.was_on", "automation.was_off"
MODE, TEST = "binary_sensor.solar_battery_manager_outage_mode", "switch.solar_battery_manager_outage_test"
OUTAGE = {
    "grid_voltage_entity": VOLT, "load_power_entity": LOAD, "battery_power_entity": BATT,
    "outage_pause_automations": [AUTO_ON, AUTO_OFF], "outage_thermostats": [ZONE1, ZONE2],
    "outage_aux_power_entities": [AUX], "outage_humidifier": HUM, "outage_car_charger": CAR,
    "outage_low_battery_switches": [FAN, FAN2], "outage_notify_script": "script.tell",
}


class House:
    """Fake devices that do what they are told, and a log of what they were told."""

    def __init__(self, hass, freezer) -> None:
        self.hass, self.freezer, self.log, self.notes = hass, freezer, [], []

    def state(self, e):
        return self.hass.states.get(e).state

    def attr(self, e, k="temperature"):
        return self.hass.states.get(e).attributes.get(k)

    async def set(self, e, v, **attrs):
        old = self.hass.states.get(e)
        self.hass.states.async_set(e, str(v), {**(old.attributes if old else {}), **attrs})
        await self.hass.async_block_till_done()

    async def wait(self, seconds):
        while seconds > 0:
            step = min(seconds, 5)
            self.freezer.tick(timedelta(seconds=step))
            async_fire_time_changed(self.hass)
            await self.hass.async_block_till_done()
            seconds -= step

    def install(self):
        async def handle(call):
            ids = call.data["entity_id"]
            for e in [ids] if isinstance(ids, str) else ids:
                data = {k: v for k, v in call.data.items() if k != "entity_id"}
                self.log.append((call.domain, call.service, e, data))
                if call.domain == "script":
                    self.notes.append(data["variables"]["title"])
                    continue
                old = self.hass.states.get(e)
                if call.service in ("turn_on", "turn_off"):
                    self.hass.states.async_set(e, call.service[5:], old.attributes)
                elif call.service in ("set_temperature", "set_humidity"):
                    self.hass.states.async_set(e, old.state, {**old.attributes, **data})
                else:
                    self.hass.states.async_set(e, str(data.get("value", data.get("option"))), old.attributes)

        for domain, service in (
            ("number", "set_value"), ("select", "select_option"), ("climate", "set_temperature"),
            ("humidifier", "set_humidity"), ("automation", "turn_on"), ("automation", "turn_off"),
            ("script", "turn_on"),
        ):
            self.hass.services.async_register(domain, service, handle)
        real = self.hass.data["entity_components"]["switch"]

        async def switch(call):
            ids = call.data["entity_id"]
            e = ids if isinstance(ids, str) else ids[0]
            if ent := real.get_entity(e):
                await getattr(ent, f"async_{call.service}")()
            else:
                await handle(call)

        for service in ("turn_on", "turn_off"):
            self.hass.services.async_register("switch", service, switch)

    async def switch(self, e, on):
        await self.hass.services.async_call("switch", "turn_on" if on else "turn_off", {"entity_id": e}, blocking=True)
        await self.hass.async_block_till_done()


async def _start(hass, freezer, *, when="2026-12-07 12:00:00-05:00", data=None, soc=85):
    await _prepare(hass, freezer, when, soc=soc)
    for d in ("number", "select", "switch"):
        assert await async_setup_component(hass, d, {})
    h = House(hass, freezer)
    for e, v, a in (
        (VOLT, 243, {}), (LOAD, 1500, {}), (BATT, 0, {}), (AUX, 0, {}),
        (ZONE1, "heat", {"temperature": 68, "current_temperature": 67}),
        (ZONE2, "heat_cool", {"target_temp_low": 68, "target_temp_high": 76, "current_temperature": 67}),
        (HUM, "on", {"humidity": 35, "min_humidity": 15}),
        (CAR, "on", {}), (FAN, "on", {}), (FAN2, "off", {}), (AUTO_ON, "on", {}), (AUTO_OFF, "off", {}),
        ("sun.sun", "above_horizon", {"elevation": 25}),
    ):
        await h.set(e, v, **a)
    entry = MockConfigEntry(domain=DOMAIN, data={**ENTRY_DATA, **OUTAGE, **(data or {})}, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    h.install()
    h.entry = entry
    await hass.config.async_update(unit_system="us_customary")
    return h


async def _outage(h):
    await h.set(VOLT, 0)
    await h.wait(25)
    assert h.state(MODE) == "on"


async def test_starts_and_restores_only_what_was_on(hass, freezer):
    h = await _start(hass, freezer)
    await h.switch(SW_AUTO, True)
    assert float(h.state(CHARGE)) == 1
    await _outage(h)
    assert float(h.state(CHARGE)) == 275
    assert h.state(AUTO_ON) == "off" and h.state(CAR) == "off" and h.attr(HUM, "humidity") == 15
    assert h.attr(MODE, "paused_automations") == [AUTO_ON]
    await h.set(VOLT, 243)
    await h.wait(590)
    assert h.state(MODE) == "on"
    await h.wait(30)
    assert h.state(MODE) == "off"
    assert h.state(AUTO_ON) == "on" and h.state(AUTO_OFF) == "off"
    assert h.state(CAR) == "on" and h.attr(HUM, "humidity") == 35
    assert h.notes == ["Outage mode on", "Outage mode off"]


async def test_blips_and_missing_readings_do_nothing(hass, freezer):
    h = await _start(hass, freezer)
    await h.set(VOLT, 0)
    await h.wait(5)
    await h.set(VOLT, 243)
    await h.wait(60)
    await h.set(VOLT, "unavailable")
    await h.wait(120)
    assert h.state(MODE) == "off" and h.log == []


async def test_short_grid_return_does_not_end_it(hass, freezer):
    h = await _start(hass, freezer)
    await _outage(h)
    await h.set(VOLT, 243)
    await h.wait(400)
    await h.set(VOLT, 0)
    await h.wait(20)
    await h.set(VOLT, 243)
    await h.wait(400)
    assert h.state(MODE) == "on"


async def test_manager_never_cuts_charging_in_an_outage(hass, freezer):
    """The original problem: zero export drove the charge current to 1 A."""
    h = await _start(hass, freezer, when="2026-12-07 15:30:00-05:00")
    await h.switch(SW_AUTO, True)
    await _outage(h)
    h.log.clear()
    for _ in range(60):                                      # past sunset
        await h.wait(5)
        freezer.tick(timedelta(minutes=2))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    await h.switch(SW_AUTO, False)
    await h.switch(SW_AUTO, True)
    assert [x for x in h.log if x[2] == CHARGE and float(x[3]["value"]) != 275] == []
    assert float(h.state(CHARGE)) == 275 and h.state(SW_AUTO) == "on"


async def test_missing_grid_reading_does_not_cut_charging(hass, freezer):
    h = await _start(hass, freezer, data={"grid_voltage_entity": None})
    await h.switch(SW_AUTO, True)
    await h.set(CHARGE, 200)
    await h.set(GRID, "unavailable")
    await h.wait(1200)
    assert float(h.state(CHARGE)) == 200


async def test_storm_prep_ending_mid_outage(hass, freezer):
    h = await _start(hass, freezer)
    await h.switch(SW_AUTO, True)
    await _outage(h)
    await h.switch(SW_STORM, True)
    assert h.state(GC) == "Disabled"                         # no grid to charge from
    await h.switch(SW_STORM, False)
    await h.wait(120)
    assert h.state(SW_AUTO) == "on" and float(h.state(CHARGE)) == 275


async def test_storm_prep_recharges_once_the_grid_is_back(hass, freezer):
    h = await _start(hass, freezer, soc=60)
    await _outage(h)
    await h.switch(SW_STORM, True)
    await h.set(VOLT, 243)
    await h.wait(630)
    assert h.state(MODE) == "off" and h.state(GC) == "Enabled"


async def test_storm_prep_leaves_a_stopped_manager_stopped(hass, freezer):
    h = await _start(hass, freezer)
    await h.switch(SW_STORM, True)
    await h.switch(SW_STORM, False)
    assert h.state(SW_AUTO) == "off"


async def test_heat_limits(hass, freezer):
    h = await _start(hass, freezer)
    await h.set(ZONE1, "heat", temperature=74)
    await _outage(h)
    assert h.attr(ZONE1) == 69                               # capped at the start
    await h.set(ZONE1, "heat", temperature=72)
    assert h.attr(ZONE1) == 69
    await h.set(ZONE2, "heat_cool", target_temp_low=75)
    assert h.attr(ZONE2, "target_temp_low") == 69 and h.attr(ZONE2, "target_temp_high") == 76
    await h.set(ZONE1, "heat", temperature=62)
    assert h.attr(ZONE1) == 62                               # lowering is always fine


async def test_heat_mode_with_two_setpoints(hass, freezer):
    """Thermostats that keep a heating and a cooling setpoint in plain heat mode."""
    h = await _start(hass, freezer)
    await h.set(ZONE1, "heat", temperature=None, target_temp_low=74, target_temp_high=78)
    await _outage(h)
    assert (h.attr(ZONE1, "target_temp_low"), h.attr(ZONE1, "target_temp_high")) == (69, 78)
    await h.set(ZONE1, "heat", target_temp_low=73)
    assert h.attr(ZONE1, "target_temp_low") == 69
    await h.set(AUX, 4800)
    assert (h.attr(ZONE1, "target_temp_low"), h.attr(ZONE1, "target_temp_high")) == (65, 78)


async def test_aux_heat_already_running_when_the_grid_fails(hass, freezer):
    h = await _start(hass, freezer)
    await h.set(AUX, 4800)
    await _outage(h)
    assert h.attr(ZONE1) == 65 and h.attr(ZONE2, "target_temp_low") == 65
    assert "Heat turned down to prevent an overload" in h.notes


async def test_overload_and_warning(hass, freezer):
    h = await _start(hass, freezer)
    await _outage(h)
    await h.set(BATT, -8500)
    await h.wait(15)
    assert "High load on battery" in h.notes and h.attr(ZONE1) == 68
    await h.set(BATT, -10500)
    await h.set(BATT, -500)                                  # a short surge
    await h.wait(20)
    assert h.attr(ZONE1) == 68
    await h.set(ZONE1, "heat", temperature=60)
    await h.set(BATT, -10500)
    await h.wait(10)
    assert h.attr(ZONE1) == 60 and h.attr(ZONE2, "target_temp_low") == 65


async def test_car_and_low_battery(hass, freezer):
    h = await _start(hass, freezer, soc=99)
    await _outage(h)
    assert h.state(CAR) == "off"
    await h.wait(310)
    assert h.state(CAR) == "on"                              # spare solar
    await h.set(LOAD, 9500)
    await h.wait(310)
    assert h.state(CAR) == "off"
    await h.set(SOC, "unavailable")
    await h.wait(20)
    assert h.state(FAN) == "on"                              # no reading is not "empty"
    await h.set(SOC, 49)
    await h.wait(20)
    assert h.state(FAN) == "off"
    await h.set(SOC, 81)
    await h.wait(20)
    assert h.state(FAN) == "on" and h.state(FAN2) == "off"


async def test_reload_mid_outage_keeps_what_to_restore(hass, freezer):
    h = await _start(hass, freezer)
    await _outage(h)
    assert await hass.config_entries.async_reload(h.entry.entry_id)
    await hass.async_block_till_done()
    h.install()
    assert h.state(MODE) == "on" and h.attr(MODE, "paused_automations") == [AUTO_ON]
    await h.set(VOLT, 243)
    await h.wait(630)
    assert h.state(MODE) == "off" and h.state(AUTO_ON) == "on" and h.attr(HUM, "humidity") == 35


async def test_test_switch(hass, freezer):
    h = await _start(hass, freezer)
    await h.wait(700)
    await h.switch(TEST, True)
    await h.wait(30)
    assert h.state(MODE) == "on" and h.state(AUTO_ON) == "off"
    await h.switch(TEST, False)
    assert h.state(MODE) == "off" and h.state(AUTO_ON) == "on"


async def test_options_flow_keeps_both_halves(hass, freezer):
    h = await _start(hass, freezer)
    flow = hass.config_entries.options
    r = await flow.async_init(h.entry.entry_id)
    assert r["type"] is FlowResultType.MENU
    r = await flow.async_configure(r["flow_id"], {"next_step_id": "outage"})
    r = await flow.async_configure(r["flow_id"], {"grid_voltage_entity": VOLT})
    assert r["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    outage = h.entry.runtime_data.outage
    assert outage.voltage_entity == VOLT and outage.car_charger is None and outage.thermostats == []
    r = await flow.async_init(h.entry.entry_id)
    r = await flow.async_configure(r["flow_id"], {"next_step_id": "battery"})
    r = await flow.async_configure(r["flow_id"], {**ENTRY_DATA, "max_amps": 200})
    assert r["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    m = h.entry.runtime_data
    assert m.max_amps == 200 and m.outage.voltage_entity == VOLT and m.outage.car_charger is None


def test_rules():
    w = GridWatch()
    w.update(0, 0)
    assert not w.is_down(9) and w.is_down(10)
    w.update(11, None)
    assert not w.is_down(30)
    assert heat_cap(64, None, 2) == 66 and heat_cap(None, 68, 2) == 70 and heat_cap(None, None, 2) is None
    assert shed_target(67, 69, 2, 58) == 65 and shed_target(57, 68, 2, 58) == 58 and shed_target(67, 55, 2, 58) == 55
    ok = {"soc": 99, "battery_w": 0, "load_w": 3000, "sun_elevation": 20}
    assert car_charging(is_on=False, **ok) is True and car_charging(is_on=True, **ok) is None
    assert car_charging(is_on=True, **{**ok, "soc": None}) is False
