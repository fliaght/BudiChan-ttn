"""Background jobs: one poll loop per source + one cleanup loop."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from . import repository as repo
from .config import Settings, SourceConfig
from .db import Database
from .generators import seconds_to_next_slot
from .ingest import Ingestor
from .timeutil import to_iso, utcnow

log = logging.getLogger("datacenter.scheduler")

MAINTENANCE_INTERVAL = timedelta(hours=6)


class Scheduler:
    def __init__(self, settings: Settings, db: Database, ingestor: Ingestor):
        self.settings = settings
        self.db = db
        self.ingestor = ingestor
        self._tasks: list[asyncio.Task] = []
        self.next_poll_at: dict[str, datetime] = {}
        self.started_at = utcnow()

    def start(self) -> None:
        for source in self.settings.sources:
            if source.polling:
                self._tasks.append(asyncio.create_task(self._poll_loop(source), name=f"poll:{source.id}"))
        self._tasks.append(asyncio.create_task(self._maintenance_loop(), name="maintenance"))
        log.info("Background jobs started: %d polling source(s)", sum(s.polling for s in self.settings.sources))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    def next_poll_iso(self, source_id: str) -> str | None:
        dt = self.next_poll_at.get(source_id)
        return to_iso(dt) if dt else None

    async def _poll_loop(self, source: SourceConfig) -> None:
        while True:
            try:
                await self.ingestor.poll(source)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("[%s] Unexpected error while polling", source.id)
            delay = source.interval_seconds
            if source.generator:
                # Fake sensors report on the clock (for 15 min: :00, :15, :30, :45), like real ones would
                delay = seconds_to_next_slot(utcnow(), source.interval_seconds) + 2
            self.next_poll_at[source.id] = utcnow() + timedelta(seconds=delay)
            await asyncio.sleep(delay)

    async def _maintenance_loop(self) -> None:
        while True:
            try:
                removed = await asyncio.to_thread(self.prune)
                if any(removed.values()):
                    log.info("Removed old data: %s", removed)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Cleanup job failed")
            await asyncio.sleep(MAINTENANCE_INTERVAL.total_seconds())

    def prune(self) -> dict[str, int]:
        s = self.settings
        with self.db.connect() as conn:
            return repo.prune(conn, s.raw_payload_days, s.fetch_log_days, s.readings_days)
