

def test_preferred_model_goes_first_and_ignores_min_quality(db, settings):
    from app.router import ModelRouter
    from .conftest import spec
    r = ModelRouter(db, [spec("big", "a", quality=9), spec("small", "b", quality=4)])
    assert [m.id for m in r.candidates(min_quality=6)] == ["big"]
    r.set_preferred("small")
    assert [m.id for m in r.candidates(min_quality=6)] == ["small", "big"]
    r.set_preferred("gone")
    assert r.preferred is None
