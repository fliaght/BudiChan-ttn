"""Generators: make fake upstream data on a timer, so downstream work can start before the real sensors exist.

A generator returns a payload in the format of its source's parser. So fake data goes through
the same parse -> store path as real data, and looks the same in the API.

To add a generator: write a function with the same arguments as demis() and add it to GENERATORS.
"""
from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .config import SourceConfig
from .timeutil import get_zone, to_iso

# (source, {native_id: time of its newest stored report}, now) -> payload, or None if nothing is new
Generator = Callable[[SourceConfig, dict[str, datetime], datetime], Any]


def slot_floor(dt: datetime, step_seconds: int) -> datetime:
    """Round down to the report clock. With 900 s that is :00, :15, :30 or :45 (UTC)."""
    ts = int(dt.timestamp())
    return datetime.fromtimestamp(ts - ts % step_seconds, timezone.utc)


def seconds_to_next_slot(now: datetime, step_seconds: int) -> float:
    return step_seconds - (now.timestamp() % step_seconds)


# ============================ Demis system ============================
#
# Each sensor sends one report per interval_seconds, on the clock, with the same sensors as kit 4:
# vehicles (= cars + bicycles), cars, bicycles, pedestrians, temperature, pm2_5, pm10, max_speed, interval_min.
# On the first run it also makes the last `backfill_days` days, and after a restart it fills the gap.
# The numbers are random but repeatable: the same sensor and time always give the same values.

# Daily shape of each count: (night level, [(hour of peak, width in hours, height), ...]), in local time.
_PROFILES: dict[str, dict[str, tuple[float, list[tuple[float, float, float]]]]] = {
    "cars": {
        "weekday": (0.04, [(8.0, 1.2, 1.0), (17.3, 1.6, 0.95), (12.5, 3.0, 0.55)]),
        "weekend": (0.05, [(13.0, 3.5, 0.65), (19.0, 2.0, 0.3)]),
    },
    "pedestrians": {
        "weekday": (0.02, [(8.0, 1.0, 0.35), (12.5, 1.5, 0.9), (16.5, 2.5, 1.0)]),
        "weekend": (0.02, [(14.0, 3.0, 1.0), (20.5, 1.5, 0.3)]),
    },
    "bicycles": {
        "weekday": (0.01, [(7.8, 1.0, 1.0), (17.0, 1.5, 0.85), (12.5, 2.0, 0.35)]),
        "weekend": (0.01, [(14.0, 3.0, 0.5)]),
    },
}


def demis(source: SourceConfig, last_ts: dict[str, datetime], now: datetime) -> dict[str, Any] | None:
    opts = source.options
    step = timedelta(seconds=source.interval_seconds)
    zone = get_zone(str(opts.get("timezone", "Europe/Berlin")))
    newest = slot_floor(now, source.interval_seconds)
    oldest = newest - timedelta(days=float(opts.get("backfill_days", 2))) + step

    interval_min = source.interval_seconds / 60
    interval_min = int(interval_min) if interval_min.is_integer() else interval_min
    reports = []
    for sensor in opts.get("sensors") or []:
        sensor_id = str(sensor["id"])
        t = oldest
        if sensor_id in last_ts:
            t = max(t, slot_floor(last_ts[sensor_id], source.interval_seconds) + step)
        while t <= newest:
            reports.append(_demis_report(sensor, t, zone, interval_min))
            t += step
    return {"reports": reports} if reports else None


def _demis_report(sensor: dict[str, Any], ts: datetime, zone, interval_min: float) -> dict[str, Any]:
    sensor_id = str(sensor["id"])
    rng = random.Random(f"demis|{sensor_id}|{to_iso(ts)}")
    local = ts.astimezone(zone)
    hour = local.hour + local.minute / 60
    day = "weekend" if local.weekday() >= 5 else "weekday"

    report: dict[str, Any] = {"sensor_id": sensor_id}
    for key in ("name", "location", "lat", "lon"):
        if sensor.get(key) is not None:
            report[key] = sensor[key]
    report["time"] = to_iso(ts)
    counts = {}
    for kind in ("cars", "pedestrians", "bicycles"):
        # The config gives the count in the busiest window of a normal weekday
        mean = float(sensor.get(kind, 0)) * _shape(_PROFILES[kind][day], hour)
        if day == "weekend":
            mean *= float(sensor.get("weekend_factor", 1))
        counts[kind] = max(0, round(rng.gauss(mean, math.sqrt(mean) + 0.1 * mean)))
    report["vehicles"] = counts["cars"] + counts["bicycles"]
    report.update(counts)
    report["temperature"] = round(_temperature(ts, hour) + float(sensor.get("temperature_offset", 0))
                                  + rng.gauss(0, 0.15), 1)

    # Fine dust: higher with more traffic, slowly up and down with the weather. PM10 is about 1.6 x PM2.5.
    traffic = _shape(_PROFILES["cars"]["weekday"], hour)
    weather = math.sin(2 * math.pi * ts.timestamp() / (2.9 * 86400) + 1.3)
    pm2_5 = float(sensor.get("pm2_5", 8)) * (0.7 + 0.5 * traffic) * (1 + 0.35 * weather) + rng.gauss(0, 0.4)
    report["pm2_5"] = round(max(0.5, pm2_5), 1)
    report["pm10"] = round(report["pm2_5"] * rng.uniform(1.45, 1.8), 1)

    # Highest speed in the window, in m/s. Nothing passed -> no speed, like the real sensor.
    if report["vehicles"]:
        report["max_speed"] = round(float(sensor.get("speed_limit_kmh", 50)) / 3.6 * rng.uniform(0.75, 1.2), 1)
    report["interval_min"] = interval_min
    return report


def _shape(profile: tuple[float, list[tuple[float, float, float]]], hour: float) -> float:
    night, peaks = profile
    return night + sum(height * math.exp(-0.5 * ((hour - at) / width) ** 2) for at, width, height in peaks)


def _temperature(ts: datetime, local_hour: float) -> float:
    """Rough Kaiserslautern weather: season (about 1 °C in January, 18 °C in July) + day/night + slow changes."""
    day_of_year = ts.timetuple().tm_yday
    season = 9.5 - 8.5 * math.cos(2 * math.pi * (day_of_year - 20) / 365.25)
    day_night = 3.0 * math.cos(2 * math.pi * (local_hour - 14.5) / 24)          # warmest around 14:30
    weather = 2.0 * math.sin(2 * math.pi * ts.timestamp() / (3.7 * 86400))      # warmer and colder days
    return season + day_night + weather


# ============================ registry ============================

GENERATORS: dict[str, Generator] = {
    "demis": demis,
}


def get_generator(name: str) -> Generator:
    try:
        return GENERATORS[name]
    except KeyError:
        raise KeyError(f"Unknown generator: {name} (known generators: {', '.join(sorted(GENERATORS))})") from None
