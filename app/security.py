"""Security Manager: owner whitelist, system modes, permissions, audit, secret masking (§15, §16)."""
from __future__ import annotations

import logging
from enum import StrEnum

from .db import Database


class SystemMode(StrEnum):
    FULL_AUTONOMY = "FULL_AUTONOMY"
    SAFE_MODE = "SAFE_MODE"
    MAINTENANCE = "MAINTENANCE"
    EMERGENCY_STOP = "EMERGENCY_STOP"


class Permission(StrEnum):
    READ = "READ"
    WRITE = "WRITE"
    EXECUTE = "EXECUTE"
    DELETE = "DELETE"
    ADMIN = "ADMIN"


# Actions that always need explicit owner confirmation (§16).
REQUIRES_CONFIRMATION = frozenset({
    "payment", "purchase", "paid_subscription", "budget_overrun", "irreversible_delete",
    "account_delete", "recovery_change", "disable_2fa", "publish_confidential",
    "sensitive_message", "legal_commitment", "secret_disclosure", "security_policy_change",
})


class SecurityManager:
    def __init__(self, db: Database, owner_ids: list[int]):
        self.db = db
        self.owner_ids = set(owner_ids)

    def is_owner(self, user_id: int | None) -> bool:
        return user_id is not None and user_id in self.owner_ids

    @property
    def mode(self) -> SystemMode:
        return SystemMode(self.db.get_setting("system_mode", SystemMode.FULL_AUTONOMY.value))

    def set_mode(self, mode: SystemMode, actor: str) -> None:
        self.db.set_setting("system_mode", mode.value)
        self.db.audit(actor, f"set_mode:{mode.value}", Permission.ADMIN, None, "ok")

    def accepts_new_work(self) -> bool:
        return self.mode in (SystemMode.FULL_AUTONOMY, SystemMode.SAFE_MODE)

    def allows(self, permission: Permission, action: str = "") -> bool:
        """Whether an action may run autonomously right now."""
        mode = self.mode
        if mode in (SystemMode.EMERGENCY_STOP, SystemMode.MAINTENANCE):
            return permission == Permission.READ
        if action in REQUIRES_CONFIRMATION:
            return False
        if mode == SystemMode.SAFE_MODE:
            return permission == Permission.READ
        return permission in (Permission.READ, Permission.WRITE, Permission.EXECUTE)


class SecretMaskingFilter(logging.Filter):
    """Replaces known secret values in log records with ***."""

    def __init__(self, secrets: list[str]):
        super().__init__()
        self.secrets = [s for s in secrets if s and len(s) >= 6]

    def _mask(self, text: str) -> str:
        for s in self.secrets:
            text = text.replace(s, "***")
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        if self.secrets:
            msg = record.getMessage()
            masked = self._mask(msg)
            if masked != msg:
                record.msg = masked
                record.args = ()
            # tracebacks too: e.g. an HTTP error that quotes a URL with the bot token in it
            if record.exc_info and not record.exc_text:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
            if record.exc_text:
                record.exc_text = self._mask(record.exc_text)
        return True
