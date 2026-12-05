import httpx
import pytest

from app.config import Settings
from app.db import Database
from app.router import ModelRouter, ModelSpec
from app.services import build_services

OWNER = 111


def spec(id_, provider, *, quality=5, local=False, trains=False, cost=0.0, comps=("writing",), rpm=30, rpd=1000):
    return ModelSpec(id=id_, provider=provider, model=f"{id_}-model", base_url=f"https://{provider}.test/v1",
                     api_key="k", quality=quality, context=8000, competencies=list(comps), rpm=rpm, rpd=rpd,
                     trains_on_data=trains, cost_per_mtok_usd=cost, local=local)


class FakeLLM:
    """httpx transport: per-host behaviour ('ok' | 'fail' (500) | '429' | 'quota' | any status code)."""

    def __init__(self, behaviour: dict[str, str] | None = None, delay: float = 0.0, responder=None):
        self.behaviour = behaviour or {}
        self.responder = responder  # fn(messages) -> str
        self.requests: list[dict] = []
        self.calls: list[str] = []
        self.delay = delay

    async def handler(self, request: httpx.Request) -> httpx.Response:
        import asyncio
        host = request.url.host.split(".")[0]
        self.calls.append(host)
        import json as _json
        body = _json.loads(request.content)
        self.requests.append(body)
        if self.delay:
            await asyncio.sleep(self.delay)
        b = self.behaviour.get(host, "ok")
        if b == "fail":
            return httpx.Response(500, json={"error": "boom"})
        if b == "429":
            return httpx.Response(429, json={"error": "rate"})
        if b == "quota":
            return httpx.Response(429, json={"error": {"message": "Quota exceeded for metric: requests per day"}})
        if b.isdigit():
            return httpx.Response(int(b), json={"error": f"status {b}"})
        return httpx.Response(200, json={
            "choices": [{"message": {"content": self.responder(body["messages"]) if self.responder
                                     else f"answer from {host}"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        })

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


@pytest.fixture(autouse=True)
def offline_media_libraries(monkeypatch):
    """Tests never reach Openverse / Poly Haven (app/assets.py): the libraries look empty unless a test fakes them."""
    from app import assets

    def no_network():
        raise RuntimeError("offline in tests")
    monkeypatch.setattr(assets, "_client", no_network)


@pytest.fixture
def db():
    d = Database(":memory:")
    yield d
    d.close()


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, telegram_bot_token="123:SECRETTOKENVALUE", owner_telegram_ids=[OWNER],
                    data_dir=tmp_path, retry_base_delay_s=0.01, max_parallel_tasks=3)


@pytest.fixture
def make_services(settings, db):
    def _make(models, fake: FakeLLM | None = None):
        fake = fake or FakeLLM()
        router = ModelRouter(db, models, client=fake.client())
        s = build_services(settings, db=db, router=router)
        s.executor.poll_interval_s = 0.01
        return s, fake
    return _make
