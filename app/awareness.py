"""Situational awareness for plain chat: what KARA is doing right now.

Without this the chat model only saw memory notes and the last few messages, so "что с игрой?",
"что сейчас происходит?" or "добавь туда звук" after a finished project were answered by guessing.
`system_state()` builds a short, factual snapshot from the database (tasks, results, approvals, agents,
the Azure VM's last known state) that goes into the system prompt of every chat answer. It never calls
external services, so it is cheap and cannot hang a reply.
"""
from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

KIND_RU = {"chat": "вопрос", "plan": "план", "step": "шаг плана", "synthesize": "итог плана",
           "project": "проект", "deep": "глубокий проект", "mega": "мега-проект", "project_edit": "правка проекта", "video": "ролик", "web": "браузер",
           "code": "программист", "remote": "команда на Windows-машине",
           "unity": "игра в Unity", "blender": "Blender", "image": "картинка в Photoshop/GIMP",
           "desktop": "работа на экране Windows",
           "edit": "монтаж видео", "gen": "картинка нейросетью", "music": "музыка", "upscale": "увеличение фото", "subs": "субтитры", "trailer": "трейлер игры", "upgrade": "самоулучшение"}
STATUS_RU = {"pending": "в очереди", "running": "выполняется", "waiting": "ждёт", "paused": "на паузе",
             "completed": "готово", "failed": "ошибка", "cancelled": "отменена"}
ACTIVE = ["running", "waiting", "pending", "paused"]
RECENT_WINDOW_S = 3 * 86400


def _clip(text: str | None, n: int) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def _ago(ts: float, now: float) -> str:
    d = max(0, now - ts)
    if d < 90:
        return "только что"
    if d < 3600:
        return f"{int(d // 60)} мин назад"
    if d < 86400:
        return f"{int(d // 3600)} ч назад"
    return f"{int(d // 86400)} дн назад"


def _waiting_reason(cp: dict[str, Any], status: str) -> str:
    if cp.get("approval"):
        return f" — ждёт вашего «Да»: {_clip(cp['approval'].get('question'), 120)}"
    if status == "pending" and cp.get("deferred_reason"):
        return f" — отложена: {_clip(cp['deferred_reason'], 100)}"
    return ""


def system_state(s, *, exclude_task: int | None = None, now: float | None = None) -> str:
    now = now or time.time()
    lines: list[str] = []
    try:
        tz = ZoneInfo(s.settings.timezone)
    except Exception:  # noqa: BLE001
        tz = None
    lines.append("Сейчас: " + datetime.fromtimestamp(now, tz).strftime("%d.%m.%Y %H:%M"))

    lines.append(f"Режим системы: {s.security.mode.value}; работа моделей: {s.modes.mode.value}; "
                 f"моделей настроено: {len(s.router.models)}")
    brain = getattr(s.manager, "brain", None)
    if brain is not None:
        lines.append(f"Мозг KARA (кто сейчас отвечает и планирует): {brain.status()}")
    heavy = getattr(s.manager, "heavy_brain", None)
    if heavy is not None:
        lines.append(f"Тяжёлые задачи (дизайн игр, код Unity, планы): {heavy.status()}")
    agents = []
    for name, a in (("Antigravity (Google One)", getattr(s, "antigravity", None)), ("GitHub Copilot", getattr(s, "copilot", None)),
                    ("ChatGPT/Codex", s.codex),
                    ("Claude Code", s.claude_agent)):
        if a is not None:
            on = a.is_on() and a.available()
            agents.append(f"{name} {'включён' if on else 'выключен' if a.available() else 'не установлен'}")
    if agents:
        lines.append("Сильные агенты: " + ", ".join(agents))

    if s.vm is None:
        lines.append("Azure Windows-машина: управление не настроено")
    else:
        power = s.db.get_setting("azure_vm_last_power", "")
        at = float(s.db.get_setting("azure_vm_last_power_at", 0) or 0)
        from .azure_vm import POWER_RU
        lines.append(f"Azure Windows-машина {s.vm.name}: "
                     + (f"{POWER_RU.get(power, power)} (проверено {_ago(at, now)})" if power else "состояние ещё не проверялось")
                     + "; команды /vm start, /vm stop")
    workers = getattr(s, "workers", None)
    if workers is not None:
        ws = workers.list()
        if ws:
            lines.append("Воркеры: " + "; ".join(
                f"{w['name']} {'🟢 онлайн' if w['online'] else '⚪ офлайн'}"
                f" ({', '.join(w['capabilities']) or 'нет умений'})" for w in ws))

    active = [t for t in s.tasks.list(ACTIVE, limit=15) if t["id"] != exclude_task]
    if active:
        lines.append("\nЗадачи в работе:")
        for t in active[:10]:
            cp = (s.tasks.get(t["id"]) or {}).get("checkpoint") or {}
            lines.append(f"- #{t['id']} [{KIND_RU.get(t['kind'], t['kind'])}] {STATUS_RU.get(t['status'], t['status'])}"
                         f" · {_clip(t['goal'], 90)}{_waiting_reason(cp, t['status'])}")
    else:
        lines.append("\nЗадач в работе нет.")

    recent = s.db.all(
        "SELECT id, kind, status, goal, result, error, updated_at FROM tasks WHERE status IN "
        "('completed','failed','cancelled') AND kind NOT IN ('step') AND updated_at>? AND id!=? "
        "ORDER BY updated_at DESC LIMIT 8", (now - RECENT_WINDOW_S, exclude_task or -1))
    if recent:
        lines.append("Недавно завершены:")
        for t in recent:
            outcome = _clip(t["result"], 160) if t["status"] == "completed" else _clip(t["error"], 160)
            lines.append(f"- #{t['id']} [{KIND_RU.get(t['kind'], t['kind'])}] {STATUS_RU[t['status']]} "
                         f"{_ago(t['updated_at'], now)} · {_clip(t['goal'], 80)}" + (f" → {outcome}" if outcome else ""))

    projects = []
    for t in s.tasks.list(["completed"], limit=100):
        if t["kind"] in ("project", "deep"):
            plan = ((s.tasks.get(t["id"]) or {}).get("checkpoint") or {}).get("plan") or {}
            projects.append(f"#{t['id']} {plan.get('name') or _clip(t['goal'], 40)}")
    if projects:
        lines.append("Готовые проекты пользователя (можно дорабатывать): " + ", ".join(projects[:8]))
    return "\n".join(lines)


STATE_RULES = (
    "Ниже — «Состояние системы»: это факты из базы KARA на текущий момент. Если пользователь спрашивает, "
    "что происходит, как дела с задачей, готово ли что-то, включена ли машина, — отвечай строго по этим "
    "данным и называй номера задач. Если там нет нужного, честно скажи, что не знаешь, и предложи команду "
    "(/task ID, /tasks, /vm). Если пользователь говорит «туда», «это», «его» — сначала ищи, о чём речь, в "
    "недавних задачах и диалоге."
)


# --- the tasks a message is about ------------------------------------------------------------------------------
# "Что за баг?", "почему не вышло?", "подробнее про #45": the chat model gets the whole story of those tasks
# (request, result or error, the work log, sub-tasks, related bugs), not a 160-character line.
TASK_REF = re.compile(r"(?:#|задач\w*\s*№?\s*|task\s*|цикл\w*\s*)(\d{1,7})\b", re.I)
VAGUE = re.compile(r"(ошибк|баг|сбой|упал|упала|не вышл|не получ|не работ|почему|что за|что случ|подробн|лог\b|"
                   r"эт[оуаи]\b|этот|эту|там\b|туда|исправ|почин)", re.I)
QUIET_EVENTS = {"checkpoint", "running", "pending"}


def referenced_tasks(s, text: str, chat_id: int | None, history: list[dict[str, str]] | None = None,
                     now: float | None = None, limit: int = 3) -> list[int]:
    now = now or time.time()
    ids = [int(x) for x in TASK_REF.findall(text)]
    if not ids:
        for turn in reversed((history or [])[-6:]):
            found = [int(x) for x in TASK_REF.findall(turn.get("content") or "")]
            if found:
                ids = found[-2:]
                break
    if not ids and VAGUE.search(text):
        row = None
        if chat_id:
            row = s.db.one("SELECT id FROM tasks WHERE chat_id=? AND kind NOT IN ('chat','step') AND updated_at>? "
                           "ORDER BY (status='failed') DESC, updated_at DESC LIMIT 1", (chat_id, now - 6 * 3600))
        row = row or s.db.one("SELECT id FROM tasks WHERE status='failed' AND kind NOT IN ('chat','step') AND "
                              "updated_at>? ORDER BY updated_at DESC LIMIT 1", (now - 2 * 3600,))
        ids = [row["id"]] if row else []
    out = []
    for i in ids:
        if i not in out and s.tasks.get(i):
            out.append(i)
    return out[:limit]


def task_story(s, tid: int, now: float | None = None) -> str:
    now = now or time.time()
    t = s.tasks.get(tid)
    if not t:
        return ""
    lines = [f"Задача #{tid} [{KIND_RU.get(t['kind'], t['kind'])}] {STATUS_RU.get(t['status'], t['status'])}, "
             f"обновлена {_ago(t['updated_at'], now)}. Цель: {_clip(t['goal'], 200)}",
             f"Запрос: {_clip(t['request'], 600)}"]
    if t.get("result"):
        lines.append(f"Итог:\n{(t['result'] or '')[:3000]}")
    if t.get("error"):
        lines.append(f"Ошибка:\n{(t['error'] or '')[:2500]}")
    events = [e for e in s.tasks.history(tid) if e["event"] not in QUIET_EVENTS and e.get("detail")]
    if events:
        lines.append("Ход работы (последнее):")
        for e in events[-12:]:
            cut = 1500 if e["event"] in ("exam", "bugs") else 300
            lines.append(f"- {e['event']}: {(e['detail'] or '')[:cut]}")
    kids = s.db.all("SELECT id, kind, status, goal, error FROM tasks WHERE parent_id=? ORDER BY id DESC LIMIT 5",
                    (tid,))
    if kids:
        lines.append("Подзадачи: " + "; ".join(
            f"#{k['id']} [{KIND_RU.get(k['kind'], k['kind'])}] {STATUS_RU.get(k['status'], k['status'])}"
            + (f": {_clip(k['error'], 200)}" if k["error"] else "") for k in kids))
    try:
        from . import bugs
        rel = [b for b in bugs.all_(s.db, None, 300) if tid in b["tasks"] or b.get("fix_task") == tid]
        if rel:
            lines.append("Ошибки в bug control: " + "; ".join(
                f"B{b['id']} {bugs.STATUS_RU.get(b['status'], b['status'])} ×{b['count']}: {_clip(b['title'], 150)}"
                for b in rel[:4]))
    except Exception:  # noqa: BLE001
        pass
    return "\n".join(lines)


def task_details(s, text: str, chat_id: int | None, history: list[dict[str, str]] | None = None) -> str:
    return "\n\n".join(task_story(s, i) for i in referenced_tasks(s, text, chat_id, history))
