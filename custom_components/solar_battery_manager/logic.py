"""Pure decision logic for Solar Battery Manager.

Nothing in here talks to Home Assistant, so every rule can be unit-tested with
plain numbers. The integration feeds it states and carries out what it returns.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
import math
from typing import Any

from .const import (
    ADVISORY_ALERTS,
    AIM_BELOW_W,
    CAP_DETECT_W,
    CLOUD_HOLD_S,
    CLOUD_RATIO,
    DOWN_BAND_W,
    MIN_AMPS,
    MIN_CHANGE_A,
    MIN_HEADROOM_KWH,
    MIN_WRITE_GAP_S,
    PINNED_STEP_A,
    STORM_ALERT_CLEAR_H,
    STORM_FULL_PCT,
    STORM_MAX_H,
    STORM_RESTART_BELOW_PCT,
    STORM_WARN_NOT_CHARGING_MIN,
    STORM_WARN_NOT_ENABLED_S,
    UP_BAND_W,
    WATCH_ALERTS,
    WATCHDOG_GRACE_MIN,
)


# ---------------------------------------------------------------------------
# Nightly plan
# ---------------------------------------------------------------------------
def next_solar_day(now_local: datetime) -> date:
    """Before noon plan for today, after noon plan for tomorrow."""
    if now_local.hour < 12:
        return now_local.date()
    return (now_local + timedelta(days=1)).date()


def _to_local(value: Any, tz: tzinfo) -> datetime | None:
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def overflow_kwh(
    forecasts: list[Any],
    day: date,
    ceiling_w: float,
    correction: float,
    tz: tzinfo,
) -> float | None:
    """kWh of the day's 15-minute forecast above ceiling_w (all arrays summed).

    Returns None when no forecast bucket for that day exists.
    """
    buckets: dict[datetime, float] = {}
    for forecast in forecasts:
        if not isinstance(forecast, (list, tuple)):
            continue
        for bucket in forecast:
            if not isinstance(bucket, dict):
                continue
            when = _to_local(bucket.get("datetime"), tz)
            if when is None or when.date() != day:
                continue
            try:
                watts = float(bucket.get("watts") or 0)
            except (TypeError, ValueError):
                watts = 0.0
            buckets[when] = buckets.get(when, 0.0) + watts
    if not buckets:
        return None
    kwh = sum(max(0.0, w * correction - ceiling_w) for w in buckets.values()) * 0.25 / 1000
    return round(kwh, 1)


def floor_pct(
    overflow: float,
    safety_factor: float,
    battery_kwh: float,
    reserve_pct: float,
    min_headroom_kwh: float = MIN_HEADROOM_KWH,
) -> int:
    """Discharge floor that leaves overflow x safety_factor of room by morning."""
    headroom = round(max(overflow, 0.0) * safety_factor, 1)
    if headroom < min_headroom_kwh:
        return 100
    raw = 100 - headroom / battery_kwh * 100
    raw = math.floor(raw / 5) * 5
    return int(min(max(raw, reserve_pct), 100))


# ---------------------------------------------------------------------------
# Daytime charge steering
# ---------------------------------------------------------------------------
@dataclass
class StepResult:
    new_amps: int
    write: bool
    pinned: bool


def daytime_step(
    *,
    target_w: float,
    raw_export_w: float,
    avg_export_w: float,
    current_amps: float,
    secs_since_change: float,
    cloudy: bool,
    volts: float,
    max_amps: int,
    cap_detect_w: float = CAP_DETECT_W,
) -> StepResult:
    """One step of the export-target controller (same rules as the YAML package)."""
    pinned = raw_export_w >= cap_detect_w and avg_export_w >= cap_detect_w - 700
    aim = target_w - AIM_BELOW_W
    if pinned:
        amps = current_amps + max((raw_export_w - aim) / volts, PINNED_STEP_A)
    elif avg_export_w > target_w + UP_BAND_W:
        amps = current_amps + max((avg_export_w - aim) / volts, MIN_CHANGE_A)
    elif avg_export_w < target_w - DOWN_BAND_W and raw_export_w < target_w - DOWN_BAND_W:
        # Cut only if export is low on average AND right now (not a cloud that just passed)
        amps = current_amps - (aim - avg_export_w) / volts
    else:
        amps = current_amps
    new = int(round(min(max(amps, MIN_AMPS), max_amps)))

    changed = (
        abs(new - current_amps) >= MIN_CHANGE_A
        or (new == MIN_AMPS and current_amps != MIN_AMPS)
        or (new == max_amps and current_amps != max_amps)
    )
    allowed = (
        pinned
        or (new > current_amps and secs_since_change >= MIN_WRITE_GAP_S)
        or (
            new < current_amps
            and secs_since_change >= (CLOUD_HOLD_S if cloudy else MIN_WRITE_GAP_S)
        )
    )
    return StepResult(new, changed and allowed, pinned)


def is_cloudy(expected_w: float, actual_w: float) -> bool:
    """Passing cloud: actual solar well below what the forecast expects right now."""
    return expected_w > 3000 and actual_w < CLOUD_RATIO * expected_w


class TimeWeightedAverage:
    """Time-weighted average of a value over a sliding window (like HA's average_linear
    with keep_last_sample): the last value before the window carries into it."""

    def __init__(self, window_s: float) -> None:
        self.window_s = window_s
        self._samples: deque[tuple[float, float]] = deque()

    def add(self, ts: float, value: float) -> None:
        self._samples.append((ts, value))
        self._prune(ts)

    def _prune(self, now_ts: float) -> None:
        start = now_ts - self.window_s
        while len(self._samples) >= 2 and self._samples[1][0] <= start:
            self._samples.popleft()

    def average(self, now_ts: float) -> float | None:
        if not self._samples:
            return None
        self._prune(now_ts)
        start = now_ts - self.window_s
        samples = list(self._samples)
        total = 0.0
        span = 0.0
        for i, (ts, value) in enumerate(samples):
            seg_start = max(ts, start)
            seg_end = samples[i + 1][0] if i + 1 < len(samples) else now_ts
            seg_end = min(seg_end, now_ts)
            if seg_end > seg_start:
                total += value * (seg_end - seg_start)
                span += seg_end - seg_start
        if span <= 0:
            return samples[-1][1]
        return total / span


# ---------------------------------------------------------------------------
# Storm prep
# ---------------------------------------------------------------------------
def matching_alerts(alerts_attr: Any, include_advisories: bool) -> list[str]:
    """Alerts in effect that count as outage-prone (any capitalisation).

    Goes by each alert's own name. Its description may mention other alerts, so it is
    searched only when the data has no names.
    """
    names = WATCH_ALERTS + (ADVISORY_ALERTS if include_advisories else [])
    if isinstance(alerts_attr, list) and all(isinstance(a, dict) and a.get("Event") for a in alerts_attr):
        events = {str(a["Event"]).strip().lower() for a in alerts_attr}
        return [name for name in names if name.lower() in events]
    text = str(alerts_attr or "").lower()
    return [name for name in names if name.lower() in text]


def grid_charge_options(options: Any) -> tuple[str, str]:
    """The select's own 'on' and 'off' option names, whatever their capitalisation."""
    opts = [str(o) for o in (options or [])]
    on = next((o for o in opts if o.lower().startswith("enable")), "Enabled")
    off = next((o for o in opts if o.lower().startswith("disable")), "Disabled")
    return on, off


@dataclass
class StormInputs:
    storm_on: bool
    auto_started: bool
    alert_active: bool
    now_ts: float
    started_ts: float | None
    alert_last_seen_ts: float | None
    soc: float
    automation_on: bool
    floor_min: float | None
    has_grid_charge: bool
    grid_charge_enabled: bool
    grid_charge_enabled_min: float
    soc_unchanged_min: float


@dataclass
class StormActions:
    record_start: bool = False
    finish: bool = False
    pause_manager: bool = False
    set_floor_100: bool = False
    grid_charge: str | None = None          # "on" / "off" / None
    full_notice: bool = False
    warn: str | None = None                 # "not_enabled" / "not_charging"
    watchdog_off: bool = False
    notes: list[str] = field(default_factory=list)


def storm_check(i: StormInputs) -> StormActions:
    """What the 5-minute storm prep check should correct right now."""
    act = StormActions()
    if not i.storm_on:
        if i.has_grid_charge and i.grid_charge_enabled and i.grid_charge_enabled_min >= WATCHDOG_GRACE_MIN:
            act.watchdog_off = True
        return act

    started = i.started_ts
    if started is None:
        act.record_start = True
        started = i.now_ts

    alert_cleared = (
        i.auto_started
        and not i.alert_active
        and i.alert_last_seen_ts is not None
        and i.now_ts - i.alert_last_seen_ts >= STORM_ALERT_CLEAR_H * 3600
    )
    if alert_cleared or i.now_ts - started >= STORM_MAX_H * 3600:
        act.finish = True
        return act

    if i.automation_on:
        act.pause_manager = True
    if i.floor_min is None or i.floor_min < 100:
        act.set_floor_100 = True

    if not i.has_grid_charge:
        return act
    if i.soc >= STORM_FULL_PCT and i.grid_charge_enabled:
        act.grid_charge = "off"
        act.full_notice = True
    elif i.soc < STORM_RESTART_BELOW_PCT and not i.grid_charge_enabled:
        act.grid_charge = "on"
        if i.now_ts - started >= STORM_WARN_NOT_ENABLED_S:
            act.warn = "not_enabled"
    elif (
        i.grid_charge_enabled
        and i.soc < 99
        and i.grid_charge_enabled_min >= STORM_WARN_NOT_CHARGING_MIN
        and i.soc_unchanged_min >= STORM_WARN_NOT_CHARGING_MIN
    ):
        act.warn = "not_charging"
    return act
