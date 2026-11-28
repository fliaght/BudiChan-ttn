"""Load settings: config.yaml (structure) + .env / environment variables (secrets and overrides).

Other modules only use the Settings object made here. They never read files or env vars themselves.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
APP_VERSION = "0.1.0"
_SOURCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
AGGREGATES = ("sum", "mean", "max", "min", "last")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class SourceConfig:
    id: str
    name: str
    parser: str
    url: str | None = None              # empty = push only, no polling
    generator: str | None = None        # set = make fake data on a timer instead of polling a URL (app/generators.py)
    enabled: bool = True
    interval_seconds: int = 60
    timeout_seconds: int = 15
    options: dict[str, Any] = field(default_factory=dict)
    field_map: dict[str, str] = field(default_factory=dict)
    # Device details that the upstream does not send: {native_id: {"name", "location", "lat", "lon"}}.
    # They win over what the upstream sends.
    devices: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def polling(self) -> bool:
        return self.enabled and bool(self.url or self.generator)


@dataclass(frozen=True)
class MetricDef:
    key: str
    label: str
    unit: str = ""
    type: str = "number"
    description: str = ""
    aggregate: str = "last"         # how /latest and /day merge the messages in one time slot: AGGREGATES


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    cors_origins: list[str]
    slot_minutes: int
    day_slot_minutes: int
    timezone: str
    db_path: Path
    raw_payload_days: int
    fetch_log_days: int
    readings_days: int
    device_offline_after_minutes: int
    sources: list[SourceConfig]
    metrics: dict[str, MetricDef]
    api_keys: frozenset[str]
    ingest_token: str | None
    log_level: str
    config_path: Path

    def source(self, source_id: str) -> SourceConfig | None:
        return next((s for s in self.sources if s.id == source_id), None)

    @property
    def api_key_required(self) -> bool:
        return bool(self.api_keys)


def _load_dotenv(path: Path) -> None:
    """Very small .env reader: KEY=VALUE lines, # comments. Does not overwrite existing env vars."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def _split_csv(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def _resolve(path: str | Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else BASE_DIR / p


def _device_details(source_id: str, raw: Any) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for native_id, spec in (raw or {}).items():
        spec = dict(spec or {})
        where = f"Source {source_id}, device {native_id}"
        unknown = sorted(set(spec) - {"name", "location", "lat", "lon"})
        if unknown:
            raise ConfigError(f"{where}: unknown keys {unknown} (use name, location, lat, lon)")
        if ("lat" in spec) != ("lon" in spec):
            raise ConfigError(f"{where}: give both lat and lon, or neither")
        if "lat" in spec:
            lat, lon = float(spec["lat"]), float(spec["lon"])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ConfigError(f"{where}: lat must be -90..90 and lon -180..180 (EPSG:4326 decimal degrees)")
            spec["lat"], spec["lon"] = lat, lon
        out[str(native_id)] = spec
    return out


def load_settings(config_path: str | Path | None = None) -> Settings:
    _load_dotenv(BASE_DIR / ".env")
    path = _resolve(config_path or os.environ.get("DC_CONFIG", "config.yaml"))
    if not path.is_file():
        raise ConfigError(f"Config file not found: {path}. Copy the template first: "
                          f"cp config.example.yaml config.yaml")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    server = raw.get("server") or {}
    api = raw.get("api") or {}
    database = raw.get("database") or {}
    retention = raw.get("retention") or {}
    monitor = raw.get("monitor") or {}

    metrics: dict[str, MetricDef] = {}
    for key, spec in (raw.get("metrics") or {}).items():
        spec = spec or {}
        aggregate = str(spec.get("aggregate", "last"))
        if aggregate not in AGGREGATES:
            raise ConfigError(f"Metric {key}: aggregate must be one of {', '.join(AGGREGATES)}, not {aggregate!r}")
        metrics[key] = MetricDef(
            key=key,
            label=str(spec.get("label", key)),
            unit=str(spec.get("unit", "") or ""),
            type=str(spec.get("type", "number")),
            description=str(spec.get("description", "") or ""),
            aggregate=aggregate,
        )

    sources: list[SourceConfig] = []
    for item in raw.get("sources") or []:
        sid = str(item.get("id", ""))
        if not _SOURCE_ID_RE.match(sid):
            raise ConfigError(f"Invalid source id: {sid!r} (use only lowercase letters, digits, _ and -)")
        if any(s.id == sid for s in sources):
            raise ConfigError(f"Duplicate source id: {sid}")
        if not item.get("parser"):
            raise ConfigError(f"Source {sid} has no parser")
        field_map = {str(k): str(v) for k, v in (item.get("field_map") or {}).items()}
        unknown = sorted(set(field_map.values()) - set(metrics))
        if unknown:
            raise ConfigError(f"The field_map of source {sid} points to metrics that are not defined in 'metrics': {unknown}")
        sources.append(
            SourceConfig(
                id=sid,
                name=str(item.get("name", sid)),
                parser=str(item["parser"]),
                url=item.get("url") or None,
                generator=item.get("generator") or None,
                enabled=bool(item.get("enabled", True)),
                interval_seconds=max(5, int(item.get("interval_seconds", 60))),
                timeout_seconds=max(1, int(item.get("timeout_seconds", 15))),
                options=dict(item.get("options") or {}),
                field_map=field_map,
                devices=_device_details(sid, item.get("devices")),
            )
        )

    env = os.environ
    return Settings(
        host=env.get("DC_HOST") or str(server.get("host", "127.0.0.1")),
        port=int(env.get("DC_PORT") or server.get("port", 9010)),
        cors_origins=list(server.get("cors_origins") or []),
        slot_minutes=max(1, int(api.get("slot_minutes", 2))),
        day_slot_minutes=max(1, int(api.get("day_slot_minutes", 15))),
        timezone=str(api.get("timezone", "Europe/Berlin")),
        db_path=_resolve(env.get("DC_DB_PATH") or database.get("path", "data/datacenter.db")),
        raw_payload_days=int(retention.get("raw_payload_days", 30)),
        fetch_log_days=int(retention.get("fetch_log_days", 30)),
        readings_days=int(retention.get("readings_days", 0)),
        device_offline_after_minutes=int(monitor.get("device_offline_after_minutes", 15)),
        sources=sources,
        metrics=metrics,
        api_keys=frozenset(_split_csv(env.get("DC_API_KEYS"))),
        ingest_token=env.get("DC_INGEST_TOKEN") or None,
        log_level=(env.get("DC_LOG_LEVEL") or "INFO").upper(),
        config_path=path,
    )
