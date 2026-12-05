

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


def test_new_providers_join_only_with_their_keys(settings):
    """The owner's list (docs/ai_studio_model_options.md): Cohere, Alibaba, DeepSeek,
    Scaleway, Mistral and Z.AI again (06.12.2026; Cloudflare and Hugging Face: the owner will not use them). Paid ones are blocked by a zero budget."""
    import tempfile

    from app.db import Database
    from app.router import ModelRouter, load_registry
    new = {"cohere", "dashscope", "deepseek", "scaleway", "mistral", "zai"}
    assert not {m.provider for m in load_registry("data/models.yaml", settings)} & new
    for k in ("cohere_api_key", "dashscope_api_key", "deepseek_api_key",
              "scaleway_api_key", "mistral_api_key", "zai_api_key"):
        setattr(settings, k, "x")
    models = load_registry("data/models.yaml", settings)
    assert new <= {m.provider for m in models} and not {"cloudflare", "huggingface"} & {m.provider for m in models}
    assert "x" in settings.secret_values()  # the new keys are masked in logs
    r = ModelRouter(Database(tempfile.mktemp(suffix=".db")), models)
    free = {m.provider for m in r.candidates()}
    assert {"cohere", "mistral", "zai"} <= free
    assert {"deepseek-flash", "deepseek-pro"} <= {m.id for m in models}  # DeepSeek: there, but paid
    assert not free & {"dashscope", "deepseek", "scaleway"}  # paid: off while the budget is 0


async def test_catalog_check_pauses_models_a_provider_no_longer_lists(db, settings):
    import httpx

    from app.router import ModelRouter
    from .conftest import spec

    def handler(request):
        host = request.url.host
        if host == "a.test":
            return httpx.Response(200, json={"data": [{"id": "here-model"}, {"id": "other"}]})
        if host == "b.test":
            return httpx.Response(500)
        return httpx.Response(200, json={"object": "list", "data": []})
    r = ModelRouter(db, [spec("here", "a"), spec("gone", "a"), spec("unknown", "b"), spec("box", "c", local=True)],
                    client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert await r.verify_catalog() == {"a": ["gone"]}
    ids = [m.id for m in r.candidates()]
    assert "gone" not in ids and {"here", "unknown", "box"} <= set(ids)  # no list → no verdict
    assert next(h for h in r.health() if h["id"] == "gone")["last_error"].startswith("нет в каталоге")


def test_openrouter_models_are_the_living_free_ones(settings):
    """qwen3-coder:free and gpt-oss-120b:free left OpenRouter's catalog (05.12.2026); the free router stays."""
    from app.router import load_registry
    settings.openrouter_api_key = "x"
    ids = {m.model for m in load_registry("data/models.yaml", settings) if m.provider == "openrouter"}
    assert "openrouter/free" in ids and "nvidia/nemotron-3-ultra-550b-a55b:free" in ids
    assert not ids & {"qwen/qwen3-coder:free", "openai/gpt-oss-120b:free"}


def test_an_old_failure_is_history_not_a_red_model(db, settings):
    """The «Модели» tab showed models red for a 429 from 12 hours ago: once the pause is over the model is
    «ready» (the old error is a note), only a model resting right now is «paused»."""
    import time

    from app.router import ModelRouter
    from app.router.router import FailureKind
    from .conftest import spec
    r = ModelRouter(db, [spec("old", "a"), spec("now", "b"), spec("fresh", "c")])
    r._mark_failed(r.models[0], FailureKind.QUOTA, "HTTP 429")
    r._mark_failed(r.models[1], FailureKind.QUOTA, "HTTP 429")
    db.execute("UPDATE provider_health SET until=? WHERE model_id='old'", (time.time() - 60,))
    r._cooldown_until.pop("old")
    h = {x["id"]: x for x in r.health()}
    assert h["old"]["state"] == "ready" and h["old"]["last_error"] is None and h["old"]["was_error"] == "HTTP 429"
    assert h["now"]["state"] == "paused" and h["now"]["last_error"] == "HTTP 429"
    assert h["fresh"]["state"] == "untested"


async def test_a_thinking_model_gets_its_own_time_and_short_thinking(db, settings):
    """Gemini's Flash models think for 40-110 s (A1, 05.12.2026): their own timeout and reasoning_effort=low
    come from data/models.yaml; Gemma's <thought> at the start of the answer is not part of the answer."""
    import httpx

    from app.router import ModelRouter, load_registry
    from app.router.router import split_thinking
    settings.gemini_api_key = "x"
    flash = next(m for m in load_registry("data/models.yaml", settings) if m.id == "gemini-3.8-flash")
    assert flash.timeout_s == 150 and flash.extra == {"reasoning_effort": "low"}
    seen = []

    def handler(request):
        import json
        seen.append((json.loads(request.content), request.extensions.get("timeout")))
        return httpx.Response(200, json={"choices": [{"message": {"content": "<thought>думаю…</thought>\nПариж"}}]})
    r = ModelRouter(db, [flash], client=httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=30))
    res = await r._call(flash, [{"role": "user", "content": "столица Франции?"}], 100, None)
    assert res.text == "Париж"
    assert seen[0][0]["reasoning_effort"] == "low" and seen[0][1]["read"] == 150
    assert split_thinking("<think>a</think>b") == ("b", "a") and split_thinking("просто ответ") == ("просто ответ", "")


async def test_a_model_that_does_not_cope_hands_the_question_to_the_next(db, settings):
    """The owner (05.12.2026): «если одна модель не справляется — пусть находит это и переключается».
    An empty answer or a looping one is a failure: the next model answers; a JSON task skips plain text."""
    import httpx

    from app.router import ModelRouter
    from app.router.router import answer_problem, json_problem
    from .conftest import spec
    answers = {"empty": "", "loop": "Да.\n" * 20, "prose": "Конечно! Вот ответ без JSON.", "good": '{"ok": true}'}

    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": answers[request.url.host.split(".")[0]]}}]})
    r = ModelRouter(db, [spec("a", "empty", quality=9), spec("b", "loop", quality=8), spec("c", "prose", quality=7),
                         spec("d", "good", quality=6)], client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    res = await r.chat([{"role": "user", "content": "x"}])
    assert res.model_id == "c" and res.attempts == ["a", "b", "c"]  # prose is a fine answer without a check
    st = {h["id"]: h for h in r.health()}
    assert st["a"]["state"] == "paused" and st["a"]["kind"] == "bad_answer"  # rests 2 min, then may try again
    r._cooldown_until.clear()
    res = await r.chat([{"role": "user", "content": "x"}], check=json_problem)
    assert res.model_id == "d" and res.text == '{"ok": true}'
    # when nobody passes the caller's check, the last plain answer is still returned (the caller decides)
    r._cooldown_until.clear()
    answers["good"] = "тоже без JSON"
    assert (await r.chat([{"role": "user", "content": "x"}], check=json_problem)).model_id == "d"
    assert answer_problem("ок") is None and answer_problem("  ") and answer_problem("бла " * 200)
    assert json_problem('Вот:\n```json\n{"a": [1]}\n```') is None and json_problem("[1, 2]") is None


def test_json_prompts_are_recognised():
    from app.manager import wants_json
    assert wants_json([{"role": "system", "content": 'Ответь ТОЛЬКО JSON: {"a":1}'}])
    assert wants_json([{"role": "user", "content": "верни в формате JSON список"}])
    assert not wants_json([{"role": "user", "content": "что такое JSON?"}])


def test_thinking_calls_go_to_the_strongest_not_the_fastest(db, settings):
    """The owner (05.12.2026): hard work must not go to light models. In the balanced mode a fast model gets a
    speed bonus for everyday calls, but not for thinking calls (min_quality ≥ 8)."""
    from app.router import ModelRouter, RouterMode
    from .conftest import spec
    r = ModelRouter(db, [spec("strong", "a", quality=9), spec("quick", "b", quality=8, comps=("fast",))])
    r.set_mode(RouterMode.BALANCED)
    assert [m.id for m in r.candidates()][0] == "quick"
    assert [m.id for m in r.candidates(min_quality=8)] == ["strong", "quick"]
