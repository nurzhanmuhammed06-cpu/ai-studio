"""Persistent Memory (§21).

- 13 sections from the master prompt; `sensitive` sections are stored apart from ordinary context and
  are never sent to providers that train on prompts.
- Secrets (passwords, OTP, keys) are refused.
- The owner can list, correct and delete anything (/memory, /forget).
- Short conversation context per chat, so follow-up messages make sense.
"""
from __future__ import annotations

import re
import time
from typing import Any

from .db import Database

SECTIONS = {
    "system": "System Memory", "project": "Project Memory", "agent": "Agent Memory", "task": "Task Context",
    "learning": "Learning Memory", "resource": "Resource Memory", "account": "Account Memory",
    "comms": "Communications Memory", "crm": "CRM Memory", "prefs": "User Preferences", "life": "Life Memory",
    "finance": "Financial Memory", "decisions": "Decision Journal",
}
SENSITIVE_SECTIONS = {"finance", "life", "comms", "crm", "account"}

SECRET_PATTERNS = [
    re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{30,}\b"),            # telegram bot token
    re.compile(r"\b(sk|gsk|csk|AIza|ghp|github_pat)[-_A-Za-z0-9]{16,}"),  # common API key prefixes
    re.compile(r"(парол|password|passwd|otp|одноразов\w* код|pin[- ]?код|cvv)", re.I),
    re.compile(r"\b(?:\d[ -]?){16}\b"),                       # card number
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    section TEXT NOT NULL,
    content TEXT NOT NULL,
    sensitive INTEGER NOT NULL DEFAULT 0,
    source TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memories_section ON memories(section);
CREATE TABLE IF NOT EXISTS dialog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dialog_chat ON dialog(chat_id, id);
"""


class SecretRefused(ValueError):
    pass


def looks_secret(text: str) -> bool:
    return any(p.search(text) for p in SECRET_PATTERNS)


class Memory:
    def __init__(self, db: Database, dialog_turns: int = 20, dialog_chars: int = 14000):
        self.db = db
        self.dialog_turns = dialog_turns
        self.dialog_chars = dialog_chars
        db.conn.executescript(SCHEMA)

    # ---- long-term memory ------------------------------------------------
    def remember(self, content: str, section: str = "prefs", source: str | None = None) -> int:
        content = content.strip()
        if not content:
            raise ValueError("пустая запись")
        if section not in SECTIONS:
            raise ValueError(f"неизвестный раздел {section}")
        if looks_secret(content):
            raise SecretRefused("Похоже на пароль, код или ключ — такое в память не сохраняю.")
        now = time.time()
        cur = self.db.execute(
            "INSERT INTO memories(section, content, sensitive, source, created_at, updated_at) VALUES(?,?,?,?,?,?)",
            (section, content, int(section in SENSITIVE_SECTIONS), source, now, now),
        )
        return cur.lastrowid

    def update(self, mem_id: int, content: str) -> bool:
        if looks_secret(content):
            raise SecretRefused("Похоже на пароль, код или ключ — такое в память не сохраняю.")
        cur = self.db.execute("UPDATE memories SET content=?, updated_at=? WHERE id=?", (content.strip(), time.time(), mem_id))
        return cur.rowcount == 1

    def forget(self, mem_id: int) -> bool:
        return self.db.execute("DELETE FROM memories WHERE id=?", (mem_id,)).rowcount == 1

    def list(self, section: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if section:
            return self.db.all("SELECT * FROM memories WHERE section=? ORDER BY id DESC LIMIT ?", (section, limit))
        return self.db.all("SELECT * FROM memories ORDER BY id DESC LIMIT ?", (limit,))

    def context_for(self, query: str, *, include_sensitive: bool, limit: int = 12) -> list[str]:
        """Preferences always; other memories ranked by naive word overlap with the query."""
        rows = self.db.all("SELECT section, content, sensitive FROM memories ORDER BY id DESC LIMIT 500")
        if not include_sensitive:
            rows = [r for r in rows if not r["sensitive"]]
        words = {w for w in re.findall(r"\w{4,}", query.lower())}

        def score(r):
            overlap = len(words & set(re.findall(r"\w{4,}", r["content"].lower())))
            return (r["section"] == "prefs", overlap)

        picked = [r for r in sorted(rows, key=score, reverse=True) if r["section"] == "prefs" or score(r)[1] > 0]
        return [f"[{SECTIONS[r['section']]}] {r['content']}" for r in picked[:limit]]

    # ---- dialog context --------------------------------------------------
    def add_turn(self, chat_id: int, role: str, content: str) -> None:
        self.db.execute("INSERT INTO dialog(chat_id, role, content, at) VALUES(?,?,?,?)",
                        (chat_id, role, content[:2500], time.time()))
        self.db.execute(
            "DELETE FROM dialog WHERE chat_id=? AND id NOT IN (SELECT id FROM dialog WHERE chat_id=? ORDER BY id DESC LIMIT ?)",
            (chat_id, chat_id, self.dialog_turns * 2),
        )

    def recent_dialog(self, chat_id: int) -> list[dict[str, str]]:
        """This chat's last turns, oldest first, at most dialog_chars in all (the oldest go first)."""
        rows = self.db.all("SELECT role, content FROM dialog WHERE chat_id=? ORDER BY id", (chat_id,))
        out, size = [], 0
        for r in reversed(rows):
            size += len(r["content"])
            if out and size > self.dialog_chars:
                break
            out.append({"role": r["role"], "content": r["content"]})
        out.reverse()
        while out and out[0]["role"] != "user" and len(out) > 1:
            out.pop(0)  # models expect the conversation to start with the user
        return out

    def elsewhere(self, chat_id: int, *, hours: float = 48, limit: int = 12, now: float | None = None) -> str:
        """The owner's other chats (Telegram and every web chat are one Bruce): their latest turns, so a question in
        one place knows what was said in another."""
        since = (now or time.time()) - hours * 3600
        rows = self.db.all("SELECT chat_id, role, content, at FROM dialog WHERE chat_id<>? AND at>? "
                           "ORDER BY id DESC LIMIT ?", (chat_id, since, limit))
        lines = []
        for r in reversed(rows):
            where = f"веб-чат {-9_000_000 - r['chat_id']}" if r["chat_id"] <= -9_000_000 else "Telegram"
            who = "владелец" if r["role"] == "user" else "Bruce"
            text = " ".join(r["content"].split())
            lines.append(f"[{time.strftime('%d.%m %H:%M', time.localtime(r['at']))}, {where}] {who}: "
                         f"{text[:300] + ('…' if len(text) > 300 else '')}")
        return "\n".join(lines)

    # ---- learning: durable facts from the dialog -----------------------------------------------------
    def unlearned(self, chat_id: int, every: int = 6) -> tuple[list[dict[str, Any]], int] | None:
        """Turns since the last time facts were taken from this chat, once there are `every` new messages from the
        owner; (turns, last id) or None."""
        last = int(self.db.get_setting(f"memory_learned_{chat_id}", 0) or 0)
        rows = self.db.all("SELECT id, role, content FROM dialog WHERE chat_id=? AND id>? ORDER BY id",
                           (chat_id, last))
        if sum(1 for r in rows if r["role"] == "user") < every:
            return None
        return rows, rows[-1]["id"]

    def mark_learned(self, chat_id: int, last_id: int) -> None:
        self.db.set_setting(f"memory_learned_{chat_id}", last_id)

    def add_learned(self, facts: Any, source: str = "auto") -> list[int]:
        """New facts from the model: known sections only, no secrets, no near-duplicates of what is stored."""
        if not isinstance(facts, list):
            return []
        have = [set(re.findall(r"\w{4,}", r["content"].lower())) for r in self.list(limit=300)]
        out = []
        for f in facts[:5]:
            if not isinstance(f, dict):
                continue
            text, section = str(f.get("text") or "").strip()[:500], str(f.get("section") or "prefs")
            if not text or section not in SECTIONS or section in SENSITIVE_SECTIONS or looks_secret(text):
                continue
            words = set(re.findall(r"\w{4,}", text.lower()))
            if not words or any(len(words & h) / len(words) >= 0.7 for h in have):
                continue
            out.append(self.remember(text, section, source=source))
            have.append(words)
        return out

    def clear_dialog(self, chat_id: int) -> None:
        self.db.execute("DELETE FROM dialog WHERE chat_id=?", (chat_id,))
