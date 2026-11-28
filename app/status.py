"""Health rules (for sources, devices and the whole service).
The dashboard (/monitor/api/overview) uses these rules.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from . import repository as repo
from .config import Settings, SourceConfig
from .timeutil import parse_iso, to_iso, utcnow

STALE_FACTOR = 3          # no success for more than 3 poll intervals -> "stale"


def source_state(source: SourceConfig, stats: dict[str, Any], now: datetime) -> str:
    if not source.enabled:
        return "disabled"
    if not source.url and not source.generator:
        return "push_only"
    if stats["last_attempt_at"] is None:
        return "pending"
    if stats["last_attempt_ok"] is False:
        return "error"
    last_ok = parse_iso(stats["last_success_at"])
    if last_ok is None or now - last_ok > timedelta(seconds=source.interval_seconds * STALE_FACTOR + 60):
        return "stale"
    return "ok"


def device_state(last_message_at: str | None, now: datetime, offline_after_minutes: int) -> str:
    last = parse_iso(last_message_at)
    if last is None:
        return "never"
    return "online" if now - last <= timedelta(minutes=offline_after_minutes) else "offline"


def overall_state(sources: list[dict[str, Any]]) -> str:
    active = [s for s in sources if s["polling"] and s["state"] != "pending"]
    bad = [s for s in active if s["state"] in ("error", "stale")]
    if not active or not bad:
        return "ok"
    return "down" if len(bad) == len(active) else "degraded"


def collect_sources(conn: sqlite3.Connection, settings: Settings, scheduler=None) -> list[dict[str, Any]]:
    now = utcnow()
    since = to_iso(now - timedelta(hours=24))
    out = []
    for s in settings.sources:
        stats = repo.source_stats(conn, s.id, since)
        out.append({
            "id": s.id,
            "name": s.name,
            "url": s.url,
            "parser": s.parser,
            "enabled": s.enabled,
            "polling": s.polling,
            "interval_seconds": s.interval_seconds,
            "state": source_state(s, stats, now),
            "next_poll_at": scheduler.next_poll_iso(s.id) if scheduler and s.polling else None,
            **stats,
        })
    return out
