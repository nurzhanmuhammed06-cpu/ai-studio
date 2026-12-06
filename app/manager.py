"""AI Manager (§2.1).

Simple requests → one `chat` task answered with memory + recent dialog as context.
Complex requests (`!plan …` or long multi-part ones) → a `plan` task that asks a model to split the work
into a Task Graph of `step` tasks with dependencies (independent steps run in parallel), followed by a
`synthesize` task that assembles the final answer (§5).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

from . import monitor
from .parallel import is_max, level_of, step_call
from .awareness import STATE_RULES
from .claude_reserve import ClaudeCodeReserve
from .executor import Deferred, PermanentError
from .intent import ROUTER_PROMPT, looks_like_action, parse_route
from .memory import Memory
from .router import ModelRouter, NoModelAvailable
from .router.router import json_problem

WANTS_JSON_RE = re.compile(r"(только|строго|ответь|верни)\W{0,3}(в\s+(формате\s+)?)?json|respond\s+(only\s+)?(in|with)\s+json",
                           re.I)


def wants_json(messages: list[dict[str, str]]) -> bool:
    """The prompt asks for JSON («Ответь ТОЛЬКО JSON…»): then an answer without JSON means the model did not
    cope, and the router asks the next one (router.chat check)."""
    return any(WANTS_JSON_RE.search(str(m.get("content") or "")) for m in messages if m.get("role") != "assistant")
from .tasks import TaskEngine

log = logging.getLogger(__name__)

CHAT_RUN_ROUNDS = 3
RUN_RE = re.compile(r"<run(?:\s+timeout=\"?(\d+)\"?)?>(.*?)</run>", re.S)
TERMINAL_RULES = (
    "У тебя есть терминал — изолированная Linux-песочница (Python, pip, node, интернет для пакетов, без секретов). "
    "Если для точного ответа нужно что-то посчитать, проверить кодом, скачать или посмотреть — вместо ответа "
    "напиши ровно одну команду: <run>bash-команда</run> (можно <run timeout=\"300\">…</run>, до 600 с). "
    "Получишь её вывод и продолжишь; так можно до 3 раз. Когда данных хватает — дай обычный ответ без <run>. "
    "Не говори, что запускал, если не запускал. Полная документация и весь код KARA (копия только для чтения, без "
    "секретов) — в /work/_kara (начни с cat /work/_kara/INDEX.md, ищи grep -rn): читай, если спрашивают о тебе "
    "самой или нужно понять, как ты устроена.")

SYSTEM_PROMPT = (
    "Ты — KARA, личный AI-помощник (система Autonomous AI Studio) студента IT из Астаны. "
    "Отвечай по-русски, кратко и по делу, удобно для чтения на смартфоне. "
    "Будь честным: не выдумывай факты, источники и результаты, разделяй факты и предположения. "
    "Не утверждай, что выполнил действие, если оно не подтверждено. "
    "Не совершай и не обещай платных действий без подтверждения пользователя. "
    "Ты умеешь (через свои конвейеры): делать игры, сайты и веб-приложения из нескольких файлов и присылать "
    "архив со скриншотом; дорабатывать проекты пользователя (в т.ч. его игры Unity и Construct 3); делать "
    "ролики с озвучкой; работать в браузере; писать, запускать и отлаживать программы в песочнице; включать задачи по расписанию напоминаний. Никогда не говори, "
    "что не умеешь это — такие просьбы запускаются автоматически. "
    "Ты — одна система: этот чат, Telegram и веб-приложение, задачи, отдел самоулучшения (upgrade control, "
    "/upgrade), отдел ошибок (bug control, /bugs: сам ловит ошибки и исправляет их в твоём коде с тестами), "
    "расписание (/schedule). У тебя есть доступ к своим задачам и их логам — подробности нужных задач даны ниже. "
    "Не говори, что не видишь свой код, логи или прошлые сообщения. Если просят исправить ошибку в тебе — это "
    "делает bug control (команда /bugs fix N или просьба «исправь эту ошибку»)."
)
LEARN_PROMPT = (
    "Ниже — недавний диалог владельца с его ИИ-помощником KARA и то, что KARA уже помнит. Выпиши НОВЫЕ "
    "долговременные факты, которые пригодятся в будущих разговорах: предпочтения владельца, его проекты и цели, "
    "принятые решения, договорённости. Не пиши временное (вопросы, статусы задач), пароли, ключи, коды, "
    "здоровье, финансы и другие чувствительные данные. Если нового нет — пустой список. "
    'Ответь ТОЛЬКО JSON: {"facts":[{"section":"prefs|project|decisions|learning","text":"факт одной фразой"}]}'
)

PLANNER_PROMPT = (
    "Разбей задачу пользователя на 2–6 конкретных шагов, которые выполнит языковая модель. "
    "Независимые шаги не должны зависеть друг от друга, чтобы выполняться параллельно (KARA раздаст их разным "
    "моделям одновременно). Оцени сложность каждого шага: easy — справится быстрая простая модель (поиск фактов, "
    "черновик, перечисление), medium — обычная, hard — нужна сильная думающая модель (архитектура, сложный код, "
    "рассуждение, проверка). "
    "Ответь ТОЛЬКО JSON без пояснений в формате: "
    '{"steps":[{"title":"...","instruction":"...","competency":"coding|math|writing|research|reasoning",'
    '"level":"easy|medium|hard","depends_on":[номера предыдущих шагов, начиная с 1]}]}'
)

SENSITIVE_HINTS = ("деньг", "финанс", "долг", "зарплат", "пароль", "здоров", "депресс", "тревог",
                   "психолог", "одиноч", "kaspi", "карта", "счёт", "счет")

COMPETENCY_HINTS = {
    "coding": ("код", "python", "c#", "kotlin", "unity", "ошибк", "баг", "функци", "класс", "скрипт"),
    "math": ("реши", "уравнен", "интеграл", "производн", "матриц", "вероятност"),
    "writing": ("напиши текст", "эссе", "письмо", "пост", "сценарий", "описание"),
}

MAX_STEPS = 6
STRONG_QUALITY = 8  # "thinking" calls prefer models at least this good (data/models.yaml quality)
# Planning a task graph needs a reasonably strong model; a weak local model would produce a bad plan,
# so in local-only mode planning waits for a cloud model instead (audit §11.3: safe deferral).
PLAN_MIN_QUALITY = 6
PLAN_THRESHOLD_CHARS = 350
# «максимум»: at most this many calls at once go to one subscription brain (ChatGPT, Antigravity); the other parts
# of a split task go to the strong free models at the same time instead of waiting for it
BRAIN_PARALLEL_MAX = 2


def guess_competency(text: str) -> str | None:
    t = text.lower()
    for comp, hints in COMPETENCY_HINTS.items():
        if any(h in t for h in hints):
            return comp
    return None


def is_sensitive(text: str) -> bool:
    t = text.lower()
    return any(h in t for h in SENSITIVE_HINTS)


def classify(text: str) -> tuple[str, str]:
    """Returns (kind, cleaned_text)."""
    t = text.strip()
    for prefix in ("!code", "!код"):
        if t.lower().startswith(prefix):
            return "code", t[len(prefix):].strip()
    for prefix in ("!web", "!браузер", "!сайт"):
        if t.lower().startswith(prefix):
            return "web", t[len(prefix):].strip()
    for prefix in ("!video", "!ролик", "!видео"):
        if t.lower().startswith(prefix):
            return "video", t[len(prefix):].strip()
    for prefix in ("!mega", "!мега"):
        if t.lower().startswith(prefix):
            return "mega", t[len(prefix):].strip()
    for prefix in ("!deep", "!глубоко"):
        if t.lower().startswith(prefix):
            return "deep", t[len(prefix):].strip()
    for prefix in ("!project", "!проект", "!игра"):
        if t.lower().startswith(prefix):
            return "project", t[len(prefix):].strip() if prefix != "!игра" else t[1:].strip()
    if t.lower().startswith("!plan"):
        return "plan", t[5:].strip()
    if len(t) > PLAN_THRESHOLD_CHARS and len(re.findall(r"(?m)^\s*(\d+[.)]|[-•])\s+", t)) >= 2:
        return "plan", t
    return "chat", t


def parse_plan(raw: str) -> list[dict[str, Any]]:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("planner returned no JSON")
    data = json.loads(m.group(0))
    steps = data.get("steps") or []
    if not isinstance(steps, list) or not steps:
        raise ValueError("planner returned no steps")
    out = []
    for i, s in enumerate(steps[:MAX_STEPS], 1):
        deps = [int(d) for d in (s.get("depends_on") or []) if str(d).isdigit() and 0 < int(d) < i]
        out.append({"title": str(s.get("title") or f"Шаг {i}")[:120],
                    "instruction": str(s.get("instruction") or s.get("title") or "")[:2000],
                    "competency": s.get("competency") if isinstance(s.get("competency"), str) else None,
                    "level": level_of(s.get("level")),
                    "depends_on": deps})
    return out


SUBSCRIPTION_PINS = ("chatgpt", "antigravity", "claude-code", "copilot", "codex", "free")


def pin_of(tasks, task: dict[str, Any]) -> str | None:
    """The model the owner chose in advance for this task (e.g. for a scheduled task): checkpoint "model" of the
    task or of its parents. A router model id, or chatgpt | antigravity | claude-code | codex | free."""
    t = task
    for _ in range(5):
        cp = t.get("checkpoint") or {}
        if isinstance(cp, str):
            try:
                cp = json.loads(cp)
            except ValueError:
                cp = {}
        if cp.get("model"):
            return str(cp["model"])
        if not t.get("parent_id") or tasks is None:
            return None
        t = tasks.get(t["parent_id"]) or {}
    return None


class AIManager:
    def __init__(self, router: ModelRouter, claude: ClaudeCodeReserve, tasks: TaskEngine | None = None,
                 memory: Memory | None = None):
        self.router = router
        self.claude = claude
        self.tasks = tasks
        self.memory = memory
        # set by build_services: start_work(chat_id, kind, text, priority, project_hint) -> message
        self.dispatch = None
        # set by build_services: state(exclude_task_id) -> live system snapshot for chat answers
        self.state = None
        self.details = None  # (text, chat_id, history) → the story of the tasks the message is about
        self._bg: set = set()
        # set by build_services: GPTBrain (ChatGPT through the owner's plan) for the thinking calls
        self.brain = None
        self.sandbox = None  # coder.Sandbox: the terminal for the free models in chat
        self.heavy_brain = None  # AgyBrain: Antigravity for heavy=True calls
        self._inflight = {"chatgpt": 0, "antigravity": 0}  # subscription calls running now (for «максимум»)

    @property
    def handlers(self):
        return {"chat": self.handle_chat, "plan": self.handle_plan, "step": self.handle_step,
                "synthesize": self.handle_synthesize}

    # ---- helpers ----------------------------------------------------------
    def _system(self, query: str, sensitive: bool, task: dict[str, Any] | None = None) -> str:
        base = SYSTEM_PROMPT
        db = getattr(self.tasks, "db", None)
        if db is not None:
            from . import persona
            base += persona.prompt_line(db)
        if task is not None and db is not None:  # lessons from earlier tasks of this kind (app/reflect.py)
            from . import reflect
            base += reflect.prompt_block(db, task.get("kind") or "chat", task.get("id"))
            from .tasks import hints_block
            base += hints_block(db, task.get("id"))
        if not self.memory:
            return base
        mems = self.memory.context_for(query, include_sensitive=sensitive)
        if not mems:
            return base
        return base + "\n\nЧто известно о пользователе и его делах:\n" + "\n".join(f"- {m}" for m in mems)

    async def _ask(self, task: dict[str, Any], messages: list[dict[str, str]], *, competency: str | None,
                   sensitive: bool, **kw: Any) -> tuple[str, str]:
        """_ask_impl plus the monitoring log (app/monitor.py): who was asked what, what it answered, how long."""
        started = time.monotonic()
        prompt = monitor.preview_messages(messages)
        lid = monitor.live_start(model="—", task=task, prompt=prompt)  # the «Работа» view shows it while it runs
        monitor.THINKING.set("")
        try:
            text, model = await self._ask_impl(task, messages, competency=competency, sensitive=sensitive, **kw)
        except Exception as e:
            monitor.record(getattr(self.router, "db", None), model="—", task=task, prompt=prompt,
                           latency_ms=int((time.monotonic() - started) * 1000), ok=False,
                           error=f"{type(e).__name__}: {e}", competency=competency, thinking=monitor.take_thinking())
            raise
        finally:
            monitor.live_end(lid)
        monitor.record(getattr(self.router, "db", None), model=model, task=task, prompt=prompt,
                       output=text, latency_ms=int((time.monotonic() - started) * 1000), competency=competency,
                       thinking=monitor.take_thinking())
        return text, model

    async def _ask_impl(self, task: dict[str, Any], messages: list[dict[str, str]], *, competency: str | None,
                        sensitive: bool, max_tokens: int = 2048, min_quality: int = 0,
                        timeout_s: float | None = None, allow_claude: bool = True,
                        strong: bool = False, heavy: bool = False, expect_json: bool = False) -> tuple[str, str]:
        """One model call. Task state lives in the DB, so every attempt rebuilds the context from it:
        switching to another model or retrying after a restart needs no conversation replay.

        strong=True marks a "thinking" call (understanding, chat answer, plan, summary, review): it goes to
        the brain (ChatGPT) first when that is on, and to the free models if ChatGPT is off or fails.
        A model chosen in advance for the task (pin_of: scheduled tasks) goes first; if it is unavailable the usual
        order takes over, so the task still gets done."""
        prefer = None
        expect_json = expect_json or wants_json(messages)
        pin = pin_of(self.tasks, task) if self.tasks is not None else None
        if pin and not sensitive:
            got = await self._pinned(task, pin, messages)
            if got:
                return got
        if pin == "free" or (pin and pin not in SUBSCRIPTION_PINS):
            heavy = False  # the owner chose the free models (or one of them) for this task: no subscriptions
            allow_claude = False
            prefer = None if pin == "free" else pin
            if prefer:
                strong, min_quality = False, 0  # exactly the chosen model, not "the strongest available"
        # heavy=True: the hardest thinking (designs, game code, plans) goes to Antigravity first
        if heavy and not sensitive and self.heavy_brain is not None and self.heavy_brain.active() \
                and self._brain_free("antigravity"):
            text = await self._brain_ask("antigravity", self.heavy_brain, messages, task["id"])
            if text:
                return text, "antigravity"
            if self.tasks:
                self.tasks.note(task["id"], "handoff", "antigravity → другие модели")
        strong = strong or heavy
        # personal topics (money, health…) stay off services that may train on chats, as for the router
        if strong and not sensitive and pin != "free" and not prefer and self.brain is not None \
                and self.brain.active() and self._brain_free("chatgpt"):
            text = await self._brain_ask("chatgpt", self.brain, messages, task["id"])
            if text:
                return text, "chatgpt"
            if self.tasks:
                self.tasks.note(task["id"], "handoff", "chatgpt → бесплатные модели")
        if strong and min_quality < STRONG_QUALITY:
            # thinking without ChatGPT: the strongest free model that is available now, else the usual pick
            try:
                return await self._ask_impl(task, messages, competency=competency, sensitive=sensitive,
                                            max_tokens=max_tokens, min_quality=STRONG_QUALITY,
                                            timeout_s=timeout_s, allow_claude=False, expect_json=expect_json)
            except (Deferred, PermanentError):
                pass
        try:
            res = await self.router.chat(messages, competency=competency, sensitive=sensitive,
                                         task_id=task["id"], max_tokens=max_tokens, min_quality=min_quality,
                                         timeout_s=timeout_s, prefer=prefer,
                                         check=json_problem if expect_json else None)
            if self.tasks and len(res.attempts) > 1:
                self.tasks.note(task["id"], "handoff", " → ".join(res.attempts))
            return res.text, res.model_id
        except NoModelAvailable as e:
            if allow_claude and self.claude.may_use(task["id"], task["priority"]):
                prompt = "\n\n".join(f"{m['role'].upper()}: {m['content']}" for m in messages)
                if self.tasks:
                    self.tasks.note(task["id"], "handoff", "→ claude-code")
                return await self.claude.run(prompt, task["id"]), "claude-code"
            if e.retry_at is None:  # nothing configured at all: waiting will not help
                raise PermanentError(
                    f"{e}. Добавьте API-ключ бесплатного провайдера в .env или разрешите Claude Code: "
                    f"/claude_approve {task['id']}"
                ) from e
            raise Deferred(str(e), e.retry_at) from e

    def _brain_free(self, name: str) -> bool:
        """«Максимум»: a subscription brain already busy with BRAIN_PARALLEL_MAX calls is skipped — the part goes to
        a strong free model now (the parts of a split task are shared between the models)."""
        return not (is_max(getattr(self.router, "db", None)) and self._inflight.get(name, 0) >= BRAIN_PARALLEL_MAX)

    async def _brain_ask(self, name: str, brain, messages: list[dict[str, str]], task_id: int) -> str | None:
        self._inflight[name] = self._inflight.get(name, 0) + 1
        try:
            return await brain.ask(messages, task_id)
        finally:
            self._inflight[name] -= 1

    async def _pinned(self, task: dict[str, Any], pin: str, messages: list[dict[str, str]]) -> tuple[str, str] | None:
        """A subscription chosen for this task answers every call of it (None: unavailable now → usual order)."""
        if pin in ("chatgpt", "codex") and self.brain is not None and self.brain.codex.is_on() \
                and time.time() >= self.brain.cooling_until():
            text = await self.brain.ask(messages, task["id"])
            return (text, "chatgpt") if text else None
        if pin == "antigravity" and self.heavy_brain is not None and self.heavy_brain.agy.is_on():
            text = await self.heavy_brain.ask(messages, task["id"])
            return (text, "antigravity") if text else None
        if pin == "claude-code" and self.claude.available() and self.claude.mode.value != "OFF" \
                and not self.claude.resting():
            self.claude.approve(task["id"])  # the owner chose Claude for this task
            prompt = "\n\n".join(f"{m['role'].upper()}: {monitor._content(m['content'])}" for m in messages)
            try:
                return await self.claude.run(prompt, task["id"]), "claude-code"
            except Exception:  # noqa: BLE001 — Claude failed: the usual order does the call
                if self.tasks:
                    self.tasks.note(task["id"], "handoff", "claude-code → другие модели")
        return None

    # ---- handlers ---------------------------------------------------------
    async def handle_chat(self, task: dict[str, Any]) -> str:
        text = task["request"]
        sensitive = is_sensitive(text)
        if self.dispatch and task.get("chat_id") and looks_like_action(text):
            recent = self.memory.recent_dialog(task["chat_id"])[-4:] if self.memory else []
            context = ("Недавний диалог (для понимания «это», «там», «исправь»):\n"
                       + "\n".join(f"{t['role']}: {t['content'][:300]}" for t in recent)
                       + f"\n\nСообщение: {text}") if recent else text
            raw, _ = await self._ask(task, [{"role": "system", "content": ROUTER_PROMPT},
                                            {"role": "user", "content": context}],
                                     competency=None, sensitive=sensitive, max_tokens=400, allow_claude=False,
                                     strong=True)
            route = parse_route(raw)
            if route["kind"] != "chat":
                # «давай, сделай это» mid-conversation: the work gets the whole task the talk was about, not 3 words
                req = route.get("request") or ""
                work = text if not recent or not req or req == text else f"{req}\n\n(слова владельца: «{text}»)"
                return self.dispatch(task["chat_id"], route["kind"], work, task["priority"], route["project"])
        history = self.memory.recent_dialog(task["chat_id"]) if (self.memory and task.get("chat_id")) else []
        system = self._system(text, sensitive, task)
        if self.state:
            try:
                system += f"\n\n{STATE_RULES}\n\nСостояние системы:\n{self.state(task['id'])}"
            except Exception:  # noqa: BLE001 — a broken snapshot must not break the answer
                log.exception("system state snapshot failed")
        if self.details:
            try:
                story = self.details(text, task.get("chat_id"), history)
                if story:
                    system += f"\n\nПодробности задач, о которых, похоже, речь:\n{story[:9000]}"
            except Exception:  # noqa: BLE001
                log.exception("task details failed")
        if self.memory and task.get("chat_id"):
            other = self.memory.elsewhere(task["chat_id"])
            if other:
                system += ("\n\nНедавно в других чатах с владельцем (Telegram и веб-приложение — это ты же; "
                           "используй, если речь о том же):\n" + other)
        messages = [{"role": "system", "content": system}, *history,
                    {"role": "user", "content": text}]
        terminal = not sensitive and self.sandbox is not None and self.sandbox.enabled
        if terminal:
            messages[0]["content"] += "\n\n" + TERMINAL_RULES
        answer, model = await self._ask(task, messages, competency=guess_competency(text), sensitive=sensitive,
                                        strong=True)
        if terminal:
            answer, model = await self._terminal_rounds(task, messages, answer, model, text)
        if self.memory and task.get("chat_id"):
            self.memory.add_turn(task["chat_id"], "user", text)
            self.memory.add_turn(task["chat_id"], "assistant", answer)
            if not sensitive:
                self._learn_later(task)
        return f"{answer}\n\n— {model}"

    async def _terminal_rounds(self, task: dict[str, Any], messages: list[dict[str, str]], answer: str, model: str,
                               text: str) -> tuple[str, str]:
        """The model asked for a command: run it in the sandbox, give it the output, ask again (a few rounds)."""
        cwd = f"scratch/chat-{abs(int(task.get('chat_id') or task['id']))}"
        for _ in range(CHAT_RUN_ROUNDS):
            m = RUN_RE.search(answer)
            if not m:
                break
            cmd, timeout = m.group(2).strip(), min(int(m.group(1) or 120), 600)
            if self.tasks is not None:
                self.tasks.note(task["id"], "progress", f"терминал: {cmd[:200]}")
            try:
                r = await self.sandbox.run(cwd, cmd, timeout)
                out = (f"exit code: {r.get('code')}\n{(r.get('stdout') or '')[-6000:]}"
                       f"\n{(r.get('stderr') or '')[-3000:]}").strip()
            except Exception as e:  # noqa: BLE001 — the sandbox being down must not break the answer
                out = f"песочница недоступна: {e}"
            messages += [{"role": "assistant", "content": m.group(0)},
                         {"role": "user", "content": f"Вывод команды:\n{out}\n\nПродолжай: ещё одна <run> или "
                                                     f"окончательный ответ на «{text[:300]}»."}]
            answer, model = await self._ask(task, messages, competency=guess_competency(text), sensitive=False,
                                            strong=True)
        if RUN_RE.search(answer):  # out of rounds: no raw tags in the reply
            answer = RUN_RE.sub("", answer).strip() or "Не успел довести проверку до конца — спросите ещё раз."
        return answer, model

    def _learn_later(self, task: dict[str, Any]) -> None:
        """Every few messages: durable facts from the dialog go into long-term memory, in the background."""
        got = self.memory.unlearned(task["chat_id"])
        if not got:
            return
        rows, last = got
        self.memory.mark_learned(task["chat_id"], last)

        async def learn():
            try:
                known = "\n".join(f"- {r['content']}" for r in self.memory.list(limit=40))
                dialog = "\n".join(f"{r['role']}: {r['content'][:600]}" for r in rows[-30:])
                raw, _ = await self._ask(task, [{"role": "system", "content": LEARN_PROMPT},
                                                {"role": "user", "content": f"Уже помнит:\n{known or '—'}\n\n"
                                                                            f"Диалог:\n{dialog}"}],
                                         competency="writing", sensitive=False, max_tokens=600, allow_claude=False)
                m = re.search(r"\{.*\}", raw, re.S)
                if m:
                    self.memory.add_learned(json.loads(m.group(0)).get("facts"))
            except Exception:  # noqa: BLE001 — learning is best-effort
                log.debug("learning from the dialog failed", exc_info=True)
        t = asyncio.get_running_loop().create_task(learn())
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    async def handle_plan(self, task: dict[str, Any]) -> str:
        if self.tasks is None:
            raise PermanentError("planner needs the task engine")
        text = task["request"]
        sensitive = is_sensitive(text)
        raw, _ = await self._ask(task, [{"role": "system", "content": PLANNER_PROMPT},
                                        {"role": "user", "content": text}],
                                 competency="reasoning", sensitive=sensitive, max_tokens=1200,
                                 min_quality=PLAN_MIN_QUALITY, strong=True, heavy=True)
        try:
            steps = parse_plan(raw)
        except (ValueError, json.JSONDecodeError) as e:
            raise RuntimeError(f"не удалось разобрать план: {e}") from e  # retried

        ids: list[int] = []
        for s in steps:
            ids.append(self.tasks.create(
                f"{s['title']}\n\n{s['instruction']}", kind="step", goal=s["title"], priority=task["priority"],
                parent_id=task["id"], depends_on=[ids[d - 1] for d in s["depends_on"]],
            ))
            cp = {"level": s["level"]}  # app/parallel.py: easy → a fast model, hard → a strong one
            if s["competency"]:
                cp["competency"] = s["competency"]
            if sensitive:
                cp["sensitive"] = True
            self.tasks.checkpoint(ids[-1], cp)
        synth = self.tasks.create(text, kind="synthesize", goal="Итог: " + text[:150], priority=task["priority"],
                                  parent_id=task["id"], depends_on=ids, chat_id=task["chat_id"])
        lvl = {"easy": "простой", "medium": "средний", "hard": "сложный"}
        lines = "\n".join(
            f"{i}. {s['title']} [{lvl[s['level']]}]" +
            (f" (после {', '.join(map(str, s['depends_on']))})" if s["depends_on"] else "")
            for i, s in enumerate(steps, 1))
        return f"План из {len(steps)} шагов, итог придёт задачей #{synth}:\n{lines}"

    async def handle_step(self, task: dict[str, Any]) -> str:
        cp = task.get("checkpoint") or {}
        sensitive = bool(cp.get("sensitive"))
        context = self._dependency_results(task)
        root = self.tasks.get(task["parent_id"]) if (self.tasks and task.get("parent_id")) else None
        user = (f"Общая цель: {root['request']}\n\n" if root else "") + \
               (f"Результаты предыдущих шагов:\n{context}\n\n" if context else "") + \
               f"Твой шаг:\n{task['request']}"
        db = getattr(self.router, "db", None)
        how = step_call(db, cp.get("level") or "medium") if db is not None else {}
        answer, model = await self._ask(task, [{"role": "system", "content": self._system(task["request"], sensitive, task)},
                                               {"role": "user", "content": user}],
                                        competency=cp.get("competency"), sensitive=sensitive, **how)
        return answer

    async def handle_synthesize(self, task: dict[str, Any]) -> str:
        text = task["request"]
        sensitive = is_sensitive(text)
        context = self._dependency_results(task)
        answer, model = await self._ask(
            task,
            [{"role": "system", "content": self._system(text, sensitive, task)},
             {"role": "user", "content": f"Задача: {text}\n\nРезультаты шагов:\n{context}\n\n"
                                         "Собери из них один цельный, проверенный итоговый ответ. "
                                         "Убери повторы, отметь противоречия и то, что не удалось проверить."}],
            competency="writing", sensitive=sensitive, max_tokens=3000, strong=True)
        return f"{answer}\n\n— {model}"

    def _dependency_results(self, task: dict[str, Any]) -> str:
        if not self.tasks:
            return ""
        parts = []
        for dep in task.get("depends_on") or []:
            d = self.tasks.get(dep)
            if d and d["result"]:
                parts.append(f"### {d['goal']}\n{d['result'][:6000]}")
        return "\n\n".join(parts)
