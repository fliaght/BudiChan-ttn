"""Format of the Demis system (our demo sensors; the data is made by app/generators.py).

One report:
    {"sensor_id": "1", "location": "Stiftsplatz, Kaiserslautern", "lat": 49.444, "lon": 7.7687,
     "time": "2026-11-28T13:46:00Z", "vehicles": 7, "cars": 5, "bicycles": 2, "pedestrians": 18,
     "temperature": 4.3, "pm2_5": 8.1, "pm10": 13.0, "max_speed": 8.6, "interval_min": 2}
Many reports:
    {"reports": [ <one report>, ... ]}      (a plain JSON list of reports also works)

sensor_id and time are required. sensor_id, name, team, location, lat and lon describe the sensor.
lat / lon are EPSG:4326 (WGS 84) decimal degrees.
Every other field is a measurement and goes through field_map.
"""
from __future__ import annotations

from typing import Any

from ..config import SourceConfig
from ..timeutil import parse_iso
from . import register
from .base import DeviceRecord, ParseResult, ParserError, ReadingRecord, coerce_value, coordinates, metric_name

_DEVICE_KEYS = {"sensor_id", "time", "name", "team", "location", "lat", "lon"}


@register("demis")
def parse(payload: Any, source: SourceConfig) -> ParseResult:
    if isinstance(payload, dict) and "reports" in payload:
        reports = payload["reports"]
    elif isinstance(payload, dict):
        reports = [payload]
    else:
        reports = payload
    if not isinstance(reports, list):
        raise ParserError(f"Expected a report, a list of reports or {{'reports': [...]}}, got {type(payload).__name__}")

    result = ParseResult()
    devices: dict[str, DeviceRecord] = {}
    for i, report in enumerate(reports):
        if not isinstance(report, dict):
            result.warnings.append(f"reports[{i}] is not an object, skipped")
            continue
        if report.get("sensor_id") in (None, ""):
            result.warnings.append(f"reports[{i}] has no sensor_id, skipped")
            continue
        native_id = str(report["sensor_id"])
        ts = parse_iso(report.get("time"))
        if ts is None:
            result.warnings.append(f"sensor {native_id}: reports[{i}] has no valid 'time', skipped")
            continue

        position = coordinates(report.get("lat"), report.get("lon"))
        if position is None and ("lat" in report or "lon" in report):
            result.warnings.append(f"sensor {native_id}: reports[{i}] has invalid lat / lon, ignored")
        device = devices.get(native_id)
        if device is None or ts >= device.last_message_at:
            # Keep the sensor details from its newest report. A detail it leaves out keeps its earlier value.
            if position is None and device is not None and device.latitude is not None:
                position = (device.latitude, device.longitude)
            devices[native_id] = DeviceRecord(
                native_id=native_id,
                name=report.get("name") or f"Demis sensor {native_id}",
                team=report.get("team") or (device.team if device else None),
                location=report.get("location") or (device.location if device else None),
                latitude=position[0] if position else None,
                longitude=position[1] if position else None,
                last_message_at=ts,
            )

        for field_name, raw_value in report.items():
            if field_name in _DEVICE_KEYS:
                continue
            coerced = coerce_value(raw_value)
            if coerced is None:
                continue
            num, text = coerced
            result.readings.append(ReadingRecord(native_id=native_id, ts=ts, metric=metric_name(source, field_name),
                                                 value=num, value_text=text))

    result.devices = list(devices.values())
    return result
