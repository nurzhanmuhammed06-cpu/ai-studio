from aiohttp.test_utils import TestClient, TestServer
import pytest

from app import web
from app.worker_api import make_app

from .conftest import spec

H = {"X-Bruce": "1"}


@pytest.fixture
async def client(make_services, settings):
    settings.web_password = "correct horse"
    settings.worker_token = "tok"
    s, _ = make_services([spec("p", "p")])
    app = make_app(s.workers, "tok", s.executor.wake, web.WebApp(s))
    c = TestClient(TestServer(app))
    await c.start_server()
    yield c, s
    await c.close()


async def login(c):
    response = await c.post("/api/login", json={"password": "correct horse"})
    assert response.status == 200


def project(s, *, status="completed"):
    from app.tasks import Status

    project_id = s.tasks.create("сделай змейку", kind="project", goal="Змейка")
    s.tasks.checkpoint(project_id, {
        "plan": {"name": "snake", "files": [{"path": "README.md", "purpose": "описание"}]},
        "done": ["README.md"],
    })
    s.projects.dir_for(project_id).mkdir(parents=True)
    (s.projects.dir_for(project_id) / "README.md").write_text("Игра")
    s.tasks.set_status(project_id, Status(status))
    return project_id


@pytest.mark.asyncio
async def test_mega_projects_returns_project_ids_and_names(client):
    c, s = client
    await login(c)
    project(s)

    response = await c.get("/api/mega/projects")

    assert response.status == 200
    projects = (await response.json())["projects"]
    assert projects and {"id", "name"} <= projects[0].keys()
    assert projects[0]["id"].isdigit() and projects[0]["name"] == "snake"


@pytest.mark.asyncio
async def test_mega_start_restarts_a_saved_build(client):
    c, s = client
    await login(c)
    project_id = project(s, status="failed")

    response = await c.post("/api/mega/start", json={"project_id": str(project_id)}, headers=H)

    assert response.status == 200
    assert await response.json() == {"result": "started"}
    task = s.tasks.get(project_id)
    assert task["status"] == "pending" and task["checkpoint"]["done"] == []


@pytest.mark.asyncio
async def test_mega_start_returns_404_for_missing_project(client):
    c, _ = client
    await login(c)

    response = await c.post("/api/mega/start", json={"project_id": "999999"}, headers=H)

    assert response.status == 404
    assert await response.json() == {"error": "Project not found"}
