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
from .timeutil import parse_iso, to_iso, utcnow

log = logging.getLogger("datacenter.scheduler")

MAINTENANCE_INTERVAL = timedelta(hours=6)


def next_poll_delay(now: datetime, newest_message: datetime | None, *, period: float, after: float,
                    fallback: float, retry: float = 5, max_late: float = 60) -> float:
    """Seconds until the next poll of a source that follows its device's broadcasts.

    The device sends every `period` seconds. We poll `after` seconds after the next expected broadcast.
    If that broadcast is late, we check again every `retry` seconds, for up to `max_late` seconds.
    If the device is silent, we fall back to polling every `fallback` seconds (and re-align once it is back).
    """
    if newest_message is None:
        return fallback
    wait = (newest_message + timedelta(seconds=period + after) - now).total_seconds()
    if wait > 0:
        return min(wait, fallback)
    return retry if -wait < max_late else fallback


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
                # Fake sensors report on the clock (for 2 min: every even minute), like real ones would
                delay = seconds_to_next_slot(utcnow(), source.interval_seconds) + 2
            elif source.options.get("follow_broadcast_seconds"):
                # Poll right after the device's next broadcast instead of at random times
                newest = await asyncio.to_thread(self._newest_message, source)
                delay = next_poll_delay(utcnow(), newest, period=float(source.options["follow_broadcast_seconds"]),
                                        after=float(source.options.get("after_broadcast_seconds", 5)),
                                        fallback=source.interval_seconds)
            self.next_poll_at[source.id] = utcnow() + timedelta(seconds=delay)
            await asyncio.sleep(delay)

    def _newest_message(self, source: SourceConfig) -> datetime | None:
        with self.db.connect() as conn:
            times = [parse_iso(t) for t in repo.last_ts_by_device(conn, source.id).values()]
        return max(times, default=None)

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
