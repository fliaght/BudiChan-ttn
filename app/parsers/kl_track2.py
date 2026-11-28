"""Format of the 42 Kaiserslautern Track2 gateway.

One kit (?kit=N):
    {"kit": 4, "team": "", "standort": "", "letzte_meldung": "2026-...+01:00",
     "aktuell": {"count": 0, "intervall_min": 2, "laerm": null, ...},
     "verlauf": [{"zeit": "2026-...+01:00", "count": 0, "intervall_min": 2}, ...]}
All kits (no parameter):
    {"kits": [ <one kit>, ... ]}
Error:
    {"fehler": "Kit 7 gibt es nicht. Vorhanden: 1, 2, 3, 4, 5, 6"}

German words: standort = location, letzte_meldung = last message, aktuell = current,
verlauf = history, zeit = time, fehler = error.
"""
from __future__ import annotations

from typing import Any

from ..config import SourceConfig
from ..timeutil import parse_iso
from . import register
from .base import DeviceRecord, ParseResult, ParserError, ReadingRecord, coerce_value, metric_name

_KNOWN_KIT_KEYS = {"kit", "team", "standort", "letzte_meldung", "aktuell", "verlauf"}
_TIME_FIELD = "zeit"


@register("kl_track2")
def parse(payload: Any, source: SourceConfig) -> ParseResult:
    if not isinstance(payload, dict):
        raise ParserError(f"Expected a JSON object, got {type(payload).__name__}")
    if "fehler" in payload:
        raise ParserError(f"Upstream error: {payload['fehler']}")

    if "kits" in payload:
        kits = payload["kits"]
        if not isinstance(kits, list):
            raise ParserError("'kits' is not a list")
    elif "kit" in payload:
        kits = [payload]
    else:
        raise ParserError(f"Unknown structure, top-level keys: {sorted(payload)[:10]}")

    result = ParseResult()
    ingest_current = bool(source.options.get("ingest_current", False))

    for kit in kits:
        if not isinstance(kit, dict) or kit.get("kit") is None:
            result.warnings.append("Skipped an entry without a 'kit' number")
            continue
        native_id = str(kit["kit"])
        last_message = parse_iso(kit.get("letzte_meldung"))
        current = kit.get("aktuell") if isinstance(kit.get("aktuell"), dict) else {}

        extra = {k: v for k, v in kit.items() if k not in _KNOWN_KIT_KEYS}
        extra["current"] = current
        result.devices.append(
            DeviceRecord(
                native_id=native_id,
                name=f"Kit {native_id}",
                team=(kit.get("team") or None),
                location=(kit.get("standort") or None),
                last_message_at=last_message,
                extra=extra,
            )
        )

        history = kit.get("verlauf") or []
        if not isinstance(history, list):
            result.warnings.append(f"kit {native_id}: 'verlauf' is not a list, ignored")
            history = []
        for i, entry in enumerate(history):
            if not isinstance(entry, dict):
                continue
            ts = parse_iso(entry.get(_TIME_FIELD))
            if ts is None:
                result.warnings.append(f"kit {native_id}: verlauf[{i}] has no valid '{_TIME_FIELD}'")
                continue
            _emit(result, source, native_id, ts, entry)

        if ingest_current and last_message and current:
            _emit(result, source, native_id, last_message, current)

    return result


def _emit(result: ParseResult, source: SourceConfig, native_id: str, ts, values: dict) -> None:
    for field_name, raw_value in values.items():
        if field_name == _TIME_FIELD:
            continue
        coerced = coerce_value(raw_value)
        if coerced is None:
            continue
        num, text = coerced
        result.readings.append(
            ReadingRecord(native_id=native_id, ts=ts, metric=metric_name(source, field_name), value=num, value_text=text)
        )
