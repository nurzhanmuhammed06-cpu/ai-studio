"""Understand plain messages without commands ("создай игру", "смонтируй ролик", "улучши мою игру X").

1. `quick_intent` — free regex rules for the obvious cases (no model call).
2. If a message looks like a request for action but the rules are not sure, the chat handler asks a cheap
   model to classify it (ROUTER_PROMPT) and hands the work to the right pipeline.
3. `find_project` resolves "мою игру ShortRoute" to an existing project, importing it from var/imports if
   needed, so edits go to `project_edit` automatically.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

CREATE = r"(созда|сдела|напиш|разработ|собер|запили|сгенер|построй|сверста|make|create|build|write|develop)"
THING = (r"(игр|game|сайт|site|лендинг|landing|приложени|app\b|веб-?прил|web ?app|"
         r"калькулятор|трекер|portfolio|портфолио|магазин|страниц)")
CODE_THING = r"(программ|скрипт|script|бот[а-яa-z]*\b|парсер|parser|api\b|сервер|утилит|cli\b|библиотек|модул)"
CODE_DO = (r"(запусти|протестируй|оттестируй|отладь|исправь ошибк|почини код|почини скрипт|напиши тест|"
           r"run the|debug|write tests)")
GAME = r"(игр[уыа]|игру|игра\b|game)"
UNITY = r"(юнити|unity)"
BLENDER = r"(блендер|blender|3d[- ]?модел|3д[- ]?модел|трёхмерн|трехмерн)"
IMAGE_APP = r"(фотошоп|photoshop|gimp|гимп)"
GEN_IMAGE = r"(сгенерируй|нейросет|stable diffusion|sdxl|генерац)\S*.{0,40}(картин|изображ|фото|арт|иллюстрац|обо[ий])"
MUSIC = r"(сгенерируй|сочини|напиши|сделай|создай)\S*.{0,30}(музык|мелоди|трек|саундтрек|бит\b)"
DESKTOP = (r"(на (виндовс|windows|винде)[- ]?машин|на (виртуалк|вм\b|азур|azure)|на экране (виндовс|windows)|"
           r"(зайди|открой|нажми|кликни)[^.]{0,40}(на|в) (виндовс|windows|винд))")
# work for days: «свою AI-студию», «огромную платформу», «целую экосистему» (app/mega.py)
MEGA = (r"((ai|ии|аи)[- ]?студи|огромн|гигантск|гипер|масштабн|грандиозн|целую\s+(систем|платформ|студи|экосистем|"
        r"компани)|экосистем|операционн\w*\s+систем|комплексн\w*\s+(систем|платформ|проект))")
VIDEO = r"(ролик|видео|video|клип|шортс|shorts|reels)"
WEB = (r"(найди|поищи|загугли|узнай в интернете|посмотри в интернете|открой сайт|зайди на|проверь сайт|"
       r"search|browse|google)")
EDIT = r"(улучши|доработ|исправ|почини|добавь|измени|переделай|обнови|improve|fix|add|change|update)"
MY_THING = r"(мо[юйеия]\w*|в )\s*(игр|проект|сайт|приложени)"
ACTION_HINT = re.compile(rf"{CREATE}|{EDIT}|{WEB}|смонтир|озвуч|юнити|unity|блендер|blender|фотошоп|photoshop|"
                         r"\bдавай\b|запуска|поехали|действуй|приступ|займись|берись|реализуй|внедри|"
                         # «продолжай улучшение …», «так меняй код и файлы» (web chat 05.12: answered read-only)
                         r"продолж|возобнов|доделай|доведи|\bменя[йюе]|поменя|\bправь|внеси|\bделай", re.I)

ROUTER_PROMPT = (
    "Определи, что хочет пользователь. Варианты: "
    "chat — вопрос, совет, объяснение, короткий текст или код в ответе; "
    "deep — создать новую игру (большой проект по этапам с плейтестом); "
    "mega — ОГРОМНАЯ задача на дни и недели: своя AI-студия, платформа, сложная система из многих частей; "
    "unity — игра именно на Unity; blender — 3D-модель, сцена или рендер в Blender; "
    "image — обработать или нарисовать картинку в Photoshop/GIMP; "
    "edit — смонтировать ролик из видео, которые прислал пользователь (монтаж, нарезка, склейка); "
    "gen — сгенерировать картинку нейросетью (фото, арт, иллюстрация без точного дизайна); "
    "music — сочинить музыку или мелодию; "
    "desktop — сделать что-то руками на Windows-машине (открыть программу, нажимать кнопки, настроить); "
    "project — создать новый сайт, приложение или программу из нескольких файлов; "
    "project_edit — изменить/улучшить уже существующий проект пользователя; "
    "video — сделать ролик/видео; "
    "code — написать, запустить, протестировать или отладить программу, скрипт, бота, API (код надо запускать); "
    "web — найти что-то в интернете или выполнить действия на сайте; "
    "fix — исправить ошибку или баг в самой KARA (в её задаче, системе, приложении, самоулучшении), о которой "
    "шла речь (например «можешь сам исправить?» после сообщения об ошибке); "
    "improve — изменить, улучшить или дополнить саму KARA (её код, команды, веб-приложение, отделы, "
    "возможности), например «добавь себе …», «научись …», «сделай, чтобы ты сам …». "
    'Ответь ТОЛЬКО JSON: {"kind":"chat|deep|mega|unity|blender|image|edit|gen|music|desktop|project|project_edit|video|web|code|fix|improve","project":"название проекта или null",'
    '"request":"если kind не chat — задача целиком, понятная без диалога: что сделать, с подробностями из разговора '
    '(«это», «так», «давай» раскрой словами); иначе пусто"}'
)


# «добавь в себя …», «улучши себя», «научись …», «сделай, чтобы ты умел …», «измени KARA: …»: a change to KARA
SELF_IMPROVE = re.compile(r"((добав|улучш|измен|передела|доработ|допиш|встро|подключ|научи)\w*\s+(в\s+)?"
                          r"(себ[яе]|сам\w*\s+себя|kara|кар[аеуы]|bruce|брюс\w*)\b|"
                          r"(научись|самоулучш\w*|улучши\s+свой\s+код|сделай,?\s+чтобы\s+ты\s+(умел|мог|сам))|"
                          r"(в\s+себя|себе)\s+(функци|возможност|команд|инструмент|умени)|"
                          r"(продолж|возобнов|доделай|доведи)\w*\s+(\S+\s+){0,2}?(само)?(улучшени|доработк))", re.S)
SELF_FIX = re.compile(r"((исправ|почин|пофикс|устрани|fix)\w*.{0,40}(баг|ошибк|сбой|bug)|"
                      r"(баг|ошибк|сбой|bug)\w*.{0,40}(исправ|почин|пофикс|устрани|fix)|"
                      r"(исправ|почин)\w*\s+(себя|сам\w*|это|эту|её|ее)\b)", re.S)


def quick_intent(text: str) -> str | None:
    t = text.lower()
    if SELF_FIX.search(t) and not re.search(CODE_THING, t) and not re.search(MY_THING, t):
        return "fix"  # a bug in KARA herself: bug control
    if SELF_IMPROVE.search(t) and not re.search(MY_THING, t):
        return "improve"  # a change to KARA herself: upgrade control
    if re.search(EDIT, t) and re.search(MY_THING, t):
        return "project_edit"
    if re.search(CREATE, t) and re.search(MEGA, t):
        return "mega"
    if re.search(CREATE, t) and re.search(VIDEO, t) or re.search(r"озвуч", t):
        return "video"
    if re.search(CODE_DO, t) or (re.search(CREATE, t) and re.search(CODE_THING, t)):
        return "code"
    if re.search(r"(смонтир|монтаж|нарежь|склей|перемонтир|обработай (моё|мое|это) видео)", t):
        return "edit"
    if re.search(GEN_IMAGE, t):
        return "gen"
    if re.search(MUSIC, t):
        return "music"
    if re.search(DESKTOP, t):
        return "desktop"
    if re.search(UNITY, t) and (re.search(CREATE, t) or re.search(GAME, t)):
        return "unity"
    if re.search(BLENDER, t):
        return "blender"
    if re.search(IMAGE_APP, t):
        return "image"
    if re.search(CREATE, t) and re.search(GAME, t):
        return "deep"
    if re.search(CREATE, t) and re.search(THING, t):
        return "project"
    if re.search(WEB, t):
        return "web"
    if re.search(r"https?://\S+", t) and re.search(r"(открой|зайди|посмотри|проверь|заполни|open|visit)", t):
        return "web"
    return None


def looks_like_action(text: str) -> bool:
    return bool(ACTION_HINT.search(text) or SELF_IMPROVE.search(text.lower()))


def parse_route(raw: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return {"kind": "chat", "project": None}
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {"kind": "chat", "project": None}
    kind = data.get("kind") if data.get("kind") in {"chat", "deep", "mega", "unity", "blender", "image", "edit", "gen", "music", "desktop", "project", "project_edit", "video", "web", "code", "fix", "improve"} else "chat"
    project = data.get("project")
    request = str(data.get("request") or "").strip()
    return {"kind": kind, "project": str(project) if project and str(project).lower() != "null" else None,
            "request": request if kind != "chat" and request.lower() not in ("null", "none") else ""}


def _norm(s: str) -> str:
    return re.sub(r"[^a-zа-я0-9]", "", s.lower())


def find_project(tasks, imports_dir: Path, text: str, hint: str | None = None) -> tuple[int | None, Path | None]:
    """Return (project task id, None) for an existing project, or (None, zip) for an import that matches,
    or (None, None). Matching is by name mentioned in the text/hint; with a single project, that one."""
    words = {_norm(w) for w in re.findall(r"[\w-]{3,}", f"{text} {hint or ''}")} - {""}
    explicit = re.search(r"#(\d+)", text)
    if explicit:
        t = tasks.get(int(explicit.group(1)))
        if t and t["kind"] in ("project", "deep") and t["status"] == "completed":
            return t["id"], None
    projects = [t for t in tasks.list(["completed"], limit=200) if t["kind"] in ("project", "deep")]
    named = []
    for t in projects:
        plan = (tasks.get(t["id"])["checkpoint"] or {}).get("plan") or {}
        name = _norm(plan.get("name", ""))
        if name and any(w in name or name in w for w in words if len(w) >= 4):
            named.append(t["id"])
    if named:
        return max(named), None
    zips = sorted(imports_dir.glob("*.zip")) if imports_dir.exists() else []
    for z in zips:
        stem = _norm(z.stem)
        if any(w in stem or stem in w for w in words if len(w) >= 4):
            return None, z
    if len(projects) == 1:
        return projects[0]["id"], None
    return None, None
