"""Downstream API, version 1. Three endpoints, all need the API key:

GET /api/v1/latest              the newest recording: {"<time>": [{"id", "location", "sensors": {...}}, ...]}
                                  location = {"name", "coordinates": {"latitude", "longitude"}, "crs": "EPSG:4326"}
GET /api/v1/day?date=...        every recording of one day, oldest first (same shape)
GET /api/v1/daysum?date=...     average, median and standard deviation of every sensor of every device for one day

A "recording" is one time slot (default 15 minutes). The messages of one device inside the slot are merged
per sensor, using the "aggregate" rule of the metric in config.yaml: counts are summed, levels averaged,
max_speed takes the highest value.
"A day" and every time we show are in the time zone of config.yaml -> api.timezone (Europe/Berlin).

POST /api/v1/ingest is for the upstream only (push intake), not for downstream users.
Every error looks like {"error": {"code", "message"}}.
"""
from __future__ import annotations

import asyncio
import json
import statistics
from datetime import date as Date, datetime, time, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from .. import repository as repo
from ..config import Settings
from ..db import Database
from ..generators import slot_floor
from ..timeutil import get_zone, now_iso, parse_iso, to_iso, to_local_iso, utcnow
from .deps import ApiError, check_ingest_token, get_db, get_settings, require_api_key
from .schemas import DeviceReport, DeviceSummary, ErrorResponse, IngestResult, ItemResponse

router = APIRouter(prefix="/api/v1",
                   responses={401: {"model": ErrorResponse}, 422: {"model": ErrorResponse}})
data_router = APIRouter(dependencies=[Depends(require_api_key)], tags=["Data"])

MAX_PUSH_BYTES = 5 * 1024 * 1024

CRS = "EPSG:4326"
_LOCATION_1 = {"name": "Stiftsplatz, Kaiserslautern", "coordinates": {"latitude": 49.444, "longitude": 7.7687},
               "crs": CRS}
_DEVICE_1 = {"id": "1", "location": _LOCATION_1,
             "sensors": {"bicycles": 3, "cars": 28, "interval_min": 2, "max_speed": 9.4, "pedestrians": 231,
                         "pm10": 13.9, "pm2_5": 8.4, "temperature": 5.7, "vehicles": 31}}
_DEVICE_2 = {"id": "4",
             "location": {"name": "42 Kaiserslautern",
                          "coordinates": {"latitude": 49.440346, "longitude": 7.771338}, "crs": CRS},
             "sensors": {"bicycles": 1, "cars": 17, "interval_min": 2, "max_speed": 13.6, "pedestrians": 4,
                         "pm10": 9.2, "pm2_5": 5.6, "temperature": 5.1, "vehicles": 18}}
_LATEST_EXAMPLE = {"2026-11-28T15:45:00+01:00": [_DEVICE_1, _DEVICE_2]}
_DAY_EXAMPLE = {"2026-11-28T00:00:00+01:00": [_DEVICE_1, _DEVICE_2],
                "2026-11-28T00:15:00+01:00": [_DEVICE_1, _DEVICE_2]}
_DAYSUM_EXAMPLE = {"2026-11-28": [
    {"id": "1", "location": _LOCATION_1, "sensors": {
        "cars": {"average": 2.9, "median": 2, "std_dev": 2.4},
        "temperature": {"average": 4.6, "median": 4.4, "std_dev": 2.1}}},
]}
_DateParam = Query(None, description="The day, YYYY-MM-DD (German local time). Default: today",
                   examples=["2026-11-28"])


def _example(value: Any) -> dict:
    return {200: {"content": {"application/json": {"example": value}}}}


# ============================================================ data (needs an API key)

@data_router.get("/latest", response_model=dict[str, list[DeviceReport]], responses=_example(_LATEST_EXAMPLE),
                 summary="The newest recording")
def latest(settings: Settings = Depends(get_settings), db: Database = Depends(get_db)):
    """The newest time slot that has data, with every device that reported in it. `{}` if there is no data yet."""
    step = settings.slot_minutes * 60
    with db.connect() as conn:
        newest = repo.newest_ts(conn)
        if newest is None:
            return {}
        start = slot_floor(parse_iso(newest), step)
        rows = repo.slot_reports(conn, step_seconds=step, since=to_iso(start),
                                 until=to_iso(start + timedelta(seconds=step)))
    return _recordings(rows, get_zone(settings.timezone), settings)


@data_router.get("/day", response_model=dict[str, list[DeviceReport]], responses=_example(_DAY_EXAMPLE),
                 summary="Every recording of one day (oldest first)")
def day(date: Date | None = _DateParam, settings: Settings = Depends(get_settings), db: Database = Depends(get_db)):
    """Every time slot of the day (00:00 to 24:00 German time) that has data, oldest first. `{}` if none."""
    zone = get_zone(settings.timezone)
    start, end = _day_range(date, zone)
    with db.connect() as conn:
        rows = repo.slot_reports(conn, step_seconds=settings.slot_minutes * 60, since=to_iso(start), until=to_iso(end))
    return _recordings(rows, zone, settings)


@data_router.get("/daysum", response_model=dict[str, list[DeviceSummary]], responses=_example(_DAYSUM_EXAMPLE),
                 summary="Average, median and standard deviation of every sensor, for one day")
def daysum(date: Date | None = _DateParam, settings: Settings = Depends(get_settings),
           db: Database = Depends(get_db)):
    """For each device and each sensor: statistics of all its values of that day (00:00 to 24:00 German time).
    The key is the date. The list is empty if there is no data that day."""
    zone = get_zone(settings.timezone)
    start, end = _day_range(date, zone)
    with db.connect() as conn:
        rows = repo.number_values(conn, since=to_iso(start), until=to_iso(end))

    devices: dict[str, dict[str, Any]] = {}
    values: dict[tuple[str, str], list[float]] = {}
    for r in rows:
        if r["device_id"] not in devices:
            devices[r["device_id"]] = {"id": r["native_id"], "location": _location(r), "sensors": {}}
        values.setdefault((r["device_id"], r["metric"]), []).append(r["value"])
    for (device_id, metric), vals in values.items():
        devices[device_id]["sensors"][metric] = {
            "average": round(statistics.fmean(vals), 2),
            "median": _number(round(statistics.median(vals), 2)),
            "std_dev": round(statistics.pstdev(vals), 2),
        }
    return {start.astimezone(zone).date().isoformat(): list(devices.values())}


def _day_range(day_: Date | None, zone) -> tuple[datetime, datetime]:
    """The start and end of a local day, in UTC. A day is 23 or 25 hours long when the clocks change."""
    day_ = day_ or utcnow().astimezone(zone).date()
    start = datetime.combine(day_, time(0), tzinfo=zone)
    end = datetime.combine(day_ + timedelta(days=1), time(0), tzinfo=zone)
    return start, end


def _recordings(rows, zone, settings: Settings) -> dict[str, list[dict[str, Any]]]:
    """Rows from repo.slot_reports -> {"<local slot time>": [{"id", "location", "sensors"}, ...]}.
    All messages of one device in one slot become one entry; each sensor is merged by its aggregate rule."""
    out: dict[str, list[dict[str, Any]]] = {}
    entries: dict[tuple[str, str], dict[str, Any]] = {}
    values: dict[tuple[str, str, str], list[tuple[float | None, str | None]]] = {}
    for r in rows:
        key = (r["slot"], r["device_id"])
        if key not in entries:
            entries[key] = {"id": r["native_id"], "location": _location(r), "sensors": {}}
            out.setdefault(to_local_iso(r["slot"], zone), []).append(entries[key])
        values.setdefault((*key, r["metric"]), []).append((r["value"], r["value_text"]))
    for (slot, device_id, metric), vals in values.items():
        metric_def = settings.metrics.get(metric)
        entries[(slot, device_id)]["sensors"][metric] = _merge(metric_def.aggregate if metric_def else "last", vals)
    return out


def _merge(rule: str, vals: list[tuple[float | None, str | None]]) -> int | float | str | None:
    """Merge the values of one sensor in one slot (oldest first). Text values can only use "last"."""
    numbers = [v for v, _ in vals if v is not None]
    if rule == "last" or not numbers:
        value, text = vals[-1]
        return text if value is None else _number(value)
    if rule == "sum":
        result = sum(numbers)
    elif rule == "mean":
        result = statistics.fmean(numbers)
    elif rule == "max":
        result = max(numbers)
    else:
        result = min(numbers)
    return _number(round(result, 2))


def _location(row) -> dict[str, Any]:
    """{"name", "coordinates": {"latitude", "longitude"} or null, "crs": "EPSG:4326"}"""
    known = row["latitude"] is not None and row["longitude"] is not None
    return {"name": row["location"],
            "coordinates": {"latitude": row["latitude"], "longitude": row["longitude"]} if known else None,
            "crs": CRS}


def _number(value: float) -> int | float:
    return int(value) if float(value).is_integer() else value      # counts come out as 28, not 28.0


# ============================================================ push intake (optional, for the upstream)

@router.post("/ingest/{source_id}", response_model=ItemResponse[IngestResult], tags=["Intake"],
             summary="Upstream pushes data to us (needs the push token; off when DC_INGEST_TOKEN is not set)",
             dependencies=[Depends(check_ingest_token)])
async def push_ingest(source_id: str, request: Request):
    settings: Settings = request.app.state.settings
    source = settings.source(source_id)
    if source is None or not source.enabled:
        raise ApiError(404, "not_found", f"Source not found or turned off: {source_id}")
    body = await request.body()
    if len(body) > MAX_PUSH_BYTES:
        raise ApiError(413, "payload_too_large", f"Body is larger than {MAX_PUSH_BYTES // 1024 // 1024} MB")
    try:
        text = body.decode("utf-8")
        payload = json.loads(text)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ApiError(422, "invalid_json", f"Request body is not valid UTF-8 JSON: {exc}") from None
    outcome = await asyncio.to_thread(request.app.state.ingestor.ingest_payload, source, text, payload, mode="push")
    data = {"ok": outcome.ok, "unchanged": outcome.unchanged, "readings_new": outcome.readings_new,
            "devices": outcome.devices, "error": outcome.error, "warnings": outcome.warnings}
    return {"data": data, "meta": {"generated_at": now_iso(), "count": 1}}


router.include_router(data_router)
