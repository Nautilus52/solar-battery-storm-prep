"""Pure decision rules for outage mode (no Home Assistant imports)."""

from __future__ import annotations

from typing import Any

from .const import (
    CAR_MAX_LOAD_START_W,
    CAR_MAX_LOAD_STOP_W,
    CAR_SOC_START,
    CAR_SOC_STOP,
    CAR_SUN_START,
    CAR_SUN_STOP,
    GRID_BACK_S,
    GRID_BACK_V,
    GRID_DOWN_S,
    GRID_DOWN_V,
)


class GridWatch:
    """Turns grid voltage readings into 'down' and 'back for good'.

    A missing reading proves nothing either way, so it restarts both clocks.
    """

    def __init__(self) -> None:
        self._low_since: float | None = None
        self._high_since: float | None = None

    def update(self, now: float, volts: float | None) -> None:
        low = volts is not None and volts < GRID_DOWN_V
        high = volts is not None and volts > GRID_BACK_V
        self._low_since = (self._low_since if self._low_since is not None else now) if low else None
        self._high_since = (self._high_since if self._high_since is not None else now) if high else None

    def is_down(self, now: float) -> bool:
        return self._low_since is not None and now - self._low_since >= GRID_DOWN_S

    def is_back(self, now: float) -> bool:
        return self._high_since is not None and now - self._high_since >= GRID_BACK_S


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def heat_cap(room: Any, previous_target: float | None, step: float) -> int | None:
    """Highest heat setpoint allowed: a step above the room.

    Without a room reading, a step above the previous setpoint; None if neither is known.
    """
    base = _number(room)
    if base is None:
        base = previous_target
    return None if base is None else round(base + step)


def shed_target(room: Any, target: float, drop: float, lowest: float) -> float:
    """Setpoint that stops the heating: below the room, not under `lowest`, never raised."""
    base = _number(room)
    return min(target, max(round((target if base is None else base) - drop), lowest))


def car_charging(
    *,
    is_on: bool,
    soc: float | None,
    battery_w: float | None,
    load_w: float | None,
    sun_elevation: float | None,
) -> bool | None:
    """Charge the car only on spare solar. True/False to switch, None to leave alone."""
    if None in (soc, battery_w, load_w, sun_elevation):
        return False if is_on else None
    if is_on:
        stop = (
            soc < CAR_SOC_STOP or battery_w < -1000
            or load_w > CAR_MAX_LOAD_STOP_W or sun_elevation < CAR_SUN_STOP
        )
        return False if stop else None
    start = (
        soc >= CAR_SOC_START and battery_w > -300
        and load_w < CAR_MAX_LOAD_START_W and sun_elevation > CAR_SUN_START
    )
    return True if start else None
