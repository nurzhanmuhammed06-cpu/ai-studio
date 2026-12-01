"""AI Manager (§2.1). Phase 1: turns a message into a task and answers it via the Model Router.
Phase 2 adds planning into a Task Graph, departments and memory."""
from __future__ import annotations

import logging
from typing import Any

from .claude_reserve import ClaudeCodeReserve
from .executor import PermanentError
from .router import ModelRouter, NoModelAvailable

log = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "Ты — Autonomous AI Studio, личный AI-помощник студента IT из Астаны. "
    "Отвечай по-русски, кратко и по делу, удобно для чтения на смартфоне. "
    "Будь честным: не выдумывай факты, источники и результаты, разделяй факты и предположения. "
    "Не утверждай, что выполнил действие, если оно не подтверждено. "
    "Не совершай и не обещай платных действий без подтверждения пользователя."
)

# Words that suggest a sensitive topic: such requests avoid providers that train on prompts.
SENSITIVE_HINTS = ("деньг", "финанс", "долг", "зарплат", "пароль", "здоров", "депресс", "тревог",
                   "психолог", "одиноч", "kaspi", "карта", "счёт", "счет")

COMPETENCY_HINTS = {
    "coding": ("код", "python", "c#", "kotlin", "unity", "ошибк", "баг", "функци", "класс", "скрипт"),
    "math": ("реши", "уравнен", "интеграл", "производн", "матриц", "вероятност"),
    "writing": ("напиши текст", "эссе", "письмо", "пост", "сценарий", "описание"),
}


def guess_competency(text: str) -> str | None:
    t = text.lower()
    for comp, hints in COMPETENCY_HINTS.items():
        if any(h in t for h in hints):
            return comp
    return None


def is_sensitive(text: str) -> bool:
    t = text.lower()
    return any(h in t for h in SENSITIVE_HINTS)


class AIManager:
    def __init__(self, router: ModelRouter, claude: ClaudeCodeReserve):
        self.router = router
        self.claude = claude

    async def handle_chat(self, task: dict[str, Any]) -> str:
        text = task["request"]
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": text}]
        try:
            res = await self.router.chat(
                messages, competency=guess_competency(text), sensitive=is_sensitive(text), task_id=task["id"]
            )
            return f"{res.text}\n\n— {res.model_id}"
        except NoModelAvailable as e:
            if self.claude.may_use(task["id"], task["priority"]):
                out = await self.claude.run(f"{SYSTEM_PROMPT}\n\nЗадача: {text}", task["id"])
                return f"{out}\n\n— claude-code"
            raise PermanentError(
                f"{e}. Добавьте API-ключ бесплатного провайдера в .env или разрешите Claude Code: "
                f"/claude_approve {task['id']}"
            ) from e
