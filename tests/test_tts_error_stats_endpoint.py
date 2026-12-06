from collections import Counter

import pytest
from aiohttp.test_utils import TestClient, TestServer

from app import tts_errors, web
from tests.conftest import spec


@pytest.fixture
async def client(make_services, settings):
    settings.web_password = "correct horse"
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning", "coding"))])
    app = web.make_app(s)
    c = TestClient(TestServer(app))
    await c.start_server()
    yield c
    await c.close()


async def login(client):
    response = await client.post("/api/login", json={"password": "correct horse"})
    assert response.status == 200


@pytest.mark.asyncio
async def test_tts_error_stats_endpoint_aggregates_providers(client, monkeypatch):
    monkeypatch.setattr(tts_errors, "_errors", Counter())
    tts_errors.record("edge", "no_audio")
    tts_errors.record("edge", "provider_error")
    tts_errors.record("google", "invalid_audio")
    await login(client)

    response = await client.get("/api/tts_errors")
    assert response.status == 200
    assert await response.json() == {"edge": 2, "google": 1, "total": 3}


@pytest.mark.asyncio
async def test_tts_error_stats_endpoint_returns_empty_object_without_errors(client, monkeypatch):
    monkeypatch.setattr(tts_errors, "_errors", Counter())
    await login(client)

    response = await client.get("/api/tts_errors")
    assert response.status == 200
    assert await response.json() == {}
