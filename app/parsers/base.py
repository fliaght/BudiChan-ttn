"""The parser interface.

A parser has one job: turn one kind of upstream JSON into our common DeviceRecord / ReadingRecord.
It does not touch the database and does not use the network, so you can test it with saved sample JSON.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from ..config import SourceConfig

UNMAPPED_PREFIX = "raw."


class ParserError(Exception):
    """The upstream sent an error message, or we do not understand the data structure."""


@dataclass
class DeviceRecord:
    native_id: str
    name: str | None = None
    team: str | None = None
    location: str | None = None
    latitude: float | None = None          # EPSG:4326 (WGS 84), decimal degrees
    longitude: float | None = None
    last_message_at: datetime | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class ReadingRecord:
    native_id: str
    ts: datetime
    metric: str
    value: float | None
    value_text: str | None = None


@dataclass
class ParseResult:
    devices: list[DeviceRecord] = field(default_factory=list)
    readings: list[ReadingRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


Parser = Callable[[Any, SourceConfig], ParseResult]


def metric_name(source: SourceConfig, upstream_field: str) -> str:
    """Upstream field name -> our metric name. Fields with no mapping are kept as raw.<field name>, so no data is lost."""
    return source.field_map.get(upstream_field) or f"{UNMAPPED_PREFIX}{upstream_field}"


def coordinates(lat: Any, lon: Any) -> tuple[float, float] | None:
    """(latitude, longitude) in EPSG:4326 decimal degrees, or None if one is missing or out of range."""
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    return (la, lo) if -90 <= la <= 90 and -180 <= lo <= 180 else None


def coerce_value(value: Any) -> tuple[float | None, str | None] | None:
    """Split an upstream value into (number, text). Returns None for "no value" (null / empty text): nothing is stored."""
    if value is None:
        return None
    if isinstance(value, bool):
        return (1.0 if value else 0.0), None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return float(value), None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            num = float(text.replace(",", "."))
            if math.isfinite(num):
                return num, None
        except ValueError:
            pass
        return None, text
    # Nested data (dict / list): store it as JSON text
    return None, json.dumps(value, ensure_ascii=False, separators=(",", ":"))
