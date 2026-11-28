"""Data intake pipeline: get data (poll or push) -> save raw body -> parse -> store -> write log.

Poll and push both end in ingest_payload(), so they always behave the same way.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from . import repository as repo
from .config import APP_VERSION, Settings, SourceConfig
from .db import Database
from .generators import get_generator
from .parsers import ParserError, get_parser
from .timeutil import now_iso, parse_iso, utcnow

log = logging.getLogger("datacenter.ingest")


@dataclass
class IngestOutcome:
    source_id: str
    ok: bool
    unchanged: bool = False
    readings_new: int = 0
    devices: int = 0
    raw_id: int | None = None
    error: str | None = None
    warnings: list[str] = field(default_factory=list)


class Ingestor:
    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self._client: httpx.AsyncClient | None = None

    async def start(self) -> None:
        self._client = httpx.AsyncClient(
            headers={"User-Agent": f"DataCenter/{APP_VERSION}", "Accept": "application/json"},
            follow_redirects=True,
        )

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------ poll
    async def poll(self, source: SourceConfig) -> IngestOutcome:
        if source.generator:
            outcome = await asyncio.to_thread(self.generate, source)
            if outcome.readings_new:
                log.info("[%s] Generated %d measurement(s)", source.id, outcome.readings_new)
            elif not outcome.ok:
                log.warning("[%s] Generator failed: %s", source.id, outcome.error)
            return outcome
        if not source.url:
            return IngestOutcome(source.id, ok=False, error="This source has no url")
        if self._client is None:
            await self.start()
        started_at = now_iso()
        t0 = time.perf_counter()
        status: int | None = None
        try:
            resp = await self._client.get(source.url, timeout=source.timeout_seconds)
            status = resp.status_code
            body = resp.text
            if status != 200:
                raise _FetchError(f"HTTP {status}: {body[:300]}")
            try:
                payload = json.loads(body)
            except ValueError as exc:
                raise _FetchError(f"Response is not valid JSON: {exc}; starts with: {body[:120]!r}") from None
        except (httpx.HTTPError, _FetchError) as exc:
            duration = _ms_since(t0)
            message = str(exc) or type(exc).__name__
            await asyncio.to_thread(self._log_failure, source.id, "poll", started_at, duration, status, message)
            log.warning("[%s] Poll failed (%d ms): %s", source.id, duration, message)
            return IngestOutcome(source.id, ok=False, error=message)

        outcome = await asyncio.to_thread(
            self.ingest_payload, source, body, payload,
            mode="poll", started_at=started_at, duration_ms=_ms_since(t0), http_status=status,
        )
        if outcome.ok and not outcome.unchanged:
            log.info("[%s] Added %d measurement(s) from %d device(s)", source.id, outcome.readings_new, outcome.devices)
        elif not outcome.ok:
            log.warning("[%s] Parse failed: %s", source.id, outcome.error)
        return outcome

    # ------------------------------------------------------------------ device details from config.yaml
    def apply_device_config(self) -> None:
        """Write sources[].devices from config.yaml to devices that are already stored (run at start-up)."""
        with self.db.connect() as conn:
            for source in self.settings.sources:
                for native_id, spec in source.devices.items():
                    repo.set_device_details(conn, repo.device_id_for(source.id, native_id),
                                            name=spec.get("name"), location=spec.get("location"),
                                            latitude=spec.get("lat"), longitude=spec.get("lon"))

    # ------------------------------------------------------------------ fake data (sources with a generator)
    def generate(self, source: SourceConfig, now=None) -> IngestOutcome:
        started_at = now_iso()
        t0 = time.perf_counter()
        try:
            with self.db.connect() as conn:
                last = {k: parse_iso(v) for k, v in repo.last_ts_by_device(conn, source.id).items()}
            payload = get_generator(source.generator)(source, last, now or utcnow())
        except Exception as exc:
            log.exception("[%s] Generator crashed", source.id)
            message = f"Generator crashed: {type(exc).__name__}: {exc}"
            self._log_failure(source.id, "generate", started_at, _ms_since(t0), None, message)
            return IngestOutcome(source.id, ok=False, error=message)
        if payload is None:      # no new report is due yet
            with self.db.connect() as conn:
                repo.insert_fetch_log(conn, source_id=source.id, mode="generate", started_at=started_at, ok=True,
                                      duration_ms=_ms_since(t0), unchanged=True)
            return IngestOutcome(source.id, ok=True, unchanged=True)
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return self.ingest_payload(source, body, payload, mode="generate", started_at=started_at,
                                   duration_ms=_ms_since(t0))

    # ------------------------------------------------------------------ shared store logic (sync, runs in a thread)
    def ingest_payload(self, source: SourceConfig, body: str, payload: Any, *, mode: str,
                       started_at: str | None = None, duration_ms: int | None = None,
                       http_status: int | None = None) -> IngestOutcome:
        started_at = started_at or now_iso()
        parser = get_parser(source.parser)
        with self.db.connect() as conn:
            raw_id, is_new, raw_row = repo.store_raw(conn, source.id, body, started_at)
            if not is_new and raw_row["parse_ok"] == 1:
                # Exactly the same as an earlier body that parsed fine -> nothing new
                repo.insert_fetch_log(conn, source_id=source.id, mode=mode, started_at=started_at, ok=True,
                                      duration_ms=duration_ms, http_status=http_status, unchanged=True,
                                      raw_id=raw_id)
                return IngestOutcome(source.id, ok=True, unchanged=True, raw_id=raw_id)
            try:
                result = parser(payload, source)
            except ParserError as exc:
                return self._parse_failed(conn, source, mode, started_at, duration_ms, http_status, raw_id, str(exc))
            except Exception as exc:  # a bug in the parser must not stop polling
                log.exception("[%s] Parser crashed", source.id)
                return self._parse_failed(conn, source, mode, started_at, duration_ms, http_status, raw_id,
                                          f"Parser crashed: {type(exc).__name__}: {exc}")
            now = now_iso()
            repo.upsert_devices(conn, source.id, _with_device_config(source, result.devices), now)
            new = repo.insert_readings(conn, source.id, result.readings, raw_id, now)
            repo.mark_raw_parsed(conn, raw_id, True)
            repo.insert_fetch_log(conn, source_id=source.id, mode=mode, started_at=started_at, ok=True,
                                  duration_ms=duration_ms, http_status=http_status, readings_new=new,
                                  raw_id=raw_id, warnings=result.warnings)
        return IngestOutcome(source.id, ok=True, readings_new=new, devices=len(result.devices), raw_id=raw_id,
                             warnings=result.warnings)

    def _parse_failed(self, conn, source, mode, started_at, duration_ms, http_status, raw_id, message) -> IngestOutcome:
        repo.mark_raw_parsed(conn, raw_id, False, message)
        repo.insert_fetch_log(conn, source_id=source.id, mode=mode, started_at=started_at, ok=False,
                              duration_ms=duration_ms, http_status=http_status, raw_id=raw_id, error=message)
        return IngestOutcome(source.id, ok=False, raw_id=raw_id, error=message)

    def _log_failure(self, source_id, mode, started_at, duration_ms, http_status, message) -> None:
        with self.db.connect() as conn:
            repo.insert_fetch_log(conn, source_id=source_id, mode=mode, started_at=started_at, ok=False,
                                  duration_ms=duration_ms, http_status=http_status, error=message)

    # ------------------------------------------------------------------ re-parse (after you change field_map or a parser)
    def reparse(self, source: SourceConfig, rebuild: bool = False) -> dict[str, int]:
        parser = get_parser(source.parser)
        stats = {"payloads": 0, "failed": 0, "readings_new": 0, "readings_deleted": 0}
        started_at = now_iso()
        with self.db.connect() as conn:
            if rebuild:
                stats["readings_deleted"] = repo.delete_source_readings(conn, source.id)
            for raw_id in repo.raw_ids(conn, source.id):
                row = repo.get_raw(conn, raw_id)
                stats["payloads"] += 1
                try:
                    result = parser(json.loads(row["body"]), source)
                except Exception as exc:
                    stats["failed"] += 1
                    repo.mark_raw_parsed(conn, raw_id, False, str(exc))
                    continue
                now = now_iso()
                repo.upsert_devices(conn, source.id, _with_device_config(source, result.devices), now)
                stats["readings_new"] += repo.insert_readings(conn, source.id, result.readings, raw_id, now)
                repo.mark_raw_parsed(conn, raw_id, True)
            repo.insert_fetch_log(conn, source_id=source.id, mode="reparse", started_at=started_at,
                                  ok=stats["failed"] == 0, readings_new=stats["readings_new"],
                                  error=f"{stats['failed']} raw body(ies) failed to parse" if stats["failed"] else None)
        return stats


def _with_device_config(source: SourceConfig, devices: list) -> list:
    """Device details from config.yaml (sources[].devices) win over what the upstream sends."""
    for device in devices:
        spec = source.devices.get(device.native_id)
        if not spec:
            continue
        device.name = spec.get("name") or device.name
        device.location = spec.get("location") or device.location
        if "lat" in spec:
            device.latitude, device.longitude = spec["lat"], spec["lon"]
    return devices


class _FetchError(Exception):
    pass


def _ms_since(t0: float) -> int:
    return int((time.perf_counter() - t0) * 1000)
