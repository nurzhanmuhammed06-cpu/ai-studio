import pytest
from aiohttp.test_utils import TestClient, TestServer

from app import web
from app.worker_api import make_app

from .conftest import spec


@pytest.fixture
async def client(make_services, settings):
    settings.web_password = "correct horse"
    settings.worker_token = "tok"
    services, _ = make_services([spec("p", "p")])
    app = make_app(services.workers, "tok", services.executor.wake, web.WebApp(services))
    test_client = TestClient(TestServer(app))
    await test_client.start_server()
    yield test_client, services
    await test_client.close()


@pytest.mark.asyncio
async def test_settings_api_includes_configured_owner_display_name(client):
    test_client, services = client
    services.settings.owner_display_name = "Studio Owner"
    login = await test_client.post("/api/login", json={"password": "correct horse"})
    assert login.status == 200

    response = await test_client.get("/api/settings")

    assert response.status == 200
    assert (await response.json())["owner_display_name"] == "Studio Owner"
