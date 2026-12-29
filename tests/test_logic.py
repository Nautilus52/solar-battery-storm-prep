"""Unit tests for the pure decision logic (numbers from the YAML-package era)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import math
import random
from zoneinfo import ZoneInfo

import pytest

from custom_components.solar_battery_manager.logic import (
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

TZ = ZoneInfo("America/New_York")


# ---------------------------------------------------------------- nightly plan
@pytest.mark.parametrize(
    ("hour", "expected"),
    [(0, date(2026, 10, 20)), (11, date(2026, 10, 20)), (12, date(2026, 10, 21)), (18, date(2026, 10, 21))],
)
def test_next_solar_day(hour, expected):
    assert next_solar_day(datetime(2026, 10, 20, hour, 30, tzinfo=TZ)) == expected


# The floor table from 22 Oct (reserve 20 %, 61.44 kWh)
@pytest.mark.parametrize(
    ("overflow", "factor", "expected"),
    [
        (5, 1.2, 90), (10, 1.2, 80), (20, 1.2, 60), (26.6, 1.2, 45),
        (5, 2.0, 80), (10, 2.0, 65), (20, 2.0, 30), (26.6, 2.0, 20),
        (35.9, 2.0, 20),                 # bigger than the battery: stops at the reserve
        (1.3, 2.0, 100),                 # 2.6 kWh room < 3 kWh: don't cycle
        (0, 2.0, 100),
    ],
)
def test_floor_pct(overflow, factor, expected):
    assert floor_pct(overflow, factor, 61.44, 20) == expected


def _curve(day: date, peak: float, shape: float, scale: float = 1.0):
    out = []
    for i in range(96):
        t = datetime(day.year, day.month, day.day, tzinfo=TZ) + timedelta(minutes=15 * i)
        h = t.hour + t.minute / 60
        w = peak * math.sin(math.pi * (h - 7.25) / 10.9) ** shape if 7.25 < h < 18.15 else 0
        out.append({"datetime": t.isoformat(), "watts": round(w * scale, 1)})
    return out


def test_overflow_reproduces_oct19_floor():
    """Curve fitted on 19 Oct: 1.00 -> 85 % (what actually happened), 1.25 -> 50 %."""
    day = date(2026, 10, 19)
    # Same fitted curve as the 19 Oct analysis, split 70/30 between two arrays
    ground = _curve(day, 13000, 0.6, 0.7)
    roof = _curve(day, 13000, 0.6, 0.3)
    ov_100 = overflow_kwh([ground, roof], day, 11000, 1.0, TZ)
    ov_125 = overflow_kwh([ground, roof], day, 11000, 1.25, TZ)
    assert floor_pct(ov_100, 1.2, 61.44, 35) == 85
    assert floor_pct(ov_125, 1.2, 61.44, 35) == 50


def test_overflow_sums_arrays_filters_day_and_handles_missing():
    day = date(2026, 10, 21)
    a = _curve(day, 10000, 1.3) + _curve(day + timedelta(days=1), 30000, 1.3)
    b = _curve(day, 10000, 1.3)
    both = overflow_kwh([a, b], day, 11000, 1.0, TZ)
    only_a = overflow_kwh([a], day, 11000, 1.0, TZ)
    assert both > 0 and only_a == 0          # neither array alone passes 11 kW
    assert overflow_kwh([a, b], date(2026, 10, 25), 11000, 1.0, TZ) is None
    assert overflow_kwh([None, "junk", [1, None]], day, 11000, 1.0, TZ) is None
    # datetime objects and naive strings work too
    naive = [{"datetime": f"2026-10-21T12:{m:02d}:00", "watts": 15000} for m in (0, 15)]
    assert overflow_kwh([naive], day, 11000, 1.0, TZ) == 2.0
    objs = [{"datetime": datetime(2026, 10, 21, 12, tzinfo=TZ), "watts": 15000}]
    assert overflow_kwh([objs], day, 11000, 1.0, TZ) == 1.0


# ------------------------------------------------------------- daytime control
def _step(export_raw, export_avg, current, secs=999, cloudy=False):
    return daytime_step(
        target_w=9000, raw_export_w=export_raw, avg_export_w=export_avg,
        current_amps=current, secs_since_change=secs, cloudy=cloudy, volts=53, max_amps=275,
    )


def test_pinned_steps_hard_and_ignores_gap():
    r = _step(10000, 9800, 1, secs=5)
    assert r.pinned and r.write and r.new_amps == 41


def test_inside_band_does_nothing():
    r = _step(9200, 9200, 120)
    assert not r.write and r.new_amps == 120


def test_above_band_steps_up_after_gap_only():
    assert _step(9400, 9600, 120, secs=60).write is False
    r = _step(9400, 9600, 120, secs=130)
    assert r.write and r.new_amps == 131


def test_cut_needs_low_average_and_low_live_reading():
    r = _step(7000, 7000, 120)
    assert r.write and r.new_amps == 82
    assert _step(9100, 7000, 120).write is False          # cloud just passed


def test_cloud_hold():
    assert _step(7000, 7000, 120, secs=300, cloudy=True).write is False
    assert _step(7000, 7000, 120, secs=300, cloudy=False).write is True
    assert _step(7000, 7000, 120, secs=601, cloudy=True).write is True


def test_clamps_and_cloud_detection():
    assert _step(0, 0, 50).new_amps == 1
    assert _step(10000, 10000, 270).new_amps == 275
    assert is_cloudy(20000, 12000) and not is_cloudy(20000, 16000) and not is_cloudy(2500, 0)


def test_time_weighted_average():
    avg = TimeWeightedAverage(120)
    avg.add(0, -10000)
    avg.add(60, -8000)
    assert avg.average(120) == pytest.approx(-9000)
    assert avg.average(300) == pytest.approx(-8000)   # last value carries through the window
    assert TimeWeightedAverage(120).average(10) is None


def test_full_day_simulation_writes_and_clipping():
    """Clear 23 kW day plus a cloudy-morning day, battery starting at 37 %: same envelope
    as the YAML version (about 75 writes clear, ~80 cloudy). Clipping while the battery
    still had room is the controller's doing and must stay small; clipping after it is
    full is the battery running out of room (as on 22 Oct)."""
    for clouds, max_writes in ((False, 90), (True, 100)):
        random.seed(7)
        soc, limit, applied, last_change = 37.0, 1, 1, -9999.0
        writes, clipped, samples = 0, 0.0, TimeWeightedAverage(120)  # clipped = with room
        load = 1800.0
        cloud_until, depth = -1.0, 1.0
        for i in range(int(11.5 * 360)):
            t = 7 * 3600 + 10 * i
            h = t / 3600
            pv = 23000 * math.sin(math.pi * (h - 7.25) / 10.9) ** 1.3 if 7.25 < h < 18.15 else 0
            clear = pv
            if clouds:
                if t < cloud_until:
                    pv *= depth
                elif 9.5 <= h < 13 and random.random() < 10 / 300:
                    cloud_until, depth = t + random.uniform(30, 240), random.uniform(0.35, 0.7)
            load = min(max(load + random.gauss(0, 120), 1300), 2600)
            house = load + (2100 if (int(h * 60) // 15) % 3 == 0 else 0) + random.gauss(0, 250)
            charge = min(applied * 53, max(0, pv - house)) if soc < 100 else 0
            export = pv - house - charge
            if export > 10000:
                if soc < 99.5:
                    clipped += (export - 10000) * 10 / 3.6e6
                export = 10000
            soc = min(100, soc + charge * 10 / 3.6e6 / 61.44 * 100)
            samples.add(t, -export)
            applied = limit
            if i % 6 == 0:
                r = daytime_step(
                    target_w=9000, raw_export_w=max(0, export),
                    avg_export_w=max(0, -samples.average(t)), current_amps=limit,
                    secs_since_change=t - last_change,
                    cloudy=is_cloudy(clear, pv), volts=53, max_amps=275,
                )
                if r.write:
                    limit, last_change, writes = r.new_amps, t, writes + 1
        assert 20 <= writes <= max_writes, writes
        assert clipped < 2.5, clipped


# ------------------------------------------------------------------ storm prep
def test_alert_text_mentioning_another_alert_does_not_count():
    flood = [{
        "Event": "Flood Advisory", "Headline": "Flood Advisory issued",
        "Description": "A Severe Thunderstorm Warning and a Wind Advisory are also in effect nearby.",
    }]
    assert matching_alerts(flood, True) == []
    assert matching_alerts(flood + [{"Event": "High Wind Watch"}], False) == ["High Wind Watch"]


def test_matching_alerts():
    data = [{"Event": "Wind Advisory"}, {"Description": "...WINTER STORM WATCH IN EFFECT..."}]
    assert matching_alerts(data, False) == ["Winter Storm Watch"]
    assert matching_alerts(data, True) == ["Winter Storm Watch", "Wind Advisory"]
    assert matching_alerts('[{"event_type": "High Wind Warning"}]', False) == ["High Wind Warning"]
    assert matching_alerts([{"Event": "Flood Watch"}], True) == []
    assert matching_alerts(None, True) == []


def test_grid_charge_options():
    assert grid_charge_options(["Enabled", "Disabled"]) == ("Enabled", "Disabled")
    assert grid_charge_options(["disabled", "enabled"]) == ("enabled", "disabled")
    assert grid_charge_options(None) == ("Enabled", "Disabled")


NOW = 1_800_000_000.0


def _storm(**kw):
    base = dict(
        storm_on=True, auto_started=True, alert_active=True, now_ts=NOW,
        started_ts=NOW - 2 * 3600, alert_last_seen_ts=NOW, soc=60, automation_on=False,
        floor_min=100, has_grid_charge=True, grid_charge_enabled=False,
        grid_charge_enabled_min=60, soc_unchanged_min=1,
    )
    base.update(kw)
    return storm_check(StormInputs(**base))


def test_storm_check_grid_charging():
    assert _storm().grid_charge == "on"
    assert _storm(soc=80, grid_charge_enabled=True, grid_charge_enabled_min=20).grid_charge is None
    full = _storm(soc=100, grid_charge_enabled=True)
    assert full.grid_charge == "off" and full.full_notice
    assert _storm(soc=100).grid_charge is None
    assert _storm(soc=99).grid_charge is None             # no flapping between 99 and 100
    assert _storm(soc=97).grid_charge == "on"
    stuck = _storm(soc=70, grid_charge_enabled=True, grid_charge_enabled_min=45, soc_unchanged_min=40)
    assert stuck.warn == "not_charging"
    assert _storm(started_ts=NOW - 900).warn == "not_enabled"
    assert _storm(started_ts=NOW - 60).warn is None


def test_storm_check_holds_floor_and_pauses_manager():
    act = _storm(soc=100, floor_min=45, automation_on=True)
    assert act.set_floor_100 and act.pause_manager


def test_storm_check_finishing():
    assert not _storm(alert_active=False, alert_last_seen_ts=NOW - 3600).finish
    assert _storm(alert_active=False, alert_last_seen_ts=NOW - 3.1 * 3600).finish
    assert not _storm(auto_started=False, alert_active=False, alert_last_seen_ts=None).finish
    assert _storm(auto_started=False, started_ts=NOW - 49 * 3600).finish
    mid = _storm(auto_started=False, started_ts=None)
    assert mid.record_start and not mid.finish


def test_storm_check_watchdog():
    assert _storm(storm_on=False, grid_charge_enabled=True, grid_charge_enabled_min=3).watchdog_off
    assert not _storm(storm_on=False, grid_charge_enabled=True, grid_charge_enabled_min=1).watchdog_off
    no_gc = _storm(has_grid_charge=False)
    assert no_gc.grid_charge is None and not no_gc.finish
