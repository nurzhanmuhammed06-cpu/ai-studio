"""Upgrade control: KARA improves his own code, on his own, with full freedom over it.

One cycle (a task of kind "upgrade", started by the schedule, /upgrade now, or an idea in the backlog):
0. sync     — first the server takes the newest code from GitHub (/update), so KARA improves the same code the
              owner develops elsewhere (Claude Code); a conflict pauses self-improvement until they are merged;
1. observe  — quality control's numbers: which kinds of tasks fail, retry, get low review scores or /recut,
              the owner's ideas (/upgrade idea …), what earlier cycles tried and how it ended;
2. propose  — the strongest model picks ONE improvement with the biggest payoff and says how a test proves it;
3. prepare  — a copy of the running source (app, tests, scripts, data) in the sandbox's workspace; the exam
              (the whole test suite, in the sandbox container: no secrets) runs on it first → the baseline;
4. code     — a coding sub-task (Claude Code first, then Antigravity, Codex, then the free-model agent that runs
              the tests in the sandbox and fixes what fails) changes the copy and adds tests;
5. exam     — the suite again: nothing that passed may fail, the number of passing tests may not drop; one
              round of fixes if it does;
6. check    — the change as a patch: not empty, not huge, no secrets, text files only; a second model reviews it;
7. deploy   — the patch goes to the host watchdog (scripts/wayne_updater.sh, installed outside the repository):
              git apply + commit, rebuild, restart; a version that does not start is rolled back by the host;
8. canary   — for CANARY_S the share of failed tasks is compared with the week before; worse → the host reverts.
              With too few own tasks to judge (a personal bot), the synthetic canary decides: the live self-checks
              that depend on the code (database, sandbox, a model answer, the web app patrol, reflection) run
              before the deploy and after the watch; a check that newly fails → revert.
              the commit (git revert), the journal says why.
Every step is in the journal (/upgrade); the owner's stop (/upgrade off) also writes var/update/upgrade.off,
which the host watchdog checks itself — so the stop works whatever the bot's code becomes.
"""
from __future__ import annotations

import difflib
import json
import logging
import re
import shlex
import shutil
import time
from pathlib import Path
from typing import Any

from . import approvals, critic
from . import exam as exams
from . import self_update as su
from .cli_agents import AGENT_LABELS, successor
from .executor import Deferred, PermanentError, Suspend

log = logging.getLogger(__name__)

SRC_PARTS = ("app", "tests", "scripts", "data", "worker", "docs", "AGENTS.md", "requirements.txt",
             "requirements-dev.txt", "pytest.ini", "sandbox")
SKIP_PARTS = {"__pycache__", ".pytest_cache", ".upgrade", ".venv", "node_modules"}
DEFAULT_EVERY_H = 6  # with nothing in the plan KARA thinks up an improvement himself this often (owner, 05.12.2026)
CANARY_S = 3 * 3600
BUG_CANARY_S = 3600  # a bug fix is small and targeted: watch it for an hour, so the next bug does not wait long
DEPLOY_WAIT_S = 40 * 60
DEPLOY_POLL_S = 20
MAX_PATCH_LINES = 4000  # bigger than this: the owner's «Да» first (plan 3.3)
HARD_PATCH_LINES = 40000  # bigger than this cannot be reviewed at all
MAX_FIX_ROUNDS = 2  # agents test their own work in the terminal; two more tries after a failed exam
JOURNAL_MAX = 100
SYNC_FRESH_S = 15 * 60  # a sync this recent is enough for the next cycle

SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_\w{20,}|AIza[0-9A-Za-z_-]{30,}|"
                       r"gsk_[A-Za-z0-9]{20,}|xox[abp]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY|"
                       r"tskey-[a-z]+-[A-Za-z0-9]{10,}|KGAT_[A-Za-z0-9]{10,})")

RULES = (
    "Ты свободен менять любой свой код. Но: не обходи правила сервисов (капчи решает только владелец, никаких "
    "мультиаккаунтов и обхода лимитов), не тратить деньги владельца и не публиковать от его имени без его «Да», "
    "не выводи ключи и личные данные в код, логи и наружу, не отправляй исходники и данные на сторонние сервисы.")

PROPOSE_PROMPT = (
    "Ты — upgrade control, отдел самоулучшения ИИ-студии KARA (Telegram-бот на Python 3.13, aiogram, SQLite, "
    "задачи через executor, модели через router; папки: app — код, tests — тесты pytest, data — настройки "
    "моделей). Твоя цель — чтобы KARA со временем работал всё лучше: меньше ошибок и повторов, качественнее "
    "результаты, проще код, новые полезные возможности. Выбери ОДНО улучшение на этот цикл, самое полезное и "
    "реально выполнимое за одну правку (до нескольких сотен строк). Порядок важности: то, что чаще ломается или "
    "плохо оценивается; идеи владельца и отдела качества; упрощение; новые возможности. Не повторяй то, что "
    "уже пробовали и откатили, если не знаешь, почему теперь получится. Улучшение должно доказываться тестом.\n"
    "Этот этап — только выбор и план: копия кода для правки и тесты будут у агента на следующем этапе. Если у тебя "
    "есть терминал, весь код KARA для чтения лежит в /work/_kara (cat, grep); тесты здесь не запускай. То, что "
    "здесь не получается воспроизвести ошибку или запустить тест, — не причина отказаться: предложи исправление "
    "по коду и отчёту, агент проверит его тестами.\n"
    + RULES + "\n"
    'Ответь ТОЛЬКО JSON: {"title":"коротко, по-русски","kind":"fix|quality|simplify|feature",'
    '"why":"почему это важнее всего сейчас, с цифрами из отчёта","plan":"что именно изменить, по шагам",'
    '"files":["app/…"],"test":"какой тест докажет, что стало лучше","risk":"low|medium|high",'
    '"idea":"номер идеи из списка, если берёшь её, иначе пусто",'
    '"next":["до 3 других полезных улучшений на будущие циклы, коротко"]} '
    'или {"title":"","why":"почему сейчас нечего улучшать (или почему это задание из плана невыполнимо)"}.')
def find_proposal(raw: str) -> dict[str, Any]:
    """The proposer's JSON: {"title", ...}. Models and CLIs may wrap it (Antigravity's {"response": "..."},
    code fences, text around it, a JSON string inside JSON): look inside until an object with "title" turns up.
    Raises ValueError when there is none — that is a broken answer, not «nothing to improve»."""
    def objects(text: str):
        dec = json.JSONDecoder()
        i = text.find("{")
        while i != -1:
            try:
                obj, end = dec.raw_decode(text, i)
                yield obj
                i = text.find("{", end)
            except ValueError:
                i = text.find("{", i + 1)

    def walk(x: Any, depth: int = 0) -> dict[str, Any] | None:
        if depth > 4:
            return None
        if isinstance(x, dict):
            if "title" in x:
                return x
            for v in x.values():
                got = walk(v, depth + 1)
                if got is not None:
                    return got
        elif isinstance(x, list):
            for v in x[:20]:
                got = walk(v, depth + 1)
                if got is not None:
                    return got
        elif isinstance(x, str) and "{" in x:
            for obj in objects(x):
                got = walk(obj, depth + 1)
                if got is not None:
                    return got
        return None
    got = walk(raw)
    if got is None:
        raise ValueError("в ответе нет предложения (поля title): " + re.sub(r"\s+", " ", raw)[:300])
    return got


BUG_TASK = ("\n\nЗАДАНИЕ ЭТОГО ЦИКЛА — ИСПРАВИТЬ ОШИБКУ (пункт {n} плана, отдел bug control):\n{report}\n\n"
            "Найди настоящую причину (не прячь ошибку за try/except и не ослабляй проверки), исправь её и добавь "
            "регрессионный тест, который падал бы до исправления. Если причина вне кода (сеть, лимит, настройка "
            "сервера) — верни title пустым и объясни в why, что должен сделать владелец. В idea укажи {n}.")
NO_REGRESSION_TEST = ("НЕТ РЕГРЕССИОННОГО ТЕСТА: исправление ошибки должно добавить или изменить тест в tests/, "
                      "который падал бы до исправления и проходит после.")
PLAN_TASK = ("\n\nЗАДАНИЕ ЭТОГО ЦИКЛА ИЗ ПЛАНА ВЛАДЕЛЬЦА (пункт {n}): {text}\n"
             "Составь предложение именно для этого пункта (в idea укажи {n}). Если оно слишком большое для одной "
             "правки — верни title пустым и в \"parts\" — 2–6 шагов по порядку, каждый выполним и проверяем тестом "
             "отдельно (KARA сделает их циклами подряд). Если его нельзя сделать безопасно — верни title пустым, "
             "parts пустым и объясни в why, что мешает.")

CODE_PROMPT = (
    "Ты улучшаешь собственный код ИИ-студии KARA. В этой папке — копия его исходников: app (код), tests "
    "(pytest), scripts, data. Задача этого цикла:\n{proposal}\n\n"
    "ПЕРЕД ПРАВКОЙ (обязательно): прочитай .upgrade/CODEMAP.md — карту всего кода KARA (каждый файл: назначение, "
    "классы и функции, кто кого импортирует), чтобы видеть систему целиком; затем прочитай ЦЕЛИКОМ эти файлы — "
    "правила и устройство, файлы задачи, их зависимости, тех, кто от них зависит, и их тесты:\n{must_read}\n"
    "Что уже делали прошлые циклы (и что откатили) — в docs/upgrade-journal.md; не повторяй откаченное.\n\n"
    "Сделай изменение полностью и аккуратно, в стиле существующего кода. Добавь или обнови тесты в tests/, "
    "которые доказывают улучшение. Проверяй сам в терминале (инструмент run): `bash .upgrade/exam.sh install` "
    "(один раз ставит зависимости), затем `bash .upgrade/exam.sh` или только нужные тесты `bash .upgrade/exam.sh "
    "tests/test_x.py`; исправляй и запускай снова, пока все тесты не пройдут. Не удаляй и не ослабляй существующие тесты, "
    "если изменение их не отменяет по смыслу. Не трогай папку .upgrade.\n" + RULES)

FIX_PROMPT = (
    "Изменение «{title}» в этой папке не прошло экзамен (тесты). Исправь код (не ослабляя тесты), чтобы все "
    "тесты прошли. Карта всего кода — .upgrade/CODEMAP.md. Запусти `bash .upgrade/exam.sh` в терминале (инструмент run), исправляй и повторяй, пока всё не пройдёт.\n\nИтог экзамена:\n{exam}")

REVIEW_PROMPT = (
    "Ты — строгий ревьюер изменений, которые ИИ-студия KARA сделалаа в своём коде сама. Изменение уже прошло "
    "все тесты. Проверь: делает ли оно то, что заявлено; не ломает ли работу бота (запуск, задачи, Telegram); "
    "нет ли ключей и личных данных; не ослаблены ли тесты; не нарушает ли правила: " + RULES + "\n"
    'Ответь ТОЛЬКО JSON: {"verdict":"ship|reject","notes":"коротко, по-русски, что хорошо и что плохо"}.')

EXAM_SH = """#!/usr/bin/env bash
# Upgrade control's exam, run in the sandbox container (no secrets): `install` once, then the test suite
# (or the tests named as arguments: `bash .upgrade/exam.sh tests/test_x.py`).
# The venv is shared by cycles; an install cut short (a restart in the middle of pip) used to leave it half-built,
# and then every exam failed on import. It is checked on every install and rebuilt when broken or outdated.
# One venv per set of requirements: parallel cycles («подряд») never rebuild the venv another exam is using.
REQ=$(cat requirements*.txt 2>/dev/null | sha256sum | cut -c1-16)
V=${UPGRADE_VENV:-/work/.upgrade-venv-$REQ}
healthy() { [ -x "$V/bin/python" ] && [ "$(cat "$V/.req" 2>/dev/null)" = "$REQ" ] \\
  && "$V/bin/python" -c "import aiogram.types, aiohttp, pytest" >/dev/null 2>&1; }
if [ "$1" = "install" ]; then
  healthy && { echo "deps ok"; exit 0; }
  rm -rf "$V"; python -m venv "$V" || exit 3
  "$V/bin/pip" install -q --disable-pip-version-check -r requirements-dev.txt > /tmp/upgrade-pip.log 2>&1 \\
    || { tail -30 /tmp/upgrade-pip.log; rm -rf "$V"; exit 3; }
  "$V/bin/python" -c "import aiogram.types, aiohttp, pytest" || { echo "deps broken after install"; rm -rf "$V"; exit 3; }
  echo "$REQ" > "$V/.req"; echo "deps ok (fresh)"; exit 0
fi
rm -f .upgrade/junit.xml
"$V/bin/python" -m pytest -q -p no:cacheprovider -o addopts="" --continue-on-collection-errors -rfE \
  --junitxml=.upgrade/junit.xml -o junit_family=xunit2 "$@" 2>&1 | tail -80
exit "${PIPESTATUS[0]}"
"""


# --- settings, journal, ideas ----------------------------------------------------------------------------------
def enabled(db) -> bool:
    return bool(db.get_setting("upgrade_enabled", False))


def stopped(update_dir: Path) -> bool:
    """The owner's stop flag: the host watchdog refuses every self-change while it exists, so no cycle starts."""
    return (Path(update_dir) / "upgrade.off").exists()


def set_enabled(db, update_dir: Path, on: bool) -> None:
    db.set_setting("upgrade_enabled", on)
    flag = Path(update_dir) / "upgrade.off"
    try:
        flag.parent.mkdir(parents=True, exist_ok=True)
        if on:
            flag.unlink(missing_ok=True)
        else:
            flag.write_text(str(time.time()))  # the host watchdog refuses self-changes while this exists
    except OSError:
        pass


def blocked(db) -> dict[str, Any] | None:
    """Self-improvement paused: GitHub's code and the server's self-upgrades conflict until they are merged."""
    return db.get_setting("upgrade_blocked")


UPGRADE_AGENT_DAILY = 15  # plan 6.2: strong-agent runs a day self-improvement may spend; the rest is the owner's


def agent_budget(db) -> int:
    return max(0, int(db.get_setting("upgrade_agent_daily", UPGRADE_AGENT_DAILY) or 0))


def agent_runs(db, now: float | None = None) -> tuple[int, int]:
    """(runs of the coding agents for self-improvement, runs for everything else) in the last 24 h."""
    now = now or time.time()
    try:
        r = db.one("SELECT SUM(CASE WHEN t.kind='upgrade' OR p.kind='upgrade' THEN 1 ELSE 0 END) AS up, COUNT(*) AS n "
                   "FROM model_calls c LEFT JOIN tasks t ON t.id=c.task_id LEFT JOIN tasks p ON p.id=t.parent_id "
                   "WHERE c.source='agent' AND c.at>?", (now - 86400,))
    except Exception:  # noqa: BLE001 — no call log yet
        return 0, 0
    up = int(r["up"] or 0)
    return up, int(r["n"] or 0) - up


def budget_spent(db, now: float | None = None) -> bool:
    """Today's strong-agent runs for self-improvement are used up. In «подряд» there is no daily limit (the owner,
    06.12.2026: «в режиме подряд не работало ограничение запусков агентов за сутки для самоулучшения»): the agents
    work as long as their own plans allow (an agent that hits its plan limit rests by itself, app/cli_agents.py)."""
    if continuous(db):
        return False
    return agent_runs(db, now)[0] >= agent_budget(db)


def every_h(db) -> float:
    return float(db.get_setting("upgrade_every_h", DEFAULT_EVERY_H) or DEFAULT_EVERY_H)


# --- «подряд»: self-improvement without waiting (the owner, 06.12.2026: «режим самоулучшений подряд без ожидания:
# он выполняет самоулучшения, которые я планирую, а когда в плане нет — сам придумывает… максимально
# производительно и качественно, помнишь модуль параллельной работы») -----------------------------------------
# The next cycle starts as soon as there is room, not every N hours. Several cycles run at once (as many as the
# parallel module's slots allow, up to MAX_CYCLES): while one deploys or is watched, the next is already writing
# code. Quality stays: every cycle still passes the whole exam and the review; deploys go one at a time; a change
# that another deploy overtook is re-checked on the fresh code first (stage «rebase»); the next deploy waits for
# the previous one's watch (CONTINUOUS_CANARY_S), so a revert always undoes the right change. The daily
# strong-agent budget (upgrade_agent_daily) does not apply here: it limits only the cycles on a schedule.
CONTINUOUS_KEY = "upgrade_continuous"
MACHINERY_STAGES = ("sync", "prepare", "deploy")  # a failure here is KARA's own bug, not a bad change
MAX_CYCLES = 3
CONTINUOUS_CANARY_S = 30 * 60
UPGRADE_SLOTS = 2  # a cycle is heavy work (app/parallel.py)


# Paces of «подряд» (the owner, 06.12.2026: «хотел бы ещё выбирать режимы для самоулучшений подряд»). They live
# inside the work mode (app/parallel.py): cycles never take more slots than it gives, and «только мои задачи»
# pauses them all.
PACES = {
    "balanced": ("Сбалансированный", "циклов столько, сколько дают свободные слоты режима работы (до 3); сильные "
                                     "агенты без суточного лимита запусков"),
    "max": ("Максимум", "как можно больше циклов разом (до 3), сильные агенты без суточного лимита — самый быстрый "
                        "темп"),
    "careful": ("Качество", "по одному циклу, только сильные агенты (без суточного лимита), полное наблюдение за "
                            "каждой выкаткой (1–3 ч)"),
    "economy": ("Экономия", "по одному циклу и только бесплатные модели — подписки не тратятся"),
    "plan": ("Только мой план", "делает только пункты вашего плана; план пуст — сам ничего не придумывает и ждёт"),
}
PACE_KEY = "upgrade_pace"
DEFAULT_PACE = "balanced"


def continuous(db) -> bool:
    return bool(db.get_setting(CONTINUOUS_KEY, False))


def pace(db) -> str:
    p = db.get_setting(PACE_KEY) or DEFAULT_PACE
    return p if p in PACES else DEFAULT_PACE


def set_pace(db, p: str) -> str:
    if p not in PACES:
        raise ValueError(f"нет режима {p}: {', '.join(PACES)}")
    db.set_setting(PACE_KEY, p)
    return p


def set_continuous(db, on: bool) -> None:
    db.set_setting(CONTINUOUS_KEY, bool(on))


def continuous_status(s) -> dict[str, Any]:
    """For the web app: the pace, how many cycles may run now and what holds them back."""
    from .parallel import MODES, background_allowed, mode
    held = None
    if not background_allowed(s.db):
        held = f"на паузе: режим работы «{MODES[mode(s.db)][0]}»"
    elif not enabled(s.db):
        held = "самоулучшение выключено"
    return {"on": continuous(s.db), "pace": pace(s.db), "pace_name": PACES[pace(s.db)][0],
            "paces": [{"id": k, "name": v[0], "about": v[1]} for k, v in PACES.items()],
            "cycles": cycles_allowed(s), "active": len(active_cycles(s.db)), "held": held,
            "work_mode": MODES[mode(s.db)][0]}


def active_cycles(db) -> list[int]:
    return [r["id"] for r in db.all("SELECT id FROM tasks WHERE kind='upgrade' AND status IN "
                                    "('pending','running','waiting') ORDER BY id")]


def cycles_allowed(s) -> int:
    """How many cycles may run at once: one on a schedule; «подряд» — by the parallel module's limit."""
    if not continuous(s.db) or pace(s.db) in ("careful", "economy"):
        return 1
    par = getattr(s, "parallel", None)
    try:  # as if all of them were wanted: an idle queue must not cap «auto» at one slot
        limit = int(par.decide(MAX_CYCLES * UPGRADE_SLOTS)[0]) if par is not None else 4
    except Exception:  # noqa: BLE001
        limit = 4
    keep = 0 if pace(s.db) == "max" else 1  # «максимум» leaves no slot spare for the owner's next task
    return max(1, min(MAX_CYCLES, limit // UPGRADE_SLOTS - keep))


def free_slots(s) -> int:
    """Slots left for one more cycle, counting it in the demand (app/parallel.py)."""
    par = getattr(s, "parallel", None)
    if par is None:
        return UPGRADE_SLOTS
    try:
        return int(par.headroom(UPGRADE_SLOTS))
    except Exception:  # noqa: BLE001
        return UPGRADE_SLOTS


def writer_choice(db) -> str:
    """Who writes the code: the owner's choice; «подряд» at the «экономия» pace — the free models. The daily agent
    budget does not apply in «подряд» (budget_spent)."""
    if continuous(db) and pace(db) == "economy":
        return "free"
    return agent_choice(db)


JOURNAL_FILE = "docs/upgrade-journal.md"  # in git: every deployed change writes what it did, the next cycle reads it
JOURNAL_TAIL = 6000
JOURNAL_HEAD = ("# Журнал самоулучшений KARA\n\nКаждое выкаченное самоулучшение дописывает сюда, что сделано (KARA "
                "сам, app/upgrade.py). Следующий цикл читает конец журнала перед выбором и правкой. Откат правки "
                "убирает и её запись — поэтому неудачи и откаты попадают в запись следующего выкаченного цикла "
                "(«не вышло с прошлой записи»), а последние циклы всегда есть в журнале в базе.\n")


def journal_tail(src_root: str | Path, limit: int = JOURNAL_TAIL) -> str:
    """The last entries of docs/upgrade-journal.md, cut at an entry boundary."""
    try:
        text = (Path(src_root) / JOURNAL_FILE).read_text(encoding="utf-8")
    except OSError:
        return ""
    entries = re.split(r"(?m)^(?=## )", text)[1:]
    out = ""
    for e in reversed(entries):
        if len(out) + len(e) > limit:
            break
        out = e + out
    return out.strip()


def journal_file_entry(db, tid: int, prop: dict[str, Any], cp: dict[str, Any], changed: list[str],
                       since: float, now: float | None = None) -> str:
    """The entry a deployed change adds to docs/upgrade-journal.md: what, why, files, tests, who wrote it, plus
    the cycles that failed or were reverted since the previous entry (their own commits never reached git)."""
    now = time.time() if now is None else now
    ex, base = cp.get("exam") or {}, cp.get("baseline") or {}
    lines = [f"## {time.strftime('%Y-%m-%d %H:%M', time.gmtime(now))} UTC · #{tid} · "
             f"{str(prop.get('title') or '')[:150]} ({prop.get('kind') or '—'})",
             f"- Зачем: {' '.join(str(prop.get('why') or '').split())[:500]}",
             f"- Что сделано: {('; '.join(' '.join(str(x).split()) for x in prop.get('plan') if str(x).strip()) if isinstance(prop.get('plan'), list) else ' '.join(str(prop.get('plan') or '').split()))[:900]}",
             f"- Файлы: {', '.join(c for c in changed if c != JOURNAL_FILE)[:500]}",
             f"- Тесты: прошло {ex.get('passed')} (до правки {base.get('passed')}); доказывает: "
             f"{' '.join(str(prop.get('test') or '').split())[:300]}",
             f"- Код писал: {cp.get('agent') or '—'}; ревью: {' '.join(str(cp.get('review') or '').split())[:300]}"]
    missed = [e for e in journal(db) if float(e.get("at") or 0) > since and e.get("task") != tid
              and e.get("status") in ("failed", "rejected", "reverted")]
    if missed:
        lines.append("- Не вышло с прошлой записи:")
        lines += [f"  - #{e['task']} {STATUS_RU.get(e['status'], e['status'])}: {e['title'][:120]} — "
                  f"{' '.join(str(e.get('detail') or '').split())[:200]}" for e in missed[-8:]]
    return "\n".join(lines) + "\n"


def append_journal_file(root: str | Path, entry: str) -> None:
    f = Path(root) / JOURNAL_FILE
    f.parent.mkdir(parents=True, exist_ok=True)
    old = f.read_text(encoding="utf-8") if f.is_file() else JOURNAL_HEAD
    tag = entry.split("\n", 1)[0].split(" · ", 1)[-1].split(" · ", 1)[0]  # «#84»: a retried stage writes once
    if re.search(rf"(?m)^## .* · {re.escape(tag)} · ", old):
        return
    f.write_text(old.rstrip("\n") + "\n\n" + entry, encoding="utf-8")


def journal(db) -> list[dict[str, Any]]:
    return list(db.get_setting("upgrade_journal", []) or [])


def log_entry(db, task_id: int, title: str, status: str, detail: str = "") -> None:
    j = journal(db) + [{"at": time.time(), "task": task_id, "title": title[:150], "status": status,
                        "detail": detail[:600]}]
    db.set_setting("upgrade_journal", j[-JOURNAL_MAX:])


# --- the plan of improvements ----------------------------------------------------------------------------------
# Items: {n, text, source (владелец | bruce | качество), priority (high | normal | low), order, status, at,
#         not_before, task (the cycle that took it), result}. Status: queued → working → deployed → kept | reverted,
#         or failed | rejected | idle (could not be done), or dismissed (the owner removed it).
# Cycles take the owner's plan first, in its order (priority, then position); with nothing due they choose
# themselves and add what they took (and up to NEXT_MAX ideas for later) as KARA's items the owner can dismiss.
PLAN_KEY = "upgrade_plan"
PRIORITIES = {"high": 0, "normal": 1, "low": 2}
OPEN = ("queued", "working")
FINISHED_KEEP = 80
NEXT_MAX, BRUCE_QUEUED_MAX = 3, 10


def plan(db) -> list[dict[str, Any]]:
    items = db.get_setting(PLAN_KEY)
    if items is None:  # the older flat list of ideas becomes the plan
        items = [{**i, "status": "queued", "priority": "normal", "order": k}
                 for k, i in enumerate(db.get_setting("upgrade_ideas", []) or [])]
        db.set_setting(PLAN_KEY, items)
    return [dict(i) for i in items]


def _save(db, items: list[dict[str, Any]]) -> None:
    open_ = [i for i in items if i.get("status") in OPEN]
    done = [i for i in items if i.get("status") not in OPEN][-FINISHED_KEEP:]
    db.set_setting(PLAN_KEY, open_ + done)


def _sort_key(i: dict[str, Any]) -> tuple:
    return PRIORITIES.get(i.get("priority") or "normal", 1), float(i.get("order") or 0), int(i["n"])


def ideas(db) -> list[dict[str, Any]]:
    """The queue: items still to do, in the order cycles will take them."""
    return sorted((i for i in plan(db) if i.get("status") == "queued"), key=_sort_key)


def add_idea(db, text: str, source: str = "владелец", priority: str = "normal",
             not_before: float | None = None, status: str = "queued") -> int:
    items = plan(db)
    n = max([int(i["n"]) for i in items] or [0]) + 1
    order = max([float(i.get("order") or 0) for i in items if i.get("status") in OPEN] or [0]) + 1
    items.append({"n": n, "text": text.strip()[:1000], "source": source, "at": time.time(), "status": status,
                  "priority": priority if priority in PRIORITIES else "normal", "order": order,
                  "not_before": not_before or None, "task": None, "result": ""})
    _save(db, items)
    return n


def item(db, n: Any) -> dict[str, Any] | None:
    return next((i for i in plan(db) if str(i["n"]) == str(n).strip()), None)


def update_item(db, n: Any, **fields: Any) -> dict[str, Any] | None:
    items = plan(db)
    for i in items:
        if str(i["n"]) == str(n).strip():
            if "priority" in fields and fields["priority"] not in PRIORITIES:
                fields.pop("priority")
            if "text" in fields:
                fields["text"] = str(fields["text"]).strip()[:1000]
            i.update(fields)
            _save(db, items)
            return i
    return None


def drop_idea(db, n: Any) -> None:
    """The owner removes an item from the plan (it stays in the history as dismissed)."""
    it = item(db, n)
    if it and it.get("status") == "queued":
        update_item(db, n, status="dismissed")
        if it.get("bug"):
            from . import bugs
            bugs.on_item_finished(db, it, "dismissed", "владелец убрал из плана")


def reorder(db, ns: list[Any]) -> None:
    """New order of the queued items (the owner dragged them): positions 1, 2, 3 …"""
    pos = {str(n): k for k, n in enumerate(ns, 1)}
    items = plan(db)
    for i in items:
        if str(i["n"]) in pos:
            i["order"] = pos[str(i["n"])]
    _save(db, items)


def _waits_for_earlier(i: dict[str, Any], items: list[dict[str, Any]]) -> bool:
    """Parallel cycles: a step builds on the earlier steps, a series goes one at a time."""
    if i.get("parent"):
        k = _step_no(i)
        if any(s.get("parent") == i["parent"] and s is not i and s.get("status") in OPEN and _step_no(s) < k
               for s in items):
            return True
    if i.get("series"):
        return any(s.get("series") == i["series"] and s.get("status") == "working" for s in items)
    return False


def next_item(db, now: float | None = None) -> dict[str, Any] | None:
    now = now or time.time()
    items = plan(db)
    return next((i for i in ideas(db) if float(i.get("not_before") or 0) <= now
                 and not _waits_for_earlier(i, items)), None)


def due_owner_item(db, now: float | None = None) -> dict[str, Any] | None:
    """An item that starts a cycle without waiting for the schedule: one the owner timed ("не раньше …") that is
    now due, or a bug to fix (bug control)."""
    now = now or time.time()
    items = plan(db)
    return next((i for i in ideas(db) if (i.get("not_before") or i.get("bug") or i.get("now"))
                 and float(i.get("not_before") or 0) <= now and not _waits_for_earlier(i, items)), None)


def finish_item(db, task_id: int, status: str, detail: str = "") -> None:
    items = plan(db)
    done = []
    for i in items:
        if i.get("task") == task_id and i.get("status") in (*OPEN, "deployed"):
            i["status"], i["result"] = status, detail[:500]
            i["finished_at"] = time.time()
            done.append(i)
    stop = None
    for b in {i["series"] for i in done if i.get("series")}:
        stop = _series_guard(items, b) or stop
    failed = [i for i in done if status in STEP_FAILED and i.get("parent")]
    for i in failed:  # a step of a split task did not work out: the later steps build on it, do not run them blind
        k = _step_no(i)
        for s in items:
            if (s.get("parent") == i["parent"] and s.get("status") == "queued" and _step_no(s) > k):
                s["status"], s["now"], s["finished_at"] = "failed", False, time.time()
                s["result"] = f"не начат: предыдущий шаг {k} не вышел — {detail[:300]}"
    _save(db, items)
    if stop:
        db.set_setting(SERIES_STOP_KEY, stop)
    if any(i.get("bug") for i in done):
        from . import bugs
        for i in done:
            bugs.on_item_finished(db, i, status, detail)


STEP_FAILED = ("failed", "rejected", "reverted", "idle")

# A series (the owner, 06.12.2026): «пусть делает эти задачи подряд и не ждёт, пусть перестанет, если улучшения станут
# некачественными». Series items start one after another without the 6-hour schedule (each still goes through the
# exam, the review and a 1-hour watch with rollback); the rest of the series stops after a rollback, or after
# SERIES_STOP_AFTER items in a row that did not ship (failed exam, rejected by the reviewer, nothing to do).
SERIES_CANARY_S = 3600
SERIES_STOP_AFTER = 2
SERIES_STOP_KEY = "upgrade_series_stop"


def add_series(db, texts: list[str], source: str = "владелец") -> list[int]:
    ns, batch = [], int(time.time() * 1000)  # the series' own id: an earlier series' results do not count
    used = [int(i["series"]) for i in plan(db) if str(i.get("series") or "").isdigit()]
    if used and batch <= max(used):
        batch = max(used) + 1  # two series in the same millisecond must not merge (a flaky test, 06.12.2026)
    for t in texts:
        n = add_idea(db, t, source=source, priority="high")
        update_item(db, n, now=True, series=batch)
        ns.append(n)
    db.set_setting(SERIES_STOP_KEY, None)
    return ns


def _series_guard(items: list[dict[str, Any]], batch: Any) -> str | None:
    """Pause the series' queued items when its recent results are bad; the reason, or None."""
    ended = sorted((i for i in items if i.get("series") == batch and i.get("finished_at")
                    and i.get("status") not in ("split", "paused", "dismissed", "deployed")),
                   key=lambda i: (float(i["finished_at"]), int(i["n"])))
    if not ended:
        return None
    last = ended[-SERIES_STOP_AFTER:]
    why = None
    if ended[-1]["status"] == "reverted":
        why = f"правка «{ended[-1]['text'][:80]}» ухудшила работу и откачена"
    elif len(last) == SERIES_STOP_AFTER and all(i["status"] in STEP_FAILED for i in last):
        why = (f"{SERIES_STOP_AFTER} улучшения подряд не получились: "
               + "; ".join(f"«{i['text'][:60]}» — {STATUS_RU.get(i['status'], i['status'])}" for i in last))
    if not why:
        return None
    paused = 0
    for i in items:
        if i.get("series") == batch and i.get("status") == "queued":
            i["status"], i["now"], i["finished_at"] = "paused", False, time.time()
            i["result"] = f"серия остановлена: {why}"[:500]
            paused += 1
    return why if paused else None


def _step_no(i: dict[str, Any]) -> int:
    m = re.search(r"шаг (\d+)/\d+", i.get("text") or "")
    return int(m.group(1)) if m else int(i["n"])


SAME_IDEA = 0.55  # share of common words above which two ideas are the same one


def _idea_words(text: str) -> set[str]:
    """Words of an idea without numbers: «9 событий handoff» and «27 событий handoff» are the same idea."""
    return {w for w in re.findall(r"[a-zа-яё_]+", (text or "").lower()) if len(w) > 2}


def _idea_key(text: str) -> str:
    return " ".join(sorted(_idea_words(text))) or (text or "").strip().lower()


def same_idea(a: str, b: str) -> bool:
    wa, wb = _idea_words(a), _idea_words(b)
    return bool(wa and wb) and len(wa & wb) / len(wa | wb) >= SAME_IDEA


def add_bruce_ideas(db, texts: Any) -> list[int]:
    """Ideas the cycle found for later: queued at the end, marked as KARA's (the owner sees and may dismiss them).
    An idea already waiting in the plan (the same words, other numbers) is not added again: the waiting item gets
    the fresher text instead (the owner, 05.12.2026: the same item was written three times)."""
    if not isinstance(texts, list):
        return []
    items = plan(db)
    done = {_idea_key(i["text"]) for i in items}
    queued = sum(1 for i in ideas(db) if i.get("source") == "bruce")
    out = []
    for t in texts[:NEXT_MAX]:
        t = str(t or "").strip()
        if not t:
            continue
        twin = next((i for i in items if i.get("status") in OPEN and same_idea(i["text"], t)), None)
        if twin:
            if twin.get("source") != "владелец" and twin.get("status") == "queued":
                update_item(db, twin["n"], text=t[:1000])
            continue
        if _idea_key(t) in done or queued >= BRUCE_QUEUED_MAX:
            continue
        out.append(add_idea(db, t, source="bruce", priority="low"))
        items = plan(db)
        queued += 1
    return out


def dedupe_plan(db) -> list[tuple[int, int]]:
    """Removes waiting KARA ideas that repeat an earlier waiting one: the earlier item stays (its place in the
    queue) and takes the newest text. Returns (removed, kept) pairs."""
    items = plan(db)
    pairs = []
    waiting = [i for i in items
               if i.get("status") == "queued" and i.get("source") != "владелец" and not i.get("parent")]
    for k, i in enumerate(waiting):
        if i.get("status") != "queued":
            continue
        for j in waiting[k + 1:]:
            if j.get("status") == "queued" and same_idea(i["text"], j["text"]):
                i["text"] = j["text"]
                j["status"], j["result"], j["finished_at"] = "dismissed", f"повтор пункта {i['n']}", time.time()
                pairs.append((int(j["n"]), int(i["n"])))
    if pairs:
        _save(db, items)
    return pairs


STATUS_RU = {"queued": "🕓 в очереди", "working": "⚙️ в работе", "dismissed": "✕ убрано", "deployed": "✅ выкачено", "kept": "🟢 прижилось", "reverted": "↩️ откачено", "rejected": "🚫 отклонено",
             "failed": "⚠️ не вышло", "idle": "💤 нечего улучшать",
             "split": "🧩 разбито на шаги", "paused": "⏸ серия остановлена"}


AGENT_CHOICES = ("auto", "claude-code", "antigravity", "copilot", "codex", "free")
AGENT_ALIASES = {"claude": "claude-code", "agy": "antigravity", "google": "antigravity", "gpt": "codex",
                 "chatgpt": "codex", "github": "copilot", "бесплатные": "free"}


def agent_choice(db) -> str:
    return db.get_setting("upgrade_agent", "auto")


def set_agent_choice(db, choice: str) -> str | None:
    choice = AGENT_ALIASES.get(choice, choice)
    if choice not in AGENT_CHOICES:
        return None
    db.set_setting("upgrade_agent", choice)
    return choice


def agent_line(db, agents: list) -> str:
    choice = agent_choice(db)
    who, _ = successor(agents, choice)
    return (f"🧠 Код самоулучшений пишет: {AGENT_LABELS.get(who, who)}"
            + (" (авто: Claude Code, если включён и не на лимите, иначе Antigravity → Copilot → ChatGPT → бесплатные)"
               if choice == "auto" else f" (выбран {AGENT_LABELS.get(choice, choice)}, но он сейчас недоступен)"
               if choice != who else ""))


def status_text(db, update_dir: Path, agents: list | None = None) -> str:
    on = enabled(db)
    lines = [f"🧬 Upgrade control: {'включён' if on else 'выключен'}"
             + (f", цикл раз в {every_h(db):g} ч" if on else "")]
    if (Path(update_dir) / "upgrade.off").exists() and on:
        lines.append("⚠️ На сервере стоит стоп-флаг upgrade.off — сторож не примет правки.")
    if not su.installed(Path(update_dir)):
        lines.append("⚠️ Сторож на сервере не установлен: sudo bash scripts/install_updater.sh")
    if agents is not None:
        lines.append(agent_line(db, agents))
    used, other = agent_runs(db)
    lines.append(f"🎟 Бюджет агентов на самоулучшение: {used} из {agent_budget(db)} запусков за сутки "
                 f"(вашим задачам — {other}); изменить: /upgrade budget N"
                 + (" — в режиме «подряд» не действует" if continuous(db) else
                    " — исчерпан, следующий плановый цикл подождёт" if used >= agent_budget(db) else ""))
    if blocked(db):
        lines.append("⏸ На паузе: код на GitHub и самоулучшения на сервере конфликтуют. Попросите Claude Code «слей "
                     "самоулучшения KARA», затем /update — пауза снимется сама.")
    can = db.get_setting("upgrade_canary")
    if can:
        left = max(0, float(can.get("len") or CANARY_S) - (time.time() - float(can["since"])))
        lines.append(f"🐤 Проверка в работе: «{can['title']}», ещё {left / 3600:.1f} ч")
    j = journal(db)
    if j:
        lines.append("\nПоследние циклы:")
        for e in j[-8:][::-1]:
            when = time.strftime("%d.%m %H:%M", time.localtime(e["at"]))
            lines.append(f"{when} #{e['task']} {STATUS_RU.get(e['status'], e['status'])} — {e['title']}"
                         + (f"\n   {e['detail'][:200]}" if e.get("detail") else ""))
    ii = ideas(db)
    if ii:
        lines.append("\nПлан улучшений (по порядку):")
        lines += [f"{i['n']}. {'❗' if i.get('priority') == 'high' else ''}{i['text'][:80]}"
                  + (" (KARA)" if i.get("source") == "bruce" else "") for i in ii[:8]]
    lines.append("\n/upgrade on|off · /upgrade now [N или текст] · /upgrade idea текст · /upgrade drop N · "
                 "/upgrade top N · /upgrade every 6 · /upgrade agent auto|claude|agy|copilot|gpt|free")
    return "\n".join(lines)


# --- quality control: what to improve --------------------------------------------------------------------------
def _cp(row: dict[str, Any]) -> dict[str, Any]:
    try:
        return json.loads(row.get("checkpoint") or "{}")
    except ValueError:
        return {}


def observe(db, src_root: Path, days: int = 7, now: float | None = None) -> str:
    now = now or time.time()
    since = now - days * 86400
    rows = db.all("SELECT id, kind, status, attempts, error, checkpoint, parent_id FROM tasks "
                  "WHERE updated_at>? AND kind NOT IN ('upgrade')", (since,))
    by: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    scores: dict[str, list[float]] = {}
    recuts = 0
    for r in rows:
        k = by.setdefault(r["kind"], {"n": 0, "done": 0, "failed": 0, "attempts": 0})
        k["n"] += 1
        k["attempts"] += int(r["attempts"] or 0)
        if r["status"] == "completed":
            k["done"] += 1
        elif r["status"] == "failed":
            k["failed"] += 1
            if r["error"]:
                errors.append(f"[{r['kind']} #{r['id']}] {str(r['error'])[:220]}")
        cp = _cp(r)
        rv = cp.get("review") if isinstance(cp.get("review"), dict) else None
        if rv and isinstance(rv.get("score"), (int, float)):
            scores.setdefault(r["kind"], []).append(float(rv["score"]))
        if r["kind"] == "edit" and cp.get("base"):
            recuts += 1
    lines = [f"## Задачи за {days} дн. (вид: всего / готово / провал / среднее число попыток)"]
    for kind, k in sorted(by.items(), key=lambda x: -x[1]["n"]):
        lines.append(f"- {kind}: {k['n']} / {k['done']} / {k['failed']} / {k['attempts'] / max(1, k['n']):.1f}")
    if not by:
        lines.append("- задач не было")
    if scores:
        lines.append("## Оценки критиков (среднее)")
        lines += [f"- {k}: {sum(v) / len(v):.1f}/10 по {len(v)}" for k, v in scores.items()]
    if recuts:
        lines.append(f"## Владелец просил перемонтаж (/recut): {recuts} раз")
    if errors:
        lines.append("## Последние ошибки")
        lines += errors[-15:]
    ev = db.all("SELECT event, COUNT(*) AS n FROM task_events WHERE at>? AND event IN "
                "('handoff','retry','unity_fix','edit','quality') GROUP BY event", (since,))
    if ev:
        lines.append("## События: " + ", ".join(f"{e['event']} {e['n']}" for e in ev))
    ii = ideas(db)
    if ii:
        lines.append("## Идеи владельца и отдела качества")
        lines += [f"{i['n']}. ({i['source']}) {i['text']}" for i in ii]
    j = journal(db)
    if j:
        lines.append("## Прошлые циклы самоулучшения")
        lines += [f"- {e['status']}: {e['title']} — {e.get('detail', '')[:150]}" for e in j[-12:]]
    tail = journal_tail(src_root)
    if tail:
        lines.append(f"## Журнал самоулучшений ({JOURNAL_FILE}, последние записи)")
        lines.append(tail)
    from . import codemap  # layer 1: the whole system at a glance, so the choice is made knowing all of it
    lines.append("## Код")
    try:
        lines.append(codemap.build_map(src_root))
    except Exception:  # noqa: BLE001 — a broken map must not stop the cycle
        log.warning("code map failed", exc_info=True)
        for f in sorted((Path(src_root) / "app").rglob("*.py")):
            if "__pycache__" not in f.parts:
                lines.append(f"- {f.relative_to(src_root).as_posix()}")
    return "\n".join(lines)


def failure_rate(db, start: float, end: float) -> tuple[int, float]:
    rows = db.all("SELECT status FROM tasks WHERE updated_at>? AND updated_at<=? AND status IN "
                  "('completed','failed') AND kind NOT IN ('upgrade') AND (parent_id IS NULL OR parent_id NOT IN "
                  "(SELECT id FROM tasks WHERE kind='upgrade'))", (start, end))
    n = len(rows)
    return n, (sum(1 for r in rows if r["status"] == "failed") / n if n else 0.0)


# --- the source copy and the patch ----------------------------------------------------------------------------
def _files(root: Path) -> dict[str, Path]:
    out = {}
    for part in SRC_PARTS:
        p = root / part
        if p.is_file():
            out[part] = p
        elif p.is_dir():
            for f in p.rglob("*"):
                if f.is_file() and not (SKIP_PARTS & set(f.relative_to(root).parts)) and f.suffix != ".pyc":
                    out[f.relative_to(root).as_posix()] = f
    return out


def snapshot(src_root: Path, dest: Path) -> None:
    shutil.rmtree(dest, ignore_errors=True)
    for rel, f in _files(Path(src_root)).items():
        d = dest / rel
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, d)


def _lines(data: bytes) -> list[str]:
    text = data.decode("utf-8")
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n\\ No newline at end of file\n"
    return lines


def make_patch(base: Path, new: Path) -> tuple[str, list[str]]:
    """A git-style patch of everything that changed between the two copies; the changed paths."""
    a, b = _files(Path(base)), _files(Path(new))
    out, changed = [], []
    for rel in sorted(set(a) | set(b)):
        old = a[rel].read_bytes() if rel in a else None
        cur = b[rel].read_bytes() if rel in b else None
        if old == cur:
            continue
        try:
            ol = _lines(old) if old is not None else []
            nl = _lines(cur) if cur is not None else []
        except UnicodeDecodeError as e:
            raise ValueError(f"двоичный файл изменён: {rel}") from e
        changed.append(rel)
        head = [f"diff --git a/{rel} b/{rel}\n"]
        if old is None:
            head.append("new file mode 100644\n")
        elif cur is None:
            head.append("deleted file mode 100644\n")
        diff = list(difflib.unified_diff(ol, nl, "/dev/null" if old is None else f"a/{rel}",
                                         "/dev/null" if cur is None else f"b/{rel}"))
        diff = [ln if ln.endswith("\n") else ln + "\n" for ln in diff]
        out.append("".join(head + diff))
    return "".join(out), changed


def patch_lines(patch: str) -> int:
    return sum(1 for ln in patch.splitlines() if ln[:1] in "+-" and not ln.startswith(("+++", "---")))


def patch_problems(patch: str, secrets: list[str]) -> list[str]:
    """What forbids a change outright: a key or a password in it, or a size past HARD_PATCH_LINES. A change over
    MAX_PATCH_LINES is allowed (plan 3.3) but goes to the owner for «Да» first, like a change to the safety net."""
    added = [ln[1:] for ln in patch.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    probs = []
    n = patch_lines(patch)
    if n > HARD_PATCH_LINES:
        probs.append(f"слишком большая правка: {n} строк (предел {HARD_PATCH_LINES}) — разбейте на шаги")
    for ln in added:
        if SECRET_RE.search(ln) or any(s and len(s) >= 8 and s in ln for s in secrets):
            probs.append("в правке похоже на ключ или пароль")
            break
    return probs


def review_verdict(raw: str) -> dict[str, Any]:
    """The reviewer's answer. Only an explicit "ship" ships: an answer that cannot be read, or has no verdict,
    is a rejection (before 04.12 such an answer shipped the change unreviewed)."""
    dec = json.JSONDecoder()
    i = (raw or "").find("{")
    while i != -1:
        try:
            obj, end = dec.raw_decode(raw, i)
        except ValueError:
            i = raw.find("{", i + 1)
            continue
        if isinstance(obj, dict) and str(obj.get("verdict") or "").strip().lower() in ("ship", "reject"):
            return {"verdict": str(obj["verdict"]).strip().lower(), "notes": str(obj.get("notes") or "")}
        i = raw.find("{", end)
    return {"verdict": "reject", "notes": "ответ ревьюера не разобрать: " + re.sub(r"\s+", " ", raw or "")[:300]}


def exam_counts(output: str) -> dict[str, int]:
    tail = output[-3000:]

    def num(word: str) -> int:
        m = re.findall(rf"(\d+) {word}", tail)
        return int(m[-1]) if m else 0
    return {"passed": num("passed"), "failed": num("failed"), "errors": num("errors?")}


def exam_ok(base: dict[str, int], now: dict[str, int]) -> bool:
    bad_now, bad_base = now["failed"] + now["errors"], base["failed"] + base["errors"]
    return now["passed"] > 0 and now["passed"] >= base["passed"] and bad_now <= bad_base


# --- the department -------------------------------------------------------------------------------------------
# --- deploys one at a time ------------------------------------------------------------------------------------
GEN_KEY = "upgrade_gen"  # +1 with every deployed self-change: a cycle that began on an older one is re-checked


def deploy_gen(db) -> int:
    return int(db.get_setting(GEN_KEY, 0) or 0)


def deploy_blocker(db, tid: int) -> str | None:
    """Why this cycle may not deploy right now (None: go)."""
    for other in active_cycles(db):
        if other == tid:
            continue
        r = db.one("SELECT checkpoint FROM tasks WHERE id=?", (other,))
        try:
            ocp = json.loads(r["checkpoint"] or "{}") if r else {}
        except ValueError:
            ocp = {}
        if ocp.get("stage") == "deploy" and ocp.get("requested_at"):
            return f"выкатывается правка #{other} — выкачу следом"
    can = db.get_setting("upgrade_canary")
    if can and continuous(db) and can.get("task") != tid:
        return f"слежу за прошлой правкой #{can.get('task')} — выкачу, когда наблюдение закончится"
    return None


async def _git_apply(root: Path, patch: Path) -> bool:
    """`git apply` of a patch onto a plain folder (no repository needed)."""
    import asyncio
    for args in (("--check",), ()):
        proc = await asyncio.create_subprocess_exec("git", "apply", *args, str(patch.resolve()), cwd=str(root),
                                                    stdout=asyncio.subprocess.DEVNULL,
                                                    stderr=asyncio.subprocess.DEVNULL)
        if await proc.wait() != 0:
            return False
    return True


def _span(seconds: float) -> str:
    return f"{seconds / 3600:g} ч" if seconds >= 3600 else f"{int(seconds // 60)} мин"


class UpgradeControl:
    def __init__(self, manager, tasks, settings, sandbox, projects_dir: Path, src_root: Path | None = None,
                 claude=None):
        self.m, self.tasks, self.s, self.sandbox = manager, tasks, settings, sandbox
        self.db = tasks.db
        self.projects = Path(projects_dir)
        self.src = Path(src_root or Path(__file__).resolve().parents[1])
        self.update_dir = su.update_dir(settings.data_dir)
        self.probe = None  # async () -> list of failed live checks; wired in services (the synthetic canary)
        self.claude = claude  # ClaudeCodeReserve: upgrade work may use the owner's Claude Code
        self.agents: list = []  # set by build_services: the coding CLIs, for choosing who writes the upgrade

    def handlers(self):
        return {"upgrade": self.handle}

    def _work(self, tid: int) -> Path:
        return self.projects / f"upgrade-{tid}"

    def _base(self, tid: int) -> Path:
        return Path(self.s.data_dir) / "upgrade" / str(tid) / "base"

    async def _exam(self, tid: int, install: bool = False, only: list[str] | None = None) -> dict[str, Any]:
        cwd = f"upgrade-{tid}"
        # the official exam script is written anew before every run: the agent works in this folder and must
        # not be able to grade itself by editing it
        (self._work(tid) / ".upgrade").mkdir(parents=True, exist_ok=True)
        (self._work(tid) / ".upgrade" / "exam.sh").write_text(EXAM_SH, encoding="utf-8")
        junit = self._work(tid) / ".upgrade" / "junit.xml"
        junit.unlink(missing_ok=True)
        try:
            if install:
                r = await self.sandbox.run(cwd, "bash .upgrade/exam.sh install", 600)
                if r["code"] != 0:
                    raise PermanentError(f"песочница не смогла поставить зависимости: "
                                         f"{(r['stdout'] + r['stderr'])[-400:]}")
            args = " ".join(shlex.quote(t) for t in only or [])
            r = await self.sandbox.run(cwd, f"bash .upgrade/exam.sh {args}".strip(), 900)
        except OSError as e:
            raise RuntimeError(f"песочница недоступна: {e}") from e
        out = (r.get("stdout") or "") + (r.get("stderr") or "")
        return {**exam_counts(out), "code": r["code"], "tail": out[-2500:], "tests": exams.parse_junit(junit)}

    def _baseline_file(self, tid: int) -> Path:
        return self._base(tid).parent / "baseline_tests.json"

    async def _judge(self, tid: int, base_counts: dict[str, int], res: dict[str, Any]) -> tuple[bool, str]:
        """Test by test against the baseline; a test that broke gets one rerun (a flaky one is not a regression)."""
        try:
            base_tests = json.loads(self._baseline_file(tid).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            base_tests = {}
        if not base_tests or not res.get("tests"):  # no per-test results: the old rule by numbers
            ok = exam_ok(base_counts, res)
            return ok, ("" if ok else "по числу тестов")
        now = dict(res["tests"])
        c = exams.compare(base_tests, now)
        if c["regressions"] or c["new_failing"] or c["other_reason"]:
            suspects = c["regressions"] + c["new_failing"] + c["other_reason"]
            again = await self._exam(tid, only=[exams.node_id(t) for t in suspects][:60])
            for t, o in (again.get("tests") or {}).items():
                if o == exams.PASS and t in now:
                    now[t] = "flaky-passed"
            flaky = [t for t, o in now.items() if o == "flaky-passed"]
            now = {t: (exams.PASS if o == "flaky-passed" else o) for t, o in now.items()}
            c = exams.compare(base_tests, now)
            if flaky:
                c["flaky"] = flaky
        text = exams.summary(c) + (f"\nмигающие (прошли при повторе): {len(c['flaky'])}" if c.get("flaky") else "")
        return c["ok"], text

    def _child(self, task: dict[str, Any], request: str, title: str) -> int:
        tid = task["id"]
        cid = self.tasks.create(request, kind="code", goal=f"Самоулучшение #{tid}: {title[:100]}",
                                priority=task.get("priority", 3), parent_id=tid)
        who, skip = successor(self.agents, writer_choice(self.db))
        self.tasks.checkpoint(cid, {"project": f"upgrade-{tid}", "quiet": True, "max_steps": 40,
                                    "agent_timeout_s": 3600,  # time to run the tests and fix in the terminal
                                    "prefer_agent": who, "skip_agents": skip,
                                    "trust_agent": True})  # the exam, fix round and review below check it
        self.tasks.note(tid, "handoff", f"код пишет: {AGENT_LABELS.get(who, who)}")
        if self.claude is not None and who == "claude-code":
            self.claude.approve(cid)  # the owner's Claude Code is worth spending on making KARA better
        return cid

    def _end(self, task: dict[str, Any], title: str, status: str, detail: str) -> str:
        log_entry(self.db, task["id"], title or "цикл самоулучшения", status, detail)
        if status == "failed":
            # a cycle that failed on the machinery (sync, preparing, deploy) — not on the agent's code, which the
            # exam judges — is a bug of KARA himself: bug control sees it and fixes it once it repeats. Six cycles
            # in a row failed on «новая версия не запустилась» (06.12.2026) and nobody noticed.
            stage = ((self.tasks.get(task["id"]) or {}).get("checkpoint") or {}).get("stage") or "sync"
            if stage in MACHINERY_STAGES:
                from . import bugs
                bugs.record(self.db, detail, where=f"upgrade:{stage}", source="upgrade", task_id=task["id"])
        finish_item(self.db, task["id"], status, detail)
        shutil.rmtree(self._work(task["id"]), ignore_errors=True)
        shutil.rmtree(self._base(task["id"]).parent, ignore_errors=True)
        icon = STATUS_RU.get(status, status)
        return f"🧬 Upgrade control: {icon}{(' — ' + title) if title else ''}\n{detail}"

    async def _rebase(self, task: dict[str, Any], title: str) -> str:
        """Another cycle deployed while this one worked: put this change onto the fresh code and pass the exam on
        it again (a change tested on yesterday's code is not tested). Does not apply → the item goes back to the
        queue and is done anew on the fresh code."""
        tid = task["id"]
        pfile = self.update_dir / "patches" / f"{tid}.patch"
        work, base = self._work(tid), self._base(tid)
        old = work.with_name(work.name + "-old")
        shutil.rmtree(old, ignore_errors=True)
        work.rename(old)
        shutil.rmtree(base, ignore_errors=True)
        snapshot(self.src, base)
        snapshot(self.src, work)
        applied = pfile.exists() and await _git_apply(work, pfile)
        shutil.rmtree(old, ignore_errors=True)
        if not applied:
            cp = (self.tasks.get(tid) or {}).get("checkpoint") or {}
            if cp.get("item"):  # not this item's fault: done anew on the fresh code (bugs keep their attempts)
                update_item(self.db, cp["item"], status="queued", task=None)
            pfile.unlink(missing_ok=True)
            return self._end(task, title, "idle", "правку обогнала другая выкаченная правка и она не ложится на "
                                                  "свежий код — пункт вернул в очередь, сделаю заново")
        # the baseline of the fresh code: the exam compares against it
        clean = work.with_name(work.name + "-clean")
        shutil.rmtree(clean, ignore_errors=True)
        work.rename(clean)
        snapshot(self.src, work)
        baseline = await self._exam(tid, install=True)
        shutil.rmtree(work, ignore_errors=True)
        clean.rename(work)
        (work / ".upgrade").mkdir(exist_ok=True)
        self._baseline_file(tid).parent.mkdir(parents=True, exist_ok=True)
        self._baseline_file(tid).write_text(json.dumps(baseline.get("tests") or {}), encoding="utf-8")
        self.tasks.note(tid, "rebase", "другая правка выкачена раньше: переложил эту на свежий код, экзамен заново")
        self.tasks.update_checkpoint(tid, stage="exam", gen=deploy_gen(self.db), fix_rounds=0,
                                     baseline={k: baseline[k] for k in ("passed", "failed", "errors")})
        raise Deferred("переложил правку на свежий код — экзамен заново", time.time() + 1)

    def _reading(self, tid: int, prop: dict[str, Any]) -> str:
        """Layer 2: write the code map into the work copy and list what must be read in full before the change."""
        from . import codemap
        work = self._work(tid)
        try:
            info = codemap.scan(work)
            (work / ".upgrade").mkdir(exist_ok=True)
            (work / ".upgrade" / "CODEMAP.md").write_text(codemap.build_map(work, info), encoding="utf-8")
            files = [str(f) for f in (prop.get("files") or []) if isinstance(f, (str, Path))]
            must = codemap.related(work, files, info)
        except Exception:  # noqa: BLE001
            log.warning("code map for #%s failed", tid, exc_info=True)
            must = [g for g in codemap.GUIDES if (work / g).is_file()]
        return "\n".join(f"- {f}" for f in must)

    def _touches_tests(self, tid: int) -> bool:
        try:
            _, changed = make_patch(self._base(tid), self._work(tid))
        except ValueError:
            return False
        return any(c.startswith("tests/") for c in changed)

    def _touches_runtime_code(self, tid: int) -> bool:
        try:
            _, changed = make_patch(self._base(tid), self._work(tid))
        except ValueError:
            return False
        return any(
            not c.startswith("tests/") and not c.startswith("docs/") and c != JOURNAL_FILE
            for c in changed
        )

    async def handle(self, task: dict[str, Any]) -> str:
        task = self.tasks.get(task["id"]) or task
        tid = task["id"]
        cp = task.get("checkpoint") or {}
        stage = cp.get("stage") or "sync"
        prop = cp.get("proposal") or {}
        title = prop.get("title", "")

        if stage == "sync" and stopped(self.update_dir):
            # the watchdog would refuse the change anyway: do not spend the agents' hours on it
            if cp.get("item"):
                update_item(self.db, cp["item"], now=False)
            log_entry(self.db, tid, "цикл самоулучшения", "idle", "самоулучшение выключено владельцем")
            return ("🧬 Upgrade control: самоулучшение выключено (/upgrade off) — сторож на сервере не примет правку, "
                    "поэтому код не трогаю. Пункт остаётся в плане; включите /upgrade on — и я возьмусь.")

        if stage == "sync":
            if not self.sandbox.enabled:
                raise PermanentError("Для самоулучшения нужна песочница для тестов: SANDBOX_TOKEN в .env.")
            fresh = time.time() - float(self.db.get_setting("upgrade_last_sync", 0) or 0) < SYNC_FRESH_S
            if su.installed(self.update_dir) and self.db.get_setting("upgrade_sync", True) and not fresh:
                if not cp.get("sync_at"):
                    if not su.request(self.update_dir, task.get("chat_id") or 0, task=tid,
                                      message="свежий код с GitHub перед самоулучшением"):
                        raise Deferred("сервер занят другим обновлением", time.time() + 120)
                    cp = self.tasks.update_checkpoint(tid, sync_at=time.time())
                    self.tasks.note(tid, "sync", "беру свежий код с GitHub")
                res = su.read_result(self.update_dir)
                if not res or res.get("task") != tid or res.get("action") != "update" or res.get("state") != "done":
                    if time.time() - float(cp["sync_at"]) > DEPLOY_WAIT_S:
                        return self._end(task, "", "failed", "сторож на сервере не ответил на синхронизацию")
                    raise Deferred("беру свежий код с GitHub", time.time() + DEPLOY_POLL_S)
                if res.get("conflict"):
                    self.db.set_setting("upgrade_blocked", {"at": time.time(), "task": tid,
                                                            "shared": bool(res.get("shared"))})
                    return self._end(task, "", "failed", su.format_result(res))
                if not res.get("ok"):
                    return self._end(task, "", "failed", f"не удалось взять свежий код: {res.get('message')}")
                self.db.set_setting("upgrade_blocked", None)
                self.db.set_setting("upgrade_last_sync", time.time())
            cp = self.tasks.update_checkpoint(tid, stage="propose")
            stage = "propose"

        if stage == "propose":
            if not self.sandbox.enabled:
                raise PermanentError("Для самоулучшения нужна песочница для тестов: SANDBOX_TOKEN в .env.")
            report = observe(self.db, self.src)
            extra = f"\n\nПросьба владельца на этот цикл: {task['request']}" if cp.get("asked") else ""
            planned = item(self.db, cp["item"]) if cp.get("item") else (None if cp.get("asked")
                                                                       else next_item(self.db))
            if planned and planned.get("status") in ("queued", "working"):
                update_item(self.db, planned["n"], status="working", task=tid)
                self.tasks.update_checkpoint(tid, item=planned["n"])
                if planned.get("bug"):
                    from . import bugs
                    extra += BUG_TASK.format(n=planned["n"], report=bugs.report(self.db, planned["bug"], self.tasks)
                                             or planned["text"])
                else:
                    extra += PLAN_TASK.format(n=planned["n"], text=planned["text"])
            else:
                planned = None
            others = [t for t in active_cycles(self.db) if t != tid]
            busy_titles = []
            for o in others:
                ocp = (self.tasks.get(o) or {}).get("checkpoint") or {}
                t = (ocp.get("proposal") or {}).get("title") or \
                    ((item(self.db, ocp["item"]) or {}).get("text", "") if ocp.get("item") else "")
                if t:
                    busy_titles.append(f"#{o}: {str(t)[:150]}")
            if busy_titles:
                extra += ("\n\nПараллельно уже идут другие циклы самоулучшения — не повторяй их и не трогай те же "
                          "места без нужды:\n" + "\n".join(busy_titles))
            from . import reflect  # KARA's picture of himself from facts: improve the real weak spots
            try:
                extra += "\n\nМой портрет из фактов (app/reflect.py):\n" + reflect.portrait(self.db)[:3000]
            except Exception:  # noqa: BLE001
                log.debug("portrait failed", exc_info=True)
            extra += reflect.prompt_block(self.db, "upgrade", tid)
            raw = await critic.ask_strong(self.m, task, [{"role": "system", "content": PROPOSE_PROMPT},
                                                         {"role": "user", "content": report + extra}],
                                          competency="reasoning", sensitive=False, max_tokens=3000, heavy=True)
            try:
                prop = find_proposal(raw)
            except ValueError as e:
                self.tasks.note(tid, "propose_bad", str(e)[:500])
                raise RuntimeError(f"ответ модели не разобрать, повторю: {e}") from e  # retried
            add_bruce_ideas(self.db, prop.get("next"))
            parts = [str(p).strip() for p in (prop.get("parts") or []) if str(p).strip()][:6]
            if not str(prop.get("title") or "").strip() and planned and parts and not planned.get("bug"):
                # too big for one change: the owner's item becomes steps that run one after another
                for k, part in enumerate(parts, 1):
                    n = add_idea(self.db, f"{planned['text'][:200]} — шаг {k}/{len(parts)}: {part}",
                                 source=planned.get("source") or "владелец", priority="high")
                    update_item(self.db, n, now=True, parent=planned["n"],
                                **({"series": planned["series"]} if planned.get("series") else {}))
                update_item(self.db, planned["n"], status="split")
                steps = "\n".join(f"{k}. {p}" for k, p in enumerate(parts, 1))
                log_entry(self.db, tid, planned["text"][:150], "idle", f"разбито на {len(parts)} шагов")
                shutil.rmtree(self._work(tid), ignore_errors=True)
                return (f"🧬 Upgrade control: задача большая — разбил на шаги ({len(parts)}), делаю их по очереди "
                        f"(каждый с тестами, выкаткой и откатом):\n{steps}")
            if not str(prop.get("title") or "").strip():
                why = str(prop.get("why") or "").strip()[:400]
                if planned and (planned.get("source") == "владелец" or planned.get("bug")):
                    # the owner asked for this: never a silent "nothing to improve" — say why and what to do
                    return self._end(task, planned["text"][:150], "failed",
                                     (why or "модель не объяснила, почему не взялась") + "\nНапишите задачу "
                                     "конкретнее (что должно измениться и где) — или повторите: /upgrade now "
                                     f"{planned['n']}")
                return self._end(task, "", "idle", why or "модель не нашла, что улучшить сейчас")
            title = str(prop["title"])[:150]
            took = planned["n"] if planned else (prop.get("idea") if item(self.db, prop.get("idea") or "") else None)
            if took:
                update_item(self.db, took, status="working", task=tid)
            else:  # KARA's own choice: it goes into the plan too, so the owner sees what is being done
                update_item(self.db, add_idea(self.db, title, source="bruce"), status="working", task=tid)
            cp = self.tasks.update_checkpoint(tid, proposal=prop, stage="prepare")
            stage = "prepare"

        if stage == "prepare":
            work, base = self._work(tid), self._base(tid)
            snapshot(self.src, base)
            snapshot(self.src, work)
            (work / ".upgrade").mkdir(exist_ok=True)
            (work / ".upgrade" / "exam.sh").write_text(EXAM_SH, encoding="utf-8")
            baseline = await self._exam(tid, install=True)
            self._baseline_file(tid).parent.mkdir(parents=True, exist_ok=True)
            self._baseline_file(tid).write_text(json.dumps(baseline.get("tests") or {}), encoding="utf-8")
            self.tasks.note(tid, "exam", "до правки:\n" + baseline["tail"][-2500:])
            if baseline["failed"] or baseline["errors"]:
                from . import bugs
                found = bugs.record_exam(self.db, baseline["tail"])
                if found:
                    self.tasks.note(tid, "bugs", "тесты падают на текущем коде → bug control: "
                                    + ", ".join(f"B{b}" for b in found))
            if baseline["passed"] == 0:
                return self._end(task, title, "failed", "экзамен не запускается даже на текущем коде (ошибки "
                                 "переданы в bug control, /bugs): " + baseline["tail"][-1200:])
            cp = self.tasks.update_checkpoint(tid, baseline={k: baseline[k] for k in ("passed", "failed", "errors")},
                                              stage="code", gen=deploy_gen(self.db))
            stage = "code"

        if stage == "code":
            child = cp.get("child")
            if not child:
                proposal = "\n".join(f"{k}: {v}" for k, v in prop.items() if k != "idea")
                child = self._child(task, CODE_PROMPT.format(proposal=proposal,
                                                             must_read=self._reading(tid, prop)), title)
                self.tasks.update_checkpoint(tid, child=child)
                raise Suspend([child], f"пишу код: {title}")
            ct = self.tasks.get(int(child)) or {}
            if ct.get("status") not in ("completed", "failed", "cancelled"):
                raise Suspend([int(child)], f"пишу код: {title}")
            if ct.get("status") != "completed":
                return self._end(task, title, "failed", f"агент-программист не справился: {ct.get('error') or ''}"[:500])
            agent = ct.get("model") or (ct.get("checkpoint") or {}).get("prefer_agent") or ""
            cp = self.tasks.update_checkpoint(tid, stage="exam", child=None, agent=str(agent)[:60])
            stage = "exam"

        if stage == "exam":
            res = await self._exam(tid)
            base = cp.get("baseline") or {"passed": 0, "failed": 0, "errors": 0}
            ok, by_test = await self._judge(tid, base, res)
            planned = item(self.db, cp["item"]) if cp.get("item") else None
            if ok and prop.get("kind") != "docs" and not self._touches_runtime_code(tid):
                ok = False  # Anti-Placebo Gate (#232/#226): test-only or docs-only patches cannot close a code cycle
                by_test = ("ANTI_PLACEBO: правка затронула только tests/ или docs/, не изменив рабочий код приложения.\n" + by_test)
            if ok and planned and planned.get("bug") and not self._touches_tests(tid):
                ok = False  # plan 4.4: a fixed bug stays fixed only with a test that would catch it again
                by_test = (NO_REGRESSION_TEST + "\n" + by_test)
            self.tasks.note(tid, "exam", "после правки:\n" + by_test[:2500])
            if not ok:
                rounds = int(cp.get("fix_rounds") or 0)
                summary = (f"было: {base['passed']} прошло / {base['failed'] + base['errors']} с ошибкой; стало: "
                           f"{res['passed']} / {res['failed'] + res['errors']}\n{by_test}")
                if rounds >= MAX_FIX_ROUNDS:
                    return self._end(task, title, "failed", f"не прошло экзамен ({summary})\n{res['tail'][-800:]}")
                child = self._child(task, FIX_PROMPT.format(title=title, exam=summary + "\n" + res["tail"]), title)
                self.tasks.update_checkpoint(tid, stage="code", child=child, fix_rounds=rounds + 1)
                raise Suspend([child], f"исправляю после экзамена: {title}")
            cp = self.tasks.update_checkpoint(tid, exam={k: res[k] for k in ("passed", "failed", "errors")},
                                              exam_by_test=by_test[:1500], stage="review")
            stage = "review"

        if stage == "review":
            try:
                patch, changed = make_patch(self._base(tid), self._work(tid))
            except ValueError as e:
                return self._end(task, title, "rejected", str(e))
            if not patch:
                return self._end(task, title, "failed", "агент ничего не изменил")
            probs = patch_problems(patch, self.s.secret_values())
            if probs:
                return self._end(task, title, "rejected", "; ".join(probs))
            weak = exams.weakened(self._base(tid), self._work(tid))
            guarded = exams.protected_changes(changed, self._base(tid), self._work(tid))
            v = cp.get("review_v")
            if not v:  # asked once: the owner's «Да» below re-enters this stage
                raw = await critic.ask_strong(self.m, task, [
                    {"role": "system", "content": REVIEW_PROMPT},
                    {"role": "user", "content": f"Заявлено: {json.dumps(prop, ensure_ascii=False)[:3000]}\n\n"
                                                f"Экзамен: {cp.get('exam')} (до правки: {cp.get('baseline')})\n"
                                                f"{cp.get('exam_by_test') or ''}\n"
                                                + (f"Ослабление тестов: {'; '.join(weak)}\n" if weak else "")
                                                + f"\nПравка:\n{patch[:60_000]}"}],
                    competency="coding", sensitive=False, max_tokens=1500)
                v = review_verdict(raw)
                cp = self.tasks.update_checkpoint(tid, review_v=v)
            if v["verdict"] != "ship":
                return self._end(task, title, "rejected", f"ревьюер: {str(v.get('notes') or '')[:400]}")
            big = patch_lines(patch) > MAX_PATCH_LINES
            if weak or guarded or big:
                # free to do it, but the owner sees it first: these are what make the freedom safe
                what = ([f"ослабляет тесты: {'; '.join(weak)[:700]}"] if weak else []) + \
                       ([f"меняет страховку: {', '.join(guarded)[:400]}"] if guarded else []) + \
                       ([f"очень большая ({patch_lines(patch)} строк, файлы: {', '.join(changed)[:300]})"] if big else [])
                question = (f"🧬 Самоулучшение #{tid} «{title[:120]}» прошло экзамен и ревью, но " + " и ".join(what)
                            + ". Выкатить?")
                if not approvals.ask(self.tasks, task, approvals.short_key(f"upgrade-guard|{tid}|{patch}"),
                                     question):
                    return self._end(task, title, "rejected", "владелец не разрешил: " + "; ".join(what)[:400])
            # the change records itself in docs/upgrade-journal.md: it reaches git with the change, and the
            # next cycle reads what was done (after the owner's «Да» above, so the asked-about patch is unchanged)
            since = float(self.db.get_setting("upgrade_journal_file_at", 0) or 0)
            cp = self.tasks.update_checkpoint(tid, review=str(v.get("notes") or "")[:600])
            if not cp.get("journaled"):  # a rebased change already carries its entry
                append_journal_file(self._work(tid), journal_file_entry(self.db, tid, prop, cp, changed, since))
                cp = self.tasks.update_checkpoint(tid, journaled=True)
            patch, changed = make_patch(self._base(tid), self._work(tid))
            pdir = self.update_dir / "patches"
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / f"{tid}.patch").write_text(patch, encoding="utf-8")
            cp = self.tasks.update_checkpoint(tid, stage="deploy", changed=changed, journal_at=time.time())
            stage = "deploy"

        if stage == "deploy":
            if not su.installed(self.update_dir):
                return self._end(task, title, "failed", "сторож на сервере не установлен: "
                                                        "sudo bash scripts/install_updater.sh")
            if not cp.get("requested_at"):
                wait = deploy_blocker(self.db, tid)
                if wait:
                    raise Deferred(wait, time.time() + 60)
                if "gen" in cp and int(cp["gen"]) != deploy_gen(self.db):
                    return await self._rebase(task, title)  # another change was deployed after this one began
                if self.probe is not None and "base_probe" not in cp:
                    cp = self.tasks.update_checkpoint(tid, base_probe=await safe_probe(self.probe))
                if not su.request(self.update_dir, task.get("chat_id") or 0, action="self",
                                  patch=f"patches/{tid}.patch", message=title, task=tid):
                    raise Deferred("сервер занят другим обновлением", time.time() + 300)
                cp = self.tasks.update_checkpoint(tid, requested_at=time.time())
            res = su.read_result(self.update_dir)
            if not res or res.get("task") != tid or res.get("action") != "self" or res.get("state") != "done":
                if time.time() - float(cp["requested_at"]) > DEPLOY_WAIT_S:
                    return self._end(task, title, "failed", "сторож на сервере не ответил")
                raise Deferred("выкатываю на сервер", time.time() + DEPLOY_POLL_S)
            (self.update_dir / "patches" / f"{tid}.patch").unlink(missing_ok=True)
            if not res.get("ok"):
                return self._end(task, title, "failed", f"на сервере: {res.get('message')}")
            self.db.set_setting("upgrade_journal_file_at", float(cp.get("journal_at") or time.time()))
            self.db.set_setting(GEN_KEY, deploy_gen(self.db) + 1)
            n, rate = failure_rate(self.db, time.time() - 7 * 86400, time.time())
            planned = item(self.db, cp["item"]) if cp.get("item") else None
            watch = (BUG_CANARY_S if planned and planned.get("bug") else
                     SERIES_CANARY_S if planned and planned.get("series") else CANARY_S)
            if continuous(self.db) and pace(self.db) != "careful":
                watch = min(watch, CONTINUOUS_CANARY_S)  # the next change is waiting for its turn
            self.db.set_setting("upgrade_canary", {"task": tid, "title": title, "rev": res.get("new"),
                                                   "old": res.get("old"), "since": time.time(),
                                                   "base_rate": rate, "base_n": n, "len": watch,
                                                   "base_probe": cp.get("base_probe")})
            ex = cp.get("exam") or {}
            detail = (f"{prop.get('why', '')[:250]}\nФайлы: {', '.join(cp.get('changed') or [])[:300]}\n"
                      f"Тесты: {ex.get('passed')} прошли. Ревью: {cp.get('review', '')[:200]}\n"
                      f"Следующие {_span(watch)} слежу за ошибками; станет хуже — откачу сам.")
            return self._end(task, title, "deployed", detail)
        raise PermanentError(f"неизвестный этап {stage}")


# --- the schedule and the canary -------------------------------------------------------------------------------
def improve_from_text(s, chat_id: int, text: str) -> str:
    """«Добавь в себя …», «улучши себя: …»: the owner's request becomes a plan item and a cycle starts now
    (or right after the one that is running). Works even when scheduled self-improvement is off."""
    if not s.upgrade.sandbox.enabled:
        return "Чтобы менять свой код, мне нужна песочница для тестов (SANDBOX_TOKEN в .env)."
    if blocked(s.db):
        return ("Самоулучшение на паузе: конфликт с изменениями на GitHub. Сначала «слей самоулучшения KARA» "
                "в Claude Code или /update.")
    n = add_idea(s.db, text, source="владелец", priority="high")
    if stopped(su.update_dir(s.settings.data_dir)):
        return (f"🧬 Записал в план (пункт {n}), но самоулучшение сейчас выключено (/upgrade off): сторож на сервере "
                "не примет правку моего кода. Включите /upgrade on — и я сразу возьмусь за этот пункт.")
    update_item(s.db, n, now=True)
    tid = start_cycle(s, request=f"просьба владельца: {text[:300]}", item_n=n, chat_id=chat_id)
    if tid:
        update_item(s.db, n, task=tid)
    who, _ = successor(s.upgrade.agents, agent_choice(s.db))
    head = (f"🧬 Принял: меняю свой код — цикл #{tid}." if tid else
            f"🧬 Принял (пункт {n} плана): начну сразу после текущего цикла самоулучшения.")
    return (f"{head}\nКод пишет: {AGENT_LABELS.get(who, who)} (с терминалом: сам гоняет тесты). Дальше: экзамен "
            "всеми тестами → ревью → выкатка → наблюдение; если станет хуже — откат сам. Большую задачу разобью на "
            "шаги. Ход: /upgrade, итог пришлю сюда.")


def start_cycle(s, request: str = "плановое самоулучшение", asked: bool = False,
                item_n: int | None = None, chat_id: int | None = None, urgent: bool = False) -> int | None:
    """A new cycle, if there is room: one at a time on a schedule, more in «подряд»; an urgent bug fix (a task is
    waiting for it, app/bugs.py hotfix) may run next to one more cycle and goes first in the queue."""
    if len(active_cycles(s.db)) >= cycles_allowed(s) + (1 if urgent else 0):
        return None
    owner = s.settings.owner_telegram_ids[0] if s.settings.owner_telegram_ids else None
    tid = s.tasks.create(request, kind="upgrade", goal="Самоулучшение", priority=1 if urgent else 3,
                         chat_id=chat_id or owner)
    s.tasks.checkpoint(tid, {"asked": asked, **({"item": item_n} if item_n else {})})
    s.db.set_setting("upgrade_last_start", time.time())
    s.executor.wake()
    return tid


def tick(s, now: float | None = None) -> str | None:
    """Every few minutes: finish the canary of the last change, start the next cycle when it is time."""
    now = now or time.time()
    db = s.db
    d = su.update_dir(s.settings.data_dir)
    reconcile(db)
    stop = db.get_setting(SERIES_STOP_KEY)
    if stop:
        db.set_setting(SERIES_STOP_KEY, None)
        return (f"⏸ Upgrade control: серию улучшений остановил — {stop}. Остальные задачи серии ждут вашего решения "
                "(вкладка «Самоулучшение» / /upgrade).")
    can = db.get_setting("upgrade_canary")
    if can and now - float(can["since"]) >= float(can.get("len") or CANARY_S):
        n, rate = failure_rate(db, float(can["since"]), now)
        few = n < MIN_OWN_TASKS
        if few and can.get("base_probe") is not None and "probe" not in can:
            return None  # too few own tasks to judge: wait for the synthetic canary (canary_probe)
        worse = not few and rate > float(can.get("base_rate") or 0) + 0.2
        broke = new_failures(can) if few else []
        if (worse or broke) and can.get("rev"):
            if not su.request(d, 0, action="revert", rev=can["rev"], message=can["title"]):
                return None  # the host is busy: try again on the next tick
            db.set_setting("upgrade_canary", None)
            why = (f"после правки провалилось {rate:.0%} задач (было {float(can['base_rate']):.0%})" if worse else
                   f"своих задач мало ({n}), а самопроверка после правки сломалась: {', '.join(broke)}")
            log_entry(db, can["task"], can["title"], "reverted", why + " — откатываю")
            finish_item(db, can["task"], "reverted", (f"провалов {rate:.0%}" if worse else
                                                      "сломалось: " + ", ".join(broke)) + " — откачено")
            return f"↩️ Upgrade control: «{can['title']}» ухудшило работу ({why}) — откатываю."
        db.set_setting("upgrade_canary", None)
        log_entry(db, can["task"], can["title"], "kept", f"задач после правки: {n}, провалов {rate:.0%}")
        finish_item(db, can["task"], "kept", f"прижилось: задач {n}, провалов {rate:.0%}")
        return None
    if blocked(db) or (can and not continuous(db)):
        return None  # «подряд»: the next cycles write code during the watch; only their deploy waits for it
    if stopped(d):
        return None  # the owner's stop: the watchdog refuses self-changes, starting a cycle only wastes the agents
    from .parallel import background_allowed
    if not background_allowed(db):
        return None  # the work mode «только мои задачи» (app/parallel.py): no new cycle; the canary above still runs
    timed = due_owner_item(db, now)
    if not enabled(db) and not (timed and timed.get("now")):  # the owner's own request runs even when off
        return None
    if continuous(db):
        if not enabled(db):
            return None
        running = len(active_cycles(db))
        if running >= cycles_allowed(s) or free_slots(s) < (UPGRADE_SLOTS if running else 1):
            return None  # no room: the owner's tasks and the running cycles have the slots (one may always go)
        item_n = (timed or next_item(db, now) or {}).get("n")  # the plan first; empty — KARA thinks one up
        if not item_n and pace(db) == "plan":
            return None  # «только мой план»: nothing in the plan — wait
        tid = start_cycle(s, item_n=item_n, request="самоулучшение подряд")
        if tid and item_n:
            update_item(db, item_n, status="working", task=tid)  # the next cycle takes the next item
        return None
    if not timed and now - float(db.get_setting("upgrade_last_start", 0) or 0) < every_h(db) * 3600:
        return None
    if not timed and budget_spent(db, now):
        return None  # plan 6.2: today's share of the agents' quota is spent — wait (the owner's request still runs)
    busy = db.one("SELECT COUNT(*) AS n FROM tasks WHERE status='running' AND kind!='upgrade'")
    if busy and busy["n"]:
        return None  # the owner's work first
    start_cycle(s, item_n=timed["n"] if timed else None)
    return None


MIN_OWN_TASKS = 4  # fewer own tasks in the watch than this: the share of failures says nothing
PROBE_CHECKS = ("база данных", "песочница", "модели", "веб и интерфейс", "саморефлексия")


async def probe(s) -> list[str]:
    """Synthetic traffic for the canary: the live self-checks that depend on KARA's code (not on the weather:
    workers, disk, installed agents). Returns the names of the checks that failed."""
    from . import selftest
    skip = tuple(name for name, _ in selftest.CHECKS if name not in PROBE_CHECKS)
    return sorted(name for st, name, _ in await selftest.run(s, skip=skip) if st == "fail")


async def safe_probe(fn) -> list[str] | None:
    """None = could not check (then the canary judges by tasks alone)."""
    try:
        res = await fn()
        return sorted(str(x) for x in res) if res is not None else None
    except Exception:  # noqa: BLE001
        log.exception("synthetic canary probe failed")
        return None


def new_failures(can: dict[str, Any]) -> list[str]:
    if can.get("probe") is None or can.get("base_probe") is None:
        return []
    return sorted(set(can["probe"]) - set(can["base_probe"]))


async def canary_probe(s, now: float | None = None) -> bool:
    """The synthetic canary (plan 2.5): when the watch is over and there were too few own tasks to judge, run
    the same live checks as before the deploy and leave the result for tick(). True if it ran."""
    now = now or time.time()
    can = s.db.get_setting("upgrade_canary")
    if not can or "probe" in can or can.get("base_probe") is None or getattr(s.upgrade, "probe", None) is None:
        return False
    if now - float(can["since"]) < float(can.get("len") or CANARY_S):
        return False
    if failure_rate(s.db, float(can["since"]), now)[0] >= MIN_OWN_TASKS:
        return False
    res = await safe_probe(s.upgrade.probe)
    fresh = s.db.get_setting("upgrade_canary")
    if not fresh or fresh.get("task") != can.get("task"):
        return False
    fresh["probe"] = res if res is not None else list(fresh["base_probe"])  # could not check: no verdict
    s.db.set_setting("upgrade_canary", fresh)
    return True


def reconcile(db) -> None:
    """A cycle that died with an error (or was cancelled) leaves its plan item "working": give it its outcome."""
    for i in plan(db):
        if i.get("status") == "working" and i.get("task"):
            t = db.one("SELECT status, error FROM tasks WHERE id=?", (i["task"],))
            if t is None or t["status"] in ("failed", "cancelled"):
                finish_item(db, i["task"], "failed", (t or {}).get("error") or "цикл прерван")


def next_cycle_at(db) -> float | None:
    if not enabled(db):
        return None
    if continuous(db):
        return time.time()
    return float(db.get_setting("upgrade_last_start", 0) or 0) + every_h(db) * 3600
