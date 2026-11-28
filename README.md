# BudiChan-ttn · LoRa Data Center

A small data center for LoRa sensor devices. It pulls sensor messages from a LoRa / TTN gateway on a schedule, stores them in SQLite, and gives them to downstream apps through a simple HTTP API. A web dashboard shows the health of the whole pipeline.

It was built for the 42 Kaiserslautern hackathon (Track2). Our device there is **kit 4**: it counts cars, bicycles and pedestrians, and measures temperature, fine dust (PM2.5 / PM10) and peak speed.

- **Simple API**: three endpoints (`latest`, `day`, `daysum`) for downstream apps. A new 2-minute recording right after every LoRa broadcast, 15-minute recordings for a whole day, German local time, locations in EPSG:4326.
- **Config instead of code**: upstream field names, units, merge rules and device locations live in one config file ([`config.example.yaml`](config.example.yaml) is the template).
- **Nothing gets lost**: every raw upstream message is saved, so data can be parsed again after a mapping change. Unknown fields are kept as `raw.<field>`.
- **Demo data**: the built-in *Demis system* makes realistic fake sensor data, so frontends can be built before all sensors work.
- **Easy to run**: one script, Docker, or systemd. Works well behind a Cloudflare Tunnel.

| Address (default `http://127.0.0.1:9010`) | Use |
|---|---|
| `/` | Monitor dashboard: data sources, devices, amount of stored data, database status, pull log |
| `/guide` | **Downstream guide** (rendered from [docs/API.md](docs/API.md)). Send this link to downstream users |
| `/docs` | API docs (Swagger). Generated automatically; you can try calls online |
| `/api/v1/latest` | The newest complete recording (all devices in the newest 2-minute time slot) |
| `/api/v1/day?date=YYYY-MM-DD` | One day (German time) in 15-minute recordings, oldest first |
| `/api/v1/daysum?date=YYYY-MM-DD` | Average, median and standard deviation of every sensor of every device for one day |
| `/healthz` | Liveness check |

Example: `GET /api/v1/latest`

```json
{
  "2026-11-28T19:14:00+01:00": [
    {
      "id": "4",
      "location": {
        "name": "42 Kaiserslautern",
        "coordinates": { "latitude": 49.440346, "longitude": 7.771338 },
        "crs": "EPSG:4326"
      },
      "sensors": { "vehicles": 2, "cars": 2, "bicycles": 0, "pedestrians": 1,
                   "temperature": 5.1, "pm2_5": 5.6, "pm10": 9.2, "max_speed": 13.6, "interval_min": 2 }
    }
  ]
}
```

## Quick start

You need Python 3.12 or newer (or Docker).

```bash
git clone https://github.com/fliaght/BudiChan-ttn.git
cd BudiChan-ttn
cp .env.example .env     # optional: set DC_API_KEYS here (see below)
./run.sh                 # first run creates config.yaml and .venv, installs packages; listens on 127.0.0.1:9010
```

Then open <http://127.0.0.1:9010>.

Or with Docker:

```bash
cp -n config.example.yaml config.yaml
mkdir -p data && docker compose up -d --build
```

### Config files

| File | In git? | What it holds |
|---|---|---|
| `config.example.yaml` | yes | The template: every setting, with comments. The tests use it |
| `config.yaml` | **no** | The settings of your installation (sources, sensors, devices). Made from the template |
| `.env.example` | yes | Template for secrets |
| `.env` | **no** | Secrets: API keys (`DC_API_KEYS`), push token (`DC_INGEST_TOKEN`) |

Everything below that says `config.yaml` means your own copy. When the template gets new settings, copy them over by hand.

### Making it public

Use a Cloudflare Tunnel to point your public domain at `http://localhost:9010` (see [deploy/cloudflared.example.yml](deploy/cloudflared.example.yml)).
**Before you make it public**, set `DC_API_KEYS` in `.env` (see [.env.example](.env.example)). Otherwise anyone can read the data endpoints.
The dashboard itself needs no key. If you want to limit who can see it too, add an Access policy for `/` in Cloudflare Zero Trust.

To keep it running long term, use systemd: [deploy/datacenter.service](deploy/datacenter.service).

## How it fits together

```
Upstream gateway ──(GET right after each LoRa broadcast)──┐
Upstream push ──(POST, optional)──────────────────────────┼─► ingest.py ─► parsers/<format>.py ─► repository.py ─► SQLite
Demis demo data ──(every 2 min)───────────────────────────┘
                                                              saves the    turns it into one      the only
                                                              raw payload  common structure       SQL layer
                                                                  │
                                                                  ▼
                                                              fetch_log (result of every pull; used by the dashboard)

Downstream ──► /api/v1/latest | day | daysum   (app/api/v1.py, contract in app/api/schemas.py)
Browser    ──► /                               (app/static/ + app/api/monitor.py)
```

Each layer only depends on the layer below it. A change usually touches only one file:

| What you want to change | Where to change it |
|---|---|
| Upstream URL, pull interval, add or remove data sources | `config.yaml` → `sources` |
| Poll right after each broadcast (period, delay) | `config.yaml` → `sources` → `options.follow_broadcast_seconds` / `after_broadcast_seconds` |
| Upstream field renamed / new sensor field | `config.yaml` → `field_map` + `metrics` |
| Unit, display name or description of a metric | `config.yaml` → `metrics` |
| How a sensor is merged inside one time slot (sum / mean / max / min / last) | `config.yaml` → `metrics` → `aggregate` |
| Location name / coordinates of a device the upstream does not describe | `config.yaml` → `sources` → `devices` (restart; it wins over the upstream) |
| Length of the time slots (`latest` / `day`) / the time zone of "a day" | `config.yaml` → `api.slot_minutes` / `api.day_slot_minutes` / `api.timezone` |
| Upstream JSON **structure** changed / a whole new format | `app/parsers/` (add or edit a parser) |
| Database tables | `app/db.py` → add a new entry at the end of `MIGRATIONS` |
| Switch to PostgreSQL or similar | Rewrite `app/db.py` + `app/repository.py`; nothing else changes |
| The API for downstream users | `app/api/v1.py` + `app/api/schemas.py`, and update `docs/API.md` too |
| The dashboard | `app/static/`, `app/api/monitor.py` (not a promise to downstream users; change freely) |

## Sensors of kit 4

Kit 4 sends one message every 2 minutes through the 42 Kaiserslautern Track2 gateway. The kit 4 team **re-uses the gateway's fields** for its own sensors, so some upstream names do not match their meaning (for example `laerm` means "noise", but here it carries the number of cars). The config file maps them:

| Upstream field | API name | Unit | Meaning | Merged in a 15-minute `day` recording by |
|---|---|---|---|---|
| `count` | `vehicles` | count | Cars + bicycles (used for the official hackathon scoring) | sum |
| `laerm` | `cars` | count | Cars detected | sum |
| `feuchte` | `bicycles` | count | Bicycles detected | sum |
| `richtung` | `pedestrians` | count | Pedestrians detected | sum |
| `temperatur` | `temperature` | °C | Air temperature (BMP280); missing when the sensor is disconnected | mean |
| `feinstaub_pm25` | `pm2_5` | µg/m³ | Fine dust (PM2.5) | mean |
| `feinstaub_pm10` | `pm10` | µg/m³ | Dust (PM10) | mean |
| `geschwindigkeit` | `max_speed` | m/s | Highest speed in the 2-minute window (× 3.6 for km/h) | max |
| `intervall_min` | `interval_min` | min | Report interval | last |

## Database

SQLite. The file is `data/datacenter.db` (WAL mode). Four tables:

| Table | Contents |
|---|---|
| `reading` | Readings, long table: one row = (device, metric, time, value). New sensors need no table change |
| `device` | Device info (kit number, team, location name, latitude / longitude in EPSG:4326, last report time) |
| `raw_payload` | Raw upstream JSON, de-duplicated by content. Can be parsed again while it is kept |
| `fetch_log` | Result, duration and error of every pull / push / re-parse |

De-duplication rule: for the same (`device_id`, `metric`, `ts`) we keep only the first value we got. The upstream `verlauf` always returns the last 20 or so entries. So pulling again never creates duplicates, and after a short outage we fill the gap automatically (as long as the gap is shorter than what the upstream keeps).

## Demis system (demo data)

The source `demis` in `config.yaml` makes **fake** sensor data, so downstream users can work with all sensors before every sensor of kit 4 is connected:
3 sensors in Kaiserslautern, each sending the same sensors as kit 4 every 2 minutes, on the clock (every even minute).

- On the first start it fills in the last `backfill_days` days (2). After a restart it fills the gap.
- The data goes through the normal path (`app/generators.py` makes the reports → `app/parsers/demis.py` reads them → database), so it looks exactly like real data in the API. In the API the devices are `1` to `3`.
- The values are random but repeatable: the same sensor and time always give the same numbers.
- Change sensors, places or traffic levels: `config.yaml` → `sources` → `demis` → `options.sensors`, then restart.
- Make the next report now: `.venv/bin/python -m app.cli poll demis`

**Remove the demo data** when the real sensors are online:
1. In `config.yaml`, set `enabled: false` for `demis` (or delete the source), then restart the service.
2. `.venv/bin/python -m app.cli clear demis --yes` (deletes its measurements, devices, raw data and log).

## What to do when the upstream data changes

**A field is renamed or added** (the most common case):
1. New fields are not lost. They are first stored as `raw.<field name>`, and the dashboard shows them under "Unmapped upstream fields".
2. Add the new metric under `metrics` in `config.yaml`, and add `upstream field: metric name` under `field_map`.
3. Restart the service.
4. Re-process the old data with the new mapping too:
   ```bash
   .venv/bin/python -m app.cli reparse track2 --rebuild --yes
   ```
   (`--rebuild` first deletes this source's readings and then rebuilds them from `raw_payload`. It can only restore data that is still inside the raw payload keep time, 30 days by default. Without `--rebuild` it only adds and never deletes.)

**The JSON structure changed**: edit `app/parsers/kl_track2.py`, save the new sample in `tests/fixtures/` and add a test, then re-parse as above.

**Add a new upstream**: create a new parser in `app/parsers/` and register it in `app/parsers/__init__.py`, then add an entry under `sources` in `config.yaml`. Note: the API shows only the device number as `id`, so a new source must not reuse device numbers of other sources.

**The upstream starts pushing data** (for example a TTN webhook): set `DC_INGEST_TOKEN` in `.env`, and let the upstream call `POST /api/v1/ingest/<source ID>` with the header `Authorization: Bearer <token>`. Push and pull use the same parsing and storing code. Leave the source's `url` empty to only accept pushes and not pull.

## Admin commands

```bash
.venv/bin/python -m app.cli poll                 # pull once now
.venv/bin/python -m app.cli stats                # short summary of the database
.venv/bin/python -m app.cli clear demis --yes    # delete ALL data of one source (e.g. the demo data)
.venv/bin/python -m app.cli prune                # clean up old data by the keep rules (runs every 6 hours while the service is up)
.venv/bin/python -m app.cli reparse track2       # parse the saved raw payloads again
```

Backup: you can safely back up while the service is running: `sqlite3 data/datacenter.db ".backup backup.db"`.

## Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

The tests use real upstream samples in `tests/fixtures/` and do not use the network. GitHub Actions runs them on every push.

## Promises to downstream users

See [docs/API.md](docs/API.md) (online at `/guide`). Key points: three endpoints, `latest`, `day` and `daysum`. `latest` and `day` return `{"<slot start time>": [{"id", "location": {"name", "coordinates": {"latitude", "longitude"}, "crs": "EPSG:4326"}, "sensors": {...}}, ...]}`; `daysum` returns `{"<date>": [{"id", "location", "sensors": {"<sensor>": {"average", "median", "std_dev"}}}]}`. Times are German local time with offset (`+01:00` / `+02:00`); the database itself stores UTC. Inside v1 we only add things (new sensors, new fields) and never change them.
When you change the API, please also update the examples and the "Change log" in that document.

## License

See [LICENSE](LICENSE).
