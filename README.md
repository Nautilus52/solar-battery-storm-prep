# Solar Battery Manager

A Home Assistant integration that runs a home battery around a utility **export limit**:

- **Overnight**, it works out from the [Helios Forecast](https://github.com/ReikanYsora/Helios-Forecast) curve how much solar will spill over the export limit tomorrow, and lets the battery discharge just far enough to make room for it.
- **During the day**, it steers the inverter's charge current so the battery only soaks up what would otherwise be clipped. Everything else is exported.
- **Storm prep**: before outage-prone weather (started by hand, or by an [NWS Alerts](https://github.com/finity69x2/nws_alerts) warning), it charges the battery to 100% from the grid and holds it full until the weather passes.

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

Turning **Battery automation** back on while storm prep is running is refused; turn storm prep off instead.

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
