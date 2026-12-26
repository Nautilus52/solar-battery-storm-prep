"""Constants for Solar Battery Manager."""

from __future__ import annotations

DOMAIN = "solar_battery_manager"
NAME = "Solar Battery Manager"

# ---- Config entry keys (entities picked in the setup dialog) -----------------
CONF_SOC = "soc_entity"
CONF_GRID_POWER = "grid_power_entity"
CONF_PV_POWER = "pv_power_entity"
CONF_CHARGE_CURRENT = "charge_current_entity"
CONF_CAPACITY_POINTS = "capacity_point_entities"
CONF_FORECASTS = "forecast_entities"
CONF_GRID_CHARGE = "grid_charge_entity"
CONF_NWS = "nws_alerts_entity"

# ---- Config entry keys (system numbers) ----------------------------------------
CONF_BATTERY_KWH = "battery_kwh"
CONF_EXPORT_CAP = "export_cap_w"
CONF_MAX_AMPS = "max_amps"
CONF_VOLTS = "battery_volts"

DEFAULT_BATTERY_KWH = 61.44
DEFAULT_EXPORT_CAP = 10000
DEFAULT_MAX_AMPS = 275
DEFAULT_VOLTS = 53

# ---- Settings exposed as number entities (key: name, min, max, step, unit, default, icon)
SETTING_EXPORT_TARGET = "export_target"
SETTING_LOAD_ESTIMATE = "daytime_load_estimate"
SETTING_CORRECTION = "forecast_correction"
SETTING_SAFETY_FACTOR = "overflow_safety_factor"
SETTING_RESERVE = "backup_reserve"

SETTINGS: dict[str, dict] = {
    SETTING_EXPORT_TARGET: {
        "name": "Export target", "min": 1000, "max": 20000, "step": 100,
        "unit": "W", "default": 9000, "icon": "mdi:transmission-tower-export",
    },
    SETTING_LOAD_ESTIMATE: {
        "name": "Daytime load estimate", "min": 0, "max": 8000, "step": 250,
        "unit": "W", "default": 2000, "icon": "mdi:home-lightning-bolt",
    },
    SETTING_CORRECTION: {
        "name": "Forecast correction", "min": 0.5, "max": 2, "step": 0.05,
        "unit": None, "default": 1.0, "icon": "mdi:tune-variant",
    },
    SETTING_SAFETY_FACTOR: {
        "name": "Overflow safety factor", "min": 1, "max": 3, "step": 0.1,
        "unit": None, "default": 2.0, "icon": "mdi:arrow-expand-vertical",
    },
    SETTING_RESERVE: {
        "name": "Backup reserve", "min": 10, "max": 80, "step": 5,
        "unit": "%", "default": 20, "icon": "mdi:battery-lock",
    },
}

# ---- Fixed tunables (same values as the YAML packages) --------------------------
MIN_HEADROOM_KWH = 3.0          # below this much room, don't cycle (hold 100%)
CAP_DETECT_W = 9500             # export at/above this = pinned at the cap
UP_BAND_W = 500                 # raise charging once avg export is this far above target
DOWN_BAND_W = 800               # lower charging once avg export is this far below target
AIM_BELOW_W = 0                 # after a change, aim avg export this far below target
PINNED_STEP_A = 40              # minimum step up while export is pinned at the cap
MIN_CHANGE_A = 10               # skip charge-current writes smaller than this
MIN_WRITE_GAP_S = 120           # at most one write per 2 min (unless pinned at the cap)
CLOUD_HOLD_S = 600              # during a passing cloud, wait up to 10 min before cutting
CLOUD_RATIO = 0.75              # solar below 75% of the forecast for right now = cloud
MIN_AMPS = 1
PINNED_CONFIRM_S = 30           # export must stay at the cap this long to count as pinned
AVERAGE_WINDOW_S = 120          # grid power is averaged over 2 minutes

STORM_RESTART_BELOW_PCT = 98    # resume grid charging if the battery sags below this
STORM_FULL_PCT = 99.9
STORM_ALERT_CLEAR_H = 3         # end alert-started storm prep this long after alerts clear
STORM_MAX_H = 48                # safety net
STORM_WARN_NOT_ENABLED_S = 600  # warn if grid charging won't switch on after 10 min
STORM_WARN_NOT_CHARGING_MIN = 30
WATCHDOG_GRACE_MIN = 2          # grid charging left on outside storm prep for this long -> off

DAYTIME_INTERVAL_S = 60
STORM_CHECK_INTERVAL_S = 300

# NWS alert names that start storm prep
WATCH_ALERTS = [
    "High Wind Watch", "High Wind Warning", "Extreme Wind Warning",
    "Winter Storm Watch", "Winter Storm Warning", "Ice Storm Warning",
    "Blizzard Warning", "Severe Thunderstorm Watch", "Severe Thunderstorm Warning",
    "Tornado Watch", "Tornado Warning", "Tropical Storm Watch",
    "Tropical Storm Warning", "Hurricane Watch", "Hurricane Warning",
]
ADVISORY_ALERTS = ["Wind Advisory", "Winter Weather Advisory", "Freezing Rain Advisory"]

# Suggested entities for the setup dialog (the original installation's names)
SUGGESTED = {
    CONF_SOC: "sensor.mechanical_room_pytes_v5_battery_bank_battery_state_of_charge",
    CONF_GRID_POWER: "sensor.mechanical_room_sol_ark_15k_2p_grid_power",
    CONF_PV_POWER: "sensor.mechanical_room_sol_ark_15k_2p_combined_pv_power",
    CONF_CHARGE_CURRENT: "number.mechanical_room_sol_ark_15k_2p_configuration_max_charge_current",
    CONF_CAPACITY_POINTS: [
        f"number.mechanical_room_sol_ark_15k_2p_configuration_capacity_point_{i}"
        for i in range(1, 7)
    ],
    CONF_FORECASTS: ["sensor.ground_pv_array_power_now", "sensor.roof_pv_array_power_now"],
    CONF_GRID_CHARGE: "select.mechanical_room_sol_ark_15k_2p_configuration_grid_charge",
    CONF_NWS: "sensor.nws_alerts_alerts",
}

SIGNAL_UPDATE = f"{DOMAIN}_update"
