"""The assistant's name (the owner, 06.12.2026: «добавь возможность в настройках поставить имя вместо KARA на своё»).

Inside the system everything is still KARA (code, logs, docs); the name changes what the owner sees in the web app
and how the assistant introduces itself in answers."""
from __future__ import annotations

import re

DEFAULT = "KARA"
MAX_LEN = 30


def name(db) -> str:
    return (db.get_setting("assistant_name") or DEFAULT) if db is not None else DEFAULT


def set_name(db, value: str) -> str:
    v = re.sub(r"\s+", " ", re.sub(r"[<>\"'`\\]", "", str(value or ""))).strip()[:MAX_LEN]
    db.set_setting("assistant_name", v if v and v.upper() != DEFAULT else None)
    return name(db)


def prompt_line(db) -> str:
    n = name(db)
    if n == DEFAULT:
        return ""
    return (f"\n\nВладелец дал тебе имя «{n}»: представляйся и откликайся на него (внутри системы ты по-прежнему "
            f"KARA — так называются код, журналы и документы).")
