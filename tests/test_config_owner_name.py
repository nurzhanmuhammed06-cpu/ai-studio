from app.config import Settings


def test_owner_display_name_from_environment(monkeypatch):
    monkeypatch.setenv("OWNER_DISPLAY_NAME", "Studio Owner")

    assert Settings(_env_file=None).owner_display_name == "Studio Owner"


def test_owner_display_name_defaults_to_kara(monkeypatch):
    monkeypatch.delenv("OWNER_DISPLAY_NAME", raising=False)

    assert Settings(_env_file=None).owner_display_name == "KARA"
