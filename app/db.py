"""SQLite connection and table setup (migrations).

To change the tables: ADD a new SQL string at the end of MIGRATIONS (never edit an old one).
On start-up, every migration that has not run yet is run, based on PRAGMA user_version.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

MIGRATIONS: list[str] = [
    # ---- v1: first version ----
    """
    CREATE TABLE raw_payload (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        source_id    TEXT    NOT NULL,
        received_at  TEXT    NOT NULL,
        sha256       TEXT    NOT NULL,
        body         TEXT    NOT NULL,
        parse_ok     INTEGER,             -- NULL = not parsed yet, 1 = ok, 0 = failed
        parse_error  TEXT,
        UNIQUE (source_id, sha256)
    );
    CREATE INDEX idx_raw_source_time ON raw_payload (source_id, received_at);

    CREATE TABLE fetch_log (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        source_id     TEXT    NOT NULL,
        mode          TEXT    NOT NULL,   -- poll | push | reparse
        started_at    TEXT    NOT NULL,
        duration_ms   INTEGER,
        http_status   INTEGER,
        ok            INTEGER NOT NULL,
        unchanged     INTEGER NOT NULL DEFAULT 0,
        readings_new  INTEGER NOT NULL DEFAULT 0,
        raw_id        INTEGER,
        error         TEXT,
        warnings      TEXT                -- JSON list
    );
    CREATE INDEX idx_fetch_source_time ON fetch_log (source_id, started_at);
    CREATE INDEX idx_fetch_time ON fetch_log (started_at);

    CREATE TABLE device (
        device_id        TEXT PRIMARY KEY,    -- "<source_id>:<native_id>"
        source_id        TEXT NOT NULL,
        native_id        TEXT NOT NULL,
        name             TEXT,
        team             TEXT,
        location         TEXT,
        last_message_at  TEXT,                -- last report time, as told by the upstream
        first_seen_at    TEXT NOT NULL,
        updated_at       TEXT NOT NULL,
        extra            TEXT                 -- JSON: any other upstream attributes
    );

    CREATE TABLE reading (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,   -- always grows; used as the sync cursor
        device_id    TEXT NOT NULL,
        metric       TEXT NOT NULL,
        ts           TEXT NOT NULL,                       -- measurement time, UTC
        value        REAL,
        value_text   TEXT,
        raw_id       INTEGER,
        ingested_at  TEXT NOT NULL,
        UNIQUE (device_id, metric, ts)
    );
    CREATE INDEX idx_reading_ts ON reading (ts);
    CREATE INDEX idx_reading_ingested ON reading (ingested_at);
    """,
    # ---- v2: device position, EPSG:4326 (WGS 84, decimal degrees). Moves lat / lon out of the extra JSON ----
    """
    ALTER TABLE device ADD COLUMN latitude REAL;
    ALTER TABLE device ADD COLUMN longitude REAL;
    UPDATE device
       SET latitude = json_extract(extra, '$.lat'), longitude = json_extract(extra, '$.lon'),
           extra = json_remove(extra, '$.lat', '$.lon')
     WHERE json_valid(extra) AND json_extract(extra, '$.lat') IS NOT NULL AND json_extract(extra, '$.lon') IS NOT NULL;
    """,
]

SCHEMA_VERSION = len(MIGRATIONS)


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """One connection per task: commit on success, roll back on error, always close. Thread-safe."""
        conn = self._open()
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def migrate(self) -> int:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            current = conn.execute("PRAGMA user_version").fetchone()[0]
            for version in range(current, SCHEMA_VERSION):
                # Each migration runs in one transaction, so a failure never leaves half-made tables
                conn.executescript(
                    f"BEGIN;\n{MIGRATIONS[version]}\nPRAGMA user_version = {version + 1};\nCOMMIT;"
                )
            return conn.execute("PRAGMA user_version").fetchone()[0]

    def size_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.path) + suffix)
            if p.exists():
                total += p.stat().st_size
        return total
