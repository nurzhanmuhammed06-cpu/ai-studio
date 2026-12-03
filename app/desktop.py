"""Computer use on the Windows VM (/pc): Wayne looks at the screen and works the mouse and keyboard.

Each step is one job for the worker's desktop copy (worker/agent.py --desktop, running in the visible Windows
session): do a few actions → wait → screenshot. The core shows the screenshot (with a coordinate grid) to a
vision model, which returns the next actions or says it is done. Steps survive restarts (checkpoint), and
important steps (buy, delete, send, publish, install, passwords) wait for the owner's «Да».
"""
from __future__ import annotations

import base64
import io
import json
import re
from pathlib import Path
from typing import Any

from . import approvals
from .executor import PermanentError
from .web_agent import RISKY

MAX_STEPS = 40
MAX_BAD = 3            # model answers that are not usable, in a row
MODEL_W = 1280         # screenshots are shown to the model at most this wide (coordinates are scaled back)
GRID = 100             # grid step, in the model's pixels
ACTIONS = {"click", "double_click", "right_click", "move", "drag", "scroll", "type", "key", "wait", "run"}

PROMPT = (
    "Ты управляешь компьютером с Windows: видишь снимок экрана и управляешь мышью и клавиатурой, чтобы "
    "выполнить задачу владельца. На снимок нанесена сетка: линии каждые {grid} px, подписи — координаты "
    "в пикселях этого снимка ({w}×{h}). Координаты x, y в ответе — в пикселях этого снимка, по центру элемента.\n"
    "Действия (до 5 за шаг, после них будет новый снимок):\n"
    '- {{"action":"click","x":0,"y":0}} (также "button":"right", "count":2), "double_click", "right_click"\n'
    '- {{"action":"type","text":"..."}} — печатает в поле с фокусом (сначала кликни в поле)\n'
    '- {{"action":"key","keys":"ctrl+s"}} — клавиши: enter, tab, esc, backspace, delete, up/down/left/right, '
    "home, end, pageup, pagedown, f1–f12, ctrl, shift, alt, win, буквы и цифры\n"
    '- {{"action":"scroll","x":0,"y":0,"amount":-3}} (минус — вниз), '
    '{{"action":"drag","x":0,"y":0,"x2":0,"y2":0}}, {{"action":"wait","seconds":3}}\n'
    '- {{"action":"run","target":"notepad"}} — запустить программу, файл или адрес\n'
    "Правила: сначала посмотри, что на экране; делай короткие шаги и проверяй результат на следующем снимке; "
    "если что-то не вышло — попробуй иначе (клавиши, другое место). Никогда не вводи пароли и данные карт — "
    "если нужен вход, верни done с просьбой к владельцу. Если шаг важный и необратимый (покупка, оплата, "
    "удаление, отправка сообщения или письма, публикация, установка программ, изменение настроек системы), "
    'заполни "confirm": что именно ты сделаешь — владелец подтвердит.\n'
    'Ответь ТОЛЬКО JSON: {{"thought":"что вижу и что делаю","actions":[...],"confirm":"",'
    '"done":false,"result":"итог для владельца, когда done=true"}}')


def prepare_shot(path: Path) -> tuple[str, float, int, int]:
    """PNG for the model (base64): scaled to MODEL_W at most, with a labelled grid. Returns (b64, scale, w, h)
    where screen_px = model_px * scale."""
    data = Path(path).read_bytes()
    try:
        from PIL import Image, ImageDraw
    except ImportError:  # no Pillow: the raw screenshot, no grid
        return base64.b64encode(data).decode(), 1.0, 0, 0
    im = Image.open(io.BytesIO(data)).convert("RGB")
    scale = max(1.0, im.width / MODEL_W)
    if scale > 1.0:
        im = im.resize((round(im.width / scale), round(im.height / scale)))
    d = ImageDraw.Draw(im, "RGBA")
    for x in range(GRID, im.width, GRID):
        d.line([(x, 0), (x, im.height)], fill=(255, 0, 255, 70))
        d.text((x + 2, 2), str(x), fill=(255, 0, 255, 255))
    for y in range(GRID, im.height, GRID):
        d.line([(0, y), (im.width, y)], fill=(255, 0, 255, 70))
        d.text((2, y + 2), str(y), fill=(255, 0, 255, 255))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode(), scale, im.width, im.height


def parse_step(raw: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("ответ модели не в JSON")
    d = json.loads(m.group(0))
    acts = [a for a in (d.get("actions") or []) if isinstance(a, dict)][:5]
    bad = [a.get("action") for a in acts if a.get("action") not in ACTIONS]
    if bad:
        raise ValueError(f"неизвестные действия: {bad}")
    done = bool(d.get("done"))
    if not acts and not done:
        raise ValueError("нет действий")
    return {"thought": str(d.get("thought") or "")[:400], "actions": acts, "done": done,
            "confirm": str(d.get("confirm") or "").strip()[:400], "result": str(d.get("result") or "")[:3000]}


def to_screen(actions: list[dict[str, Any]], scale: float) -> list[dict[str, Any]]:
    out = []
    for a in actions:
        a = dict(a)
        for k in ("x", "y", "x2", "y2"):
            if k in a:
                try:
                    a[k] = round(float(a[k]) * scale)
                except (TypeError, ValueError):
                    a[k] = 0
        out.append(a)
    return out


def needs_confirm(step: dict[str, Any]) -> str:
    """What to ask the owner before these actions, or ''. The model's own flag, or risky words in its plan."""
    if step["confirm"]:
        return step["confirm"]
    typed = " ".join(str(a.get("text") or "") for a in step["actions"])
    if RISKY.search(step["thought"]) and any(a["action"] in ("click", "double_click", "key") for a in step["actions"]):
        return step["thought"]
    if re.search(r"password|пароль|\b\d{13,19}\b", typed, re.I):
        return "ввести текст, похожий на пароль или номер карты"
    return ""


def describe(actions: list[dict[str, Any]]) -> str:
    parts = []
    for a in actions:
        k = a["action"]
        if k == "type":
            parts.append(f"печатаю «{str(a.get('text'))[:60]}»")
        elif k == "key":
            parts.append(f"жму {a.get('keys')}")
        elif k == "run":
            parts.append(f"запускаю {a.get('target')}")
        elif k == "wait":
            parts.append("жду")
        else:
            parts.append(f"{k} ({a.get('x')}, {a.get('y')})")
    return ", ".join(parts)[:300]


def target(request: str, hub) -> str | None:
    """Which screen the owner means: their laptop ("…на ноутбуке"), the Azure VM, or None (whichever is free)."""
    low = request.lower()
    if re.search(r"ноут|laptop|моём компьютер|моем компьютер|мой компьютер|мой пк", low):
        names = [w["name"] for w in hub.list() if hub.personal(w) and "desktop" in w["capabilities"]]
        return names[0] if names else "laptop-desktop"
    if re.search(r"azure|виртуал|\bvm\b|windows-машин", low):
        return "azure"
    return None


class DesktopRunner:
    def __init__(self, remote, manager, tasks):
        self.r, self.m, self.tasks = remote, manager, tasks

    async def handle(self, task: dict[str, Any]) -> str:
        task = self.tasks.get(task["id"]) or task
        tid = task["id"]
        cp = task.get("checkpoint") or {}
        want = target(task["request"], self.r.hub)
        where = ("на вашем ноутбуке" if want and want != "azure" else
                 "на Windows-машине Azure" if want == "azure" else "на компьютере (ноутбук или Windows-машина Azure)")
        if not approvals.ask(self.tasks, task, "desktop",
                             f"🖱 Управлять экраном {where}: {task['request'][:300]}\n\nБуду смотреть на экран, "
                             "кликать и печатать. Важные шаги (покупки, удаление, отправка, установка) спрошу "
                             "отдельно. Если это ноутбук — не трогайте мышь, пока я работаю; остановить — ярлык "
                             "«Bruce - stop laptop» или /stop."):
            return "Хорошо, не трогаю экран."
        while True:
            step = int(cp.get("step", 0))
            actions = cp.get("next_actions") or []
            payload: dict[str, Any] = {"actions": actions}
            machine = cp.get("machine") or (want if want and want != "azure" else None)
            if machine:
                payload["only"] = machine  # every step on the same screen
            elif want == "azure":
                payload["only"] = self.r.hub_vm_desktop()
            job = await self.r._job(task, "desktop", payload, f"desktop:{tid}:{step}")
            if job.get("worker") and not cp.get("machine"):
                cp = self.tasks.update_checkpoint(tid, machine=job["worker"])
            res = job["result"] or {}
            if job["status"] == "cancelled":
                raise PermanentError("задание отменено")
            if job["status"] != "done":
                raise PermanentError(f"🖥 {job['error'] or 'рабочий не смог сделать снимок экрана'}"
                                     )
            shot = self.r.hub.job_dir(job["id"]) / "shot.png"
            history = list(cp.get("history") or [])
            if actions:
                errs = res.get("errors") or []
                history.append(describe(actions) + (f" → ошибка: {'; '.join(errs)[:200]}" if errs else ""))
            if step >= MAX_STEPS:
                self.tasks.update_checkpoint(tid, screenshot=str(shot))
                return (f"🖱 Остановился после {MAX_STEPS} шагов, задача не закончена.\nПоследние шаги:\n"
                        + "\n".join(f"- {h}" for h in history[-6:]))
            pend = cp.get("pending") or {}
            if pend.get("step") == step:  # resumed after the owner's answer: the same decision, not a new one
                decision = (pend["decision"], float(pend["scale"]))
            else:
                decision = await self._decide(task, shot, history, res)
            if decision is None:
                bad = int(cp.get("bad", 0)) + 1
                if bad >= MAX_BAD:
                    raise PermanentError("модель со зрением не смогла разобрать экран (нет модели vision или "
                                         "ответы не по формату)")
                cp = self.tasks.update_checkpoint(tid, bad=bad, step=step + 1, next_actions=[],
                                                  history=history[-30:])
                continue
            step_d, scale = decision
            if step_d["done"]:
                self.tasks.update_checkpoint(tid, screenshot=str(shot), history=history[-30:])
                return f"🖱 {step_d['result'] or 'Готово.'}\n\nШагов: {step}"
            ask = needs_confirm(step_d)
            if ask:
                key = approvals.short_key(f"{step}|{json.dumps(step_d['actions'], sort_keys=True)}")
                self.tasks.update_checkpoint(tid, screenshot=str(shot),
                                             pending={"step": step, "decision": step_d, "scale": scale})
                if not approvals.ask(self.tasks, task, key, f"🖱 Wayne на Windows-машине хочет: {ask}\n"
                                     f"({describe(step_d['actions'])})"):
                    history.append(f"владелец ответил «Нет» на: {ask[:150]}")
                    cp = self.tasks.update_checkpoint(tid, step=step + 1, next_actions=[{"action": "wait",
                                                                                        "seconds": 0.1}],
                                                      history=history[-30:], pending=None)
                    continue
            self.tasks.note(tid, "desktop", f"{step + 1}: {step_d['thought'][:150]}")
            cp = self.tasks.update_checkpoint(tid, step=step + 1, bad=0, screenshot=str(shot), pending=None,
                                              next_actions=to_screen(step_d["actions"], scale),
                                              history=history[-30:] + [f"(план) {step_d['thought'][:150]}"])

    async def _decide(self, task: dict[str, Any], shot: Path, history: list[str], res: dict[str, Any]):
        b64, scale, w, h = prepare_shot(shot)
        w, h = (w or res.get("w") or 0), (h or res.get("h") or 0)
        hist = "\n".join(f"- {x}" for x in history[-12:]) or "(начало)"
        user = f"Задача: {task['request']}\n\nЧто уже сделано:\n{hist}"
        msgs = [{"role": "system", "content": PROMPT.format(grid=GRID, w=w, h=h)},
                {"role": "user", "content": [{"type": "text", "text": user},
                                             {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}]}]
        try:
            raw, _ = await self.m._ask(task, msgs, competency="vision", sensitive=False, max_tokens=1500)
            return parse_step(raw), scale
        except (ValueError, json.JSONDecodeError, RuntimeError) as e:
            self.tasks.note(task["id"], "desktop", f"ответ модели не годится: {str(e)[:150]}")
            return None
