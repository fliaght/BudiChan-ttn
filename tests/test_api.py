import dataclasses
import json
from datetime import timedelta

from app import repository as repo

from .conftest import fixture_json, fixture_text, ingest

N_HISTORY = len(fixture_json("track2_kit6.json")["verlauf"])
N_READINGS = N_HISTORY * 2


def test_ingest_dedup(make_client):
    c = make_client()
    first = ingest(c)
    assert first.ok and first.readings_new == N_READINGS
    again = ingest(c)
    assert again.ok and again.unchanged and again.readings_new == 0


def loc(name, lat=None, lon=None):
    coords = {"latitude": lat, "longitude": lon} if lat is not None else None
    return {"name": name, "coordinates": coords, "crs": "EPSG:4326"}


def push_demis(client, reports):
    source = client.app.state.settings.source("demis")
    payload = {"reports": reports}
    return client.app.state.ingestor.ingest_payload(source, json.dumps(payload), payload, mode="push")


A = loc("A", 49.5, 7.75)          # coordinates from the first report are kept for the later ones
B = loc("B")

REPORTS = [
    {"sensor_id": "1", "location": "A", "lat": 49.5, "lon": 7.75, "time": "2026-11-20T10:01:00Z", "cars": 5,
     "temperature": 3.5, "pm2_5": 6.0, "max_speed": 8.2, "interval_min": 2},
    {"sensor_id": "1", "location": "A", "time": "2026-11-20T10:09:00Z", "cars": 7,        # later, same slot
     "pm2_5": 7.0, "max_speed": 9.6, "interval_min": 3},
    {"sensor_id": "2", "location": "B", "time": "2026-11-20T10:14:59Z", "cars": 1, "note": "hi"},
    {"sensor_id": "1", "location": "A", "time": "2026-11-20T10:15:00Z", "cars": 9, "temperature": 3.1},
    {"sensor_id": "1", "location": "A", "time": "2026-11-20T23:10:00Z", "cars": 100},      # 00:10 German time = next day
]


def test_day_groups_by_slot_in_local_time(make_client):
    c = make_client()
    ingest(c)                     # kit 6 reports every 2 minutes, 12:15:22 to 12:59:22 UTC = 13:15 to 13:59 German time
    body = c.get("/api/v1/day?date=2026-11-28").json()
    assert len(body) == 23                                    # one 2-minute recording per message
    assert list(body)[0] == "2026-11-28T13:14:00+01:00" and list(body)[-1] == "2026-11-28T13:58:00+01:00"
    assert body["2026-11-28T13:58:00+01:00"] == [{"id": "6", "location": loc(None),
                                                  "sensors": {"vehicles": 0, "interval_min": 2}}]
    assert type(body["2026-11-28T13:58:00+01:00"][0]["sensors"]["vehicles"]) is int
    assert list(c.get("/api/v1/latest").json()) == ["2026-11-28T13:58:00+01:00"]   # day ends where latest is
    assert c.get("/api/v1/day?date=2026-11-27").json() == {}


def test_day_merges_messages_in_a_slot_and_local_day_edges(make_client):
    c = make_client(day_slot_minutes=15)         # long day slots, so one slot holds several messages
    push_demis(c, REPORTS)
    # Two messages of sensor 1 in the 11:00 slot: counts summed, levels averaged, max_speed = highest,
    # interval_min = newest. Temperature came only once, so it is that one value.
    assert c.get("/api/v1/day?date=2026-11-20").json() == {
        "2026-11-20T11:00:00+01:00": [{"id": "1", "location": A,
                                       "sensors": {"cars": 12, "interval_min": 3, "max_speed": 9.6, "pm2_5": 6.5,
                                                   "temperature": 3.5}},
                                      {"id": "2", "location": B, "sensors": {"cars": 1, "raw.note": "hi"}}],
        "2026-11-20T11:15:00+01:00": [{"id": "1", "location": A, "sensors": {"cars": 9, "temperature": 3.1}}],
    }
    assert c.get("/api/v1/day?date=2026-11-21").json() == {
        "2026-11-21T00:00:00+01:00": [{"id": "1", "location": A, "sensors": {"cars": 100}}]}


def test_day_across_clock_change(make_client):
    c = make_client()           # 2026-10-25: clocks go back, the day has 25 hours
    push_demis(c, [{"sensor_id": "1", "time": "2026-10-24T22:00:00Z", "cars": 1},     # 00:00+02:00
                   {"sensor_id": "1", "time": "2026-10-25T22:59:00Z", "cars": 2},     # 23:59+01:00
                   {"sensor_id": "1", "time": "2026-10-25T23:00:00Z", "cars": 3}])    # next day
    assert list(c.get("/api/v1/day?date=2026-10-25").json()) == ["2026-10-25T00:00:00+02:00",
                                                                "2026-10-25T23:58:00+01:00"]


def test_latest(make_client):
    c = make_client()
    assert c.get("/api/v1/latest").json() == {}
    push_demis(c, REPORTS[:4])                   # newest slot: 10:14 to 10:16 UTC, with sensors 1 and 2
    assert c.get("/api/v1/latest").json() == {
        "2026-11-20T11:14:00+01:00": [{"id": "1", "location": A, "sensors": {"cars": 9, "temperature": 3.1}},
                                      {"id": "2", "location": B, "sensors": {"cars": 1, "raw.note": "hi"}}]}


def test_latest_waits_until_every_device_has_sent(make_client):
    import time

    from app.generators import seconds_to_next_slot, slot_floor
    from app.timeutil import to_iso, utcnow

    if seconds_to_next_slot(utcnow(), 120) < 5:
        time.sleep(5)                            # do not run across the end of a slot
    current = slot_floor(utcnow(), 120)
    before = current - timedelta(seconds=120)
    c = make_client()
    push_demis(c, [{"sensor_id": "1", "time": to_iso(before), "cars": 1},
                   {"sensor_id": "2", "time": to_iso(before), "cars": 2},
                   {"sensor_id": "1", "time": to_iso(current), "cars": 3}])
    # Sensor 2 has not sent in the current slot yet -> latest is still the complete slot before
    assert [d["id"] for d in list(c.get("/api/v1/latest").json().values())[0]] == ["1", "2"]
    assert list(c.get("/api/v1/latest").json()) == [to_local(before)]
    assert to_local(current) not in c.get(f"/api/v1/day?date={to_local(current)[:10]}").json()
    # Sensor 2 sends -> the current slot is complete and shows up at once, in latest and in day
    push_demis(c, [{"sensor_id": "2", "time": to_iso(current), "cars": 4}])
    assert list(c.get("/api/v1/latest").json()) == [to_local(current)]
    assert to_local(current) in c.get(f"/api/v1/day?date={to_local(current)[:10]}").json()


def test_day_with_longer_slots_leaves_out_the_running_one(make_client):
    from app.generators import slot_floor
    from app.timeutil import to_iso, utcnow

    running = slot_floor(utcnow(), 900)
    finished = running - timedelta(minutes=15)
    c = make_client(day_slot_minutes=15)
    push_demis(c, [{"sensor_id": "1", "time": to_iso(finished), "cars": 1},
                   {"sensor_id": "1", "time": to_iso(running), "cars": 2}])
    for when in (finished, running):
        day = c.get(f"/api/v1/day?date={to_local(when)[:10]}").json()
        assert (to_local(when) in day) == (when == finished)


def to_local(dt):
    from app.timeutil import get_zone, to_local_iso
    return to_local_iso(dt, get_zone("Europe/Berlin"))


def test_daysum(make_client):
    c = make_client()
    push_demis(c, REPORTS)
    body = c.get("/api/v1/daysum?date=2026-11-20").json()
    assert list(body) == ["2026-11-20"]
    one, two = body["2026-11-20"]
    assert (one["id"], one["location"], two["id"], two["location"]) == ("1", A, "2", B)
    # Every value of the day counts (5, 7, 9), not only the last one per slot; 00:10 next day is left out
    assert one["sensors"]["cars"] == {"average": 7.0, "median": 7, "std_dev": 1.63}
    assert one["sensors"]["temperature"] == {"average": 3.3, "median": 3.3, "std_dev": 0.2}
    assert two["sensors"] == {"cars": {"average": 1.0, "median": 1, "std_dev": 0.0}}     # text values are skipped
    assert c.get("/api/v1/daysum?date=2026-11-01").json() == {"2026-11-01": []}


def test_errors_and_removed_endpoints(make_client):
    c = make_client()
    bad = c.get("/api/v1/day?date=28.11.2026")
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_parameter"
    assert c.get("/api/v1/daysum?date=2026-02-30").status_code == 422
    for path in ("data", "status", "devices", "readings", "timeseries", "metrics"):
        assert c.get(f"/api/v1/{path}").status_code == 404


def test_api_key(make_client):
    c = make_client(api_keys=frozenset({"secret"}))
    for path in ("latest", "day", "daysum"):
        r = c.get(f"/api/v1/{path}")
        assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"
        assert c.get(f"/api/v1/{path}", headers={"X-API-Key": "secret"}).status_code == 200
    assert c.get("/api/v1/latest?api_key=secret").status_code == 200


def test_push_ingest(make_client):
    closed = make_client()
    assert closed.post("/api/v1/ingest/track2", content="{}").status_code == 404

    c = make_client(ingest_token="tok")
    body = fixture_text("track2_kit6.json")
    assert c.post("/api/v1/ingest/track2", content=body).status_code == 401
    r = c.post("/api/v1/ingest/track2", content=body, headers={"Authorization": "Bearer tok"})
    assert r.status_code == 200 and r.json()["data"]["readings_new"] == N_READINGS
    assert c.post("/api/v1/ingest/nope", content=body, headers={"X-Ingest-Token": "tok"}).status_code == 404


def test_parse_failure_is_logged(make_client):
    c = make_client()
    out = ingest(c, "track2_error.json")
    assert not out.ok and "Kit 9" in out.error
    fetch = c.get("/monitor/api/overview").json()["recent_fetches"][0]
    assert fetch["ok"] is False


def test_reparse_after_mapping_change(make_client, settings):
    c = make_client()
    ingest(c)
    # A maintainer changes the field map (count no longer maps to vehicles), then rebuilds from the raw bodies
    src = settings.source("track2")
    new_src = dataclasses.replace(src, field_map={**src.field_map, "count": "interval_min"})
    stats = c.app.state.ingestor.reparse(new_src, rebuild=True)
    assert stats["readings_deleted"] == N_READINGS and stats["failed"] == 0
    with c.app.state.db.connect() as conn:
        assert "vehicles" not in {r["metric"] for r in repo.distinct_metrics(conn)}


def test_monitor_pages(make_client):
    c = make_client()
    ingest(c)
    ov = c.get("/monitor/api/overview").json()
    assert len(ov["hourly"]) == 24 and ov["database"]["tables"]["reading"] == N_READINGS
    assert c.get("/").status_code == 200
    guide = c.get("/guide")
    assert guide.status_code == 200 and "<h1" in guide.text and "{{BASE_URL}}" not in guide.text
    assert c.get("/healthz").json()["ok"] is True
    assert c.get("/monitor/api/raw/track2/latest").json()["body"]["kit"] == 6


def _with_track2_devices(settings, devices):
    sources = [dataclasses.replace(s, devices=devices) if s.id == "track2" else s for s in settings.sources]
    return {"sources": sources}


def test_device_config_sets_location(make_client, settings):
    plain = make_client()
    ingest(plain)                                    # kit 6 has no location upstream
    assert plain.get("/api/v1/latest").json()["2026-11-28T13:58:00+01:00"][0]["location"] == loc(None)

    # At start-up the details from config.yaml are written to the stored device ...
    lab = {"6": {"location": "Lab", "lat": 49.44, "lon": 7.77}}
    c = make_client(**_with_track2_devices(settings, lab))
    assert c.get("/api/v1/latest").json()["2026-11-28T13:58:00+01:00"][0]["location"] == loc("Lab", 49.44, 7.77)
    # ... and they also win over the upstream on every new message
    body = fixture_json("track2_kit6.json") | {"standort": "Somewhere else"}
    c.app.state.ingestor.ingest_payload(c.app.state.settings.source("track2"), json.dumps(body), body, mode="poll")
    assert c.get("/api/v1/day?date=2026-11-28").json()["2026-11-28T13:14:00+01:00"][0]["location"]["name"] == "Lab"


def test_device_config_is_checked():
    import pytest

    from app.config import ConfigError, _device_details

    assert _device_details("x", {4: {"lat": "49.5", "lon": 7}}) == {"4": {"lat": 49.5, "lon": 7.0}}
    for bad in ({"4": {"lat": 49.5}}, {"4": {"lat": 91, "lon": 7}}, {"4": {"place": "x"}}):
        with pytest.raises(ConfigError):
            _device_details("x", bad)


def test_next_poll_delay_follows_the_broadcast():
    from datetime import datetime, timezone

    from app.scheduler import next_poll_delay

    sent = datetime(2026, 11, 28, 18, 14, 26, tzinfo=timezone.utc)          # last broadcast
    at = lambda seconds: sent + timedelta(seconds=seconds)                 # noqa: E731
    kw = {"period": 120, "after": 5, "fallback": 120}
    assert next_poll_delay(at(6), sent, **kw) == 119           # just polled: wait for the next one (+5 s)
    assert next_poll_delay(at(125), sent, **kw) == 5           # expected one is late: check again in 5 s
    assert next_poll_delay(at(184), sent, **kw) == 5           # still inside the 60 s we wait for it
    assert next_poll_delay(at(300), sent, **kw) == 120         # device silent: normal polling
    assert next_poll_delay(at(0), None, **kw) == 120           # no data yet
    assert next_poll_delay(at(-200), sent, **kw) == 120        # never wait longer than the fallback
