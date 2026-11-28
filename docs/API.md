# Data Center · Downstream Guide

> API version **v1** · Last updated 2026-11-28
>
> Base URL: `{{BASE_URL}}/api/v1` · Interactive docs (you can try calls online): [{{BASE_URL}}/docs]({{BASE_URL}}/docs)

Each LoRa device carries several sensors. It packs the readings of all its sensors into one message.
This API has **three endpoints**:

| Endpoint | What you get |
|---|---|
| `GET /api/v1/latest` | The newest recording |
| `GET /api/v1/day?date=2026-11-28` | One day in 15-minute recordings (96 per day) |
| `GET /api/v1/daysum?date=2026-11-28` | Average, median and standard deviation of every sensor of every device, for one day |

A **recording** is one time slot with the data of every device in it:

- `latest` gives **2-minute** recordings. Every device sends one LoRa message every 2 minutes, so it normally holds one message per device. **A new one comes every 2 minutes, right after the LoRa broadcast.**
- `day` gives **15-minute** recordings, so a whole day is only 96 points. The about 7 messages of each device in the 15 minutes are merged (counts added up, temperature and dust averaged, highest speed).
Every device in a response looks the same:

```json
{
  "id": "1",
  "location": {
    "name": "Stiftsplatz, Kaiserslautern",
    "coordinates": { "latitude": 49.444, "longitude": 7.7687 },
    "crs": "EPSG:4326"
  },
  "sensors": {
    "vehicles": 5, "cars": 4, "bicycles": 1, "pedestrians": 31,
    "temperature": 5.7, "pm2_5": 8.4, "pm10": 13.9, "max_speed": 9.4, "interval_min": 2
  }
}
```

`id` is the device, `location` is where it is (place name + EPSG:4326 coordinates), `sensors` holds all its readings.

---

## 1. Quick start

```bash
curl -H "X-API-Key: <your-key>" {{BASE_URL}}/api/v1/latest
curl -H "X-API-Key: <your-key>" "{{BASE_URL}}/api/v1/day?date=2026-11-28"
curl -H "X-API-Key: <your-key>" "{{BASE_URL}}/api/v1/daysum?date=2026-11-28"
```

---

## 2. Time

- **All times are German local time**, with the offset at the end: `+01:00` in winter, `+02:00` in summer. Example: `2026-11-28T19:14:00+01:00`. Every common programming language can read this format directly.
- **A day** is 00:00 to 24:00 German time. On the two days a year when the clocks change, a day has 23 or 25 hours.
- **Time slots**: the time of a recording is the **start** of its slot.
  - `latest`: 2 minutes, like the LoRa broadcast, starting at every even minute (`:00`, `:02`, `:04`, …). `19:14:00` holds everything sent from 19:14:00 to 19:15:59.
  - `day`: 15 minutes, starting at `:00`, `:15`, `:30` and `:45`. `19:15:00` holds everything sent from 19:15:00 to 19:29:59.
- **When a recording shows up**: we fetch new data a few seconds after each LoRa broadcast. A `latest` recording shows up **as soon as every device has sent its message** for that slot, and at the latest when its 2 minutes are over. A `day` recording shows up when its 15 minutes are over. You never get a half-filled recording.

---

## 3. `GET /api/v1/latest`: the newest recording

No parameters. You get the newest complete recording:

```json
{
  "2026-11-28T19:14:00+01:00": [
    {
      "id": "1",
      "location": {
        "name": "Stiftsplatz, Kaiserslautern",
        "coordinates": { "latitude": 49.444, "longitude": 7.7687 },
        "crs": "EPSG:4326"
      },
      "sensors": { "bicycles": 1, "cars": 4, "interval_min": 2, "max_speed": 9.4, "pedestrians": 31, "pm10": 13.9, "pm2_5": 8.4, "temperature": 5.7, "vehicles": 5 }
    },
    {
      "id": "4",
      "location": { "name": "42 Kaiserslautern", "coordinates": { "latitude": 49.440346, "longitude": 7.771338 }, "crs": "EPSG:4326" },
      "sensors": { "bicycles": 0, "cars": 2, "interval_min": 2, "max_speed": 13.6, "pedestrians": 1, "pm10": 9.2, "pm2_5": 5.6, "temperature": 5.1, "vehicles": 2 }
    }
  ]
}
```

| Part | Meaning |
|---|---|
| Key | The time of the recording (start of the slot) |
| List | Every device that sent data in that slot, normally with exactly one message. (If a device ever sends twice in one slot, the two are merged, see [6.](#6-devices-and-sensors)) |
| `id` | Device ID, as text, e.g. `"1"` |
| `location` | Where the device is installed. Always an object, see below |
| `sensors` | All sensor readings of the slot: `{ sensor name: value }`. A sensor that sent no value is left out |

**`location`**

| Field | Meaning |
|---|---|
| `name` | Place name, as text. `null` if not known |
| `coordinates` | Position: `latitude` (degrees north, −90 to 90) and `longitude` (degrees east, −180 to 180), in decimal degrees. `null` if not known |
| `crs` | The coordinate system of `coordinates`. Always `"EPSG:4326"` (WGS 84, the system GPS uses) |

The fields are named, so you never need to guess the order. Some tools want **[latitude, longitude]** (for example Leaflet), others want **[longitude, latitude]** (GeoJSON, OpenLayers, Mapbox). Build the order your tool needs.

- `latest` changes every 2 minutes, a few seconds after the LoRa broadcast (see [2. Time](#2-time)).
- A device that sent nothing in that slot (for example because it is offline) is not in the list.
- No data at all yet → `{}`.

---

## 4. `GET /api/v1/day`: one day in 15-minute recordings

| Parameter | Meaning | Example |
|---|---|---|
| `date` | The day, `YYYY-MM-DD`. Default: today | `date=2026-11-28` |

Same shape as `latest`, but with **15-minute** recordings, **oldest first**. All messages of a device in the 15 minutes are merged into one entry (see the last column in [6.](#6-devices-and-sensors)):

```json
{
  "2026-11-28T00:00:00+01:00": [
    { "id": "1", "location": { "name": "Stiftsplatz, Kaiserslautern", "coordinates": { "latitude": 49.444, "longitude": 7.7687 }, "crs": "EPSG:4326" },
      "sensors": { "bicycles": 0, "cars": 6, "interval_min": 2, "max_speed": 9.3, "pedestrians": 11, "pm10": 11.0, "pm2_5": 6.7, "temperature": 2.1, "vehicles": 6 } },
    { "id": "4", "location": { "name": "42 Kaiserslautern", "coordinates": { "latitude": 49.440346, "longitude": 7.771338 }, "crs": "EPSG:4326" },
      "sensors": { "bicycles": 0, "cars": 0, "interval_min": 2, "pedestrians": 0, "pm10": 8.1, "pm2_5": 4.9, "temperature": 1.8, "vehicles": 0 } }
  ],
  "2026-11-28T00:15:00+01:00": [ ... ],
  "2026-11-28T00:30:00+01:00": [ ... ]
}
```

- A full day has 96 recordings (one every 15 minutes).
- Counts in `day` are **per 15 minutes** (in `latest` they are per 2 minutes).
- For today, the list ends with the last **finished** 15 minutes. For the newest data, use `latest`.
- No data that day → `{}`.

---

## 5. `GET /api/v1/daysum`: statistics of one day

| Parameter | Meaning | Example |
|---|---|---|
| `date` | The day, `YYYY-MM-DD`. Default: today (so far) | `date=2026-11-28` |

For every device (with the same `location` object as above) and every sensor, you get three numbers for that day:

```json
{
  "2026-11-28": [
    {
      "id": "1",
      "location": {
        "name": "Stiftsplatz, Kaiserslautern",
        "coordinates": { "latitude": 49.444, "longitude": 7.7687 },
        "crs": "EPSG:4326"
      },
      "sensors": {
        "cars":        { "average": 2.9,  "median": 2,   "std_dev": 2.4 },
        "temperature": { "average": 4.6,  "median": 4.4, "std_dev": 2.1 }
      }
    },
    { "id": "2", "location": { ... }, "sensors": { ... } }
  ]
}
```

| Field | Meaning |
|---|---|
| `average` | Mean of all values of the day |
| `median` | Middle value of the day (half the values are lower, half are higher) |
| `std_dev` | Standard deviation: how far the values are from the average, typically. Small = steady, large = changes a lot. (Population standard deviation over all values of the day.) |

- The numbers use **every message of the day** (one every 2 minutes). So for counts, `average` is the average number per 2 minutes (not per 15 minutes like in `day`).
- Numbers are rounded to 2 decimals.
- For today, the numbers only cover the day so far.
- No data that day → the list is empty: `{"2026-11-28": []}`.

---

## 6. Devices and sensors

| `id` | Device |
|---|---|
| `4` | Our **real** LoRa device (kit 4 on the 42 Kaiserslautern Track2 gateway), installed at 42 Kaiserslautern, Eisenbahnstraße 42 |
| `1`, `2`, `3` | **Demo** devices with fake data (Demis system, see 10) |

Every device sends one message every 2 minutes, with these sensors:

| Sensor | Unit | Meaning | In a 15-minute `day` recording |
|---|---|---|---|
| `vehicles` | count | **Total vehicles** = `cars` + `bicycles`. This is the number used for the official hackathon scoring | Sum |
| `cars` | count | Cars detected | Sum |
| `bicycles` | count | Bicycles detected | Sum |
| `pedestrians` | count | Pedestrians detected | Sum |
| `temperature` | °C | Air temperature (BMP280 sensor). **Left out** when the sensor is disconnected | Average |
| `pm2_5` | µg/m³ | Air quality: mass concentration of fine dust (particles up to 2.5 µm) | Average |
| `pm10` | µg/m³ | Air quality: mass concentration of dust (particles up to 10 µm) | Average |
| `max_speed` | m/s | **Highest speed** recorded in the 2-minute window. Left out when nothing passed | Highest |
| `interval_min` | min | How often the device sends a message (now 2) | Newest |

- A count is "how many in these 2 minutes" in `latest`, and "how many in these 15 minutes" in `day`.
- **`max_speed` is a peak, not an average.** Show it as "Peak speed" or "Max speed". It is in m/s; multiply by 3.6 for km/h (e.g. `13.6 m/s × 3.6 = 49 km/h`).
- Counts are whole numbers (`28`). Averages are rounded to 2 decimals.
- More sensors may come. **Your code should accept sensor names it does not know.**
- A sensor name that starts with `raw.` is a new field that has no proper name yet. **Its name can change**, so do not depend on it.

---

## 7. API key

Send your key in the `X-API-Key` header:

```bash
curl -H "X-API-Key: <your-key>" {{BASE_URL}}/api/v1/latest
```

In a browser you can also put it in the URL: `{{BASE_URL}}/api/v1/latest?api_key=<your-key>`. Do not share such links, because they contain your key.
Do not put the key in a public web page. Anyone who opens the page can read it.

---

## 8. Errors

An error has a status code other than 200, and this body:

```json
{ "error": { "code": "unauthorized", "message": "Missing or invalid API key. Send it in the X-API-Key header." } }
```

| HTTP | `code` | What to do |
|---|---|---|
| 401 | `unauthorized` | Check your API key |
| 422 | `invalid_parameter` | The date is wrong. Use `YYYY-MM-DD`, e.g. `2026-11-28` |
| 500 | `internal_error` | Our problem. Try again later and tell us if it keeps happening |

---

## 9. Examples

**Python**

```python
import requests

BASE = "{{BASE_URL}}/api/v1"
HEADERS = {"X-API-Key": "<your-key>"}

latest = requests.get(f"{BASE}/latest", headers=HEADERS, timeout=10).json()
for time, devices in latest.items():
    for device in devices:
        place = device["location"]
        print(time, device["id"], place["name"], place["coordinates"], device["sensors"])

summary = requests.get(f"{BASE}/daysum", params={"date": "2026-11-28"}, headers=HEADERS, timeout=10).json()
for device in summary["2026-11-28"]:
    print(device["id"], "cars on average:", device["sensors"]["cars"]["average"])
```

**JavaScript**: put the newest data on a map

```js
const res = await fetch("{{BASE_URL}}/api/v1/latest", { headers: { "X-API-Key": "<key>" } });
const [time, devices] = Object.entries(await res.json())[0] ?? [null, []];

for (const d of devices) {
  const c = d.location.coordinates;
  if (!c) continue;                                    // position not known

  // Leaflet wants [latitude, longitude]
  const kmh = (d.sensors.max_speed ?? 0) * 3.6;          // max_speed is in m/s
  L.marker([c.latitude, c.longitude]).addTo(map)
    .bindPopup(`${d.location.name}: ${d.sensors.cars} cars, peak speed ${kmh.toFixed(0)} km/h`);

  // GeoJSON (OpenLayers, Mapbox, QGIS) wants [longitude, latitude]
  const feature = { type: "Feature", geometry: { type: "Point", coordinates: [c.longitude, c.latitude] },
                    properties: { id: d.id, name: d.location.name, time, ...d.sensors } };
}
```

**How often to call:** a new recording comes every 2 minutes, a few seconds after the LoRa broadcast. Calling `latest` every 30–60 seconds is plenty; calling more often gives you nothing new.

---

## 10. Demo data (Demis system)

Our real device (`4`) is online, but not all its sensors are connected yet. Until then, the **Demis system** sends realistic **fake** data with every sensor, so you can build and test your app now.

| Item | Details |
|---|---|
| Devices | `1` Stiftsplatz, `2` Mainzer Tor, `3` University campus (all in Kaiserslautern; the coordinates are approximate) |
| Sensors | The same as the real device: `vehicles`, `cars`, `bicycles`, `pedestrians`, `temperature`, `pm2_5`, `pm10`, `max_speed`, `interval_min` |
| When | Every 2 minutes, like the real device. About the 2 days before it started were filled in too |
| Values | Made up, with a real-looking pattern: rush hours, quiet nights, quieter weekends, day/night temperature |

- **Do not use this data for real decisions.** It does not measure anything.
- The demo devices will be removed when the real devices are online. Real devices will come in **the same format**, so your code does not need to change.

---

## 11. Versions and compatibility

- On 2026-11-28 the format changed a few times while we set up the API (see the change log). **The format in this guide is the one to build on.**
- From now on, inside v1 we only **add** things: new sensors, new devices, new fields. Please make your code ignore what it does not know.
- If we ever need to change the format in a breaking way, it goes to `/api/v2`, and we will tell you in advance.

## Change log

| Date | Version | Notes |
|---|---|---|
| 2026-11-28 | v1 | First version |
| 2026-11-28 | v1 | Added the Demis demo devices and the sensors `cars`, `pedestrians`, `bicycles` |
| 2026-11-28 | v1 | Simpler API: one data endpoint, `/api/v1/data` |
| 2026-11-28 | v1 | Three endpoints now: `latest`, `day`, `daysum`. Times are German local time. Removed `/api/v1/data` and `/api/v1/status` |
| 2026-11-28 | v1 | `location` is now an object: `name`, `coordinates` (`latitude`, `longitude`) and `crs` (`EPSG:4326`). It was a text before |
| 2026-11-28 | v1 | Sensors of the real device (kit 4): `vehicles`, `cars`, `bicycles`, `pedestrians`, `temperature`, `pm2_5`, `pm10`, `max_speed` (m/s), `interval_min`. A recording now **merges** all messages of its 15 minutes (counts added up, temperature / dust averaged, highest speed) instead of showing only the last one. The Demis demo devices send the same sensors every 2 minutes |
| 2026-11-28 | v1 | **Device `4` has a location now**: "42 Kaiserslautern", latitude 49.440346, longitude 7.771338 |
| 2026-11-28 | v1 | **Recordings are now 2 minutes long** (like the LoRa broadcast), not 15. A recording shows up as soon as every device has sent its message for it, a few seconds after the broadcast. A full day has 720 recordings |
| 2026-11-28 | v1 | **`day` uses 15-minute recordings again** (96 per day, smaller responses), with the messages merged. `latest` stays at 2 minutes |
