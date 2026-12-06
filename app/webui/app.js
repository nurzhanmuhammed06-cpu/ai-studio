"use strict";
// KARA web app: chat, tasks, live monitoring of machines and models, settings. No build step, no libraries.
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
// a JavaScript error here goes to KARA's bug control (at most 5 per page load)
let errSent = 0;
function reportError(message, stack) {
  if (errSent++ >= 5 || !message) return;
  fetch("/api/client-error", { method: "POST", headers: { "Content-Type": "application/json", "X-Bruce": "1" }, credentials: "same-origin",
    body: JSON.stringify({ message: String(message).slice(0, 1000), stack: String(stack || "").slice(0, 3000), where: (typeof S !== "undefined" && S.view) || "" }) }).catch(() => {});
}
window.addEventListener("error", (e) => reportError(e.message, e.error?.stack));
window.addEventListener("unhandledrejection", (e) => { const r = e.reason; if (r?.message === "login") return; reportError(r?.message || String(r), r?.stack); });
// no emoji in the web app (the owner, 06.12.2026): texts from the server (task results, statuses) lose them too
const EMOJI = /[\u{1F000}-\u{1FAFF}\u{2600}-\u{2712}\u{2714}\u{2716}\u{2718}-\u{27A3}\u{27A5}-\u{27BF}\u{2300}-\u{23FF}\u{2B00}-\u{2BFF}\u{FE0F}\u{200D}]\s?/gu;
const noEmoji = (s) => String(s ?? "").replace(EMOJI, "");
// the assistant's name chosen by the owner (Настройки → «Имя»): every «KARA» the page shows becomes it
let NAME = "KARA";
const named = (s) => (NAME === "KARA" ? s : s.replace(/KARA/g, NAME));
function renameNode(n) {
  if (NAME === "KARA") return;
  if (n.nodeType === 3) { if (n.nodeValue.includes("KARA") && !n.parentElement?.closest("textarea,script,style,.msg.user")) n.nodeValue = named(n.nodeValue); return; }
  if (n.nodeType !== 1) return;
  for (const a of ["placeholder", "title", "alt"]) { const v = n.getAttribute?.(a); if (v && v.includes("KARA")) n.setAttribute(a, named(v)); }
  const w = document.createTreeWalker(n, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
  for (let x = w.nextNode(); x; x = w.nextNode()) if (x !== n) renameNode(x);
}
const nameObserver = new MutationObserver((ms) => { for (const m of ms) { if (m.type === "characterData") renameNode(m.target); else m.addedNodes.forEach(renameNode); } });
function applyName(n) {
  n = String(n || "KARA").trim() || "KARA";
  if (n === NAME) return;
  if (NAME !== "KARA") { location.reload(); return; }  // a second rename: start from the original page
  NAME = n; document.title = named(document.title); renameNode(document.body);
  nameObserver.observe(document.body, { childList: true, subtree: true, characterData: true });
}
const esc = (s) => noEmoji(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const S = { view: "chat", conv: null, convs: [], commands: [], lastEvent: 0, lastCall: 0, tasks: {}, attached: [],
  taskFilter: "active", callsModel: null, palIdx: 0, busy: false, feedTimer: null, online: false, settings: null };

const KIND = { chat: "Чат", plan: "План", step: "Шаг", synthesize: "Итог", deep: "Большой проект", project: "Проект",
  project_edit: "Правка проекта", code: "Код", web: "Браузер", video: "Ролик", edit: "Монтаж", unity: "Unity",
  blender: "Blender", image: "GIMP", gen: "Картинка", music: "Музыка", desktop: "Экран", remote: "PowerShell",
  trailer: "Трейлер", upgrade: "Самоулучшение", milestone: "Этап", improve: "Улучшение", setenv: "Ключ",
  agent_host: "Сервер", agent_gpu: "Видеокарта", fix: "Исправление" };
const STATUS = { pending: "в очереди", running: "работает", waiting: "ждёт", paused: "пауза", completed: "готово",
  failed: "ошибка", cancelled: "отменено", deferred: "отложено" };
const ACTIVE = ["pending", "running", "waiting", "paused"];
const STAGE = { sync: "свежий код с GitHub", propose: "выбираю, что улучшить", prepare: "готовлю копию кода",
  code: "агент пишет код", exam: "экзамен: все тесты", review: "ревью правки", deploy: "выкатка", canary: "наблюдение" };

// ---------- api ----------
async function api(path, opts = {}) {
  const o = { method: opts.method || "GET", headers: {}, credentials: "same-origin" };
  if (opts.body !== undefined) {
    if (opts.body instanceof FormData) o.body = opts.body;
    else { o.body = JSON.stringify(opts.body); o.headers["Content-Type"] = "application/json"; }
  }
  if (o.method !== "GET") o.headers["X-Bruce"] = "1";
  const r = await fetch(path, o);
  if (r.status === 401 && path !== "/api/login") { showLogin(); throw new Error("login"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}
function toast(t) { const el = $("#toast"); el.textContent = noEmoji(t); el.classList.remove("hidden"); clearTimeout(el._t); el._t = setTimeout(() => el.classList.add("hidden"), 3000); }
const fileUrl = (p, dl) => "/api/file?path=" + encodeURIComponent(p) + (dl ? "&dl=1" : "");
const ago = (t) => { if (!t) return "—"; const s = Date.now() / 1000 - t; if (s < 60) return "только что"; if (s < 3600) return Math.floor(s / 60) + " мин назад"; if (s < 86400) return Math.floor(s / 3600) + " ч назад"; return new Date(t * 1000).toLocaleDateString("ru"); };
const hhmm = (t) => new Date(t * 1000).toLocaleTimeString("ru", { hour: "2-digit", minute: "2-digit" });
const ms = (v) => v >= 1000 ? (v / 1000).toFixed(1) + " с" : (v || 0) + " мс";
const base = (p) => String(p).split(/[\\/]/).pop();

// ---------- markdown (safe: everything is escaped first) ----------
function md(src) {
  const blocks = [];
  let s = String(src || "").replace(/```(\w*)\n?([\s\S]*?)```/g, (_, lang, code) => { blocks.push(code.replace(/\n$/, "")); return `\u0000${blocks.length - 1}\u0000`; });
  s = esc(s);
  s = s.replace(/`([^`\n]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>")
    .replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,!?:]|$)/g, "$1<i>$2</i>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
    .replace(/(^|[\s>])(https?:\/\/[^\s<]+[^\s<.,!?)])/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>');
  const out = []; let list = null;
  for (const line of s.split("\n")) {
    const h = line.match(/^(#{1,4})\s+(.*)/), ul = line.match(/^\s*[-•*]\s+(.*)/), ol = line.match(/^\s*\d+[.)]\s+(.*)/);
    if ((ul || ol) && !line.includes("\u0000")) {
      const tag = ul ? "ul" : "ol";
      if (list !== tag) { if (list) out.push(`</${list}>`); out.push(`<${tag}>`); list = tag; }
      out.push(`<li>${(ul || ol)[1]}</li>`); continue;
    }
    if (list) { out.push(`</${list}>`); list = null; }
    if (h) out.push(`<h${Math.min(4, h[1].length + 2)}>${h[2]}</h${Math.min(4, h[1].length + 2)}>`);
    else if (line.trim() === "") out.push("");
    else if (/^\u0000\d+\u0000$/.test(line.trim())) out.push(line.trim());
    else out.push(line + "<br>");
  }
  if (list) out.push(`</${list}>`);
  let html = out.join("\n").replace(/(<br>\n?)+$/, "").replace(/\n{2,}/g, "</p><p>");
  html = ("<p>" + html + "</p>").replace(/<p>\s*<\/p>/g, "");
  return html.replace(/\u0000(\d+)\u0000/g, (_, i) => `</p><pre><button class="copy">копировать</button><code>${esc(blocks[+i])}</code></pre><p>`).replace(/<p>\s*<\/p>/g, "");
}
document.addEventListener("click", (e) => {
  if (e.target.classList.contains("copy")) {
    navigator.clipboard?.writeText(e.target.nextElementSibling.textContent).then(() => { e.target.textContent = "скопировано"; setTimeout(() => (e.target.textContent = "копировать"), 1500); });
  }
});

// ---------- auth ----------
function showLogin() { $("#app").classList.add("hidden"); $("#login").classList.remove("hidden"); stopFeed(); setTimeout(() => $("#password").focus(), 50); }
$("#loginForm").addEventListener("submit", async (e) => {
  e.preventDefault(); $("#loginErr").textContent = "";
  try { await api("/api/login", { method: "POST", body: { password: $("#password").value } }); $("#password").value = ""; boot(); }
  catch (err) { $("#loginErr").textContent = err.message; }
});

async function boot() {
  try { const me = await api("/api/me"); S.commands = me.commands; applyName(me.name); } catch { return; }
  $("#login").classList.add("hidden"); $("#app").classList.remove("hidden");
  buildChips();
  await loadLook();
  await loadConvs();
  const saved = +(localStorageGet("bruce.conv") || 0);
  if (saved && S.convs.some((c) => c.id === saved)) openConv(saved); else if (S.convs[0]) openConv(S.convs[0].id); else renderEmpty();
  go(localStorageGet("bruce.view") || "chat");
  startFeed();
  try { const tzName = Intl.DateTimeFormat().resolvedOptions().timeZone; if (tzName) api("/api/settings", { method: "POST", body: { key: "owner_tz", value: tzName } }).catch(() => {}); } catch { /* old browser */ }
}
function localStorageGet(k) { try { return localStorage.getItem(k); } catch { return null; } }
function localStorageSet(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } }
// the owner's own look (Detroit-style theme «KARA»): background and KARA's face, kept on his server (data/look)
const lookUrl = (k) => (S.look?.[k] ? `/api/look/${k}?v=${S.look[k]}` : "");
function avatarImg() { const a = lookUrl("avatar"); return `<img src="${a || "/static/icon.svg"}" alt="" class="${a ? "av own" : "av"}">`; }
async function loadLook() { try { S.look = await api("/api/look"); } catch { S.look = {}; } applyLook(); }
function look2() { return { show: +(localStorageGet("kara.bgShow") ?? 70), glass: +(localStorageGet("kara.glass") ?? 45) }; }
function applyLook() {
  const bg = lookUrl("bg"), root = document.documentElement, l = look2();
  root.style.setProperty("--bg-dim", String((1 - l.show / 100) * 0.85));      // 0 = the picture as is
  root.style.setProperty("--glass", String(0.92 - l.glass / 100 * 0.6));      // panel opacity 0.92 … 0.32
  if (bg) root.style.setProperty("--user-bg", `url("${bg}")`); else root.style.removeProperty("--user-bg");
  root.classList.toggle("has-bg", !!bg);
  const av = lookUrl("avatar");
  $$(".brand-icon").forEach((i) => { i.src = av || "/static/icon.svg"; i.classList.toggle("own", !!av); });
}
function shrinkImage(file, max) {  // a data URL small enough for localStorage
  return new Promise((resolve, reject) => {
    const img = new Image(), url = URL.createObjectURL(file);
    img.onload = () => {
      const k = Math.min(1, max / Math.max(img.width, img.height)), c = document.createElement("canvas");
      c.width = Math.round(img.width * k); c.height = Math.round(img.height * k);
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height); URL.revokeObjectURL(url);
      resolve(c.toDataURL("image/jpeg", 0.85));
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("не картинка")); };
    img.src = url;
  });
}
function setLed(state, title) {
  const led = $("#karaLed"); if (!led) return;
  led.dataset.state = state; led.title = title;
}

// ---------- navigation ----------
const TITLES = { home: "Сводка", files: "Файлы", chat: "Чат", tasks: "Задачи", plan: "План", monitor: "Монитор", live: "Работа моделей", models: "Модели", limits: "Лимиты", mega: "Мега-проекты", requests: "Просьбы KARA", desktops: "Экраны машин", settings: "Настройки" };
function go(view) {
  S.view = view; localStorageSet("bruce.view", view);
  $$(".view").forEach((v) => v.classList.toggle("hidden", v.id !== "view-" + view));
  $$("[data-view]").forEach((a) => a.classList.toggle("active", a.dataset.view === view));
  $("#title").textContent = noEmoji(view === "chat" ? (S.convs.find((c) => c.id === S.conv)?.title || "Чат") : TITLES[view]);
  closeMenu(); refreshView();
}
$$("[data-view]").forEach((a) => a.addEventListener("click", () => go(a.dataset.view)));
$("#menuBtn").addEventListener("click", () => { $("#sidebar").classList.add("open"); $("#scrim").classList.add("open"); });
$("#scrim").addEventListener("click", closeMenu);
function closeMenu() { $("#sidebar").classList.remove("open"); $("#scrim").classList.remove("open"); }
function refreshView() {
  ({ home: loadHome, files: loadFiles, chat: () => S.conv && loadMessages(), tasks: loadTasks, plan: loadPlan, monitor: loadMonitor, live: loadLive, models: loadModels, limits: loadLimits, rating: loadRating, mega: loadMega, requests: loadRequests, desktops: loadDesktops, settings: loadSettings })[S.view]?.();
}

// ---------- «Сводка»: everything important on one screen ----------
async function loadHome() {
  const d = await api("/api/home");
  const stat = (v, l, cls) => `<div class="stat ${cls || ""}"><div class="v">${v}</div><div class="l">${l}</div></div>`;
  const w = d.work;
  $("#homeStats").innerHTML = stat(d.running.length + (d.queued ? ` <small>+${d.queued}</small>` : ""), "в работе (+ в очереди)")
    + stat(d.today.done + (d.today.failed ? ` <small class="bad">/ ${d.today.failed}</small>` : ""), "готово за сутки (/ ошибок)")
    + stat(d.free_left, "бесплатных запросов осталось")
    + stat(w ? `${w.limit}` : "—", w ? `задач одновременно · ${esc(w.mode_name)}` : "")
    + (d.approvals || d.requests ? stat(d.approvals + d.requests, "ждут вашего ответа", "warn") : "")
    + (d.stability != null ? stat(d.stability + "%", "стабильность за сутки") : "");
  $("#homeActions").innerHTML = [["chat", "Новый чат"], ["files", `Файлы (${d.files})`], ["mega", "Мега-проект"], ["plan", "План улучшений"], ["limits", "Лимиты"], ["settings", "Режим работы"]]
    .map(([v, l]) => `<button class="btn small" data-go="${v}">${l}</button>`).join("") + (d.approvals || d.requests ? `<button class="btn small primary" data-go="${d.requests ? "requests" : "monitor"}">Ответить</button>` : "");
  $("#homeRunning").innerHTML = d.running.map((t) => `<div class="row-item" data-open-task="${t.id}"><div class="top"><span class="pill">#${t.id}</span><span class="pill">${KIND[t.kind] || esc(t.kind)}</span><b>${esc(t.goal || "")}</b></div>${t.last_step ? `<div class="small muted">${esc(t.last_step.text)} · ${ago(t.last_step.at)}</div>` : ""}${modelLine(t)}</div>`).join("") || '<div class="muted small">Сейчас ничего не выполняется.</div>';
  $("#homeRecent").innerHTML = d.recent.map((t) => `<div class="row-item" data-open-task="${t.id}"><div class="top"><span class="dot ${t.status === "completed" ? "on" : "bad"}"></span><span class="pill">${KIND[t.kind] || esc(t.kind)}</span><span>${esc(t.goal)}</span><span class="muted small" style="margin-left:auto">${ago(t.at)}</span></div></div>`).join("") || '<div class="muted small">Пока пусто.</div>';
  $("#homeNext").innerHTML = (d.upgrade.enabled ? "" : '<div class="muted">Самоулучшение выключено.</div>') + (d.upgrade.next.map((x, i) => `<div>${i + 1}. ${esc(x)}</div>`).join("") || '<div class="muted">План пуст.</div>');
}
$("#homeActions").addEventListener("click", (e) => { const v = e.target.dataset.go; if (!v) return; if (v === "chat") $("#newChat").click(); else go(v); });

// ---------- «Файлы»: every result in one place ----------
async function loadFiles() {
  const ft = $("#fileFilter .on")?.dataset.ft || "", q = $("#fileSearch").value.trim();
  const d = await api("/api/files?type=" + ft + (q ? "&q=" + encodeURIComponent(q) : ""));
  const size = (n) => n >= 1048576 ? (n / 1048576).toFixed(1) + " МБ" : Math.max(1, Math.round(n / 1024)) + " КБ";
  const prev = (f) => f.type === "image" ? `<img loading="lazy" src="${fileUrl(f.path)}" alt="">`
    : f.type === "video" ? `<video preload="none" controls src="${fileUrl(f.path)}"></video>`
    : f.type === "audio" ? `<audio preload="none" controls src="${fileUrl(f.path)}"></audio>`
    : `<div class="fext">${esc((f.name.split(".").pop() || "").toUpperCase())}</div>`;
  $("#fileList").innerHTML = d.files.map((f) => `<div class="fcard">${prev(f)}<div class="fb"><b title="${esc(f.name)}">${esc(f.name)}</b>
    <div class="muted small">${esc(f.goal)}</div><div class="row small" style="gap:8px;margin-top:4px"><a href="${fileUrl(f.path, 1)}">Скачать</a><a data-open-task="${f.task_id}">задача #${f.task_id}</a><span class="muted">${size(f.size)} · ${ago(f.at)}</span></div></div></div>`).join("")
    || '<div class="muted">Пока нет файлов: здесь появятся видео, картинки, музыка и архивы, которые сделает KARA.</div>';
}
$("#fileFilter").addEventListener("click", (e) => { const b = e.target.closest("[data-ft]"); if (!b) return; $$("#fileFilter button").forEach((x) => x.classList.toggle("on", x === b)); loadFiles(); });
let fileSearchT = 0;
$("#fileSearch").addEventListener("input", () => { clearTimeout(fileSearchT); fileSearchT = setTimeout(loadFiles, 300); });

// ---------- conversations ----------
async function loadConvs() {
  const q = ($("#convSearch")?.value || "").trim();
  S.convs = await api("/api/convs" + (q ? "?q=" + encodeURIComponent(q) : ""));
  $("#convs").innerHTML = S.convs.map((c) => `<div class="conv ${c.id === S.conv ? "active" : ""}" data-id="${c.id}"><span class="t">${esc(c.title)}</span><button class="x" data-del="${c.id}" title="Удалить">✕</button></div>`).join("") || `<div class="muted small" style="padding:8px">${$("#convSearch")?.value.trim() ? "Ничего не нашлось" : "Пока нет чатов"}</div>`;
}
let convSearchT = 0;
$("#convSearch")?.addEventListener("input", () => { clearTimeout(convSearchT); convSearchT = setTimeout(loadConvs, 300); });
$("#convs").addEventListener("click", async (e) => {
  const del = e.target.dataset.del;
  if (del) { e.stopPropagation(); if (!confirm("Удалить этот чат? Задачи останутся.")) return; await api("/api/convs/" + del, { method: "DELETE" }); if (+del === S.conv) S.conv = null; await loadConvs(); S.conv ? openConv(S.conv) : (S.convs[0] ? openConv(S.convs[0].id) : renderEmpty()); return; }
  const c = e.target.closest(".conv"); if (c) { openConv(+c.dataset.id); go("chat"); }
});
$("#newChat").addEventListener("click", () => { S.conv = null; localStorageSet("bruce.conv", ""); renderEmpty(); loadConvs(); go("chat"); $("#input").focus(); });
function openConv(id) { S.conv = id; localStorageSet("bruce.conv", id); $$(".conv").forEach((c) => c.classList.toggle("active", +c.dataset.id === id)); loadMessages(true); if (S.view === "chat") $("#title").textContent = S.convs.find((c) => c.id === id)?.title || "Чат"; }

const SUGGEST = [
  ["Сделай игру", "/deep сделай 2D-платформер в браузере: персонаж, монеты, 3 уровня"],
  ["Ответь как ChatGPT", "Объясни простыми словами, как работают нейросети"],
  ["Смонтируй ролик", "/edit сделай динамичный ролик для TikTok из загруженных видео, субтитры и музыка"],
  ["Работа в браузере", "/web найди 3 свежие новости про ИИ и кратко перескажи"],
  ["Картинка", "/gen уютная кофейня в дождливом Токио, неон, вечер"],
  ["Экран ноутбука", "/pc на ноутбуке открой блокнот и напиши привет"],
];
function renderEmpty() {
  $("#messages").innerHTML = `<div class="empty-chat"><img src="/static/icon.svg" alt=""><h2>Чем займёмся?</h2><p class="muted">Пишите как в ChatGPT или Claude. KARA сама поймёт, ответить словами или запустить работу: игру, сайт, ролик, монтаж, задачу на компьютере.</p><div class="suggest">${SUGGEST.map(([t, q]) => `<button data-q="${esc(q)}"><b>${esc(t)}</b><span>${esc(q)}</span></button>`).join("")}</div></div>`;
}
$("#messages").addEventListener("click", (e) => { const b = e.target.closest("[data-q]"); if (b) { $("#input").value = b.dataset.q; autosize(); $("#input").focus(); } });

// ---------- chat ----------
let msgReq = 0;
async function loadMessages(scroll) {
  if (!S.conv) return renderEmpty();
  const my = ++msgReq;
  const data = await api(`/api/convs/${S.conv}/messages`);
  if (my !== msgReq) return;
  Object.assign(S.tasks, data.tasks);
  S.convLive = Object.values(data.tasks).some((t) => ACTIVE.includes(t.status));
  const box = $("#messages");
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 50;
  if (!data.messages.length) return renderEmpty();
  box.innerHTML = data.messages.map(renderMsg).join("");
  if (scroll || nearBottom) box.scrollTop = box.scrollHeight;
}
function renderMsg(m) {
  const files = m.files?.length ? `<div class="files">${m.files.map((f) => `<a class="file-chip" href="${fileUrl(f)}" target="_blank">${esc(base(f))}</a>`).join("")}</div>` : "";
  if (m.role === "user") return `<div class="msg user">${esc(m.text)}${files}</div>`;
  const t = m.task_id ? S.tasks[m.task_id] : null;
  let body = m.text ? `<div class="md">${md(m.text)}</div>` : "";
  if (t && t.kind === "chat") {   // a chat answer: the task's result is the message itself
    body = t.status === "completed" ? `<div class="md">${md(String(t.result || "").replace(/\n+— [^\n]+$/, ""))}</div>`
      : ["failed", "cancelled"].includes(t.status) ? `<div class="md" style="color:var(--bad)">${esc(t.error || STATUS[t.status])}</div>`
        : `<div class="typing"><i></i><i></i><i></i></div>${t.deferred_reason ? `<div class="muted small">${esc(t.deferred_reason)}</div>` : ""}`;
    return `<div class="msg bruce"><div class="who">${avatarImg()}KARA${t.model ? " · " + esc(t.model) : ""}</div><div class="bubble">${body}${askBox(t)}</div></div>`;
  }
  return `<div class="msg bruce"><div class="who">${avatarImg()}KARA</div>${body || files ? `<div class="bubble">${body}${files}</div>` : ""}${t ? taskCard(t) : ""}</div>`;
}
function pill(st, t) {  // «ждёт вас» only when KARA really needs the owner; a parent waiting for its sub-task is not an error
  let label = STATUS[st] || st;
  if (st === "waiting" && t) label = t.approval || t.input_request ? "ждёт вас" : t.waiting_on?.length ? "ждёт подзадачу #" + t.waiting_on.join(", #") : "ждёт";
  return `<span class="pill ${st}">${label}</span>`;
}
function taskCard(t) {
  const live = ACTIVE.includes(t.status);
  const res = t.status === "completed" && t.result ? `<div class="result md">${md(t.result.length > 3000 ? t.result.slice(0, 3000) + "\n…" : t.result)}</div>`
    : t.status === "failed" ? `<div class="result" style="color:var(--bad)">${esc(t.error || "")}</div>` : "";
  return `<div class="tcard" data-task="${t.id}"><div class="head"><span class="pill">#${t.id}</span><span class="pill">${KIND[t.kind] || t.kind}</span><span class="goal">${esc(t.goal || "")}</span>${pill(t.status, t)}</div>
    ${t.deferred_reason && live ? `<div class="muted small" style="margin-top:6px">${esc(t.deferred_reason)}</div>` : ""}
    ${live && t.last_step ? `<div class="small step" style="margin-top:6px">▶ ${esc(t.last_step.text)} <span class="muted">· ${ago(t.last_step.at)}</span></div>` : ""}
    ${live && t.stage ? `<div class="muted small">этап: ${esc(STAGE[t.stage] || t.stage)}</div>` : ""}
    ${modelLine(t)}
    ${askBox(t)}${res}${mediaBox(t.media)}
    ${live ? '<div class="progress-bar"><i></i></div>' : ""}
    <div style="margin-top:8px;display:flex;gap:8px;align-items:center"><a data-open-task="${t.id}">Подробнее и ход работы</a>${live ? `<a data-cancel="${t.id}" style="color:var(--bad);margin-left:auto">Отменить</a>` : ""}${rateBox(t)}</div></div>`;
}
function modelLine(t) {  // which model or agent works on the task now (or did it)
  const now = t.models_now || [], used = (t.models_used || []).filter((m) => !now.includes(m));
  if (now.length) return `<div class="small models" style="margin-top:4px">Модель: <b>${now.map(esc).join(", ")}</b>${used.length ? ` <span class="muted">· до этого: ${used.slice(0, 3).map(esc).join(", ")}</span>` : ""}</div>`;
  if (used.length) return `<div class="muted small models" style="margin-top:4px">${ACTIVE.includes(t.status) ? "Модели" : "Сделали"}: ${used.slice(0, 4).map(esc).join(", ")}</div>`;
  return "";
}
function rateBox(t) {
  if (t.status !== "completed" || ["chat", "step", "reflect"].includes(t.kind)) return "";
  const r = t.rating;
  return `<span class="rate" style="margin-left:auto"><button class="icon-btn ${r === true ? "on" : ""}" data-rate="${t.id}" data-good="1" title="Понравилось">Хорошо</button><button class="icon-btn ${r === false ? "on" : ""}" data-rate="${t.id}" data-good="0" title="Не то">Не то</button></span>`;
}
function askBox(t) {
  if (t.approval) return `<div class="ask">${esc(t.approval.question)}<div class="row"><button class="btn small primary" data-approve="${t.id}" data-key="${esc(t.approval.key)}" data-yes="1">Да</button><button class="btn small" data-approve="${t.id}" data-key="${esc(t.approval.key)}" data-yes="0">Нет</button></div></div>`;
  if (t.input_request) return `<div class="ask">${esc(t.input_request.question)}<form class="row" data-answer="${t.id}"><input placeholder="Ваш ответ"><button class="btn small primary">Отправить</button></form></div>`;
  return "";
}
function mediaBox(media) {
  if (!media?.length) return "";
  return `<div class="media">${media.map((p) => {
    const ext = p.split(".").pop().toLowerCase(), u = fileUrl(p);
    if (["png", "jpg", "jpeg", "gif", "webp"].includes(ext)) return `<a href="${u}" target="_blank"><img src="${u}" loading="lazy" alt=""></a>`;
    if (["mp4", "webm", "mov"].includes(ext)) return `<video src="${u}" controls preload="metadata" playsinline></video>`;
    if (["mp3", "wav", "ogg", "m4a"].includes(ext)) return `<audio src="${u}" controls preload="none"></audio>`;
    return `<a class="file-chip" href="${fileUrl(p, 1)}">${esc(base(p))}</a>`;
  }).join("")}</div>`;
}
document.addEventListener("click", async (e) => {
  const a = e.target.closest("[data-approve]");
  if (a) { a.disabled = true; try { await api(`/api/tasks/${a.dataset.approve}/approve`, { method: "POST", body: { key: a.dataset.key, yes: a.dataset.yes === "1" } }); toast(a.dataset.yes === "1" ? "Разрешено" : "Отказано"); } catch (err) { toast(err.message); } refreshView(); return; }
  const rt = e.target.closest("[data-rate]");
  if (rt) {
    const good = rt.dataset.good === "1";
    const note = good ? "" : (prompt("Что не так? (можно оставить пустым)") || "");
    await api(`/api/tasks/${rt.dataset.rate}/rate`, { method: "POST", body: { good, note } });
    toast(good ? "Спасибо!" : "Учту при ежедневном разборе"); refreshView();
    if (!$("#modal").classList.contains("hidden") && rt.closest("#modal")) openTask(+rt.dataset.rate);
    return;
  }
  if (e.target.closest("#notifyBtn")) { askNotify(); return; }
  const hb = e.target.closest("[data-hint]");
  if (hb) {
    const text = prompt("Подсказка для задачи (дойдёт до следующих шагов моделей и агентов):") || "";
    if (!text.trim()) return;
    await api(`/api/tasks/${hb.dataset.hint}/hint`, { method: "POST", body: { text } });
    toast("Подсказка передана"); return;
  }
  const rr = e.target.closest("[data-retry]");
  if (rr) {
    let note = "";
    if (rr.dataset.other) { note = prompt("Что сделать иначе?") || ""; if (!note.trim()) return; }
    const r = await api(`/api/tasks/${rr.dataset.retry}/retry`, { method: "POST", body: { note } });
    toast(`Новая задача #${r.id}`); openTask(r.id); return;
  }
  const c = e.target.closest("[data-cancel]");
  if (c) { if (!confirm(`Отменить задачу #${c.dataset.cancel}?`)) return; await api(`/api/tasks/${c.dataset.cancel}/cancel`, { method: "POST" }); toast("Отменено"); refreshView(); return; }
  const o = e.target.closest("[data-open-task]");
  if (o) { openTask(+o.dataset.openTask); return; }
  const call = e.target.closest("[data-call]");
  if (call) { openCall(+call.dataset.call); return; }
  const img = e.target.closest("img[data-zoom]");
  if (img) { modal(`<img src="${img.src}" style="width:100%;border-radius:12px">`); }
});
document.addEventListener("submit", async (e) => {
  const f = e.target.closest("[data-answer]"); if (!f) return;
  e.preventDefault(); const v = $("input", f).value.trim(); if (!v) return;
  await api(`/api/tasks/${f.dataset.answer}/answer`, { method: "POST", body: { text: v } }); toast("Передал задаче"); refreshView();
});

// composer
const input = $("#input");
function autosize() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, window.innerHeight * 0.4) + "px"; palette(); }
input.addEventListener("input", autosize);
input.addEventListener("keydown", (e) => {
  const pal = $("#palette");
  if (!pal.classList.contains("hidden")) {
    const items = $$("div", pal);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); S.palIdx = (S.palIdx + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length; items.forEach((d, i) => d.classList.toggle("sel", i === S.palIdx)); return; }
    // a command typed in full + Enter: send it (do not just pick it again)
    if (e.key === "Enter" && !e.shiftKey && S.commands.some(([c]) => "/" + c === input.value.trim().toLowerCase())) { pal.classList.add("hidden"); e.preventDefault(); send(); return; }
    if ((e.key === "Enter" || e.key === "Tab") && items[S.palIdx]) { e.preventDefault(); pickCommand(items[S.palIdx].dataset.cmd); return; }
    if (e.key === "Escape") { pal.classList.add("hidden"); return; }
  }
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && window.matchMedia("(min-width: 861px)").matches) { e.preventDefault(); send(); }
});
function palette() {
  const v = input.value, pal = $("#palette");
  const m = v.match(/^\/(\S*)$/);
  if (!m) { pal.classList.add("hidden"); return; }
  const items = S.commands.filter(([c, d]) => c.startsWith(m[1].toLowerCase()) || d.toLowerCase().includes(m[1].toLowerCase()));
  if (!items.length) { pal.classList.add("hidden"); return; }
  S.palIdx = 0;
  pal.innerHTML = items.map(([c, d], i) => `<div data-cmd="${c}" class="${i ? "" : "sel"}"><b>/${c}</b><span>${esc(d)}</span></div>`).join("");
  pal.classList.remove("hidden");
}
$("#palette").addEventListener("click", (e) => { const d = e.target.closest("[data-cmd]"); if (d) pickCommand(d.dataset.cmd); });
function pickCommand(c) { input.value = "/" + c + " "; $("#palette").classList.add("hidden"); input.focus(); autosize(); }
const MODES = [["Чат", ""], ["Большой проект", "/deep "], ["Код", "/code "], ["Браузер", "/web "], ["Монтаж", "/edit "], ["Картинка", "/gen "], ["Unity", "/unity "], ["Экран", "/pc "], ["Самоулучшение", "/upgrade now "]];
function buildChips() {
  $("#modeChips").innerHTML = MODES.map(([l, p]) => `<button data-prefix="${p}">${l}</button>`).join("");
  $("#modeChips").addEventListener("click", (e) => {
    const b = e.target.closest("[data-prefix]"); if (!b) return;
    const text = input.value.replace(/^\/\S+\s*/, "");
    input.value = b.dataset.prefix + text; input.focus(); autosize();
    $$("#modeChips button").forEach((x) => x.classList.toggle("on", x === b && b.dataset.prefix));
  });
}
$("#composer").addEventListener("submit", (e) => { e.preventDefault(); send(); });
$("#fileInput").addEventListener("change", async (e) => {
  const files = [...e.target.files]; e.target.value = ""; if (!files.length) return;
  if (!S.conv) await ensureConv("Файлы");
  const fd = new FormData(); fd.append("conv", S.conv); files.forEach((f) => fd.append("file", f, f.name));
  toast("Загружаю " + files.length + " файл(ов)…");
  try { const r = await api("/api/upload", { method: "POST", body: fd }); S.attached.push(...r.files); renderAttached(); toast("Загружено"); }
  catch (err) { toast("Не загрузилось: " + err.message); }
});
function renderAttached() { $("#attached").innerHTML = S.attached.map((f, i) => `<span class="file-chip">${esc(base(f))} <a data-unattach="${i}">✕</a></span>`).join(""); }
$("#attached").addEventListener("click", (e) => { const i = e.target.dataset.unattach; if (i !== undefined) { S.attached.splice(+i, 1); renderAttached(); } });
async function ensureConv(title) { const r = await api("/api/convs", { method: "POST", body: { title } }); S.conv = r.id; localStorageSet("bruce.conv", r.id); await loadConvs(); }
async function send() {
  const text = input.value.trim(); if ((!text && !S.attached.length) || S.busy) return;
  S.busy = true; $("#sendBtn").disabled = true;
  try {
    if (!S.conv) await ensureConv("Новый чат");
    const box = $("#messages"); if ($(".empty-chat", box)) box.innerHTML = "";
    box.insertAdjacentHTML("beforeend", `<div class="msg user">${esc(text)}</div><div class="msg bruce"><div class="bubble"><div class="typing"><i></i><i></i><i></i></div></div></div>`);
    box.scrollTop = box.scrollHeight;
    input.value = ""; autosize();
    await api(`/api/convs/${S.conv}/send`, { method: "POST", body: { text, files: S.attached } });
    S.attached = []; renderAttached(); $$("#modeChips button").forEach((x) => x.classList.remove("on"));
    await loadMessages(true); await loadConvs(); $("#title").textContent = S.convs.find((c) => c.id === S.conv)?.title || "Чат";
  } catch (err) { toast(err.message); input.value = text; }
  finally { S.busy = false; $("#sendBtn").disabled = false; }
}

// ---------- task detail ----------
async function openTask(id) {
  const t = await api("/api/tasks/" + id);
  const ev = t.events.map((e) => `<div><span class="tm">${hhmm(e.at)}</span><span class="ev muted">${esc(e.event)}</span><span>${esc(e.detail || "")}</span></div>`).join("");
  const kids = t.children.length ? `<h4>Подзадачи</h4><div class="list">${t.children.map((c) => `<div class="row-item" data-open-task="${c.id}"><div class="top"><span class="pill">#${c.id}</span><span class="g">${esc(c.goal)}</span>${pill(c.status)}</div></div>`).join("")}</div>` : "";
  const calls = t.calls.length ? `<h4>Вызовы моделей</h4><div class="list">${t.calls.map(callRow).join("")}</div>` : "";
  modal(`<h3>#${t.id} · ${esc(t.goal)}</h3><div>${pill(t.status, t)} <span class="pill">${KIND[t.kind] || t.kind}</span> <span class="pill">${t.priority_name}</span>${t.model ? ` <span class="pill">${esc(t.model)}</span>` : ""}</div>
    ${askBox(t)}${rateBox(t) ? `<p class="rate-row">Как вам результат? ${rateBox(t)}</p>` : ""}
    <div class="kv"><span>Создана</span><span>${new Date(t.created_at * 1000).toLocaleString("ru")}</span><span>Обновлена</span><span>${ago(t.updated_at)}</span><span>Попыток</span><span>${t.attempts}</span>${t.parent_id ? `<span>Родитель</span><span><a data-open-task="${t.parent_id}">#${t.parent_id}</a></span>` : ""}</div>
    <h4>Запрос</h4><pre class="block">${esc(t.request)}</pre>
    ${t.result ? `<h4>Результат</h4><div class="md card">${md(t.result)}</div>` : ""}${t.error ? `<h4>Ошибка</h4><pre class="block" style="color:var(--bad)">${esc(t.error)}</pre>` : ""}
    ${mediaBox(t.media)}
    <h4>Ход работы</h4><div class="timeline">${ev || '<span class="muted">пусто</span>'}</div>${kids}${calls}
    ${ACTIVE.includes(t.status) ? `<p style="display:flex;gap:8px"><button class="btn" data-hint="${t.id}">Подсказать</button><button class="btn danger" data-cancel="${t.id}">Отменить задачу</button></p>` : ""}
    ${["completed", "failed", "cancelled"].includes(t.status) && !["step", "reflect"].includes(t.kind) ? `<p style="display:flex;gap:8px"><button class="btn small" data-retry="${t.id}">Повторить</button><button class="btn small" data-retry="${t.id}" data-other="1">Сделай иначе</button></p>` : ""}`);
}
function modal(html) { $("#modalBody").innerHTML = html; $("#modal").classList.remove("hidden"); }
$("#modalClose").addEventListener("click", () => $("#modal").classList.add("hidden"));
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") $("#modal").classList.add("hidden"); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#modal").classList.add("hidden"); });

// ---------- tasks view ----------
let searchT = 0;
$("#taskSearch")?.addEventListener("input", () => { clearTimeout(searchT); searchT = setTimeout(loadTasks, 300); });
$("#taskFilter").addEventListener("click", (e) => { const b = e.target.closest("[data-f]"); if (!b) return; S.taskFilter = b.dataset.f; $$("#taskFilter button").forEach((x) => x.classList.toggle("on", x === b)); loadTasks(); });
async function loadTasks() {
  let q = S.taskFilter === "active" ? "status=" + ACTIVE.join(",") : S.taskFilter === "failed" ? "status=failed" : "top=1";
  const needle = ($("#taskSearch")?.value || "").trim();
  if (needle) q = "q=" + encodeURIComponent(needle);
  const d = await api("/api/tasks?limit=120&" + q);
  $("#taskCounts").textContent = Object.entries(d.counts).map(([k, v]) => `${STATUS[k] || k}: ${v}`).join(" · ");
  $("#taskList").innerHTML = d.tasks.map((t) => `<div class="row-item" data-open-task="${t.id}"><div class="top"><span class="pill">#${t.id}</span><span class="pill">${KIND[t.kind] || t.kind}</span><span class="g">${esc(t.goal)}</span>${pill(t.status, t)}</div><div class="sub">${t.approval ? "" + esc(t.approval.question) : t.deferred_reason && ACTIVE.includes(t.status) ? "" + esc(t.deferred_reason) : esc((t.result || t.error || "").slice(0, 160))} · ${ago(t.updated_at)}${t.model ? " · " + esc(t.model) : ""}</div></div>`).join("") || '<div class="muted">Здесь пусто.</div>';
}

// ---------- monitor ----------
async function loadMonitor() {
  const [sys, w] = await Promise.all([api("/api/system"), api("/api/workers")]);
  const h = sys.health, memUsed = h.mem_total_gb ? 100 - (100 * h.mem_available_gb) / h.mem_total_gb : 0;
  const stat = (v, l, pct) => `<div class="stat"><div class="v">${v}</div><div class="l">${l}</div>${pct !== undefined ? `<div class="meter"><i style="width:${Math.min(100, pct)}%"></i></div>` : ""}</div>`;
  $("#stats").innerHTML = [
    stat(h.running_now?.length ?? 0, "задач работает сейчас"), stat((h.tasks.pending || 0) + (h.tasks.waiting || 0), "в очереди и ждут"),
    stat(h.load_1m >= 0 ? h.load_1m : "—", "нагрузка CPU (1 мин)"), stat(memUsed.toFixed(0) + "%", `память (${h.mem_total_gb} ГБ)`, memUsed),
    stat(h.disk_used_pct + "%", `диск, свободно ${h.disk_free_gb} ГБ`, h.disk_used_pct), stat(fmtUp(h.uptime_s), "работает без перезапуска"),
    stat(h.mode === "FULL_AUTONOMY" ? "" : "", h.mode), stat(h.models_configured, "моделей подключено"),
  ].join("");
  $("#approvalsBox").innerHTML = sys.approvals.length ? `<h2>Ждут вашего решения</h2><div class="list">${sys.approvals.map((a) => `<div class="card"><b>#${a.task}</b> ${esc(a.question)}<div style="margin-top:8px;display:flex;gap:8px"><button class="btn small primary" data-approve="${a.task}" data-key="${esc(a.key)}" data-yes="1">Да</button><button class="btn small" data-approve="${a.task}" data-key="${esc(a.key)}" data-yes="0">Нет</button><a data-open-task="${a.task}" style="margin-left:auto">задача</a></div></div>`).join("")}</div>` : "";
  const vm = w.vm ? `<div class="machine"><div class="h"><span class="dot ${w.vm.power === "running" ? "on" : w.vm.power === "deallocated" ? "" : "warn"}"></span>Azure VM<span class="pill" style="margin-left:auto">${esc(w.vm.power)}</span></div>
      <div class="muted small">${w.vm.billing ? "сейчас тратит кредиты" : "выключена, кредиты не тратит"}${w.vm.error ? " · " + esc(w.vm.error) : ""}</div>
      <div style="display:flex;gap:8px"><button class="btn small" data-vm="start">Включить</button><button class="btn small" data-vm="stop">Выключить</button></div></div>` : "";
  const active = {}; w.jobs.filter((j) => j.status === "leased").forEach((j) => (active[j.worker] = j));
  $("#machines").innerHTML = vm + w.workers.map((x) => {
    const j = active[x.name], info = x.info || {};
    return `<div class="machine"><div class="h"><span class="dot ${x.online ? (info.paused ? "warn" : "on") : ""}"></span>${esc(x.name)}${x.personal ? ' <span class="pill">ваш ноутбук</span>' : ""}<span class="muted small" style="margin-left:auto">${x.online ? "онлайн" : "был " + ago(x.last_seen)}</span></div>
      ${info.paused ? '<div class="small" style="color:var(--warn)">на паузе (от батареи)</div>' : ""}
      ${x.personal ? `<div class="small muted">Доступ: ${{ on: "без вопросов", ask: "спрашивать", off: "запрещён" }[x.policy] || x.policy}</div>` : ""}
      <div class="caps">${(x.capabilities || []).map((c) => `<span class="pill">${esc(c)}</span>`).join("")}</div>
      ${j ? `<div class="small"><b>Задание ${j.id}</b> (${esc(j.capability)}, задача <a data-open-task="${j.task_id}">#${j.task_id}</a>): ${esc(j.progress || "работает…")}</div>` : '<div class="small muted">свободен</div>'}
      ${x.shot ? `<img data-zoom src="${fileUrl(x.shot)}&t=${Math.floor(x.shot_at)}" alt="экран" loading="lazy"><div class="muted small">экран ${ago(x.shot_at)}</div>` : ""}</div>`;
  }).join("") || '<div class="muted">Рабочих машин пока нет (Azure VM, ноутбук).</div>';
  $("#jobs").innerHTML = "<tr><th>ID</th><th>Машина</th><th>Что</th><th>Задача</th><th>Статус</th><th>Прогресс</th><th>Когда</th></tr>" + w.jobs.map((j) => `<tr><td>${j.id}</td><td>${esc(j.worker || "—")}</td><td>${esc(j.capability)}</td><td><a data-open-task="${j.task_id}">#${j.task_id}</a></td><td>${pill({ queued: "pending", leased: "running", done: "completed" }[j.status] || j.status)}</td><td>${esc((j.error || j.progress || "").slice(0, 80))}</td><td>${ago(j.updated_at)}</td></tr>`).join("");
  const up = sys.upgrade;
  $("#upgradeBox").innerHTML = `<div>${esc(up.agent_line)}</div>${up.canary ? `<div class="small">на проверке: ${esc(up.canary.title)}</div>` : ""}
    <div class="timeline">${up.journal.map((e) => `<div><span class="tm">${new Date(e.at * 1000).toLocaleDateString("ru")}</span><span class="ev">#${e.task} ${esc(e.status)}</span><span>${esc(e.title)} <span class="muted">${esc((e.detail || "").slice(0, 160))}</span></span></div>`).join("") || '<span class="muted">циклов пока не было</span>'}</div>
    ${up.ideas.length ? `<div class="small muted">Идеи: ${up.ideas.map((i) => esc(i.text)).join(" · ")}</div>` : ""}`;
  if (!$("#feed").children.length) { S.lastEvent = 0; S.lastCall = 0; await pollFeed(true); }
}
function fmtUp(s) { const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60); return d ? `${d} д ${h} ч` : h ? `${h} ч ${m} м` : `${m} мин`; }
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-vm]"); if (!b) return;
  if (b.dataset.vm === "stop" && !confirm("Выключить Azure VM? Задачи на ней прервутся.")) return;
  try { await api("/api/vm/" + b.dataset.vm, { method: "POST" }); toast("Команда отправлена, займёт 1–3 минуты"); } catch (err) { toast(err.message); }
});

// ---------- models ----------
// ---------- limits ----------
const left = (t) => { const mins = Math.ceil(Math.max(0, t - Date.now() / 1000) / 60), h = Math.floor(mins / 60), m = mins % 60; return h >= 24 ? `${Math.floor(h / 24)} д ${h % 24} ч` : h ? `${h} ч${m ? " " + m + " мин" : ""}` : `${m} мин`; };
const back = (t) => new Date(t * 1000).toLocaleString("ru", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
function bar(used, max) {
  if (!max) return "";
  const p = Math.min(100, Math.round(100 * used / max)), c = p >= 90 ? "var(--bad)" : p >= 70 ? "var(--warn, #e0a030)" : "var(--accent2)";
  return `<div class="meter" title="${used} из ${max}"><i style="width:${p}%;background:${c}"></i></div>`;
}
async function loadLimits() {
  const d = await api("/api/limits");
  const card = (a) => {
    const st = a.rest_until ? ["warn", `лимит исчерпан — вернётся ${back(a.rest_until)} (через ${left(a.rest_until)})`]
      : a.available === false ? ["", "не установлен"] : a.on === false ? ["", "выключен"] : ["on", "✓ доступен"];
    return `<div class="mcard"><div class="h"><span class="dot ${st[0]}"></span><span>${esc(a.label)}</span></div>
      <div class="small">${esc(st[1])}</div><div class="nums"><div><b>${a.calls_24h}</b>вызовов за сутки</div></div>
      ${a.note ? `<div class="muted small">${esc(a.note)}</div>` : ""}
      ${a.last_limit ? `<div class="small" style="color:var(--bad)" title="${esc(a.last_limit)}">последний отказ: ${esc(a.last_limit.slice(0, 140))}</div>` : ""}</div>`;
  };
  $("#limitGenerators").innerHTML = (d.generators || []).map((g) => {
    const resting = g.state === "отдыхает";
    const state = resting && g.resting_until
      ? `отдыхает — вернётся ${back(g.resting_until)} (через ${left(g.resting_until)})`
      : "работает";
    return `<div class="mcard"><div class="h"><span class="dot ${resting ? "warn" : "on"}"></span><span>${esc(g.label)}</span></div>
      <div class="small">${esc(state)}</div>${g.why ? `<div class="muted small">Причина: ${esc(g.why)}</div>` : ""}</div>`;
  }).join("") || '<div class="muted">Нет данных о встроенных генераторах.</div>';
  $("#limitAgents").innerHTML = [...d.agents, ...d.brains].map(card).join("") || '<div class="muted">Агенты не подключены.</div>';
  const u = d.upgrade, mo = d.month;
  $("#limitBudget").innerHTML = `<div class="mcard"><div class="h">Самоулучшение</div><div class="small">запусков агентов за сутки: <b>${u.used}</b> из ${u.budget}</div>${bar(u.used, u.budget)}<div class="muted small">остальное — для ваших задач (их запусков: ${u.other})</div></div>
    <div class="mcard"><div class="h">Платные модели за 30 дней</div><div class="small"><b>$${mo.cost}</b>${mo.budget ? ` из $${mo.budget}` : " (бюджет 0 — платные не используются)"}</div>${bar(mo.cost, mo.budget)}</div>`;
  S.limits = d;
  const free = d.models.filter((m) => !m.paid && !m.local);
  const paused = d.models.filter((m) => m.state === "paused").length;
  const usedDay = free.reduce((x, m) => x + m.day, 0), capDay = free.reduce((x, m) => x + m.rpd, 0);
  $("#limitSummary").innerHTML = `<div class="mcard"><div class="h">Бесплатных запросов осталось</div><div class="nums"><div><b>${d.free_left}</b>сейчас доступно</div><div><b>${usedDay}</b>потрачено за сутки</div></div>${bar(usedDay, capDay)}</div>
    <div class="mcard"><div class="h">Моделей</div><div class="nums"><div><b>${d.models.length}</b>подключено</div><div><b>${paused}</b>на паузе</div></div></div>`;
  $("#limitProviders").innerHTML = "<tr><th>Провайдер</th><th>Моделей</th><th>Запросов за сутки</th><th>Токенов</th><th>Ошибок</th><th>На паузе</th></tr>" + d.providers.map((p) =>
    `<tr><td>${esc(p.provider)}</td><td>${p.models}</td><td>${p.day} / ${p.rpd}${bar(p.day, p.rpd)}</td><td>${num(p.tokens)}</td><td>${p.failed ? `<span style="color:var(--bad)">${p.failed}</span>` : 0}</td><td>${p.paused || "—"}</td></tr>`).join("");
  renderLimitModels();
  renderLimitLeft();
}
// every model's remaining allowance as a card: visible on a phone without scrolling the wide table (06.12.2026)
function renderLimitLeft() {
  const d = S.limits; if (!d) return;
  const order = (m) => (m.off ? 4 : 0) + (m.local ? 2 : 0) + (m.state === "paused" || m.left === 0 ? 1 : 0);
  const ms_ = [...d.models].sort((a, b) => order(a) - order(b) || (b.left / (b.rpd || 1)) - (a.left / (a.rpd || 1)) || a.id.localeCompare(b.id));
  $("#limitLeft").innerHTML = ms_.map((m) => {
    const pct = m.rpd ? Math.round(100 * m.left / m.rpd) : 100;
    const lvl = m.off ? "off" : m.local ? "" : pct <= 10 ? "bad" : pct <= 35 ? "warn" : "ok";
    const st = m.off ? m.off : m.state === "paused" ? `пауза, вернётся через ${left(Date.now() / 1000 + m.resume_in_s)}`
      : m.left === 0 && !m.local ? (m.free_at ? `исчерпан, место освободится ${back(m.free_at)}` : "исчерпан на сутки")
      : `в минуту: ${m.minute} из ${m.rpm}`;
    return `<div class="lcard ${lvl}"><div class="lh"><b>${esc(m.id)}</b><span class="muted small">${esc(m.provider)}</span></div>
      <div class="lnum">${m.off ? "не используется" : m.local ? "без лимита" : `<b>${m.left}</b> из ${m.rpd}`}</div>
      <div class="lbar"><i style="width:${m.local ? 100 : pct}%"></i></div><div class="muted small">${st}</div></div>`;
  }).join("") || '<div class="muted">Нет подключённых моделей.</div>';
}
const num = (n) => n >= 1e6 ? (n / 1e6).toFixed(1) + " млн" : n >= 1e3 ? (n / 1e3).toFixed(1) + " тыс" : String(n || 0);
const KIND_RU = { rate_limit: "лимит в минуту", quota: "дневная квота", auth: "ключ не подходит", unsupported: "модели нет у провайдера", outage: "сбой у провайдера", timeout: "не успела ответить", network: "сеть", bad_answer: "плохой ответ", bad_request: "запрос отклонён", unknown: "ошибка" };
function renderLimitModels() {
  const d = S.limits; if (!d) return;
  const f = ($("#limitFilter").value || "").toLowerCase(), sort = $("#limitSort").value;
  const rows = d.models.filter((m) => !f || (m.id + " " + m.provider + " " + m.model).toLowerCase().includes(f));
  const key = { used: (m) => -(m.day / (m.rpd || 1)), left: (m) => -m.left, day: (m) => -m.day, provider: (m) => m.provider + m.id };
  rows.sort((a, b) => { const x = key[sort](a), y = key[sort](b); return x < y ? -1 : x > y ? 1 : 0; });
  const st = (m) => m.off ? `<span class="muted">${esc(m.off)}</span>` : m.state === "paused" ? `<span style="color:var(--warn,#e0a030)">пауза ${left(Date.now() / 1000 + m.resume_in_s)}</span><br><span class="muted">${esc(KIND_RU[m.kind] || m.kind || "")}</span>`
    : m.left === 0 && !m.local ? `<span style="color:var(--bad)">лимит на сутки</span>${m.free_at ? `<br><span class="muted">место освободится ${back(m.free_at)}</span>` : ""}`
    : m.kind === "ok" || m.state === "ready" ? "✓ работает" : m.state === "untested" || !m.state ? '<span class="muted">ещё не вызывалась</span>' : esc(KIND_RU[m.kind] || m.kind);
  $("#limitModels").innerHTML = "<tr><th>Модель</th><th>В минуту</th><th>За час</th><th>За сутки · осталось</th><th>Токены (вход / выход)</th><th>Ошибки · из них лимиты</th><th>Скорость</th><th>Состояние</th></tr>" + rows.map((m) => `<tr${m.off ? ' class="off"' : ""}>
      <td><b>${esc(m.id)}</b>${m.local ? ' <span class="pill">локальная</span>' : ""}${m.paid ? ` <span class="pill">платная $${m.price}/млн</span>` : ""}${m.trains_on_data ? ' <span class="pill" title="провайдер может учиться на запросах">данные</span>' : ""}<div class="muted small">${esc(m.provider)} · ${esc(m.model)} · контекст ${num(m.context)}</div></td>
      <td>${m.minute} / ${m.rpm}${bar(m.minute, m.rpm)}</td><td>${m.hour}</td>
      <td>${m.day} / ${m.rpd} · <b>${m.local ? "∞" : m.left}</b>${bar(m.day, m.rpd)}</td>
      <td class="small">${num(m.tokens_in)} / ${num(m.tokens_out)}${m.cost ? `<br>$${m.cost}` : ""}</td>
      <td class="small">${m.failed ? `<span style="color:var(--bad)">${m.failed}</span>` : 0}${m.limited ? ` · ${m.limited}` : ""}</td>
      <td class="small">${m.avg_ms ? ms(m.avg_ms) : "—"}${m.last_at ? `<br><span class="muted">${ago(m.last_at)}</span>` : ""}</td>
      <td class="small" title="${esc(m.last_error || "")}">${st(m)}</td></tr>`).join("");
}
$("#limitFilter").addEventListener("input", renderLimitModels);
$("#limitSort").addEventListener("change", renderLimitModels);

// ---------- rating ----------
function renderRatingTrend(trend) {
  const colors = ["#4f8cff", "#e76f51", "#2a9d8f", "#9b5de5", "#f4a261"];
  const days = trend?.days || [], models = trend?.models || [];
  if (!days.length || !models.length) { $("#ratingTrend").innerHTML = '<div class="muted small">Нет данных за неделю</div>'; return; }
  const left = 42, right = 700, top = 14, bottom = 178;
  const x = (i) => left + (days.length < 2 ? 0 : (right - left) * i / (days.length - 1));
  const y = (v) => bottom - v * (bottom - top);
  const lines = [0, 0.5, 1].map((v) => `<line x1="${left}" x2="${right}" y1="${y(v)}" y2="${y(v)}" stroke="var(--line)"/><text x="4" y="${y(v) + 4}" class="muted">${v * 100}%</text>`).join("");
  const series = models.map((m, n) => {
    const segments = []; let segment = [];
    (m.values || []).forEach((v, i) => { if (v == null) { if (segment.length) segments.push(segment); segment = []; } else segment.push(`${x(i)},${y(v)}`); });
    if (segment.length) segments.push(segment);
    const path = segments.filter((part) => part.length > 1).map((part) => `<polyline points="${part.join(" ")}" fill="none" stroke="${colors[n % colors.length]}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>`).join("");
    const dots = (m.values || []).map((v, i) => v == null ? "" : `<circle cx="${x(i)}" cy="${y(v)}" r="3.5" fill="${colors[n % colors.length]}"><title>${esc(m.id)} · ${Math.round(v * 100)}%</title></circle>`).join("");
    return `${path}${dots}`;
  }).join("");
  const labels = days.map((d, i) => `<text x="${x(i)}" y="202" text-anchor="middle" class="muted">${new Date(`${d}T00:00:00Z`).toLocaleDateString("ru-RU", {day:"numeric",month:"numeric",timeZone:"UTC"})}</text>`).join("");
  const legend = models.map((m, i) => `<span class="small"><i style="display:inline-block;width:9px;height:9px;border-radius:50%;background:${colors[i % colors.length]}"></i> ${esc(m.id)}</span>`).join(" · ");
  $("#ratingTrend").innerHTML = `<h3 style="margin:0 0 8px">Успешность пяти лучших моделей за неделю</h3><div class="muted small" style="margin-bottom:6px">Доля вызовов без ошибок по дням</div><svg viewBox="0 0 720 214" role="img" aria-label="Успешность моделей по дням" style="width:100%;height:auto">${lines}${series}${labels}</svg><div class="muted small">${legend}</div>`;
}

async function loadRating() {
  const d = await api("/api/rating");
  renderRatingTrend(d.trend);
  const medal = (i) => `<span class="place p${i}">${i}</span>`;
  const pct = (x) => x === null || x === undefined ? "—" : Math.round(100 * x) + "%";
  $("#ratingTop").innerHTML = d.models.slice(0, 3).map((m) => `<div class="mcard"><div class="h"><span style="font-size:1.4em">${medal(m.place)}</span><span>${esc(m.id)}</span></div>
      <div class="muted small">${esc(m.provider)} · ${esc(m.model)}</div><div class="qual" title="очки в очереди ${m.effective}"><i style="width:${Math.min(100, m.effective * 10)}%"></i></div>
      <div class="nums"><div><b>${m.effective}</b>очки</div><div><b>${pct(m.ok_7d)}</b>без ошибок</div><div><b>${m.bench ? pct(m.bench.share) : "—"}</b>экзамен</div></div></div>`).join("");
  $("#ratingTable").innerHTML = "<tr><th>#</th><th>Модель</th><th>Очки в очереди</th><th>Экзамен KARA Bench</th><th>Без ошибок (7 дн)</th><th>Вызовов 24 ч / 7 дн</th><th>Скорость</th><th>Ваши оценки</th><th>Умеет</th></tr>" + d.models.map((m) => `<tr>
      <td>${medal(m.place)}</td><td><b>${esc(m.id)}</b>${m.local ? ' <span class="pill">локальная</span>' : ""}<div class="muted small">${esc(m.provider)} · ${esc(m.model)}</div></td>
      <td><b>${m.effective}</b> <span class="muted small">(база ${m.quality}${m.penalty ? `, −${m.penalty} за ошибки` : ""}${m.bench_bonus ? `, ${m.bench_bonus > 0 ? "+" : ""}${m.bench_bonus} экзамен` : ""})</span></td>
      <td>${m.bench ? `${m.bench.passed}/${m.bench.total} · ${pct(m.bench.share)}` : '<span class="muted">не сдавала</span>'}</td>
      <td>${pct(m.ok_7d)}${m.ok_7d !== null ? bar(Math.round(100 * m.ok_7d), 100) : ""}</td>
      <td>${m.calls_24h}${m.fail_24h ? ` <span style="color:var(--bad)">(−${m.fail_24h})</span>` : ""} / ${m.calls_7d}</td>
      <td class="small">${m.avg_ms_7d ? ms(m.avg_ms_7d) : "—"}</td><td>${m.up || m.down ? `${m.up} · ${m.down}` : '<span class="muted">—</span>'}</td>
      <td class="small muted">${esc(m.competencies.join(", "))}</td></tr>`).join("");
  const f = d.facts || {weight: 1};
  const ramp = f.weight < 1 ? `Факты (экзамен, ошибки за неделю) сейчас весят ${Math.round(100 * f.weight)}%: сначала впереди сильные модели, а рейтинг по фактам набирает силу постепенно и будет учитываться полностью ${new Date(f.full_at * 1000).toLocaleDateString("ru-RU")}. ` : "Рейтинг полностью по фактам. ";
  $("#ratingInfo").textContent = ramp + (d.bench_at ? `Последний экзамен KARA Bench: ${back(d.bench_at)}. Экзамен проходит раз в неделю, когда KARA свободна.` : "Экзамен KARA Bench ещё не проводился: он проходит раз в неделю, когда KARA свободна.");
}

async function loadModels() {
  const d = await api("/api/models");
  const st = d.settings, c = st.claude;
  const ag = (n, on, s) => `<div class="agent"><span class="dot ${on ? "on" : ""}"></span><div><div class="n">${n}</div><div class="s">${s}</div></div></div>`;
  $("#agentsBox").innerHTML = `<h3 style="margin:0 0 10px">Сильные агенты (ваши подписки)</h3><div class="agents">
    ${ag("Claude Code", c.available && c.mode !== "OFF" && !c.resting_until, esc(c.status))}
    ${ag("Antigravity (Google)", st.antigravity?.on, st.antigravity ? (st.antigravity.available ? (st.antigravity.on ? "включён" : "выключен") : "не установлен") : "нет")}
    ${ag("GitHub Copilot", st.copilot?.on, st.copilot ? (st.copilot.available ? (st.copilot.on ? "включён" : "выключен") : "не установлен") : "нет")}
    ${ag("ChatGPT / Codex", st.codex?.on, st.codex ? (st.codex.available ? (st.codex.on ? "включён" : "выключен") : "не установлен") : "нет")}
    ${ag("Самоулучшение пишет", true, esc({ "claude-code": "Claude Code", antigravity: "Antigravity", copilot: "GitHub Copilot", codex: "ChatGPT/Codex", free: "бесплатные модели" }[st.upgrade.writer] || st.upgrade.writer))}</div>
    ${d.agents.length ? `<div class="small muted" style="margin-top:10px">За сутки: ${d.agents.map((a) => `${esc(a.model)} — ${a.stats.calls} выз.`).join(" · ")}</div>` : ""}`;
  $("#modelsInfo").textContent = `Режим: ${d.mode} · ${d.intelligence} · моделей: ${d.models.length}`;
  const stateRu = { paused: "пауза", ok: "в порядке", ready: "готова", untested: "ещё не вызывалась", rate_limit: "лимит", error: "ошибка" };
  $("#modelCards").innerHTML = d.models.sort((a, b) => b.stats.calls - a.stats.calls || b.quality - a.quality).map((m) => {
    const hs = m.health.state || "untested", dot = hs === "paused" ? (["auth", "unsupported"].includes(m.health.kind) ? "bad" : "warn") : hs === "ok" || hs === "ready" || m.stats.calls ? "on" : "";
    return `<div class="mcard${m.off ? " off" : ""}" data-model="${esc(m.id)}"><div class="h"><span class="dot ${dot}"></span><span>${esc(m.id)}</span>${m.local ? '<span class="pill">локальная</span>' : ""}</div>
      <div class="muted small">${esc(m.provider)} · ${esc(m.model)}</div><div class="qual" title="качество ${m.quality}"><i style="width:${m.quality * 10}%"></i></div>
      <div class="nums"><div><b>${m.stats.calls}</b>вызовов</div><div><b>${m.stats.failed}</b>ошибок</div><div><b>${ms(m.stats.avg_ms)}</b>в среднем</div></div>
      <div class="muted small">${m.off ? esc(m.off) : stateRu[hs] || hs}${m.health.resume_in_s ? ` · вернётся через ${Math.ceil(m.health.resume_in_s / 60)} мин` : ""}${m.stats.last ? " · " + ago(m.stats.last) : ""}${m.trains_on_data ? " · учится на данных" : ""}${m.health.effective_quality !== undefined && m.health.effective_quality < m.health.quality ? ` · <span style="color:var(--bad)" title="рейтинг по фактам: за сутки ошибок ${Math.round(100 * m.health.fail_24h)}% из ${m.health.calls_24h} вызовов">рейтинг q${m.health.effective_quality} (ошибок ${Math.round(100 * m.health.fail_24h)}%)</span>` : ""}</div>
      ${m.health.last_error ? `<div class="small" style="color:var(--bad);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(m.health.last_error)}</div>` : ""}${m.health.was_error ? `<div class="small muted" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(m.health.was_error)}">была ошибка ${ago(m.health.error_at)}: ${esc(m.health.was_error)}</div>` : ""}</div>`;
  }).join("");
  await loadCalls(true);
}
$("#modelCards").addEventListener("click", (e) => { const m = e.target.closest("[data-model]"); if (m) { S.callsModel = S.callsModel === m.dataset.model ? null : m.dataset.model; loadCalls(true); $("#callsTitle").scrollIntoView({ behavior: "smooth" }); } });
$("#agentsBox").addEventListener("click", () => {});
let callsBefore = null;
async function loadCalls(reset) {
  if (reset) callsBefore = null;
  const q = new URLSearchParams({ limit: 40 }); if (S.callsModel) q.set("model", S.callsModel); if (callsBefore) q.set("before", callsBefore);
  const rows = await api("/api/calls?" + q);
  $("#callsTitle").innerHTML = S.callsModel ? `Вызовы ${esc(S.callsModel)} <a class="small" id="clearModel">показать все</a>` : "Последние вызовы моделей";
  $("#clearModel")?.addEventListener("click", () => { S.callsModel = null; loadCalls(true); });
  const html = rows.map(callRow).join("");
  if (reset) $("#callList").innerHTML = html || '<div class="muted">Вызовов ещё не было.</div>'; else $("#callList").insertAdjacentHTML("beforeend", html);
  if (rows.length) callsBefore = rows[rows.length - 1].id;
  $("#moreCalls").classList.toggle("hidden", rows.length < 40);
}
$("#moreCalls").addEventListener("click", () => loadCalls(false));
function callRow(c) {
  return `<div class="row-item" data-call="${c.id}"><div class="top"><span class="dot ${c.ok ? "on" : "bad"}"></span><span class="g">${esc(c.model)}</span>${c.source === "agent" ? '<span class="pill">агент</span>' : ""}${c.task_id ? `<span class="pill">#${c.task_id} ${KIND[c.kind] || c.kind || ""}</span>` : ""}<span class="muted small">${ms(c.latency_ms)} · ${hhmm(c.at)}</span></div>
    <div class="sub">${c.ok ? "→ " + esc((c.output || "").replace(/\s+/g, " ").slice(0, 200)) : "✗ " + esc(c.error || "")}</div></div>`;
}
async function openCall(id) {
  const c = await api("/api/calls/" + id);
  modal(`<h3>${esc(c.model)} ${c.ok ? "" : '<span class="pill failed">ошибка</span>'}</h3>
    <div class="kv"><span>Когда</span><span>${new Date(c.at * 1000).toLocaleString("ru")}</span><span>Время ответа</span><span>${ms(c.latency_ms)}</span>${c.task_id ? `<span>Задача</span><span><a data-open-task="${c.task_id}">#${c.task_id}</a> ${KIND[c.kind] || c.kind || ""}</span>` : ""}${c.competency ? `<span>Навык</span><span>${esc(c.competency)}</span>` : ""}<span>Тип</span><span>${c.source === "agent" ? "агент (CLI, правит файлы)" : "модель"}</span></div>
    <h4>Что получила</h4><pre class="block">${esc(c.prompt)}</pre>
    <h4>${c.ok ? "Что ответила" : "Ошибка"}</h4><pre class="block">${esc(c.ok ? c.output : c.error)}</pre>`);
}

// ---------- remote desktops («Экраны»): Guacamole through KARA's /desk/, Tailscale only ----------
const POWER_RU = { running: "включена", starting: "включается", stopped: "остановлена", deallocated: "выключена", deallocating: "выключается", stopping: "выключается", unknown: "нет ответа Azure" };
// ---------- KARA's requests to the owner (« Просьбы», app/owner_requests.py) ----------
const REQ_KIND = { text: "вопрос", choice: "выбор", secret: "ключ", login: "логин и пароль", action: "действие" };
const REQ_ST = { done: "сделано", declined: "не смогли", cancelled: "уже не нужно" };
function reqForm(r) {
  const no = `<button type="button" class="btn small" data-req-decline>Не могу</button>`;
  if (r.kind === "secret") return `<input type="password" name="value" autocomplete="new-password" placeholder="${esc(r.env)}" required><div class="row"><button class="btn small primary">Сохранить на сервере</button>${no}</div>`;
  if (r.kind === "login") return `<input name="login" autocomplete="off" placeholder="логин / email" required><input type="password" name="password" autocomplete="new-password" placeholder="пароль" required><div class="row"><button class="btn small primary">Сохранить на сервере</button>${no}</div><div class="muted small">Сохранится как ${esc(r.env)}_LOGIN и ${esc(r.env)}_PASSWORD</div>`;
  if (r.kind === "choice") return `<div class="row wrap">${r.options.map((o) => `<button type="button" class="btn small" data-req-pick="${esc(o)}">${esc(o)}</button>`).join("")}${no}</div>`;
  if (r.kind === "action") return `<input name="text" placeholder="комментарий (необязательно)"><div class="row"><button class="btn small primary">Готово</button>${no}</div>`;
  return `<textarea name="text" rows="2" placeholder="ваш ответ" required></textarea><div class="row"><button class="btn small primary">Ответить</button>${no}</div>`;
}
async function loadRequests() {
  const d = await api("/api/requests");
  setReqBadge(d.open.length);
  $("#reqList").innerHTML = d.open.map((r) => `<form class="card req" data-req="${r.id}">
      <div class="h"><b>${REQ_KIND[r.kind] || r.kind}: ${esc(r.title)}</b><span class="muted small">${esc(r.who)}${r.task_id ? ` · <a data-open-task="${r.task_id}">задача #${r.task_id}</a>` : ""} · ${ago(r.created_at)}</span></div>
      ${r.why ? `<div class="small">${esc(r.why)}</div>` : ""}${r.how ? `<div class="small pre muted">${esc(r.how)}</div>` : ""}
      ${reqForm(r)}</form>`).join("") || '<div class="muted">Сейчас KARA ничего от вас не нужно </div>';
  $("#reqDone").innerHTML = d.recent.map((r) => `<div class="card small"><b>${REQ_KIND[r.kind] || r.kind}: ${esc(r.title)}</b> — ${REQ_ST[r.status] || r.status}${r.answer && !["secret", "login"].includes(r.kind) ? `<div class="muted">${esc(r.answer)}</div>` : ""}</div>`).join("") || '<div class="muted">Пусто.</div>';
}
function setReqBadge(n) { const b = $("#badgeRequests"); b.textContent = n; b.classList.toggle("hidden", !n); }
async function sendReq(id, body) {
  try { const r = await api(`/api/requests/${id}`, { method: "POST", body }); toast(r.message); }
  catch (err) { toast(err.message); }
  loadRequests();
}
$("#reqList").addEventListener("submit", (e) => {
  e.preventDefault(); const f = e.target.closest("[data-req]"); if (!f) return;
  const body = Object.fromEntries(new FormData(f).entries()); if (f.querySelector("[name=text]") && !f.querySelector("[name=value]")) body.done = true;
  f.querySelectorAll("input,textarea").forEach((i) => { i.value = ""; }); sendReq(f.dataset.req, body);
});
$("#reqList").addEventListener("click", (e) => {
  const f = e.target.closest("[data-req]"); if (!f) return;
  const pick = e.target.closest("[data-req-pick]");
  if (pick) sendReq(f.dataset.req, { text: pick.dataset.reqPick });
  else if (e.target.closest("[data-req-decline]")) { const why = prompt("Почему не получается? (KARA попробует другой путь)") ; if (why !== null) sendReq(f.dataset.req, { decline: true, text: why }); }
});

// ---------- mega-projects ----------
const MEGA_ST = { pending: ["warn", "в очереди"], running: ["on", "в работе"], waiting: ["warn", "ждёт"], completed: ["on", "готов"], failed: ["bad", "ошибка"], cancelled: ["", "остановлен"] };
async function loadMega() {
  const [d, projectData] = await Promise.all([api("/api/mega"), api("/api/mega/projects")]);
  $("#megaPace").textContent = `Сегодня этапов: ${d.today} из ${d.daily} (меняется в Настройках)`;
  const active = d.projects.filter((p) => ["pending", "running", "waiting"].includes(p.status)).length;
  const b = $("#badgeMega"); b.textContent = active; b.classList.toggle("hidden", !active);
  $("#projectBuildList").innerHTML = projectData.projects.map((p) => {
    const activeBuild = ["pending", "running", "waiting"].includes(p.status);
    const label = p.status === "waiting" ? "Ожидает решения" : activeBuild ? "Уже запущен" : "Запустить";
    return `<div class="card"><div class="h"><b>${esc(p.name)}</b><span class="muted small">#${esc(p.id)}</span></div>
      <div class="row"><button class="btn small" data-project-start="${esc(p.id)}" ${activeBuild ? "disabled" : ""}>${label}</button></div></div>`;
  }).join("") || '<div class="muted">Сборок проектов пока нет.</div>';
  $("#megaList").innerHTML = d.projects.map((p) => {
    const st = p.approval ? ["warn", "ждёт вашего «Да»"] : MEGA_ST[p.status] || ["", p.status];
    const ph = p.phases.map((x, i) => `<li class="mph ${x.state}"><b>${x.state === "done" ? "✓" : x.state === "now" ? "▶" : "·"} ${i + 1}. ${esc(x.title)}</b> <span class="muted small">${esc(x.goal)}</span></li>`).join("");
    const ms = p.milestones.length ? `<div class="small"><b>Этапы фазы ${p.phase + 1}:</b> ${p.milestones.map((m) => `<span class="mms ${m.state}">${m.state === "done" ? "✓" : m.state === "now" ? "▶" : "·"} ${esc(m.title)}</span>`).join(" ")}</div>` : "";
    const rep = p.reports.length ? `<details class="small"><summary>Отчёты этапов (${p.accepted} принято из ${p.built})</summary>${p.reports.map((r) => `<div>${r.passed ? "" : ""} ${r.phase}.${r.milestone} ${esc(r.title)} — ${r.score}/10, раундов ${r.rounds}<br><span class="muted">${esc(r.verdict || "")}</span></div>`).join("")}</details>` : "";
    const ask = p.approval ? `<div class="card warnbox small"><div class="pre">${esc(p.approval.question || "")}</div><div class="row"><button class="btn small primary" data-mega-yes="${esc(p.approval.key)}">Да, начинаем</button><button class="btn small" data-mega-no="${esc(p.approval.key)}">Нет</button></div></div>` : "";
    const live = ["pending", "running", "waiting"].includes(p.status);
    return `<div class="card mega" data-mega="${p.id}">
      <div class="h"><b>#${p.id} ${esc(p.title || p.request.slice(0, 80))}</b><span class="dot ${st[0]}"></span><span class="muted small">${esc(st[1])}</span></div>
      <div class="bar"><i style="width:${p.progress}%"></i></div><div class="muted small">${p.progress}%${p.working_on ? " · сейчас: " + esc(p.working_on) : ""}${p.round ? ` · доработка ${p.round}` : ""}</div>
      ${p.vision ? `<div class="small">${esc(p.vision)}</div>` : `<div class="small muted">${esc(p.request)}</div>`}
      ${p.stack ? `<div class="muted small">Стек: ${esc(p.stack)}</div>` : ""}
      ${ask}${ph ? `<ol class="mphases">${ph}</ol>` : ""}${ms}${rep}
      ${p.error && p.status === "failed" ? `<div class="small warn-t">${esc(p.error)}</div>` : ""}
      <div class="row">${p.zip ? `<a class="btn small" href="/api/file?dl=1&path=${encodeURIComponent(p.zip)}">Архив</a>` : ""}<button class="btn small" data-mega-open>Ход работы</button>${live ? '<button class="btn small" data-mega-stop>Остановить</button>' : ""}</div>
    </div>`;
  }).join("") || '<div class="muted">Мега-проектов пока нет. Опишите большой замысел выше — KARA пришлёт архитектуру на «Да».</div>';
}
$("#megaForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try { const r = await api("/api/mega", { method: "POST", body: { text: $("#megaText").value } }); $("#megaText").value = ""; toast(r.message.split("\n")[0]); loadMega(); }
  catch (err) { toast(err.message); }
});
$("#projectBuildList").addEventListener("click", async (e) => {
  const button = e.target.closest("[data-project-start]"); if (!button) return;
  try {
    await api("/api/mega/start", { method: "POST", body: { project_id: button.dataset.projectStart } });
    toast("Сборка проекта запущена");
    loadMega();
  } catch (err) { toast(err.message); }
});
$("#megaList").addEventListener("click", async (e) => {
  const card = e.target.closest("[data-mega]"); if (!card) return;
  const id = card.dataset.mega, yes = e.target.closest("[data-mega-yes]"), no = e.target.closest("[data-mega-no]");
  try {
    if (yes || no) { await api(`/api/tasks/${id}/approve`, { method: "POST", body: { key: (yes || no).dataset[yes ? "megaYes" : "megaNo"], yes: !!yes } }); toast(yes ? "Начинаю" : "Отменено"); }
    else if (e.target.closest("[data-mega-stop]")) { if (!confirm(`Остановить мега-проект #${id}? Сделанное останется в папке проекта.`)) return; await api(`/api/tasks/${id}/cancel`, { method: "POST" }); toast("Остановлен"); }
    else if (e.target.closest("[data-mega-open]")) { openTask(+id); return; }
    loadMega();
  } catch (err) { toast(err.message); }
});

async function loadDesktops() {
  const d = await api("/api/desktops");
  $("#deskNote").innerHTML = !d.gateway ? '<div class="card warnbox">Шлюз рабочих столов ещё не включён на сервере.</div>'
    : !d.unlocked ? `<form class="card warnbox desk-lock" id="deskUnlock"><div>Вы зашли через домен. Для экранов нужен второй ключ: KARA пришлёт одноразовый код в Telegram, и этот браузер откроет экраны на 12 часов.</div>
      <div class="row"><button type="button" class="btn small" id="deskCode">Получить код в Telegram</button><input id="deskCodeIn" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="код из 6 цифр" style="width:130px"><button class="btn small primary">Открыть экраны</button></div></form>`
    : !d.tailnet ? '<div class="muted small">Экраны открыты в этом браузере кодом из Telegram (на 12 часов).</div>' : "";
  $("#deskList").innerHTML = d.desktops.map((m) => {
    const off = m.vm && m.power && !["running", "starting"].includes(m.power);
    const st = m.online ? ["on", "на связи"] : off ? ["", POWER_RU[m.power] || m.power] : m.vm && m.power === "starting" ? ["warn", "включается…"] : ["bad", "не отвечает"];
    return `<div class="desk card" data-desk="${m.id}">
      <div class="desk-ico">${m.os === "windows" ? "Win" : "Linux"}</div>
      <div class="desk-body"><div class="h"><b>${esc(m.name)}</b><span class="dot ${st[0]}"></span><span class="muted small">${esc(st[1])}</span></div>
        <div class="muted small">${esc(m.note)} · ${m.protocol.toUpperCase()}</div>
        ${m.missing.length ? `<div class="small warn-t">Нужно задать в Telegram: ${m.missing.map((x) => "<code>/setenv " + esc(x) + " …</code>").join(" ")}</div>` : ""}
        <div class="row">${off ? '<button class="btn small" data-desk-start>Включить</button>' : ""}<button class="btn small primary" data-desk-open ${!m.ready || !d.unlocked || !d.gateway ? "disabled" : ""}>Открыть экран</button></div>
      </div></div>`;
  }).join("") || '<div class="muted">Машин пока нет.</div>';
}
$("#deskNote").addEventListener("click", async (e) => {
  if (!e.target.closest("#deskCode")) return;
  e.target.disabled = true;
  try { await api("/api/desktops/unlock", { method: "POST", body: {} }); toast("Код отправлен в Telegram"); $("#deskCodeIn").focus(); }
  catch (err) { toast(err.message); }
  setTimeout(() => { if (e.target.isConnected) e.target.disabled = false; }, 60000);
});
$("#deskNote").addEventListener("submit", async (e) => {
  e.preventDefault();
  try { await api("/api/desktops/unlock", { method: "POST", body: { code: $("#deskCodeIn").value } }); toast("Экраны открыты"); loadDesktops(); }
  catch (err) { toast(err.message); }
});
$("#deskList").addEventListener("click", async (e) => {
  const card = e.target.closest("[data-desk]"); if (!card) return;
  const id = card.dataset.desk;
  if (e.target.closest("[data-desk-start]")) {
    e.target.disabled = true;
    try { await api("/api/vm/start", { method: "POST" }); toast("Включаю Windows — это 1–2 минуты"); setTimeout(loadDesktops, 30000); }
    catch (err) { toast(err.message); e.target.disabled = false; }
    return;
  }
  if (e.target.closest("[data-desk-open]")) {
    try {
      const r = await api(`/api/desktops/${id}/open`, { method: "POST" });
      // Guacamole keeps its last login in this origin's storage and would reopen the previous machine: forget it
      try { Object.keys(localStorage).filter((k) => k.startsWith("GUAC")).forEach((k) => localStorage.removeItem(k)); } catch { /* private mode */ }
      $("#deskTitle").textContent = card.querySelector("b").textContent;
      $("#deskFrame").src = r.url; $("#deskOverlay").classList.remove("hidden");
    } catch (err) { toast(err.message); }
  }
});
$("#deskClose").addEventListener("click", () => { $("#deskOverlay").classList.add("hidden"); $("#deskFrame").src = "about:blank"; if (document.fullscreenElement) document.exitFullscreen().catch(() => {}); });
$("#deskFull").addEventListener("click", () => { const o = $("#deskOverlay"); (o.requestFullscreen ? o.requestFullscreen() : Promise.reject()).catch(() => toast("Браузер не дал включить полный экран")); });

// ---------- settings ----------
async function loadSettings() { S.settings = await api("/api/settings"); renderSettings(); }
function sw(key, on, disabled) { return `<label class="switch"><input type="checkbox" data-set="${key}" ${on ? "checked" : ""} ${disabled ? "disabled" : ""}><span></span></label>`; }
function sel(key, val, opts) { return `<select data-set="${key}">${opts.map(([v, l]) => `<option value="${v}" ${v === val ? "selected" : ""}>${l}</option>`).join("")}</select>`; }
function renderSettings() {
  const s = S.settings, c = s.claude, up = s.upgrade;
  const row = (l, sub, ctl) => `<div class="set"><div class="lbl">${l}<small>${sub}</small></div>${ctl}</div>`;
  const theme = localStorageGet("bruce.theme") || "kara";
  const w = s.work, lm = s.local_model || {};
  const workGroup = w ? `<div class="set-group"><h3>Режим работы</h3>
    ${row("Режим", esc(w.modes.find((x) => x.id === w.mode)?.about || ""), sel("work_mode", w.mode, w.modes.map((x) => [x.id, x.name])))}
    ${w.mode === "fixed" ? row("Задач одновременно", "сколько задач KARA ведёт сразу (тяжёлые — видео, браузер, агенты — занимают два места)", sel("parallel_fixed", String(w.fixed), Array.from({ length: w.max_slots || 16 }, (_, i) => [String(i + 1), String(i + 1)]))) : ""}
    ${w.mode === "max" ? row("Задач одновременно", "сколько задач KARA ведёт параллельно в «Максимуме» (каждая задача — одно место). Много тяжёлых задач сразу (видео, браузер, агенты) забирают процессор и память сервера; если станет тормозить — уменьшите", sel("parallel_max", String(w.max_tasks), [2, 3, 4, 5, 6, 8, 10, 12, 16, 20, 24, 32].filter((n) => n <= (w.max_slots || 32)).map((n) => [String(n), String(n)]))) : ""}
    ${w.mode === "max" && w.agent_max ? row("Одному агенту одновременно", "сколько задач сразу берёт один агент по подписке (Codex, Antigravity, Copilot, Claude Code). Следующая задача уходит свободному агенту, а когда заняты все — сильным бесплатным моделям, так работают все параллельно, а не один" + (w.agents_busy && Object.keys(w.agents_busy).length ? ` · сейчас: ${Object.entries(w.agents_busy).map(([a, n]) => `${esc(a)} — ${n}`).join(", ")}` : ""), sel("agent_parallel_max", String(w.agent_max), [1, 2, 3, 4, 6, 8].map((n) => [String(n), String(n)]))) : ""}
    ${w.mode === "auto" ? row("Не больше", "потолок для режима «Авто» («Максимум» берёт все слоты)", sel("parallel_ceiling", String(w.ceiling), [2, 3, 4, 6, 8, 10, 12, 16].map((n) => [String(n), String(n)]))) : ""}
    ${s.auto_approve ? row("Авто-согласие", "решения «Да / Нет» из вкладки «Монитор»: " + esc(s.auto_approve.modes.find((x) => x.id === s.auto_approve.mode)?.about || "") + ". Каждое авто-«Да» записывается в историю задачи", sel("auto_approve", s.auto_approve.mode, s.auto_approve.modes.map((x) => [x.id, x.name]))) : ""}
    ${row("Сейчас", `одновременно до <b>${w.limit}</b> (${esc(w.why)}), занято мест: ${w.load} · ядер ${w.cpus}, памяти ${Math.round(w.mem_mb / 102.4) / 10} ГБ`, "")}
    ${row("Локальная ИИ на Kaggle", "Qwen 3.5 35B на бесплатной видеокарте Kaggle (не путать с colibri на сервере ниже). Выключите — KARA не будет её запускать и спрашивать, а видеокарта, занятая только ею, выключится и не тратит недельную квоту" + (s.kaggle_llm ? ` · сейчас: ${s.kaggle_llm.state ? esc(s.kaggle_llm.state) : s.kaggle_llm.online ? "видеокарта включена" : "не запущена"}, на неделе ${s.kaggle_llm.llm_week_h} из ${s.kaggle_llm.llm_cap_h} ч` : " · на сервере не подключена"), sw("kaggle_llm_on", !!s.kaggle_llm?.on, !s.kaggle_llm))}
    ${row("Локальная модель", "colibri (Qwen 3.6 35B) на сервере Oracle: работает без интернета и лимитов, но медленная и забирает процессор и память у параллельных задач. По умолчанию выключена. В Azure локальной модели нет: там только Windows-машина для Unity/Blender (вкладка «Экраны»)" + (lm.models?.length ? "" : " · на сервере не подключена (COLIBRI_BASE_URL)"), sw("local_model_on", lm.on, !lm.models?.length))}
  </div>` : "";
  $("#settingsBox").innerHTML = workGroup + `
  <div class="set-group"><h3>Сильные ИИ (ваши подписки)</h3>
    ${row("Claude Code", esc(c.status) + (c.available ? "" : " · установите на сервере (INSTALL_CLAUDE=1)"), sel("claude_mode", c.mode, [["OFF", "Выключен — лимиты не тратятся"], ["RESERVE", "Резерв: срочное и одобренное"], ["BALANCED", "Сбалансированно"], ["UNRESTRICTED", "Для любых задач"]]))}
    ${row("Antigravity (Google)", "сильнейший после Claude: берёт его задачи, когда Claude выключен", sw("agy_on", s.antigravity?.on, !s.antigravity?.available))}
    ${row("GitHub Copilot", "третий после Claude и Antigravity (Copilot Student, небольшой месячный лимит)", sw("copilot_on", s.copilot?.on, !s.copilot?.available))}
    ${row("ChatGPT / Codex", "агент и «мозг» через вашу подписку", sw("gpt_on", s.codex?.on, !s.codex?.available))}
    ${row("Мозг — ChatGPT", "понимание запросов, ответы и планы через ChatGPT (иначе бесплатные модели)", sw("brain_gpt", s.brain_gpt))}
    ${row("Агенты видят ключи", "значения ключей из .env уходят провайдеру модели; включайте на время (агенты и так могут просить записать ключ через «Да»)", sw("agents_secrets", s.agents_secrets))}
    ${row("Antigravity для тяжёлых задач", "дизайн-документы, код игр, большие планы", sw("agy_brain", s.agy_brain))}
  </div>
  <div class="set-group"><h3>Самоулучшение (upgrade control)</h3>
    ${row("Включено", up.watchdog ? "сам улучшает свой код, проверяет тестами, откатывает при ухудшении" : "сторож на сервере не установлен: sudo bash scripts/install_updater.sh", sw("upgrade_enabled", up.enabled))}
    ${row("Кто пишет код", "сейчас: " + esc({ "claude-code": "Claude Code", antigravity: "Antigravity", copilot: "GitHub Copilot", codex: "ChatGPT/Codex", free: "бесплатные модели" }[up.writer] || up.writer), sel("upgrade_agent", up.agent, [["auto", "Авто (Claude → ChatGPT → Antigravity → Copilot → бесплатные)"], ["claude-code", "Claude Code"], ["antigravity", "Antigravity"], ["copilot", "GitHub Copilot"], ["codex", "ChatGPT/Codex"], ["free", "Только бесплатные"]]))}
    ${row("Подряд, без ожидания", up.continuous ? `делает пункты вашего плана один за другим, а когда план пуст — придумывает улучшения сам; выкатка по одному, каждая с полным экзаменом и ревью` : "следующий цикл начинается сразу после предыдущего; несколько циклов параллельно по свободным слотам режима работы", sw("upgrade_continuous", up.continuous))}
    ${up.continuous && up.flow ? row("Режим «подряд»", `${esc(up.flow.paces.find((p) => p.id === up.flow.pace)?.about || "")}. Сейчас: до ${up.flow.cycles} циклов, идёт ${up.flow.active}; режим работы «${esc(up.flow.work_mode)}» задаёт общий потолок${up.flow.held ? ` · <b>${esc(up.flow.held)}</b>` : ""}`, sel("upgrade_pace", up.flow.pace, up.flow.paces.map((p) => [p.id, p.name]))) : ""}
    ${row("Чинить ошибки сразу", "задача упала на ошибке в коде KARA — сначала исправляет её (тесты, ревью, выкатка), потом продолжает задачу на исправленном коде; остальная работа идёт параллельно", sw("bugfix_hotfix", up.hotfix))}
    ${up.continuous ? "" : row("Как часто", "цикл раз в N часов, когда нет ваших задач", sel("upgrade_every_h", String(up.every_h), [["6", "6 ч"], ["12", "12 ч"], ["24", "24 ч"], ["48", "48 ч"]].map(([v, l]) => [v, l])))}
    ${row("Бюджет агентов", `запусков сильных агентов в сутки на самоулучшение по расписанию (сегодня ${up.agent_runs ?? 0}); остальное — вашим задачам${up.continuous ? ". <b>В режиме «подряд» не действует</b> — агенты работают без суточного лимита" : ""}`, sel("upgrade_agent_daily", String(up.agent_daily ?? 15), [["5", "5"], ["15", "15"], ["30", "30"], ["60", "60"]]))}
  </div>
  <div class="set-group"><h3>Мега-проекты (/mega)</h3>
    ${row("Этапов в день", "огромные проекты на дни: сколько этапов KARA делает за сутки; остальное время — вашим задачам и лимитам подписок", sel("mega_daily", String(s.mega_daily ?? 8), [["2", "2"], ["4", "4"], ["8", "8"], ["16", "16"], ["32", "32"]]))}
  </div>
  ${Object.keys(s.laptops).length ? `<div class="set-group"><h3>Ваш ноутбук</h3>${Object.entries(s.laptops).map(([n, p]) => row(esc(n), "можно ли KARA брать ваш ноутбук для задач", sel("laptop:" + n, p, [["ask", "Спрашивать каждый раз"], ["on", "Без вопросов"], ["off", "Никогда"]]))).join("")}</div>` : ""}
  <div class="set-group"><h3>Этот браузер</h3>
  </div>
  <div class="set-group"><h3>Внешний вид KARA</h3>
    ${row("Лицо KARA", "портрет у её сообщений и в меню; хранится на вашем сервере, видно на всех ваших устройствах", `${S.look?.avatar ? avatarImg() + " " : ""}<label class="btn small">Выбрать<input type="file" accept="image/*" id="avatarFile" hidden></label>${S.look?.avatar ? ' <button class="btn small" id="avatarClear">Убрать</button>' : ""}`)}
    ${row("Фон", "картинка за интерфейсом (например, KARA во весь экран)", `<label class="btn small">Выбрать<input type="file" accept="image/*" id="bgFile" hidden></label>${S.look?.bg ? ' <button class="btn small" id="bgClear">Убрать</button>' : ""}`)}
    ${S.look?.bg ? row("Насколько виден фон", "в этом браузере; правее — ярче картинка", `<input type="range" id="bgShow" min="0" max="100" value="${look2().show}">`) : ""}
    ${S.look?.bg ? row("Прозрачность панелей", "правее — сквозь панели виднее фон", `<input type="range" id="glassSel" min="0" max="100" value="${look2().glass}">`) : ""}
    ${row("Уведомления", "когда вкладка свёрнута: «готово», «ошибка» и вопросы «Да/Нет»", !("Notification" in window) ? '<span class="muted">не поддерживаются</span>' : Notification.permission === "granted" ? '<span class="pill">включены</span>' : Notification.permission === "denied" ? '<span class="muted">запрещены в браузере</span>' : '<button class="btn small" id="notifyBtn">Включить</button>')}
  </div>
  <div class="set-group"><h3>Система</h3>
    ${row("Имя помощника", "как называть KARA в приложении и в ответах (пусто — KARA)", `<form id="nameForm" class="row" style="gap:6px"><input id="nameInput" maxlength="30" value="${esc(s.name || "KARA")}" style="width:150px"><button class="btn small">Сохранить</button></form>`)}
    ${row("Брать новые задачи", s.mode === "FULL_AUTONOMY" ? "работает" : "пауза: " + esc(s.mode), sw("mode", s.mode === "FULL_AUTONOMY"))}
    ${row("Обновить KARA с GitHub", "соберёт новую версию и перезапустится (2–5 мин)", '<button class="btn small" id="doUpdate">Обновить</button>')}
    ${row("Тема", "KARA — в духе Detroit: Become Human; или светлая, тёмная, как в системе", `<select id="themeSel">${[["kara", "KARA (Detroit)"], ["auto", "Как в системе"], ["dark", "Тёмная"], ["light", "Светлая"]].map(([v, l]) => `<option value="${v}" ${v === theme ? "selected" : ""}>${l}</option>`).join("")}</select>`)}
    ${row("Выйти", "на этом устройстве", '<button class="btn small danger" id="logout">Выйти</button>')}
  </div>`;
}
$("#settingsBox").addEventListener("submit", async (e) => {
  if (e.target.id !== "nameForm") return;
  e.preventDefault();
  try {
    S.settings = await api("/api/settings", { method: "POST", body: { key: "assistant_name", value: $("#nameInput").value } });
    toast("Имя сохранено"); applyName(S.settings.name); renderSettings();
  } catch (err) { toast(err.message); }
});
$("#settingsBox").addEventListener("change", async (e) => {
  if (e.target.id === "nameInput") return;  // saved by the form's button
  const el = e.target;
  if (el.id === "themeSel") { setTheme(el.value); return; }
  if (el.id === "bgShow" || el.id === "glassSel") { localStorageSet(el.id === "bgShow" ? "kara.bgShow" : "kara.glass", el.value); applyLook(); return; }
  if (el.id === "bgFile" || el.id === "avatarFile") {
    const f = el.files?.[0]; if (!f) return;
    try {
      const kind = el.id === "bgFile" ? "bg" : "avatar";
      const data = await shrinkImage(f, kind === "bg" ? 1920 : 384);
      await api("/api/look", { method: "POST", body: { kind, data } });
      await loadLook(); renderSettings(); toast("Готово");
    } catch (err) { toast(err.message); }
    return;
  }
  const key = el.dataset.set; if (!key) return;
  let value = el.type === "checkbox" ? el.checked : el.value;
  if (key === "mode") value = el.checked ? "FULL_AUTONOMY" : "MAINTENANCE";
  if (key === "auto_approve" && value === "all" && !confirm("KARA будет сама отвечать «Да» на все решения, включая оплату и покупки. Включить?")) { renderSettings(); return; }
  if (["upgrade_every_h", "upgrade_agent_daily", "mega_daily", "parallel_fixed", "parallel_ceiling", "parallel_max", "agent_parallel_max"].includes(key)) value = +value;
  try { S.settings = await api("/api/settings", { method: "POST", body: { key, value } }); renderSettings(); toast("Сохранено"); }
  catch (err) { toast(err.message); loadSettings(); }
});
$("#settingsBox").addEventListener("input", (e) => {  // the sliders preview live while dragged
  if (e.target.id === "bgShow" || e.target.id === "glassSel") { localStorageSet(e.target.id === "bgShow" ? "kara.bgShow" : "kara.glass", e.target.value); applyLook(); }
});
$("#settingsBox").addEventListener("click", async (e) => {
  if (e.target.id === "bgClear" || e.target.id === "avatarClear") {
    await api("/api/look", { method: "POST", body: { kind: e.target.id === "bgClear" ? "bg" : "avatar", clear: true } });
    await loadLook(); renderSettings(); return;
  }
  if (e.target.id === "logout") { await api("/api/logout", { method: "POST" }); showLogin(); }
  if (e.target.id === "doUpdate") {
    if (!confirm("Обновить KARA сейчас? Он перезапустится на пару минут.")) return;
    if (!S.conv) await ensureConv("Система");
    await api(`/api/convs/${S.conv}/send`, { method: "POST", body: { text: "/update" } }); toast("Обновление запущено, результат придёт в Telegram");
  }
});
function setTheme(t) { if (t === "auto") delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = t; localStorageSet("bruce.theme", t); }
setTheme(localStorageGet("bruce.theme") || "kara");

// ---------- planner: the plan of improvements and scheduled tasks ----------
const UP_ST = { queued: "в очереди", working: "в работе", deployed: "выкачено", kept: "прижилось", reverted: "откачено", rejected: "отклонено", failed: "не вышло", idle: "нечего делать", dismissed: "убрано" };
const UP_PILL = { queued: "pending", working: "running", deployed: "completed", kept: "completed", reverted: "failed", rejected: "failed", failed: "failed", idle: "paused", dismissed: "cancelled" };
const PRIO_RU = { high: "срочно", normal: "", low: "потом" };
const fmtDT = (t) => t ? new Date(t * 1000).toLocaleString("ru", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—";
const toLocalInput = (t) => { const d = new Date(t * 1000 - new Date().getTimezoneOffset() * 60000); return d.toISOString().slice(0, 16); };
const fromLocalInput = (v) => v ? new Date(v).getTime() / 1000 : null;
let planData = null;
async function loadPlan() {
  const d = planData = await api("/api/plan");
  const u = d.upgrade;
  $("#upStatus").innerHTML = `${u.enabled ? "Самоулучшение включено" : "Самоулучшение выключено (включить — Настройки)"}${u.enabled && u.next_cycle_at ? ` · следующий цикл ≈ ${fmtDT(Math.max(u.next_cycle_at, d.now))}` : ""}${u.cycle ? ` · сейчас идёт цикл <a data-open-task="${u.cycle.id}">#${u.cycle.id}</a>` : ""}<br>${esc(u.agent_line)}`;
  $("#planList").innerHTML = u.queue.map((i, k) => `<div class="pitem ${i.status}" draggable="${i.status === "queued"}" data-n="${i.n}">
      <span class="handle" title="перетащите">${i.status === "queued" ? "⋮⋮" : "•"}</span>
      <div class="txt"><b>${k + 1}.</b> ${esc(i.text)}<div class="meta">${i.source === "bruce" ? '<span class="pill bruce">предложил KARA</span>' : i.source !== "владелец" ? `<span class="pill">${esc(i.source)}</span>` : ""}${PRIO_RU[i.priority] ? `<span class="pill ${i.priority}">${PRIO_RU[i.priority]}</span>` : ""}${i.not_before ? `<span class="pill">не раньше ${fmtDT(i.not_before)}</span>` : ""}<span class="pill ${UP_PILL[i.status]}">${UP_ST[i.status]}</span>${i.task ? `<a data-open-task="${i.task}" class="small">цикл #${i.task}</a>` : ""}</div></div>
      <div class="acts">${i.status === "queued" ? `<button data-pa="up" title="выше">↑</button><button data-pa="down" title="ниже">↓</button><button data-pa="now" title="сделать сейчас">▶</button><button data-pa="edit" title="изменить"></button><button data-pa="drop" title="убрать">✕</button>` : ""}</div></div>`).join("") || '<div class="muted card">План пуст. Добавьте, что улучшить, — или KARA сама выберет по журналу качества.</div>';
  $("#planHist").innerHTML = u.history.map((i) => `<div class="pitem"><span class="handle">${{ deployed: "✓", kept: "✓", reverted: "↩", rejected: "✕", failed: "!", idle: "·", dismissed: "✕" }[i.status] || "•"}</span>
      <div class="txt">${esc(i.text)}<div class="meta"><span class="pill ${UP_PILL[i.status]}">${UP_ST[i.status] || i.status}</span>${i.source === "bruce" ? '<span class="pill bruce">KARA</span>' : ""}${i.task ? `<a data-open-task="${i.task}" class="small">цикл #${i.task}</a>` : ""}<span class="small muted">${fmtDT(i.finished_at || i.at)}</span></div>${i.result ? `<div class="small muted">${esc(i.result)}</div>` : ""}</div>
      <div class="acts"><button data-pa="again" data-n="${i.n}" title="в план снова">↻</button></div></div>`).join("") || '<div class="muted small">Пока пусто.</div>';
  renderBugs(d.bugs);
  const opts = d.models.map((m) => `<option value="${esc(m.id)}">${esc(m.label)}</option>`).join("");
  $$(".schModel").forEach((sel) => { const v = sel.value; sel.innerHTML = opts; sel.value = v || ""; });
  if (!$("#schWhen").value) $("#schWhen").value = toLocalInput(d.now + 3600);
  const label = (id) => (d.models.find((m) => m.id === id) || { label: id }).label;
  $("#schedList").innerHTML = d.schedules.map((r) => `<div class="sitem ${r.enabled ? "" : "off"}" data-sid="${r.id}">
      <div class="top"><span class="pill">${r.id}</span><b title="${esc(r.text)}">${esc(r.title)}</b><label class="switch"><input type="checkbox" data-sa="toggle" ${r.enabled ? "checked" : ""}><span></span></label></div>
      <div class="small">${esc(r.describe)} · ${r.enabled ? "следующий: <b>" + fmtDT(r.next_at) + "</b>" : "выключено"} · ${esc(r.where)}</div>
      <div class="small muted">${esc(r.model ? label(r.model) : "Авто")}${r.runs ? ` · запусков: ${r.runs}` : ""}${r.last_task ? ` · последний <a data-open-task="${r.last_task}">#${r.last_task}</a> ${r.last_status ? pill(r.last_status) : ""}` : ""}${r.last_note && !r.last_task ? " · " + esc(r.last_note) : ""}</div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:4px"><select data-sa="model" class="small">${d.models.map((m) => `<option value="${esc(m.id)}" ${m.id === (r.model || "") ? "selected" : ""}>${esc(m.label)}</option>`).join("")}</select><button class="btn small" data-sa="run">▶ Сейчас</button><button class="btn small danger" data-sa="del">Удалить</button></div></div>`).join("") || `<div class="muted card">Заданий по расписанию нет. Время — ${esc(d.tz)}.</div>`;
}
function renderBugs(b) {
  if (!b) return;
  const c = b.counts || {};
  $("#bugStatus").innerHTML = `<div style="display:flex;align-items:center;gap:10px;margin-bottom:6px"><label class="switch" title="авто-исправление" style="flex:none"><input type="checkbox" id="bugAuto" ${b.auto ? "checked" : ""}><span></span></label><span>Авто-исправление ${b.auto ? "включено" : "выключено"}${b.auto && !b.upgrade_on ? " — <b>работает, когда включено самоулучшение</b>" : ""}</span></div>Открыто ${c.open || 0} (к исправлению ${c.fixable || 0}) · исправляю ${c.fixing || 0} · исправлено ${(c.fixed || 0) + (c.verified || 0)} · ждут вас ${c.stuck || 0} <button class="btn small" id="bugScan" title="пройтись по старым ошибкам">↻ Старые ошибки</button>`;
  const f = b.finder || {}, fl = f.last;
  $("#bugStatus").innerHTML += `<div style="display:flex;align-items:center;gap:10px;margin-top:10px;flex-wrap:wrap"><label class="switch" title="обходы bug finder" style="flex:none"><input type="checkbox" id="finderOn" ${f.enabled ? "checked" : ""}><span></span></label><span>Bug finder ${f.enabled ? `ищет ошибки раз в ${f.every_h} ч` : "выключен"}${fl ? ` · последний обход ${fmtDT(fl.at)}: проверено ${fl.checked}, проблем ${fl.found}` : " · ещё не запускался"}</span><button class="btn small" id="finderHunt">Найти ошибки сейчас</button>${f.conv ? `<a class="small" data-open-conv="${f.conv}">отчёты</a>` : ""}</div>${fl && fl.problems.length ? `<div class="small muted">${fl.problems.slice(0, 5).map(esc).join("<br>")}</div>` : ""}`;
  const shown = b.items.filter((x) => !["verified", "ignored"].includes(x.status) || S.bugAll);
  $("#bugList").innerHTML = shown.map((x) => `<div class="pitem" data-bug="${x.id}">
      <span class="handle">${x.status === "fixing" ? "…" : x.status === "open" ? "!" : x.status === "stuck" ? "‖" : x.status === "ignored" ? "–" : "✓"}</span>
      <div class="txt"><b>B${x.id}</b> ${esc(x.title)}<div class="meta"><span class="pill">${esc(x.status_ru)}</span><span class="pill ${x.kind === "code" ? "failed" : x.kind === "external" ? "paused" : "pending"}">${esc(x.kind_ru)}</span><span class="pill">×${x.count}</span><span class="small muted">последний раз ${fmtDT(x.last_at)}</span>${x.fix_task ? `<a data-open-task="${x.fix_task}" class="small">цикл #${x.fix_task}</a>` : ""}</div>${x.note ? `<div class="small muted">${esc(x.note)}</div>` : ""}</div>
      <div class="acts"><button data-ba="info" title="подробно"></button>${["open", "stuck"].includes(x.status) ? `<button data-ba="fix" title="исправить сейчас"></button><button data-ba="ignore" title="не исправлять"></button>` : ""}${["ignored", "fixed", "verified"].includes(x.status) ? `<button data-ba="reopen" title="открыть снова">↻</button>` : ""}</div></div>`).join("")
    + `<button class="btn small wide" id="bugAllBtn">${S.bugAll ? "Скрыть исправленные" : "Показать и исправленные"}</button>`;
  if (!b.items.length) $("#bugList").innerHTML = '<div class="muted card">Ошибок не найдено.</div>';
}
$("#bugStatus").addEventListener("change", async (e) => {
  if (e.target.id !== "bugAuto" && e.target.id !== "finderOn") return;
  const body = e.target.id === "bugAuto" ? { auto: e.target.checked } : { finder: e.target.checked };
  try { await api("/api/bugs", { method: "POST", body }); } catch (err) { toast(err.message); }
  loadPlan();
});
$("#bugStatus").addEventListener("click", async (e) => {
  const conv = e.target.closest("[data-open-conv]");
  if (conv) { await loadConvs(); go("chat"); openConv(+conv.dataset.openConv); return; }
  if (e.target.id !== "bugScan" && e.target.id !== "finderHunt") return;
  const body = e.target.id === "bugScan" ? { scan: true } : { hunt: true };
  try { const r = await api("/api/bugs", { method: "POST", body }); toast(r.message); } catch (err) { toast(err.message); }
  loadPlan();
});
$("#bugList").addEventListener("click", async (e) => {
  if (e.target.id === "bugAllBtn") { S.bugAll = !S.bugAll; renderBugs(planData.bugs); return; }
  const b = e.target.closest("[data-ba]"); if (!b) return;
  const id = b.closest("[data-bug]").dataset.bug, act = b.dataset.ba;
  try {
    if (act === "info") { const r = await api("/api/bugs/" + id); modal(`<h3>Ошибка B${id}</h3><pre class="pre">${esc(r.report)}</pre>`); return; }
    if (act === "fix" && !confirm("Исправить эту ошибку сейчас? KARA найдёт причину, исправит код, проверит тестами и выкатит.")) return;
    const r = await api(`/api/bugs/${id}/${act}`, { method: "POST" }); toast(r.message.split("\n")[0]);
  } catch (err) { toast(err.message); }
  loadPlan();
});
$("#ideaForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/plan/items", { method: "POST", body: { text: $("#ideaText").value, priority: $("#ideaPrio").value, not_before: fromLocalInput($("#ideaWhen").value) } });
  $("#ideaText").value = ""; $("#ideaWhen").value = ""; toast("Добавлено в план"); loadPlan();
});
$("#planList").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-pa]"); if (!b) return;
  const it = b.closest("[data-n]"), n = it.dataset.n, act = b.dataset.pa;
  try {
    if (act === "up" || act === "down") {
      const ns = $$("#planList .pitem.queued").map((x) => x.dataset.n), k = ns.indexOf(n), j = act === "up" ? k - 1 : k + 1;
      if (j < 0 || j >= ns.length) return; [ns[k], ns[j]] = [ns[j], ns[k]];
      await api("/api/plan/items/reorder", { method: "POST", body: { order: ns } });
    } else if (act === "now") {
      if (!confirm("Начать цикл самоулучшения с этим пунктом сейчас?")) return;
      const r = await api(`/api/plan/items/${n}/now`, { method: "POST" }); toast("Начал цикл #" + r.task_id);
    } else if (act === "edit") {
      const cur = planData.upgrade.queue.find((i) => String(i.n) === n);
      const t = prompt("Что улучшить:", cur?.text || ""); if (t === null || !t.trim()) return;
      const p = prompt("Приоритет: high (срочно), normal или low (потом)", cur?.priority || "normal");
      await api(`/api/plan/items/${n}`, { method: "PATCH", body: { text: t, ...(p ? { priority: p.trim() } : {}) } });
    } else if (act === "drop") {
      if (!confirm("Убрать этот пункт из плана?")) return;
      await api(`/api/plan/items/${n}`, { method: "PATCH", body: { status: "dismissed" } });
    }
  } catch (err) { toast(err.message); }
  loadPlan();
});
$("#planHist").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-pa=again]"); if (!b) return;
  try { await api(`/api/plan/items/${b.dataset.n}`, { method: "PATCH", body: { status: "queued" } }); toast("Снова в плане"); } catch (err) { toast(err.message); }
  loadPlan();
});
// drag and drop (mouse; on phones the ↑↓ buttons)
let dragN = null;
$("#planList").addEventListener("dragstart", (e) => { const it = e.target.closest(".pitem.queued"); if (!it) return; dragN = it.dataset.n; it.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; });
$("#planList").addEventListener("dragend", (e) => { e.target.closest(".pitem")?.classList.remove("dragging"); $$("#planList .over").forEach((x) => x.classList.remove("over")); });
$("#planList").addEventListener("dragover", (e) => { const it = e.target.closest(".pitem.queued"); if (!it || !dragN) return; e.preventDefault(); $$("#planList .over").forEach((x) => x.classList.remove("over")); it.classList.add("over"); });
$("#planList").addEventListener("drop", async (e) => {
  e.preventDefault(); const it = e.target.closest(".pitem.queued"); if (!it || !dragN || it.dataset.n === dragN) return;
  const ns = $$("#planList .pitem.queued").map((x) => x.dataset.n).filter((x) => x !== dragN);
  ns.splice(ns.indexOf(it.dataset.n), 0, dragN); dragN = null;
  await api("/api/plan/items/reorder", { method: "POST", body: { order: ns } }); loadPlan();
});
$("#schRepeat").addEventListener("change", () => {
  const v = $("#schRepeat").value;
  $("#schWhen").classList.toggle("hidden", v !== "once"); $("#schAt").classList.toggle("hidden", v === "once" || v === "hours");
  $("#schHoursBox").classList.toggle("hidden", v !== "hours"); $("#schDays").classList.toggle("hidden", v !== "custom");
});
const DAYSETS = { daily: [0, 1, 2, 3, 4, 5, 6], weekdays: [0, 1, 2, 3, 4], weekends: [5, 6] };
function schTarget() { return $("#schWhere").value === "chat" && S.conv ? S.conv : null; }
$("#schedForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const v = $("#schRepeat").value, body = { text: $("#schText").value, model: $("#schModel").value, conv: schTarget() };
  if (v === "once") Object.assign(body, { repeat: "once", next_at: fromLocalInput($("#schWhen").value) });
  else if (v === "hours") Object.assign(body, { repeat: "hours", every_h: +$("#schHours").value });
  else Object.assign(body, { repeat: "days", at: $("#schAt").value, days: v === "custom" ? $$("#schDays input:checked").map((x) => +x.value) : DAYSETS[v] });
  try { await api("/api/schedules", { method: "POST", body }); $("#schText").value = ""; toast("Запланировано"); loadPlan(); } catch (err) { toast(err.message); }
});
$("#quickSched").addEventListener("submit", async (e) => {
  e.preventDefault();
  try { await api("/api/schedules", { method: "POST", body: { phrase: $("#quickText").value, model: $("#quickModel").value, conv: schTarget() } }); $("#quickText").value = ""; toast("Запланировано"); loadPlan(); }
  catch (err) { toast(err.message); }
});
$("#schedList").addEventListener("change", async (e) => {
  const sid = e.target.closest("[data-sid]")?.dataset.sid, act = e.target.dataset.sa; if (!sid) return;
  try {
    if (act === "toggle") await api("/api/schedules/" + sid, { method: "PATCH", body: { enabled: e.target.checked } });
    if (act === "model") { await api("/api/schedules/" + sid, { method: "PATCH", body: { model: e.target.value } }); toast("Модель сохранена"); }
  } catch (err) { toast(err.message); }
  loadPlan();
});
$("#schedList").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-sa]"); if (!b) return;
  const sid = b.closest("[data-sid]").dataset.sid;
  try {
    if (b.dataset.sa === "run") { const r = await api(`/api/schedules/${sid}/run`, { method: "POST" }); toast(r.task_id ? "Запущено: #" + r.task_id : r.reply); }
    if (b.dataset.sa === "del") { if (!confirm("Удалить задание из расписания?")) return; await api("/api/schedules/" + sid, { method: "DELETE" }); }
  } catch (err) { toast(err.message); }
  loadPlan();
});

// ---------- live feed (polling) ----------
const EV_RU = { created: "создана", running: "начала работу", completed: "готово", failed: "ошибка", cancelled: "отменена", waiting: "ждёт", pending: "в очереди", handoff: "передача", progress: "ход работы", approval: "решение", deferred: "отложена", paused: "пауза" };
function startFeed() { stopFeed(); pollFeed(true); S.feedTimer = setInterval(() => { if (!document.hidden) pollFeed(); }, 2500); }
function stopFeed() { clearInterval(S.feedTimer); S.feedTimer = null; }
document.addEventListener("visibilitychange", () => { if (!document.hidden && S.feedTimer) pollFeed(); });
let polling = false, lastRefresh = 0;
async function pollFeed(first) {
  if (polling) return; polling = true;
  try {
    const d = await api(`/api/feed?since=${S.lastEvent}&calls=${S.lastCall}`);
    setOnline(true);
    const newEv = d.events.filter((e) => e.id > S.lastEvent), newCalls = d.calls.filter((c) => c.id > S.lastCall);
    S.lastEvent = Math.max(S.lastEvent, d.last_event); S.lastCall = Math.max(S.lastCall, d.last_call);
    const feed = $("#feed"), cf = $("#callFeed");
    for (const e of newEv) feed.insertAdjacentHTML("afterbegin", `<div class="fe ${first ? "" : "new"}" data-open-task="${e.task_id}"><span class="tm">${hhmm(e.at)}</span><div class="tx"><div>#${e.task_id} ${KIND[e.kind] || e.kind}: <b>${EV_RU[e.event] || esc(e.event)}</b></div><div class="d">${esc(e.detail || e.goal || "")}</div></div></div>`);
    for (const c of newCalls) cf.insertAdjacentHTML("afterbegin", `<div class="fe ${first ? "" : "new"}" data-call="${c.id}"><span class="tm">${hhmm(c.at)}</span><div class="tx"><div><span class="dot ${c.ok ? "on" : "bad"}" style="display:inline-block"></span> <b>${esc(c.model)}</b> ${c.task_id ? "· #" + c.task_id : ""} · ${ms(c.latency_ms)}</div><div class="d">${esc((c.ok ? c.output : c.error) || "").replace(/\s+/g, " ").slice(0, 160)}</div></div></div>`);
    if (!first) notifyAbout(newEv);
    while (feed.children.length > 150) feed.lastChild.remove();
    while (cf.children.length > 150) cf.lastChild.remove();
    const run = d.running?.length || 0, ap = d.approvals.length, act = (d.counts.pending || 0) + (d.counts.running || 0) + (d.counts.waiting || 0);
    $("#statusPill").textContent = `${run ? "работает " + run : "ждёт задач"}${ap ? " · " + ap : ""}${d.mode !== "FULL_AUTONOMY" ? " · пауза: " + d.mode : ""}`;
    setLed(ap ? "alert" : run ? "busy" : "idle", ap ? `KARA ждёт вашего «Да» (${ap})` : run ? `KARA работает: ${run}` : "KARA свободна");
    const st = d.stability; $("#stab").classList.toggle("hidden", st == null);
    if (st != null) { $("#stabVal").textContent = st + "%"; $("#stabBar").style.width = st + "%"; $("#stab").dataset.level = st >= 80 ? "ok" : st >= 50 ? "warn" : "bad"; }
    $("#badgeApprovals").textContent = ap; $("#badgeApprovals").classList.toggle("hidden", !ap);
    if (d.requests != null) { if (S.reqOpen != null && d.requests > S.reqOpen && S.view !== "requests") toast("KARA просит вас помочь — вкладка «Просьбы»"); S.reqOpen = d.requests; setReqBadge(d.requests); }
    $("#badgeTasks").textContent = act; $("#badgeTasks").classList.toggle("hidden", !act);
    if (!first && S.view === "chat" && S.convLive && !newEv.length) loadMessages();
    if (!first && (newEv.length || (S.view === "models" && newCalls.length)) && Date.now() - lastRefresh > 1500) {
      lastRefresh = Date.now();
      if (S.view === "chat") { if (S.conv && (S.convLive || newEv.some((e) => e.chat_id === -9000000 - S.conv || S.tasks[e.task_id]))) loadMessages(); }
      else if (S.view !== "settings") refreshView();
    }
  } catch (err) { if (err.message !== "login") setOnline(false); }
  finally { polling = false; }
}
// browser notifications while the tab is in the background: results and questions «Да/Нет»
function notifyAbout(events) {
  if (!document.hidden || !("Notification" in window) || Notification.permission !== "granted") return;
  for (const e of events.filter((x) => ["completed", "failed", "waiting", "approval"].includes(x.event) && !["step", "reflect"].includes(x.kind)).slice(0, 3)) {
    const n = new Notification(`KARA · #${e.task_id} ${EV_RU[e.event] || e.event}`, { body: (e.goal || e.detail || "").slice(0, 200), icon: "/static/icon.svg", tag: "task-" + e.task_id });
    n.onclick = () => { window.focus(); openTask(e.task_id); n.close(); };
  }
}
function askNotify() {
  if (!("Notification" in window)) { toast("Этот браузер не умеет уведомления"); return; }
  Notification.requestPermission().then((p) => { toast(p === "granted" ? "Уведомления включены" : "Уведомления не разрешены в браузере"); loadSettings(); });
}
function setOnline(on) { S.online = on; $("#liveDot").classList.toggle("on", on); if (!on) setLed("off", "нет связи с KARA"); }

if ("serviceWorker" in navigator && window.isSecureContext) navigator.serviceWorker.register("/sw.js").catch(() => {});
boot();

// ---------- live: what every model and agent is doing right now ----------
const LIVE_OPEN = new Set();  // cards whose request the owner unfolded
let liveTimer = null;
const secs = (v) => v < 60 ? Math.floor(v) + " с" : Math.floor(v / 60) + " мин " + Math.floor(v % 60) + " с";
function taskLine(t) {
  if (!t) return '<span class="muted">без задачи</span>';
  const root = t.root ? ` <span class="muted">· для #${t.root.id} ${esc(t.root.goal.slice(0, 60))}</span>` : "";
  return `<a data-open-task="${t.id}">#${t.id}</a> <span class="pill">${esc(KIND[t.kind] || t.kind)}</span> ${esc(t.goal.slice(0, 120))}${t.stage ? ` <span class="pill">этап: ${esc(t.stage)}</span>` : ""}${root}`;
}
async function loadLive() {
  clearTimeout(liveTimer);
  let d;
  try { d = await api("/api/live"); } catch { d = null; }
  if (S.view !== "live") return;
  if (d) {
    const busy = d.busy;
    $("#liveBusy").innerHTML = busy.map((e) => {
      const src = e.source === "agent" ? "агент-программист" : "модель";
      const tried = e.tried.length > 1 ? `<div class="small muted">пробовал по очереди: ${e.tried.map(esc).join(" → ")}</div>` : "";
      const out = e.output ? `<div class="small muted">Что делает (вывод в реальном времени):</div><pre class="stream" data-stream="${e.id}">${esc(e.output.slice(-6000))}</pre>`
        : '<div class="small muted">ждёт ответа модели…</div>';
      const think = e.thinking ? `<div class="small muted">Как думает:</div><pre class="stream think">${esc(e.thinking.slice(-3000))}</pre>` : "";
      const open = LIVE_OPEN.has(e.id);
      return `<div class="card live-card"><div class="top"><span class="dot on pulse"></span><b>${esc(e.model === "—" ? "выбирает модель" : e.model)}</b> <span class="pill">${src}</span><span class="muted small" style="margin-left:auto">${secs(e.elapsed_s)}</span>${e.task ? `<button class="btn small" data-hint="${e.task.root?.id || e.task.id}" title="Подсказка дойдёт до следующих шагов">Подсказать</button><button class="btn small danger" data-cancel="${e.task.root?.id || e.task.id}" title="Отменить всю задачу">Остановить</button>` : ""}</div>
        <div class="small">${taskLine(e.task)}</div>${tried}
        <details data-live="${e.id}" ${open ? "open" : ""}><summary class="small">Что ему поручили</summary><pre class="stream">${esc(e.prompt.slice(-4000))}</pre></details>
        ${think}${out}</div>`;
    }).join("") || '<div class="muted">Сейчас никто не работает — KARA свободна.</div>';
    $$("#liveBusy pre[data-stream]").forEach((p) => (p.scrollTop = p.scrollHeight));
    $("#badgeLive").textContent = busy.length; $("#badgeLive").classList.toggle("hidden", !busy.length);
    $("#liveTasks").innerHTML = d.tasks.map((t) => `<div class="row-item" data-open-task="${t.id}"><div class="top">${taskLine(t)} ${pill(t.status, t)}</div>${t.last_event ? `<div class="sub">${esc(t.last_event.event)}${t.last_event.detail ? ": " + esc(t.last_event.detail.slice(0, 200)) : ""} · ${ago(t.last_event.at)}</div>` : ""}</div>`).join("") || '<div class="muted">Нет задач в работе.</div>';
    $("#liveRoster").innerHTML = d.roster.map((m) => `<div class="card model ${m.busy ? "busy" : ""}"><div class="top"><span class="dot ${m.busy ? "on pulse" : m.last_ok ? "" : "bad"}"></span><b>${esc(m.model)}</b><span class="pill">${m.source === "agent" ? "агент" : "модель"}</span></div>
      <div class="small muted">${m.busy ? "работает сейчас" : "последний раз " + ago(m.last_at)} · за сутки ${m.stats.calls} выз., ошибок ${m.stats.failed}, в среднем ${ms(m.stats.avg_ms)}</div>
      ${m.last_task ? `<div class="small">Последняя задача: ${taskLine(m.last_task)}</div>` : ""}
      ${m.last_thinking ? `<div class="small muted">Думал: ${esc(m.last_thinking.slice(0, 200))}</div>` : ""}
      ${m.last_output ? `<div class="small">Ответил: ${esc(m.last_output.slice(0, 200))}</div>` : ""}
      <a class="small" data-calls-of="${esc(m.model)}">все вызовы</a></div>`).join("") || '<div class="muted">Модели ещё ничего не делали.</div>';
  }
  liveTimer = setTimeout(loadLive, 1500);
}
$("#liveBusy").addEventListener("toggle", (e) => { const d = e.target.closest("details[data-live]"); if (d) (d.open ? LIVE_OPEN.add(+d.dataset.live) : LIVE_OPEN.delete(+d.dataset.live)); }, true);
$("#liveRoster").addEventListener("click", (e) => { const a = e.target.closest("[data-calls-of]"); if (a) { S.callsModel = a.dataset.callsOf; go("models"); loadCalls(true); } });
