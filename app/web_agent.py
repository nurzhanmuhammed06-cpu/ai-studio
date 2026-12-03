"""Browser agent (`/web задача`): Wayne opens sites in headless Chromium on the server and works step by step.

Each step the page is described to a free model (URL, title, visible text, numbered clickable elements)
and the model answers with one JSON action: goto, click, type, press, scroll, back or done. Safety:
- password fields are never filled (and the server browser has none of the owner's logins);
- a click or Enter that looks like an important action (send, publish, buy, pay, delete, confirm, register …)
  first asks the owner "Да / Нет" in Telegram (approvals.py); a "Нет" is told to the model, which continues
  another way;
- at most MAX_STEPS steps per task; the final page is sent as a screenshot;
- captchas are never solved or bypassed by Wayne. A captcha picture with letters is sent to the owner, who
  types the answer in Telegram (the page stays open meanwhile, so the answer still fits); an interactive
  captcha (reCAPTCHA, hCaptcha, Cloudflare) stops the task with a link and the remaining steps for the owner.
Progress (actions so far, current URL, pending action) is kept in the checkpoint, so after an approval or
a restart the agent reopens the last page and continues.
"""
from __future__ import annotations

import asyncio
import ipaddress
import time
import json
import os
import re
from urllib.parse import urlparse
from pathlib import Path
from typing import Any

from . import approvals
from .executor import PermanentError

MAX_STEPS = 20
CAPTCHA_WAIT_S = 600
CAPTCHA_POLL_S = 2.0
MIN_QUALITY = 6
RISKY = re.compile(
    r"отправ|опубликов|публик|купи|покуп|оплат|заказ|удал|подтверд|подпис|регистр|зарегистр|перевод|перевест|"
    r"submit|send|publish|post\b|buy|purchase|pay|order|checkout|delete|remove|confirm|subscribe|sign ?up|register|"
    r"transfer|upload", re.I)

SYSTEM = (
    "Ты управляешь браузером, чтобы выполнить задачу пользователя. Каждый шаг ты видишь страницу и отвечаешь "
    "ТОЛЬКО JSON одним действием: "
    '{"action":"goto","url":"https://..."} | {"action":"click","index":N} | '
    '{"action":"type","index":N,"text":"...","enter":false} | {"action":"press","key":"Enter"} | '
    '{"action":"scroll"} | {"action":"back"} | {"action":"done","answer":"итог для пользователя по-русски"}. '
    "Добавляй поле \"why\" — зачем это действие. Не вводи пароли и коды, не входи в аккаунты: если для задачи "
    "нужен вход — заверши с done и объясни. Не выдумывай: в ответе опирайся только на то, что видел на страницах."
)

LIST_JS = """() => {
  const sel = 'a,button,input,textarea,select,[role=button],[role=link],[role=tab],[role=menuitem],[onclick],summary';
  const out = []; let i = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || r.bottom < 0 || r.top > innerHeight * 3) continue;
    const st = getComputedStyle(el); if (st.visibility === 'hidden' || st.display === 'none') continue;
    el.setAttribute('data-wayne', String(i));
    const label = (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('placeholder')
                   || el.getAttribute('title') || el.getAttribute('name') || el.getAttribute('href') || '').trim();
    out.push({i, tag: el.tagName.toLowerCase(), type: el.getAttribute('type') || '', role: el.getAttribute('role') || '',
              text: label.replace(/\\s+/g, ' ').slice(0, 80)});
    if (++i >= 80) break;
  }
  return out;
}"""


def is_internal(url: str) -> bool:
    """Block the server's own network (cloud metadata, localhost, private ranges)."""
    host = (urlparse(url).hostname or "").lower()
    if host in ("localhost", "metadata.google.internal") or host.endswith(".internal") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast


def parse_action(raw: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("модель не вернула действие")
    a = json.loads(m.group(0))
    if a.get("action") not in {"goto", "click", "type", "press", "scroll", "back", "done"}:
        raise ValueError(f"неизвестное действие: {a.get('action')}")
    return a


def is_risky(action: dict[str, Any], el: dict[str, Any] | None) -> bool:
    if action["action"] == "click" and el:
        return bool(RISKY.search(el.get("text", "")) or el.get("type") == "submit")
    if action["action"] == "press" and str(action.get("key", "")).lower() == "enter":
        return True
    if action["action"] == "type" and action.get("enter") and el:
        return not (el.get("type") == "search" or re.search(r"поиск|search|найти|запрос|query|q$", el.get("text", ""), re.I))
    return False


def describe(action: dict[str, Any], el: dict[str, Any] | None, url: str) -> str:
    target = f"«{el['text']}»" if el and el.get("text") else "элемент"
    what = {"click": f"нажать {target}", "press": "нажать Enter", "type": f"ввести текст в {target} и отправить"}
    return f"Wayne хочет {what.get(action['action'], action['action'])} на странице\n{url}" + \
        (f"\nЗачем: {action['why']}" if action.get("why") else "")


CAPTCHA_JS = """() => {
  const vis = el => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
    return r.width > 2 && r.height > 2 && st.visibility !== 'hidden' && st.display !== 'none'; };
  const frames = [...document.querySelectorAll('iframe')].map(f => (f.src || '') + ' ' + (f.title || ''));
  const widget = document.querySelector('.g-recaptcha, .h-captcha, .cf-turnstile, [data-sitekey], #challenge-form, #cf-challenge-running');
  const body = (document.body ? document.body.innerText : '').slice(0, 4000).toLowerCase();
  if (widget || frames.some(f => /recaptcha|hcaptcha|turnstile|challenges\\.cloudflare|arkoselabs|funcaptcha|geetest/i.test(f))
      || /just a moment|verify you are human|i'm not a robot|я не робот|подтвердите, что вы (не робот|человек)/.test(document.title.toLowerCase() + ' ' + body))
    return {kind: 'interactive'};
  const img = [...document.querySelectorAll('img, canvas')].find(el => vis(el) &&
      /captcha|капч/i.test((el.id || '') + ' ' + (el.className || '') + ' ' + (el.getAttribute('src') || '') + ' ' + (el.getAttribute('alt') || '')));
  if (!img) return null;
  const input = [...document.querySelectorAll('input')].find(el => vis(el) && el.type !== 'hidden' &&
      /captcha|капч|code|код/i.test((el.name || '') + ' ' + (el.id || '') + ' ' + (el.placeholder || '') + ' ' + (el.getAttribute('aria-label') || '')));
  if (!input) return {kind: 'interactive'};
  if (input.value) return null;  // already typed in: let the model press the button
  const r = img.getBoundingClientRect();
  return {kind: 'text', input: input.getAttribute('data-wayne'),
          clip: {x: Math.max(0, r.x - 20), y: Math.max(0, r.y - 20), width: r.width + 40, height: r.height + 40}};
}"""


class WebAgent:
    def __init__(self, manager, tasks, base_dir: Path):
        self.m = manager
        self.tasks = tasks
        self.base = Path(base_dir)
        self.allow_file = False  # file:// would expose the server's own files; tests only
        self.notify = None  # async fn(task) -> None, set by build_services (sends the captcha to the owner)

    @property
    def handlers(self):
        return {"web": self.handle_web}

    async def handle_web(self, task: dict[str, Any]) -> str:
        try:
            from playwright.async_api import async_playwright
        except ImportError as e:
            raise PermanentError("В контейнере нет браузера (Playwright). Обновите Wayne с INSTALL_BROWSER=1.") from e
        task = self.tasks.get(task["id"]) or task
        tid = task["id"]
        cp = task.get("checkpoint") or {}
        log: list[str] = list(cp.get("log") or [])
        url = cp.get("url") or ""
        shot = self.base / f"{tid}.png"
        async with async_playwright() as p:
            browser = await p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None,
                                              args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"])
            try:
                page = await browser.new_page(viewport={"width": 1280, "height": 800}, locale="ru-RU")

                async def guard(route):
                    if is_internal(route.request.url):
                        await route.abort()
                    else:
                        await route.continue_()
                await page.route("**/*", guard)
                if url:
                    await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
                answer = None
                while len(log) < MAX_STEPS:
                    elements = await page.evaluate(LIST_JS) if url else []
                    action = cp.get("next")
                    if action:  # approved / rejected action from before the pause
                        cp["next"] = None
                    elif url and (captcha := await page.evaluate(CAPTCHA_JS)):
                        if captcha["kind"] == "interactive":
                            log.append(f"капча на {page.url}: её проходит только человек")
                            answer = (f"🔐 Дошёл до проверки «я не робот» на странице {page.url}. Капчи я не прохожу "
                                      f"и не обхожу. Откройте ссылку сами, пройдите проверку и закончите задачу "
                                      f"вручную (что я уже сделал — ниже), или дайте мне другой сайт.")
                            break
                        asked = sum(1 for x in log if x.startswith("капча: ввёл"))
                        if asked >= 3:
                            answer = f"Капча на {page.url} не принята 3 раза подряд, остановился."
                            break
                        solved = await self._ask_captcha(task, page, captcha, len(log))
                        if solved is None:
                            log.append("капча: владелец не ответил за 10 минут")
                            answer = "Остановился на капче: ответа не было 10 минут. Повторить: /resume_task " + str(tid)
                            break
                        el = next((e for e in elements if str(e["i"]) == str(captcha["input"])), None)
                        await self._do(page, {"action": "type", "text": solved}, el)
                        log.append("капча: ввёл текст, который прислал владелец")
                        self.tasks.update_checkpoint(tid, log=log, url=page.url)
                        continue
                    else:
                        text = (await page.inner_text("body"))[:3500] if url else ""
                        listing = "\n".join(f"[{e['i']}] {e['tag']}{'/' + e['type'] if e['type'] else ''}: {e['text']}"
                                            for e in elements)
                        user = (f"Задача: {task['request']}\n\nСделано шагов: {len(log)}/{MAX_STEPS}\n"
                                + ("\n".join(log[-8:]) + "\n\n" if log else "")
                                + (f"Страница: {page.url}\nЗаголовок: {await page.title()}\n\nТекст:\n{text}\n\n"
                                   f"Элементы:\n{listing}" if url else "Браузер пуст: начни с goto."))
                        raw, _ = await self.m._ask(task, [{"role": "system", "content": SYSTEM},
                                                          {"role": "user", "content": user}],
                                                   competency="reasoning", sensitive=False, allow_claude=False,
                                                   max_tokens=600, min_quality=MIN_QUALITY)
                        try:
                            action = parse_action(raw)
                        except (ValueError, json.JSONDecodeError) as e:
                            log.append(f"(ошибка ответа модели: {e})")
                            continue
                    el = next((e for e in elements if e["i"] == action.get("index")), None)
                    if action.get("_text") is not None:  # resumed action: find the element by its text again
                        el = next((e for e in elements if e["text"] == action["_text"]), el)
                    if action["action"] == "done":
                        answer = str(action.get("answer") or "Готово.")
                        break
                    if action["action"] == "type" and el and el.get("type") == "password":
                        log.append("отказ: поле пароля не заполняю")
                        continue
                    if is_risky(action, el):
                        plain = {k: v for k, v in action.items() if k != "_text"}
                        key = approvals.short_key(f"{page.url}|{json.dumps(plain, ensure_ascii=False, sort_keys=True)}")
                        self.tasks.update_checkpoint(tid, log=log, url=page.url,
                                                     next={**action, "_text": (el or {}).get("text")})
                        if not approvals.ask(self.tasks, task, key, describe(action, el, page.url)):
                            log.append(f"владелец ответил «Нет» на: {describe(action, el, page.url).splitlines()[0]}")
                            self.tasks.update_checkpoint(tid, log=log, next=None)
                            continue
                    try:
                        await self._do(page, action, el)
                        url = page.url
                        log.append(f"{action['action']} {action.get('url') or (el or {}).get('text', '')}"[:160]
                                   + f" → {page.url}"[:120])
                    except Exception as e:  # noqa: BLE001 — tell the model, let it try something else
                        log.append(f"{action['action']} не удалось: {str(e).splitlines()[0][:150]}")
                    self.tasks.update_checkpoint(tid, log=log, url=page.url if url else "", next=None)
                if url:
                    await page.screenshot(path=str(shot))
                    self.tasks.update_checkpoint(tid, screenshot=str(shot))
            finally:
                await browser.close()
        if answer is None:
            answer = f"Остановился после {MAX_STEPS} шагов, задача не завершена."
        return f"{answer}\n\nШаги:\n" + "\n".join(f"{i}. {x}" for i, x in enumerate(log, 1))

    async def _ask_captcha(self, task: dict[str, Any], page, captcha: dict[str, Any], step: int) -> str | None:
        """Send the captcha picture to the owner and wait (page kept open) for the letters they type back."""
        tid = task["id"]
        img = self.base / f"{tid}-captcha-{step}.png"
        img.parent.mkdir(parents=True, exist_ok=True)
        try:
            await page.screenshot(path=str(img), clip=captcha.get("clip"))
        except Exception:  # noqa: BLE001 — a bad clip box: send the whole screen
            await page.screenshot(path=str(img))
        key = f"captcha-{step}"
        question = "Капча на сайте. Ответьте на это сообщение текстом с картинки."
        self.tasks.update_checkpoint(tid, input_request={"key": key, "question": question, "image": str(img),
                                                         "asked_at": time.time()})
        if self.notify:
            t = self.tasks.get(tid)
            t["input_request"] = t["checkpoint"]["input_request"]
            await self.notify(t)
        deadline = time.monotonic() + CAPTCHA_WAIT_S
        while time.monotonic() < deadline:
            cp = (self.tasks.get(tid) or {}).get("checkpoint") or {}
            got = (cp.get("inputs") or {}).get(key)
            if got:
                return got
            if self.tasks.is_cancelled(tid):
                raise asyncio.CancelledError()
            await asyncio.sleep(CAPTCHA_POLL_S)
        self.tasks.update_checkpoint(tid, input_request=None)
        return None

    async def _do(self, page, action: dict[str, Any], el: dict[str, Any] | None) -> None:
        a = action["action"]
        loc = page.locator(f"[data-wayne='{el['i']}']") if el else None
        if a == "goto":
            target = str(action.get("url") or "")
            if target.startswith("file://") and not self.allow_file:
                raise ValueError("локальные файлы сервера открывать нельзя")
            if not target.startswith(("http://", "https://", "file://")):
                target = "https://" + target
            if is_internal(target):
                raise ValueError("внутренние адреса сервера открывать нельзя")
            await page.goto(target, wait_until="domcontentloaded", timeout=30_000)
        elif a == "click":
            if loc is None:
                raise ValueError("нет такого элемента")
            await loc.click(timeout=10_000)
        elif a == "type":
            if loc is None:
                raise ValueError("нет такого элемента")
            await loc.fill(str(action.get("text") or "")[:2000], timeout=10_000)
            if action.get("enter"):
                await loc.press("Enter")
        elif a == "press":
            await page.keyboard.press(str(action.get("key") or "Enter"))
        elif a == "scroll":
            await page.mouse.wheel(0, 700)
        elif a == "back":
            await page.go_back(timeout=20_000)
        await page.wait_for_load_state("domcontentloaded", timeout=20_000)
        await page.wait_for_timeout(800)
