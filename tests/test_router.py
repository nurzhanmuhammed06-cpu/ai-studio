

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
