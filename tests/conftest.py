import dataclasses
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import BASE_DIR, load_settings
from app.main import create_app

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_json(name: str):
    return json.loads(fixture_text(name))


@pytest.fixture
def settings(tmp_path):
    s = load_settings(BASE_DIR / "config.example.yaml")      # never the local config.yaml
    return dataclasses.replace(s, db_path=tmp_path / "test.db", api_keys=frozenset(), ingest_token=None)


@pytest.fixture
def make_client(settings):
    """make_client(**overrides) -> TestClient. No background polling, no network."""
    clients = []

    def _make(**overrides):
        app = create_app(dataclasses.replace(settings, **overrides), start_background=False)
        client = TestClient(app)
        client.__enter__()
        clients.append(client)
        return client

    yield _make
    for c in clients:
        c.__exit__(None, None, None)


def ingest(client, name="track2_kit6.json", source_id="track2"):
    app = client.app
    source = app.state.settings.source(source_id)
    return app.state.ingestor.ingest_payload(source, fixture_text(name), fixture_json(name), mode="poll")
