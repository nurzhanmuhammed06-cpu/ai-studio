"""Operating modes and degraded operation (audit §11).

The Python core keeps running whatever happens to the models. Every minute ModeMonitor looks at what
reasoning capacity is left and picks one of:

FULL_AUTONOMY       a cloud model is usable: normal work.
LOCAL_INTELLIGENCE  only local models (Ollama): simple tasks run locally, tasks that need a stronger model
                    (e.g. planning) are deferred instead of being done badly.
LOW_INTELLIGENCE    no model at all: tasks stay queued with their state; monitoring, reminders and backups
                    keep running (they never needed a model).
SAFE_STANDBY        the owner stopped the system (/stop, /emergency_stop): state is kept, no new work.

Recovery is automatic: cooldowns expire, the router tries the model again on the next real request, and
when the mode improves the monitor releases deferred tasks so they resume from their saved state.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from enum import StrEnum

from .db import Database
from .router import IntelligenceMode, ModelRouter
from .security import SecurityManager, SystemMode
from .tasks import TaskEngine

log = logging.getLogger(__name__)


class OperatingMode(StrEnum):
    FULL_AUTONOMY = "FULL_AUTONOMY"
    LOCAL_INTELLIGENCE = "LOCAL_INTELLIGENCE"
    LOW_INTELLIGENCE = "LOW_INTELLIGENCE"
    SAFE_STANDBY = "SAFE_STANDBY"


RANK = {OperatingMode.SAFE_STANDBY: 0, OperatingMode.LOW_INTELLIGENCE: 1,
        OperatingMode.LOCAL_INTELLIGENCE: 2, OperatingMode.FULL_AUTONOMY: 3}

DESCRIPTION = {
    OperatingMode.FULL_AUTONOMY: "облачные модели доступны, работаю в полном режиме",
    OperatingMode.LOCAL_INTELLIGENCE: "облако недоступно, работаю на локальной модели; сложные задачи жду",
    OperatingMode.LOW_INTELLIGENCE: "нет доступных моделей; задачи сохранены и ждут, мониторинг и бэкапы работают",
    OperatingMode.SAFE_STANDBY: "система остановлена владельцем; состояние сохранено",
}


def current_mode(security: SecurityManager, router: ModelRouter) -> OperatingMode:
    if security.mode in (SystemMode.MAINTENANCE, SystemMode.EMERGENCY_STOP):
        return OperatingMode.SAFE_STANDBY
    im = router.intelligence_mode()
    if im == IntelligenceMode.FULL_AUTONOMY:
        return OperatingMode.FULL_AUTONOMY
    if im == IntelligenceMode.LOCAL_INTELLIGENCE:
        return OperatingMode.LOCAL_INTELLIGENCE
    # Claude Code is a reserve for approved/high-priority tasks only, so it does not lift the mode.
    return OperatingMode.LOW_INTELLIGENCE


class ModeMonitor:
    """Tracks mode changes. A downgrade is reported only if it lasts two checks in a row, so a short
    burst of rate limits does not spam the owner; recovery is reported at once."""

    def __init__(self, db: Database, security: SecurityManager, router: ModelRouter, tasks: TaskEngine,
                 *, on_recover: Callable[[], None] = lambda: None):
        self.db = db
        self.security = security
        self.router = router
        self.tasks = tasks
        self.on_recover = on_recover
        self._pending_down: OperatingMode | None = None

    @property
    def mode(self) -> OperatingMode:
        return OperatingMode(self.db.get_setting("operating_mode", OperatingMode.FULL_AUTONOMY.value))

    def check(self) -> str | None:
        """Re-evaluate the mode. Returns a message for the owner when the change is worth reporting."""
        new = current_mode(self.security, self.router)
        old = self.mode
        if new == old:
            self._pending_down = None
            return None
        if RANK[new] < RANK[old] and new != OperatingMode.SAFE_STANDBY:
            if self._pending_down != new:
                self._pending_down = new  # confirm on the next check
                return None
        self._pending_down = None
        self.db.set_setting("operating_mode", new.value)
        self.db.audit("core", f"operating_mode:{old.value}->{new.value}", "ADMIN", None, "ok")
        log.info("operating mode %s -> %s", old.value, new.value)
        if new == OperatingMode.SAFE_STANDBY or old == OperatingMode.SAFE_STANDBY:
            return None  # the owner did it with a command and already got a reply
        if RANK[new] > RANK[old]:
            released = self.tasks.release_deferred()
            self.on_recover()
            tail = f" Возобновляю отложенные задачи: {released}." if released else ""
            return f"✅ Режим {new.value}: {DESCRIPTION[new]}.{tail}"
        return f"⚠️ Режим {new.value}: {DESCRIPTION[new]}. Продолжу сам, когда модели вернутся."
