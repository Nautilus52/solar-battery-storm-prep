# Solar Battery Manager

A Home Assistant integration that runs a home battery around a utility **export limit**:

- **Overnight**, it works out from the [Helios Forecast](https://github.com/ReikanYsora/Helios-Forecast) curve how much solar will spill over the export limit tomorrow, and lets the battery discharge just far enough to make room for it.
  If the battery sits idle above its floor for 15 minutes while the grid runs the house, it switches the inverter's timer off and on again (once a night) and tells you. Pick the timer switch under **Configure → Inverter, battery and forecast**, and *Battery power* under **Outage mode**.
- **During the day**, it steers the inverter's charge current so the battery only soaks up what would otherwise be clipped. Everything else is exported.
- **Storm prep**: before outage-prone weather (started by hand, or by an [NWS Alerts](https://github.com/finity69x2/nws_alerts) warning), it charges the battery to 100% from the grid and holds it full until the weather passes.

- **Outage mode**: while the grid is down, it keeps the battery charging at full rate, pauses the automations you pick, and holds back loads so the house stays under the inverter's limit.

It was built for a **Sol-Ark 15K-2P** with **Pytes V5°** batteries through **Solar Assistant**. It works with any inverter that exposes the same kinds of Home Assistant entities: a max charge current number, time-of-use capacity-point numbers, and a grid-charge select.

## Requirements

- Home Assistant 2025.6 or newer, with [HACS](https://hacs.xyz)
- Inverter entities (Solar Assistant provides these for a Sol-Ark):
  - battery state of charge (`sensor`, %)
  - grid power (`sensor`, W: **positive when importing, negative when exporting**)
  - total solar power (`sensor`, W)
  - max charge current (`number`, A)
  - the time-of-use capacity points (`number`, %): all of them, since they are always set together
  - grid charge Enabled/Disabled (`select`), needed for storm prep to charge from the grid
- [Helios Forecast](https://github.com/ReikanYsora/Helios-Forecast): each array's **Power now** sensor, which carries the 15-minute forecast in its `forecast` attribute
- Optional: [NWS Alerts](https://github.com/finity69x2/nws_alerts) (US only), to start storm prep automatically

## Installation (HACS)

1. In Home Assistant, open **HACS → ⋮ → Custom repositories**.
2. Add `https://github.com/Nautilus52/solar-battery-storm-prep` with type **Integration**.
3. Find **Solar Battery Manager** in HACS, select **Download**, then restart Home Assistant.
4. Go to **Settings → Devices & services → Add integration → Solar Battery Manager**.

## Setup

The setup dialog asks for the entities listed above, plus:

| Field | Default | Meaning |
|---|---|---|
| Battery capacity | 61.44 kWh | Usable capacity |
| Export limit | 10,000 W | The utility export limit set on the inverter |
| Maximum charge current | 275 A | Highest charge current the integration may set |
| Nominal battery voltage | 53 V | Converts watts to amps |

If your entities use the original installation's names, they are pre-filled. You can change any of them later under **Configure** on the integration.

**The Battery automation switch starts off.** Check the settings below, then turn it on.

## Entities

All entities sit under one device, **Solar Battery Manager**.

| Entity | What it does |
|---|---|
| `switch.solar_battery_manager_battery_automation` | **On:** automatic management. **Off:** backup mode, which holds the battery full and fills it from solar at full rate. |
| `switch.solar_battery_manager_storm_prep` | Charge to 100% from the grid and hold it full. Attribute `started_by_alert`. |
| `switch.solar_battery_manager_storm_prep_on_advisories` | Also start storm prep on Wind and Winter Weather Advisories |
| `number.solar_battery_manager_export_target` | Export to aim for, kept below the export limit (default 9,000 W) |
| `number.solar_battery_manager_daytime_load_estimate` | House load assumed when planning (default 2,000 W) |
| `number.solar_battery_manager_forecast_correction` | Multiplies the Helios forecast (default 1.00) |
| `number.solar_battery_manager_overflow_safety_factor` | Room made overnight = forecast overflow × this (default 2.0) |
| `number.solar_battery_manager_backup_reserve` | The discharge floor never goes below this (default 20%) |
| `number.solar_battery_manager_outage_warning_power` | Outage: warn when the battery supplies more than this (default 8,000 W) |
| `number.solar_battery_manager_outage_battery_power_limit` | Outage: back the heat off above this battery power (default 10,000 W) |
| `number.solar_battery_manager_outage_load_limit` | Outage: back the heat off above this house load (default 13,500 W) |
| `number.solar_battery_manager_outage_heat_step` | Outage: how far above room temperature the heat may be set (default 2°) |
| `number.solar_battery_manager_outage_low_battery` | Outage: turn the low-battery switches off below this (default 50%) |
| `switch.solar_battery_manager_outage_test` | Simulate an outage with the grid up |
| `binary_sensor.solar_battery_manager_outage_mode` | On during an outage, until the grid has been back for 10 minutes. Attributes: `started_at`, `paused_automations` |
| `button.solar_battery_manager_recalculate_floor` | Re-plan the floor now |
| `sensor.solar_battery_manager_overflow_forecast` | Planned overflow (kWh). Attributes: `floor`, `planned_for`, `last_calculated` |
| `sensor.solar_battery_manager_status` | Plain-language status: *Exporting*, *Soaking up overflow*, *Running on battery*, *Storm prep: charging from grid*, and so on |
| `sensor.solar_battery_manager_grid_power_2_min_average` | The averaged grid power the daytime control reacts to |
| `sensor.solar_battery_manager_charge_limit_changes_today` | How often the charge limit was changed today (typically 40–80 on a sunny day) |
| `binary_sensor.solar_battery_manager_storm_alert` | On while a matching NWS alert is active. Attributes: `alerts`, `nws_alert_count` |

## How it works

**Nightly plan.** It runs at sunset, at 23:00, when you press **Recalculate floor**, and when you turn the automation back on.
1. It adds up the next solar day's 15-minute forecast above *export target + daytime load*. Before noon the next solar day is today; after noon it's tomorrow.
2. It multiplies that by the safety factor and sets every capacity point to the floor that leaves that much room.
3. The floor never goes below the backup reserve. Under 3 kWh of room, it holds at 100%.
4. On the scheduled runs, and on any run after dark, it also parks the charge current at 1 A.
5. If the forecast can't be read, it leaves the floor alone and tells you.

**Daytime control.** It checks every minute while the sun is up.
- **Averaged export.** It works from a 2-minute average, and leaves the charge current alone between target − 800 W and target + 500 W.
- **Above that band,** it raises charging. If export sits **pinned at the limit for 30 seconds**, it steps up immediately, by at least 40 A.
- **Below the band,** it lowers charging, but only if the live reading is low too. That way a cloud that has just passed doesn't trigger a cut.
- **Passing clouds.** When solar is well below what Helios expected for that moment, it waits up to 10 minutes before cutting.
- **Pacing.** Otherwise it changes the setting at most once every 2 minutes.

**Storm prep.** When switched on, it pauses the daytime and nightly control and sets the floor to 100%. Every 5 minutes, and whenever Home Assistant starts, it then corrects anything that isn't as it should be:
- **Below 98%,** grid charging goes on at full rate. It retries until the inverter accepts it.
- **At 100%,** grid charging goes off and the battery holds full.
- **It ends** 3 hours after the alert that started it clears, or after 48 hours either way. Those times are saved, so they survive restarts.
- **It tells you** if the inverter won't accept grid charging, or accepts it but the battery isn't charging.
- **Outside storm prep,** grid charging is never allowed to stay on.

- **When it ends,** the battery manager goes back to on or off, whichever it was before.

Turning **Battery automation** back on while storm prep is running is refused; turn storm prep off instead.

**Outage mode.** Optional; set it up in the second step of the setup dialog, or later under **Configure → Outage mode**. It starts when grid voltage has been below 50 V for 10 seconds and ends when it has been above 200 V for 10 minutes without a break. What it changed is saved, so it is put back even if Home Assistant restarts mid-outage. While it lasts:
- **Battery:** the nightly plan, daytime control and storm prep wait, and the charge current is held at the maximum. (Otherwise zero export would cut charging to 1 A.)
- **Automations to pause** are turned off. Afterwards only the ones that were on are turned back on.
- **Thermostats:** the heat can be raised only a step above room temperature at a time. If backup heat starts, or the load stays over a limit for 5 seconds, the heat is set below room temperature and stays there until someone raises it.
- **Humidifier** is held at its lowest setting.
- **Car charging** runs only when the battery is at least 97%, the sun is well up and the load is low.
- **Low-battery switches** go off below the low-battery setting and come back on 30% above it.

It can only act as fast as the readings arrive, and only while Home Assistant is running, so it is not a substitute for blocking electric backup heat with a relay or breaker. After an outage the battery manager resumes its normal plan, which only charges from overflow; turn on **Storm prep** to refill the battery from the grid. If you remove the integration during an outage, turn the paused automations back on yourself.

## Extras

The `extras/` folder holds files HACS can't install:

- `dashboard.yaml`: the complete Solar dashboard (Helios card first). It needs [apexcharts-card](https://github.com/RomRider/apexcharts-card) and the Helios card. Paste it into a dashboard's raw configuration editor, or load it as a file-based dashboard.
- `scorecard_package.yaml`: the daily scorecard, as a YAML package. Its sensor names are unchanged from before, so its history carries over.
- `helios_fresh_start_package.yaml`: per-array energy counters that give Helios Forecast a clean learning history.

## Migrating from the YAML packages

1. **Note your current settings:** export target, daytime load estimate, forecast correction, safety factor and backup reserve.
2. **Move `solar_battery_manager_package.yaml` and `solar_storm_prep_package.yaml` out of `packages/`,** and keep them for rollback. Running them alongside the integration would make the two fight over the inverter.
3. **Replace the scorecard package** with `extras/scorecard_package.yaml`. Leave the Helios fresh-start package as it is.
4. **Restart,** install the integration (see above), then set your settings on the new number entities.
5. **Replace your dashboard** with `extras/dashboard.yaml`.
6. **Turn on Battery automation.** It recalculates the floor straight away.

**Rollback:** remove the integration, put the two packages back, restore the previous dashboard and scorecard, and restart.

## Development

```bash
pip install pytest-homeassistant-custom-component
python -m pytest
```

The decision rules live in `custom_components/solar_battery_manager/logic.py`, which has no Home Assistant imports, so they can be tested with plain numbers. `tests/test_integration.py` runs the whole integration inside a test Home Assistant instance.
