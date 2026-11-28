"""The dashboard page and its internal API.

/monitor/api/* is only for our own dashboard. It is NOT a promise to downstream users and may change any time.
Downstream users should use /api/v1/*.
"""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import markdown
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from .. import repository as repo
from ..config import APP_VERSION, BASE_DIR, Settings
from ..db import SCHEMA_VERSION, Database
from ..parsers.base import UNMAPPED_PREFIX
from ..status import collect_sources, device_state, overall_state
from ..timeutil import now_iso, to_iso, utcnow
from .deps import ApiError, get_db, get_settings

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
API_DOC = BASE_DIR / "docs" / "API.md"

router = APIRouter(include_in_schema=False)


@router.get("/")
def dashboard():
    return FileResponse(STATIC_DIR / "index.html")


@router.get("/healthz")
def healthz(db: Database = Depends(get_db)):
    """Liveness check: returns 200 if the process runs and the database can be read."""
    with db.connect() as conn:
        conn.execute("SELECT 1").fetchone()
    return {"ok": True, "time": now_iso()}


@router.get("/monitor/api/overview")
def overview(request: Request, settings: Settings = Depends(get_settings), db: Database = Depends(get_db)):
    scheduler = getattr(request.app.state, "scheduler", None)
    now = utcnow()
    # 24 full-hour buckets (including the current hour)
    first_hour = (now - timedelta(hours=23)).replace(minute=0, second=0, microsecond=0)
    since_24h = to_iso(now - timedelta(hours=24))
    with db.connect() as conn:
        sources = collect_sources(conn, settings, scheduler)
        counts = repo.table_counts(conn)
        summary = repo.reading_summary(conn, since_24h)
        devices = repo.list_devices(conn)
        per_device = repo.device_reading_counts(conn)
        latest = repo.latest_readings(conn)
        activity = {r["hour"]: r for r in repo.hourly_activity(conn, to_iso(first_hour))}
        fetches = repo.recent_fetches(conn, 25)
        unmapped = repo.unmapped_metrics(conn)

    latest_by_device: dict[str, list[dict]] = {}
    for r in latest:
        m = settings.metrics.get(r["metric"])
        latest_by_device.setdefault(r["device_id"], []).append({
            "metric": r["metric"], "label": m.label if m else r["metric"], "unit": m.unit if m else "",
            "value": r["value"] if r["value"] is not None else r["value_text"], "ts": r["ts"],
        })

    hours = []
    for i in range(24):
        key = to_iso(first_hour + timedelta(hours=i))[:13]
        a = activity.get(key)
        hours.append({"hour": key + ":00:00Z", "readings": a["readings"] if a else 0,
                      "fetches": a["fetches"] if a else 0, "failures": a["failures"] if a else 0})

    started = getattr(scheduler, "started_at", now)
    return {
        "generated_at": now_iso(),
        "version": APP_VERSION,
        "status": overall_state(sources),
        "uptime_seconds": int((now - started).total_seconds()),
        "config": {
            "api_key_required": settings.api_key_required,
            "push_ingest_enabled": bool(settings.ingest_token),
            "device_offline_after_minutes": settings.device_offline_after_minutes,
            "retention": {"raw_payload_days": settings.raw_payload_days,
                          "fetch_log_days": settings.fetch_log_days, "readings_days": settings.readings_days},
        },
        "database": {
            "engine": "SQLite",
            "size_bytes": db.size_bytes(),
            "schema_version": SCHEMA_VERSION,
            "tables": counts,
            **summary,
        },
        "sources": sources,
        "devices": [
            {
                "device_id": d["device_id"], "name": d["name"], "team": d["team"], "location": d["location"],
                "source_id": d["source_id"], "last_message_at": d["last_message_at"],
                "status": device_state(d["last_message_at"], now, settings.device_offline_after_minutes),
                "readings": per_device.get(d["device_id"], 0),
                "latest": latest_by_device.get(d["device_id"], []),
            }
            for d in devices
        ],
        "hourly": hours,
        "recent_fetches": [
            {**{k: f[k] for k in ("id", "source_id", "mode", "started_at", "duration_ms", "http_status",
                                  "readings_new", "error")},
             "ok": bool(f["ok"]), "unchanged": bool(f["unchanged"]),
             "warnings": json.loads(f["warnings"]) if f["warnings"] else []}
            for f in fetches
        ],
        "unmapped_fields": [
            {"metric": u["metric"], "upstream_field": u["metric"][len(UNMAPPED_PREFIX):], "readings": u["n"],
             "last_ts": u["last_ts"]} for u in unmapped
        ],
    }


@router.get("/monitor/api/raw/{source_id}/latest")
def latest_raw(source_id: str, db: Database = Depends(get_db)):
    """The last raw body we got from the upstream. Useful to spot field changes."""
    with db.connect() as conn:
        row = repo.latest_raw(conn, source_id)
    if row is None:
        raise ApiError(404, "not_found", f"No data received from {source_id} yet")
    try:
        body = json.loads(row["body"])
    except ValueError:
        body = row["body"]
    return JSONResponse({"source_id": source_id, "received_at": row["received_at"], "parse_ok": row["parse_ok"],
                         "parse_error": row["parse_error"], "body": body})


@router.get("/guide", response_class=HTMLResponse)
def guide(request: Request):
    """Shows docs/API.md as a web page. Downstream users can open https://<domain>/guide."""
    base_url = str(request.base_url).rstrip("/")
    text = API_DOC.read_text(encoding="utf-8").replace("{{BASE_URL}}", base_url)
    body = markdown.markdown(text, extensions=["tables", "fenced_code", "toc", "sane_lists"])
    return HTMLResponse(_GUIDE_TEMPLATE.replace("{{BODY}}", body))


_GUIDE_TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Data Center · Downstream Guide</title>
<link rel="stylesheet" href="/static/guide.css">
</head><body><nav class="top"><a href="/">&larr; Dashboard</a><a href="/docs">API docs (Swagger)</a>
<a href="/openapi.json">openapi.json</a></nav><main class="doc">{{BODY}}</main></body></html>"""
