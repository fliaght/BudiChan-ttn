from datetime import datetime, timedelta, timezone

import pytest

from app import repository as repo
from app.generators import demis, seconds_to_next_slot, slot_floor
from app.parsers import get_parser
from app.timeutil import parse_iso, to_iso

NOW = datetime(2026, 11, 28, 13, 50, 12, tzinfo=timezone.utc)
REPORTS_PER_DAY = 720       # one report every 2 minutes
SENSORS = {"vehicles", "cars", "bicycles", "pedestrians", "temperature", "pm2_5", "pm10", "interval_min"}
# + max_speed, but only when something passed


@pytest.fixture
def source(settings):
    return settings.source("demis")


def test_slot_clock():
    assert to_iso(slot_floor(NOW, 900)) == "2026-11-28T13:45:00Z"
    assert seconds_to_next_slot(NOW, 900) == pytest.approx(588)          # 13:50:12 -> 14:00:00


def test_backfill_then_resume(source):
    n_sensors = len(source.options["sensors"])
    reports = demis(source, {}, NOW)["reports"]
    days = source.options["backfill_days"]
    assert len(reports) == n_sensors * days * REPORTS_PER_DAY
    times = sorted({r["time"] for r in reports})
    assert times[-1] == "2026-11-28T13:50:00Z"
    assert all(int(t[14:16]) % 2 == 0 and t.endswith(":00Z") for t in times)        # every even minute

    # Already stored up to the newest slot -> nothing to do
    last = {str(s["id"]): parse_iso(times[-1]) for s in source.options["sensors"]}
    assert demis(source, last, NOW) is None
    # 2 minutes later -> exactly one new report per sensor
    later = demis(source, last, NOW + timedelta(minutes=2))["reports"]
    assert len(later) == n_sensors and {r["time"] for r in later} == {"2026-11-28T13:52:00Z"}


def test_values_are_plausible_and_repeatable(source):
    reports = demis(source, {}, NOW)["reports"]
    assert reports == demis(source, {}, NOW)["reports"]          # same sensor + time -> same values
    for r in reports:
        assert {"sensor_id", "location", "lat", "lon", "time"} | SENSORS <= set(r)
        assert all(isinstance(r[k], int) and r[k] >= 0 for k in ("vehicles", "cars", "pedestrians", "bicycles"))
        assert r["vehicles"] == r["cars"] + r["bicycles"]
        assert ("max_speed" in r) == (r["vehicles"] > 0)          # nothing passed -> no speed
        assert 0 < r.get("max_speed", 1) < 25                      # m/s
        assert -15 < r["temperature"] < 30 and 0 < r["pm2_5"] < r["pm10"] < 60 and r["interval_min"] == 2
    # More cars in the morning rush hour (08:00 local = 07:00 UTC) than at night (03:00 local)
    busy = sum(r["cars"] for r in reports if r["time"][11:13] == "07")
    night = sum(r["cars"] for r in reports if r["time"][11:13] == "02")
    assert busy > 5 * night


def test_parser_formats(source):
    parse = get_parser("demis")
    one = {"sensor_id": 7, "location": "Test", "lat": 1.5, "lon": -2.25, "time": "2026-11-28T14:15:00+01:00",
           "cars": 3, "pedestrians": None, "noise": 41.2}
    result = parse(one, source)
    assert [(d.native_id, d.location, d.latitude, d.longitude) for d in result.devices] == [("7", "Test", 1.5, -2.25)]
    assert {(r.metric, r.value) for r in result.readings} == {("cars", 3.0), ("raw.noise", 41.2)}
    assert to_iso(result.readings[0].ts) == "2026-11-28T13:15:00Z"
    assert len(parse([one, one], source).readings) == 4
    bad = parse({"reports": [{"time": "2026-11-28T13:15:00Z"}, {"sensor_id": "1"}]}, source)
    assert not bad.readings and len(bad.warnings) == 2
    off_map = parse({"sensor_id": "8", "time": "2026-11-28T13:15:00Z", "lat": 95, "lon": 7}, source)
    assert off_map.devices[0].latitude is None and "invalid lat / lon" in off_map.warnings[0]


def test_generate_through_api(make_client):
    c = make_client()
    ingestor, source = c.app.state.ingestor, c.app.state.settings.source("demis")
    first = ingestor.generate(source, now=NOW)
    n_sensors = len(source.options["sensors"])
    assert first.ok and first.readings_new >= n_sensors * 2 * REPORTS_PER_DAY * len(SENSORS)
    assert ingestor.generate(source, now=NOW).unchanged                              # nothing new yet
    assert ingestor.generate(source, now=NOW + timedelta(minutes=2)).readings_new >= n_sensors * len(SENSORS)

    # 13:52 UTC is in the 14:45 German-time slot, together with 13:45 ... 13:50: 4 messages merged
    newest = c.get("/api/v1/latest").json()
    assert list(newest) == ["2026-11-28T14:45:00+01:00"]
    devices = newest["2026-11-28T14:45:00+01:00"]
    assert [d["id"] for d in devices] == ["1", "2", "3"]
    assert devices[0]["location"] == {"name": "Stiftsplatz, Kaiserslautern",
                                      "coordinates": {"latitude": 49.444, "longitude": 7.7687}, "crs": "EPSG:4326"}
    assert SENSORS <= set(devices[0]["sensors"])
    with c.app.state.db.connect() as conn:
        cars = [r["value"] for r in conn.execute(
            "SELECT value FROM reading WHERE device_id = 'demis:1' AND metric = 'cars' "
            "AND ts >= '2026-11-28T13:45:00Z' AND ts < '2026-11-28T14:00:00Z'")]
    assert len(cars) == 4 and devices[0]["sensors"]["cars"] == sum(cars)
    assert len(c.get("/api/v1/day?date=2026-11-28").json()) == 60          # 00:00 to 14:45 German time
    summary = c.get("/api/v1/daysum?date=2026-11-27").json()["2026-11-27"]
    assert [d["id"] for d in summary] == ["1", "2", "3"]
    assert set(summary[0]["sensors"]["cars"]) == {"average", "median", "std_dev"}

    overview = {s["id"]: s for s in c.get("/monitor/api/overview").json()["sources"]}
    assert overview["demis"]["polling"] is True and overview["demis"]["state"] in ("ok", "stale")


def test_migration_moves_coordinates(tmp_path):
    import json
    import sqlite3

    from app.db import MIGRATIONS, Database

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(MIGRATIONS[0] + "PRAGMA user_version = 1;")
    conn.execute("INSERT INTO device (device_id, source_id, native_id, first_seen_at, updated_at, extra) "
                 "VALUES ('demis:1', 'demis', '1', 'x', 'x', ?)", (json.dumps({"lat": 49.4, "lon": 7.7, "k": 1}),))
    conn.commit()
    conn.close()
    assert Database(path).migrate() == len(MIGRATIONS)
    row = sqlite3.connect(path).execute("SELECT latitude, longitude, extra FROM device").fetchone()
    assert row[:2] == (49.4, 7.7) and json.loads(row[2]) == {"k": 1}


def test_clear_source(make_client):
    c = make_client()
    c.app.state.ingestor.generate(c.app.state.settings.source("demis"), now=NOW)
    with c.app.state.db.connect() as conn:
        removed = repo.delete_source(conn, "demis")
        assert removed["device"] == 3 and removed["reading"] > 0
        assert repo.last_ts_by_device(conn, "demis") == {}
        assert repo.table_counts(conn)["reading"] == 0
