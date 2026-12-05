

def test_preferred_model_goes_first_and_ignores_min_quality(db, settings):
    from app.router import ModelRouter
    from .conftest import spec
    r = ModelRouter(db, [spec("big", "a", quality=9), spec("small", "b", quality=4)])
    assert [m.id for m in r.candidates(min_quality=6)] == ["big"]
    r.set_preferred("small")
    assert [m.id for m in r.candidates(min_quality=6)] == ["small", "big"]
    r.set_preferred("gone")
    assert r.preferred is None


def test_a_model_that_keeps_failing_goes_down_the_queue(db, settings):
    """Plan 4.2: the rating by facts. A strong model that failed most of its calls today yields to a weaker
    one that works; one bad call is no verdict; the effect fades with the day."""
    import time

    from app import monitor
    from app.router import ModelRouter
    from .conftest import spec
    r = ModelRouter(db, [spec("big", "a", quality=9), spec("mid", "b", quality=7)])
    assert [m.id for m in r.candidates()] == ["big", "mid"]
    now = time.time()
    monitor.record(db, model="big", prompt="x", output="", ok=False, error="timeout", latency_ms=60000)
    r._rel_cache = None
    assert r.penalty("big") == 0 and [m.id for m in r.candidates()] == ["big", "mid"]  # one failure: no verdict
    for _ in range(5):
        monitor.record(db, model="big", prompt="x", output="", ok=False, error="KeyError: 'content'", latency_ms=50)
    monitor.record(db, model="big", prompt="x", output="ок", latency_ms=500)
    r._rel_cache = None
    assert r.penalty("big") == 3 and r.effective_quality(r.models[0]) == 6
    assert [m.id for m in r.candidates()] == ["mid", "big"]
    st = {x["id"]: x for x in r.health()}
    assert st["big"]["calls_24h"] == 7 and st["big"]["effective_quality"] == 6 and st["mid"]["fail_24h"] == 0
    assert r.penalty("big", now=now + 2 * 86400) == 0  # a new day, a clean slate (cache refreshes too)


async def test_a_local_model_is_the_last_resort_with_time_to_answer(db, settings):
    """Local models on the server's CPU (Ollama on A1, 05.12.2026) answer slowly: they go last, after every cloud
    model, get minutes instead of the cloud's 30 s, and a shorter answer."""
    import httpx

    from app.router import ModelRouter
    from app.router.router import LOCAL_MAX_TOKENS, LOCAL_TIMEOUT_S
    from .conftest import FakeLLM, spec
    fake = FakeLLM({"cloud": "429"})
    seen = []

    async def handler(request):
        seen.append(request.extensions.get("timeout"))
        return await fake.handler(request)
    r = ModelRouter(db, [spec("cloud", "cloud", quality=8), spec("box", "local", quality=4, local=True)],
                    client=httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=30))
    assert [m.id for m in r.candidates()] == ["cloud", "box"]
    from app.router import RouterMode
    for mode in (RouterMode.QUALITY_FIRST, RouterMode.BALANCED):
        r.set_mode(mode)
        assert [m.id for m in r.candidates()] == ["cloud", "box"], mode
    r.set_mode(RouterMode.QUALITY_FIRST)  # the default
    res = await r.chat([{"role": "user", "content": "привет"}], max_tokens=8192)
    assert res.model_id == "box" and fake.calls == ["cloud", "local"]
    assert fake.requests[-1]["max_tokens"] == LOCAL_MAX_TOKENS and fake.requests[0]["max_tokens"] == 8192
    assert fake.requests[-1]["reasoning_effort"] == "none" and "reasoning_effort" not in fake.requests[0]
    assert seen[-1]["read"] == LOCAL_TIMEOUT_S and seen[0]["read"] == 30


async def test_the_local_model_answers_one_question_at_a_time(db, settings):
    """colibri on A1's CPU: two questions at once would only slow both (and fill the RAM); cloud models keep 2."""
    import asyncio

    import httpx

    from app.router import ModelRouter
    from .conftest import spec
    busy, peak = {"local": 0, "cloud": 0}, {"local": 0, "cloud": 0}

    async def handler(request):
        p = request.url.host.split(".")[0]
        busy[p] += 1
        peak[p] = max(peak[p], busy[p])
        await asyncio.sleep(0.05)
        busy[p] -= 1
        return httpx.Response(200, json={"choices": [{"message": {"content": "ок"}}], "usage": {}})
    r = ModelRouter(db, [spec("box", "local", quality=4, local=True), spec("cloud", "cloud", quality=8)],
                    client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    box, cloud = r.models
    await asyncio.gather(*[r._call(m, [{"role": "user", "content": "x"}], 10, None) for m in (box, box, box, cloud,
                                                                                               cloud, cloud)])
    assert peak == {"local": 1, "cloud": 2}
