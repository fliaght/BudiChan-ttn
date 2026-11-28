"""All SQL lives here. Other modules only call these functions.
To move to another database (for example PostgreSQL), rewrite only this file and db.py.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any, Iterable, Sequence

from .parsers.base import UNMAPPED_PREFIX, DeviceRecord, ReadingRecord
from .timeutil import iso_days_ago, to_iso


def device_id_for(source_id: str, native_id: str) -> str:
    return f"{source_id}:{native_id}"


# ============================ Write ============================

def store_raw(conn: sqlite3.Connection, source_id: str, body: str, received_at: str) -> tuple[int, bool, sqlite3.Row]:
    """Save the raw upstream body (same content is stored once, by hash). Returns (raw_id, is_new, row)."""
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    cur = conn.execute(
        "INSERT OR IGNORE INTO raw_payload (source_id, received_at, sha256, body) VALUES (?, ?, ?, ?)",
        (source_id, received_at, digest, body),
    )
    is_new = cur.rowcount == 1
    row = conn.execute(
        "SELECT id, parse_ok FROM raw_payload WHERE source_id = ? AND sha256 = ?", (source_id, digest)
    ).fetchone()
    return row["id"], is_new, row


def mark_raw_parsed(conn: sqlite3.Connection, raw_id: int, ok: bool, error: str | None = None) -> None:
    conn.execute("UPDATE raw_payload SET parse_ok = ?, parse_error = ? WHERE id = ?", (int(ok), error, raw_id))


def upsert_devices(conn: sqlite3.Connection, source_id: str, devices: Iterable[DeviceRecord], now: str) -> None:
    for d in devices:
        conn.execute(
            """
            INSERT INTO device (device_id, source_id, native_id, name, team, location, latitude, longitude,
                                last_message_at, first_seen_at, updated_at, extra)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (device_id) DO UPDATE SET
                name            = COALESCE(excluded.name, device.name),
                team            = COALESCE(excluded.team, device.team),
                location        = COALESCE(excluded.location, device.location),
                latitude        = COALESCE(excluded.latitude, device.latitude),
                longitude       = COALESCE(excluded.longitude, device.longitude),
                last_message_at = CASE
                    WHEN device.last_message_at IS NULL THEN excluded.last_message_at
                    WHEN excluded.last_message_at IS NULL THEN device.last_message_at
                    ELSE MAX(device.last_message_at, excluded.last_message_at) END,
                updated_at      = excluded.updated_at,
                extra           = excluded.extra
            """,
            (
                device_id_for(source_id, d.native_id), source_id, d.native_id, d.name, d.team, d.location,
                d.latitude, d.longitude, to_iso(d.last_message_at) if d.last_message_at else None, now, now,
                json.dumps(d.extra, ensure_ascii=False),
            ),
        )


def set_device_details(conn: sqlite3.Connection, device_id: str, *, name: str | None, location: str | None,
                       latitude: float | None, longitude: float | None) -> None:
    """Overwrite the given details of a stored device (None = keep the stored value)."""
    conn.execute(
        """UPDATE device SET name = COALESCE(?, name), location = COALESCE(?, location),
                             latitude = COALESCE(?, latitude), longitude = COALESCE(?, longitude)
           WHERE device_id = ?""",
        (name, location, latitude, longitude, device_id))


def insert_readings(conn: sqlite3.Connection, source_id: str, readings: Sequence[ReadingRecord],
                    raw_id: int | None, now: str) -> int:
    """Insert measurements. Skips any (device_id, metric, ts) that already exists. Returns how many were added."""
    before = conn.total_changes
    conn.executemany(
        """INSERT OR IGNORE INTO reading (device_id, metric, ts, value, value_text, raw_id, ingested_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        [
            (device_id_for(source_id, r.native_id), r.metric, to_iso(r.ts), r.value, r.value_text, raw_id, now)
            for r in readings
        ],
    )
    return conn.total_changes - before


def insert_fetch_log(conn: sqlite3.Connection, *, source_id: str, mode: str, started_at: str, ok: bool,
                     duration_ms: int | None = None, http_status: int | None = None, unchanged: bool = False,
                     readings_new: int = 0, raw_id: int | None = None, error: str | None = None,
                     warnings: list[str] | None = None) -> None:
    conn.execute(
        """INSERT INTO fetch_log (source_id, mode, started_at, duration_ms, http_status, ok, unchanged,
                                  readings_new, raw_id, error, warnings)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (source_id, mode, started_at, duration_ms, http_status, int(ok), int(unchanged), readings_new, raw_id,
         error, json.dumps(warnings[:50], ensure_ascii=False) if warnings else None),
    )


def delete_source_readings(conn: sqlite3.Connection, source_id: str) -> int:
    cur = conn.execute("DELETE FROM reading WHERE device_id IN (SELECT device_id FROM device WHERE source_id = ?)",
                       (source_id,))
    return cur.rowcount


def delete_source(conn: sqlite3.Connection, source_id: str) -> dict[str, int]:
    """Delete everything of one source: measurements, devices, raw bodies and log. Cannot be undone."""
    removed = {"reading": delete_source_readings(conn, source_id)}
    for table in ("device", "raw_payload", "fetch_log"):
        removed[table] = conn.execute(f"DELETE FROM {table} WHERE source_id = ?", (source_id,)).rowcount
    return removed


def prune(conn: sqlite3.Connection, raw_days: int, fetch_days: int, reading_days: int) -> dict[str, int]:
    removed = {"raw_payload": 0, "fetch_log": 0, "reading": 0}
    if raw_days > 0:
        removed["raw_payload"] = conn.execute(
            "DELETE FROM raw_payload WHERE received_at < ?", (iso_days_ago(raw_days),)).rowcount
    if fetch_days > 0:
        removed["fetch_log"] = conn.execute(
            "DELETE FROM fetch_log WHERE started_at < ?", (iso_days_ago(fetch_days),)).rowcount
    if reading_days > 0:
        removed["reading"] = conn.execute(
            "DELETE FROM reading WHERE ts < ?", (iso_days_ago(reading_days),)).rowcount
    return removed


# ============================ Read: downstream API ============================

def _in_clause(column: str, values: Sequence[Any]) -> tuple[str, list[Any]]:
    return f"{column} IN ({','.join('?' * len(values))})", list(values)


def list_devices(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM device ORDER BY source_id, CAST(native_id AS INTEGER), native_id").fetchall()


def latest_readings(conn: sqlite3.Connection, device_ids: Sequence[str] | None = None,
                    metrics: Sequence[str] | None = None) -> list[sqlite3.Row]:
    """The newest row for each (device, metric).
    Uses a SQLite feature: with MAX(), the other columns come from the row that has the largest ts.
    """
    where, params = [], []
    if device_ids:
        clause, p = _in_clause("device_id", device_ids)
        where.append(clause); params += p
    if metrics:
        clause, p = _in_clause("metric", metrics)
        where.append(clause); params += p
    sql = ("SELECT id, device_id, metric, MAX(ts) AS ts, value, value_text FROM reading"
           + (f" WHERE {' AND '.join(where)}" if where else "")
           + " GROUP BY device_id, metric ORDER BY device_id, metric")
    return conn.execute(sql, params).fetchall()


def newest_ts(conn: sqlite3.Connection) -> str | None:
    return conn.execute("SELECT MAX(ts) FROM reading").fetchone()[0]


def slot_reports(conn: sqlite3.Connection, *, step_seconds: int, since: str, until: str) -> list[sqlite3.Row]:
    """For /latest and /day: every measurement in [since, until), with the start of its time slot (step_seconds).
    Sorted by slot, device number, metric and time, so the caller can merge each slot with one pass.
    """
    sql = f"""
        SELECT strftime('%Y-%m-%dT%H:%M:%SZ',
                        (CAST(strftime('%s', r.ts) AS INTEGER) / {int(step_seconds)}) * {int(step_seconds)},
                        'unixepoch') AS slot,
               r.device_id, d.native_id, d.location, d.latitude, d.longitude,
               r.metric, r.ts, r.value, r.value_text
        FROM reading r JOIN device d ON d.device_id = r.device_id
        WHERE r.ts >= ? AND r.ts < ?
        ORDER BY slot, CAST(d.native_id AS INTEGER), d.native_id, r.device_id, r.metric, r.ts
    """
    return conn.execute(sql, (since, until)).fetchall()


def devices_between(conn: sqlite3.Connection, since: str, until: str) -> set[str]:
    return {r[0] for r in conn.execute("SELECT DISTINCT device_id FROM reading WHERE ts >= ? AND ts < ?",
                                       (since, until))}


def number_values(conn: sqlite3.Connection, *, since: str, until: str) -> list[sqlite3.Row]:
    """For /daysum: every number measurement in [since, until), sorted by device number and metric."""
    return conn.execute(
        """SELECT r.device_id, d.native_id, d.location, d.latitude, d.longitude, r.metric, r.value
           FROM reading r JOIN device d ON d.device_id = r.device_id
           WHERE r.ts >= ? AND r.ts < ? AND r.value IS NOT NULL
           ORDER BY CAST(d.native_id AS INTEGER), d.native_id, r.device_id, r.metric""",
        (since, until)).fetchall()


def last_ts_by_device(conn: sqlite3.Connection, source_id: str) -> dict[str, str]:
    """{native_id: time of the newest measurement} for every device of a source that has data."""
    rows = conn.execute(
        "SELECT d.native_id, MAX(r.ts) FROM device d JOIN reading r ON r.device_id = d.device_id "
        "WHERE d.source_id = ? GROUP BY d.native_id", (source_id,))
    return {r[0]: r[1] for r in rows}


def distinct_metrics(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT metric, COUNT(*) AS n, MIN(ts) AS first_ts, MAX(ts) AS last_ts FROM reading GROUP BY metric"
    ).fetchall()


# ============================ Read: monitor ============================

def table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("reading", "device", "raw_payload", "fetch_log")}


def reading_summary(conn: sqlite3.Connection, since_24h: str) -> dict[str, Any]:
    row = conn.execute("SELECT MIN(ts) AS first_ts, MAX(ts) AS last_ts, MAX(ingested_at) AS last_ingested_at "
                       "FROM reading").fetchone()
    last_24h = conn.execute("SELECT COUNT(*) FROM reading WHERE ingested_at >= ?", (since_24h,)).fetchone()[0]
    return {**dict(row), "ingested_24h": last_24h}


def source_stats(conn: sqlite3.Connection, source_id: str, since_24h: str) -> dict[str, Any]:
    last = conn.execute("SELECT * FROM fetch_log WHERE source_id = ? ORDER BY id DESC LIMIT 1",
                        (source_id,)).fetchone()
    last_ok = conn.execute("SELECT MAX(started_at) FROM fetch_log WHERE source_id = ? AND ok = 1",
                           (source_id,)).fetchone()[0]
    last_err = conn.execute("SELECT started_at, error FROM fetch_log WHERE source_id = ? AND ok = 0 "
                            "ORDER BY id DESC LIMIT 1", (source_id,)).fetchone()
    consecutive = conn.execute(
        "SELECT COUNT(*) FROM fetch_log WHERE source_id = ? AND ok = 0 AND id > "
        "COALESCE((SELECT MAX(id) FROM fetch_log WHERE source_id = ? AND ok = 1), 0)",
        (source_id, source_id)).fetchone()[0]
    agg = conn.execute(
        "SELECT COUNT(*) AS fetches, COALESCE(SUM(1 - ok), 0) AS failures, AVG(duration_ms) AS avg_ms, "
        "COALESCE(SUM(readings_new), 0) AS readings_new FROM fetch_log WHERE source_id = ? AND started_at >= ?",
        (source_id, since_24h)).fetchone()
    return {
        "last_attempt_at": last["started_at"] if last else None,
        "last_attempt_ok": bool(last["ok"]) if last else None,
        "last_success_at": last_ok,
        "last_error_at": last_err["started_at"] if last_err else None,
        "last_error": last_err["error"] if last_err else None,
        "consecutive_failures": consecutive,
        "fetches_24h": agg["fetches"],
        "failures_24h": agg["failures"],
        "avg_duration_ms_24h": round(agg["avg_ms"]) if agg["avg_ms"] is not None else None,
        "readings_new_24h": agg["readings_new"],
    }


def device_reading_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {r[0]: r[1] for r in conn.execute("SELECT device_id, COUNT(*) FROM reading GROUP BY device_id")}


def recent_fetches(conn: sqlite3.Connection, limit: int = 20) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM fetch_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def hourly_activity(conn: sqlite3.Connection, since: str) -> list[sqlite3.Row]:
    """Totals per hour: rows stored, polls, failed polls. The key is 'YYYY-MM-DDTHH'."""
    return conn.execute(
        """
        SELECT hour, SUM(readings) AS readings, SUM(fetches) AS fetches, SUM(failures) AS failures FROM (
            SELECT substr(ingested_at, 1, 13) AS hour, COUNT(*) AS readings, 0 AS fetches, 0 AS failures
              FROM reading WHERE ingested_at >= ? GROUP BY hour
            UNION ALL
            SELECT substr(started_at, 1, 13), 0, COUNT(*), SUM(1 - ok)
              FROM fetch_log WHERE started_at >= ? GROUP BY 1
        ) GROUP BY hour ORDER BY hour
        """,
        (since, since),
    ).fetchall()


def unmapped_metrics(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT metric, COUNT(*) AS n, MAX(ts) AS last_ts FROM reading WHERE metric LIKE ? GROUP BY metric",
        (UNMAPPED_PREFIX + "%",),
    ).fetchall()


def latest_raw(conn: sqlite3.Connection, source_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM raw_payload WHERE source_id = ? ORDER BY id DESC LIMIT 1",
                        (source_id,)).fetchone()


def raw_ids(conn: sqlite3.Connection, source_id: str) -> list[int]:
    return [r[0] for r in conn.execute("SELECT id FROM raw_payload WHERE source_id = ? ORDER BY id", (source_id,))]


def get_raw(conn: sqlite3.Connection, raw_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM raw_payload WHERE id = ?", (raw_id,)).fetchone()
