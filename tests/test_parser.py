import dataclasses

import pytest

from app.parsers import ParserError, get_parser
from app.timeutil import to_iso

from .conftest import fixture_json

parse = get_parser("kl_track2")


@pytest.fixture
def source(settings):
    return settings.source("track2")


def test_single_kit(source):
    result = parse(fixture_json("track2_kit6.json"), source)
    assert [d.native_id for d in result.devices] == ["6"]
    history = fixture_json("track2_kit6.json")["verlauf"]
    assert len(result.readings) == len(history) * 2          # each verlauf entry has count + intervall_min
    assert {r.metric for r in result.readings} == {"vehicles", "interval_min"}      # count = cars + bikes
    first = result.readings[0]
    assert to_iso(first.ts) == "2026-11-28T12:15:22Z"        # +01:00 -> UTC
    assert result.devices[0].last_message_at is not None
    assert result.warnings == []


def test_all_kits(source):
    result = parse(fixture_json("track2_all.json"), source)
    assert sorted(d.native_id for d in result.devices) == ["1", "2", "3", "4", "5", "6"]


def test_upstream_error(source):
    with pytest.raises(ParserError, match="Kit 9"):
        parse(fixture_json("track2_error.json"), source)


def test_unknown_structure(source):
    with pytest.raises(ParserError):
        parse({"hello": 1}, source)


def test_unmapped_and_text_values(source):
    payload = {"kit": 4, "verlauf": [
        {"zeit": "2026-11-28T13:00:00+01:00", "temperatur": "21,5", "richtung": "N", "neues_feld": 7, "laerm": None},
        {"count": 3},  # no timestamp -> warning, skipped
    ]}
    result = parse(payload, source)
    by_metric = {r.metric: r for r in result.readings}
    assert by_metric["temperature"].value == 21.5
    assert by_metric["pedestrians"].value is None and by_metric["pedestrians"].value_text == "N"   # text kept
    assert by_metric["raw.neues_feld"].value == 7                # unmapped field is kept
    assert "cars" not in by_metric                                # null (laerm) is not stored
    assert len(result.warnings) == 1


def test_kit4_field_meanings(source):
    """Kit 4 re-uses the upstream fields for its own sensors."""
    entry = {"zeit": "2026-11-28T17:31:39+01:00", "count": 7, "laerm": 5, "feuchte": 2, "richtung": 11,
             "temperatur": 5.1, "feinstaub_pm25": 5.2, "feinstaub_pm10": 8.6, "geschwindigkeit": 13.9,
             "intervall_min": 2}
    by_metric = {r.metric: r.value for r in parse({"kit": 4, "verlauf": [entry]}, source).readings}
    assert by_metric == {"vehicles": 7, "cars": 5, "bicycles": 2, "pedestrians": 11, "temperature": 5.1,
                         "pm2_5": 5.2, "pm10": 8.6, "max_speed": 13.9, "interval_min": 2}


def test_ingest_current_option(source):
    src = dataclasses.replace(source, options={"ingest_current": True})
    payload = {"kit": 4, "letzte_meldung": "2026-11-28T13:00:00+01:00",
               "aktuell": {"temperatur": 20.0}, "verlauf": []}
    assert len(parse(payload, src).readings) == 1
    assert len(parse(payload, source).readings) == 0
