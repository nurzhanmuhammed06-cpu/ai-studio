# Передача проекта KARA другому ИИ-ассистенту (03.12.2026)

Ты продолжаешь разработку **KARA** — автономной ИИ-студии, которой владелец управляет из Telegram.
Репозиторий: `github.com/nurzhanmuhammed06-cpu/ai-studio`, рабочая ветка **`claude/fervent-cerf-3az1e7`**
(пушить только в неё, PR не создавать без просьбы). Владелец — студент, говорит по-русски и плохо понимает
английский: **все ответы ему — только по-русски**, команды давать готовыми к вставке, по одной в блоке.
Он не программист: объясняй просто, по шагам, проси скриншоты при ошибках.

## Цель владельца
Полностью автономная, самоулучшающаяся система для очень сложных задач (на дни и недели): делать игры
(HTML5, Unity), 3D (Blender), графику (Photoshop/GIMP), ролики, сайты, программы; управлять виртуальными
машинами, в т.ч. мышью и клавиатурой (computer use) для программ без командной строки. Главное — **бесплатно**:
бесплатные тарифы, пробные периоды, студенческие предложения.

## Жёсткие правила
- Секреты (ключи, токены, .env) не коммитить, не показывать, не сохранять в память. Ключи живут в `.env` на сервере.
- Не обходить и не решать капчи автоматически (только передача владельцу: он вводит текст с картинки).
- Не крутить много аккаунтов одного сервиса ради обхода лимитов (нарушает правила провайдеров).
- Необратимые действия (оплата, удаление, отправка от имени владельца) — только после его «Да» (кнопки в Telegram).
- Не включать платные тарифы без явной просьбы.

## Архитектура (Python 3.13, asyncio, модульный монолит)
- `app/main.py` — запуск, фоновые циклы (бэкап, здоровье, режимы, автовыключение ВМ), Worker API.
- `app/bot.py` — Telegram (aiogram 3): команды, кнопки «Да/Нет», уведомления (`notify_owner`).
- `app/tasks.py` (TaskEngine, SQLite WAL) + `app/executor.py` — персистентная очередь, пул исполнителей,
  исключения `Deferred` (перепроверить позже), `Suspend` (ждать подзадачи), `NeedsApproval`, `PermanentError`.
- `app/router/` — Model Router по бесплатным OpenAI-совместимым API (Gemini, Groq, Cerebras (GitHub Models закрыт 30.07.2026),
  OpenRouter, Cohere) с переключением при сбое, лимитами RPM/RPD; список моделей `data/models.yaml`.
- `app/manager.py` — чат, планы, синтез; `_ask(strong=True)` идёт к сильнейшим моделям (качество ≥8) или к
  «мозгу» GPTBrain (Codex CLI, если есть подписка). `app/critic.py` — самопроверка ответов.
- `app/awareness.py` — снимок состояния системы в системный промпт (бот понимает «что сейчас происходит»).
- `app/intent.py` — распознавание запросов без команд → вид задачи (deep, unity, blender, image, project, code, web, video…).
- `app/dispatch.py` — создание задач и ответ «принято».
- `app/studio.py` — «игра как студия» (/deep): дизайн-док → этапы → агент-программист → плейтест в Chromium
  (`app/playtest.py`: FPS, ошибки JS, пустой/застывший canvas, скриншоты) → судья → доработки.
- `app/mega.py` — мега-проект на дни (/mega, «своя AI-студия», «огромная платформа»): архитектура и фазы на «Да» →
  каждая фаза планируется, когда до неё дошли (по реальным файлам и docs/PROGRESS.md) → этапы: агент-программист,
  тесты в песочнице, судья, доработки → git-коммит в папке проекта. Темп: `mega_daily` этапов в сутки (по умолчанию 8).
- `app/coder.py` — агент-программист: внешние CLI-агенты (`app/cli_agents.py`: Antigravity `agy`, Codex,
  Claude Code) по очереди, иначе свой цикл инструментов на бесплатных моделях в песочнице (`sandbox/`).
- `app/web_agent.py` — браузер Playwright, капча передаётся владельцу; `app/video.py` — ролики через ffmpeg.
- `app/azure_vm.py` — включение/выключение Azure Windows-ВМ через Azure Function relay (`azure/vm_relay`).
- **R4 (сделано сегодня):** `app/workers.py` (WorkerHub: рабочие, задания, аренда с продлением, идемпотентные
  ключи), `app/worker_api.py` (aiohttp, Bearer WORKER_TOKEN, порт 8787, через Tailscale), `app/remote.py`
  (задачи `remote` = /win PowerShell, `unity`, `blender`, `image` = Photoshop если установлен, иначе GIMP;
  ошибки сборки/скрипта уходят модели на исправление до 3 раз; автозапуск ВМ, если рабочий не в сети;
  `idle_vm_check` выключает ВМ после 20 мин простоя), `worker/agent.py` (рабочий только на stdlib:
  shell/unity/blender/photoshop/gimp, Unity batchmode `-executeMethod WayneBuild.BuildWindows`, скриншот
  через `-wayne-shot`), `worker/install.ps1` (Tailscale + портативный Python + автозапуск), `docs/09-worker.md`.
- **Antigravity как «тяжёлый мозг»** (`AgyBrain` в `app/cli_agents.py`): вызовы `manager._ask(..., heavy=True)`
  (план задачи, дизайн-док /deep, код Unity-игр и исправления, скрипты Blender/GIMP) сначала идут в Antigravity,
  не больше 40 в сутки (остальное — для кода в /deep и /code); при лимите — 30 мин отдыха и бесплатные модели.
  Обычные вызовы (чат, роутинг, судьи) — на быстрых бесплатных. `/brain agy on|off`.
- **Картинки без GIMP** (`RemoteRunner._draw`): если GIMP не справился за 3 попытки или Windows-машины нет,
  модель рисует картинку SVG/CSS-страницей, Chromium на сервере снимает PNG (с прозрачным фоном для спрайтов).
  В подсказке GIMP — шпаргалка по API GIMP 3 (модели его плохо знают; падали на Gegl.Buffer.get_format).
- **/update** (`app/self_update.py`, `scripts/wayne_updater.sh`, `scripts/install_updater.sh`): бот кладёт
  `var/update/request.json`, systemd-служба `wayne-update.path` на хосте делает git fetch → ff → `docker compose
  build` → `up -d`, ждёт `var/update/booted` от нового бота до 4 мин, иначе откатывает коммит и пересобирает
  старую версию; результат (`result.json`) бот присылает владельцу (`update_watch` в main). Установка один раз:
  `sudo bash scripts/install_updater.sh` в ~/ai-studio на сервере.
- **Computer use** (/pc, задача `desktop`; `app/desktop.py`, `job_desktop` в `worker/agent.py`): второй рабочий
  `agent.py --desktop` (задача планировщика WayneDesktop при входе, автологон через Sysinternals Autologon)
  делает действия и снимок экрана через ctypes (user32 SendInput, gdi32 BitBlt, свой PNG-кодер). Ядро даёт
  снимок со шкалой (Pillow, ширина до 1280, координаты масштабируются обратно) модели vision → до 5 действий
  за шаг, до 40 шагов; рискованные шаги (`confirm` от модели, слова RISKY, пароли/карты) — через «Да».
- **Качество медиа** (`app/assets.py`): сначала готовые бесплатные ресурсы, потом генерация. Unity: модели
  Poly Haven (CC0, FBX+текстуры), музыка/звуки Openverse (CC0/CC BY, `Assets/CREDITS.txt`), картинки — SDXL
  на Kaggle (иконки с прозрачностью — GIMP). Blender: HDRI и PBR-текстуры Poly Haven во входных файлах задания
  (`IN_DIR`, агент 6), рендер 1920×1080. Ролики (`app/video.py`): редактор оценивает сценарий и переписывает
  слабый, 1080p30, несколько стоковых клипов на сцену, музыка Openverse с приглушением под голос, −14 LUFS,
  вшитые субтитры + .srt, главы и авторы в youtube.txt, обложка из кадра.
- **Локальная ИИ на сервере — Qwen 4 35B-A3B через llama.cpp** (с 06.12.2026; до этого Qwen 3.6 через colibri,
  который Qwen 4 пока не умеет). ~6 ток/с на CPU A1 (замер), модель `qwen4-local` (провайдер `colibri`,
  `local: true`, `COLIBRI_BASE_URL`, тот же адрес шлюза docker-сети и порт 8010). Служба systemd `kara-llm`,
  установка — `scripts/qwen4_service.sh`; llama.cpp собран в ~/qwen4/llama.cpp, модель ~/qwen4/m (UD-IQ3_XXS:
  17 ГБ весов + 11,5 ГБ таблицы «engram», которая читается с диска по требованию). Размышления выключены
  (`--reasoning off`): на CPU они стоят минуты. colibri остался на диске, служба `colibri` выключена; вернуть:
  `sudo systemctl disable --now kara-llm && sudo systemctl enable --now colibri`.
- **Встроенные генераторы моделей** (`app/native_media.py`, 05.12.2026, «если у модели лучше — пусть её методы»):
  голос в роликах — Gemini TTS (gemini-3.8-flash-tts, бесплатно), один голос на ролик (сбой посередине → весь
  ролик переозвучивается своим голосом); музыка — Lyria RealTime (websocket, 48 кГц стерео, бесплатно) для фона
  роликов и задач `music` вместо MusicGen; картинки — Gemini image первыми (на Free Tier сейчас limit 0 → отдыхают
  сутки, работает SDXL). Видео (Veo нет на ключе) и звуки (бесплатной модели нет) — свои. Отказ → отдых
  (`native_rest:<model>`) и свой способ. Приложения, игры, сайты: сначала агенты своими методами — `code`, `deep`,
  `mega` и с 05.12.2026 `project`/`project_edit` (`ProjectBuilder._by_agent`); файлы по одному — запасной путь.
  Документация и код KARA для любой модели (`app/kara_docs.py`): при старте копия файлов репозитория без секретов
  (.env, ключи, приватные данные исключены, значения ключей замаскированы) → `projects/_kara` = `/work/_kara` в
  песочнице, с INDEX.md (карта кода); о ней сказано в TERMINAL_RULES, coder.SYSTEM и описании MCP-инструмента run.
  Hugging Face, Cloudflare, Mistral и Z.AI убраны (владелец не будет их использовать). Рейтинг моделей: факты (экзамен,
  неделя без ошибок) набирают вес за 14 дней с `rating_since`, сначала впереди сильные.
  Серия самоулучшений (`upgrade.add_series`, 06.12.2026): задачи плана с `series` идут подряд без расписания (каждая
  с экзаменом, ревью и часом наблюдения с откатом); откат или 2 неудачи подряд → остальные `paused` + сообщение.
- **Локальная ИИ на Kaggle** (`app/kaggle_llm.py`, op `llm`/`llm_warm`/`shutdown` в `worker/agent.py`):
  Qwen 3.5 35B-A3B под Ollama на 2× T4; роутер — модель `kaggle-qwen35` (провайдер `kaggle`, `hub: true`):
  вопрос идёт в очередь GPU-заданий, отвечает воркер. Доступна, только когда воркер сообщает `llm=ready`.
  Часы GPU за неделю считаются по heartbeat (квота ≈30 ч, при исчерпании Kaggle не запускается), лимит модели
  `kaggle_llm_week_h` (10 ч). Владелец: /kaggle, /kaggle start|stop|limit N; агенты: инструмент `kaggle`.
- **GPU Kaggle** (`app/gpu.py`, `job_gpu` в `worker/agent.py`, docs/10-gpu.md): задачи `gen` (SDXL), `music`
  (MusicGen), `upscale` (Real-ESRGAN через spandrel), `subs` (faster-whisper; для видео ffmpeg вшивает .srt).
  `KaggleGPU` пушит приватный блокнот `wayne-gpu` CLI `kaggle` (KAGGLE_USERNAME/KEY), блокнот ставит Tailscale
  в userspace (TAILSCALE_AUTHKEY, эфемерный) и запускает `agent.py --gpu --idle-exit 900` через HTTP-прокси
  tailscaled. Входные файлы: `hub.put_input` → GET /worker/input. Telegram: /gen, /music, /gpu, фото/видео/аудио.
  DaVinci Resolve на Kaggle/Colab невозможен (GUI, OpenGL, кодеки Linux free, скрипты только в Studio).
- **Монтаж** (/edit, задача `edit`; `app/editor.py` — пайплайн, `app/montage.py` — анализ и рендер ffmpeg,
  docs/11-edit.md): корзина файлов в настройке `edit_bin:<chat>`; анализ (Groq whisper-large-v3-turbo со
  словами → запасной Kaggle `subs` с words.json; silencedetect, scene, контакт-лист → vision); план EDL от
  heavy-модели → `normalize_edl` (обрезка времён, привязка к словам, tighten → jump-cut); рендер сегментов →
  xfade/concat → b-roll, титры (HTML→PNG), субтитры ASS (bold с подсветкой слова / clean), музыка с
  sidechain-приглушением, loudnorm −14; ревью vision + blackdetect/ebur128 → до 2 версий; /recut ID.
- **Кадры из интернета** (`app/stock.py`): `VideoEditor._scout` после анализа просит модель запросы → Pixabay
  (видео/фото) и GIPHY (мемы — только по слову «мем/гиф/…» в задаче) → скачивает в `<task>-work/web`, media с
  полем `source`; сегменты из них по умолчанию без звука; `credits.txt` в архиве. Чекпоинт `scouted`.
- **Трейлер Unity** (`/trailer`, задача `trailer`, `RemoteRunner.handle_trailer`): задание `desktop` с
  `op: record` → `record_game` в worker/agent.py (VERSION 3) запускает сборку с `-wayne-demo -wayne-record` →
  frames.zip (JPEG) → `encode_frames` → новая задача `edit` с gameplay.mp4. UNITY_PROMPT требует демо-режим.
- **Upgrade control** (`app/upgrade.py`, /upgrade, задача `upgrade`, docs/12-upgrade.md): observe (QC-статистика
  из tasks/task_events + идеи + журнал + карта кода) → propose (heavy) → snapshot в var/projects/upgrade-N +
  экзамен в sandbox (`.upgrade/exam.sh`, venv /work/.upgrade-venv) → подзадача `code` (prefer_agent
  claude-code, Claude approved) → экзамен (exam_ok) → make_patch (git-формат, difflib) + patch_problems +
  ревью → request action=self → сторож (scripts/wayne_updater.sh, установлен в /usr/local/lib/wayne) →
  canary в настройке `upgrade_canary`, `tick()` из `upgrade_watch` (main.py) → revert. Стоп-флаг
  var/update/upgrade.off проверяет сторож. Dockerfile копирует tests и requirements-dev.txt.
- **Веб-приложение** (docs/14-web.md, `app/web.py`, `app/webui/`): тот же aiohttp-сервер, что worker API (:8787),
  токен рабочих охраняет только /worker/…; веб — пароль WEB_PASSWORD → HMAC-cookie, блок после 5 ошибок,
  заголовок X-Bruce на изменениях, файлы только из data_dir. Веб-чат = отдельный chat_id (WEB_CHAT_BASE − id),
  маршрутизация как в any_text; notify_owner для веб-чатов пишет прогресс в task_events и шлёт вопросы в Telegram.
  Журнал вызовов моделей — `app/monitor.py` (обёртка AIManager._ask → _ask_impl, CLIAgent.run), маскирует секреты.
- **План улучшений** (`upgrade.plan`: setting upgrade_plan, пункты n/text/source/priority/order/status/not_before/task):
  цикл берёт next_item (или checkpoint item), PLAN_TASK в промпт; свой выбор и "next" — пункты source=bruce;
  finish_item в _end и канарейке, reconcile для умерших циклов, due_owner_item запускает цикл по времени.
- **Расписание** (`app/schedule.py`, таблица schedules, main.schedule_watch каждые 20 с): repeat once|hours|days,
  owner_tz (zoneinfo + пакет tzdata), запуск через web.handle_text / service_command; пропуск, если прошлый
  ещё идёт. Модель заранее: checkpoint "model" → `manager.pin_of` (задача и родители) → AIManager._pinned
  (chatgpt|antigravity|claude-code) или router.chat(prefer=id) / free; coder: prefer/skip агентов.
- **Параллельная разработка** (docs/17-parallel.md, CLAUDE.md): цикл upgrade начинается с этапа sync (/update,
  результат с task=id и action=update); конфликт → setting upgrade_blocked (пауза циклов и bug control до удачного
  /update). Сторож пушит HEAD сервера в bruce/self-upgrades после self/revert/слияния и при конфликте (share()).
- **Улучшения из чата** (intent "improve": SELF_IMPROVE в intent.py, роутер): `upgrade.improve_from_text` →
  пункт плана (владелец, high, now=True) + цикл сразу; `now`-пункты идут и при выключенном /upgrade. Если правка
  велика, propose возвращает `parts` → пункт получает статус split, шаги становятся пунктами now (parent=n).
  `AGENTS.md` — руководство для агентов. Оно попадает в копию исходников вместе с `docs/` (SRC_PARTS) и в образ.
- **Сторож и диск** (scripts/wayne_updater.sh): до начала обновления — проверка, что отслеживаемые файлы совпадают с
  HEAD (иначе отказ с подсказкой `git stash`), и make_room(): при < WAYNE_MIN_FREE_GB (4) чистит `docker builder
  prune -af` + `image prune -f`, если всё равно мало — не начинает. rollback(): reset --keep, при неудаче --hard,
  при полной неудаче — пометка в результате. Причина: 03.12 на AWS сборка упала на полном диске, откат не смог
  переписать файлы, и KARA остался на старом коде под новым HEAD.
- **GitHub Copilot** (`cli_agents.CopilotAgent`, /copilot, setting copilot_on): третий в SUCCESSION
  (claude-code → antigravity → copilot → codex). HOME=var/copilot-home; COPILOT_GITHUB_TOKEN передаётся только ему.
  Сборка: INSTALL_COPILOT=1 (npm @github/copilot).
- **Руки KARA** (docs/19-hands.md): `app/host.py` + `scripts/bruce_host.sh` (служба wayne-host на сервере)
  выполняют команды агентов на сервере (`/agents server ask|trust|off`) и пишут ключи владельца в .env после «Да»
  (`/setenv`, строка `ИМЯ=значение`; значение не попадает в историю). `app/agent_tools.py` — HTTP на 127.0.0.1:8790
  с инструментами server/windows/gpu_python/bruce_chat/wait для MCP-сервера агентов. Вопросы «Да/Нет» приходят
  в Telegram и в веб, ответ в одном месте удаляет их в обоих (`approvals.remember/clear_everywhere`).
- **Терминал у всех моделей** (docs/18-terminal.md): `app/sandbox_mcp.py` — MCP-сервер (stdio, stdlib),
  инструмент `run` → POST /run песочницы. `cli_agents.Terminal` пишет конфиг на запуск (0600, удаляется):
  Claude `--mcp-config` + `mcp__sandbox__run` (Bash запрещён), Codex `-c mcp_servers.sandbox.*`, Antigravity
  `.agents/mcp_config.json` в проекте (временно); GPTBrain/AgyBrain — то же в scratch/{task}. Бесплатные модели
  в чате: `<run>…</run>` → manager._terminal_rounds (до 3 раз, scratch/chat-{chat}).
- **Bug finder** (`app/bug_finder.py`, main.bugfinder_watch): patrol через aiohttp TestServer с кодом WebApp (GET API,
  SAFE_COMMANDS в тестовом веб-чате, upload/file, расписание), Playwright по вкладкам (компьютер и телефон),
  check_data; находки → bugs.record(source="finder", kind=…). Отчёт — web-чат «🔎 Bug finder» (setting bugfinder_conv).
  Уведомления: web.broadcast → чат «🔔 Уведомления KARA» (setting web_system_conv); main.tell_owner = Telegram + веб.
- **Bug control** (`app/bugs.py`, таблица bugs): Executor.on_error и BugLogHandler (корневой логгер) → record()
  (сигнатура: исключение + глубочайший кадр app/ или нормализованный текст); классы code/task/external;
  scan_history при первом tick; tick (в main.upgrade_watch) → queue_fix: пункт плана с полем bug и приоритетом high
  → start_cycle; BUG_TASK с bugs.report в propose; finish_item → bugs.on_item_finished; канарейка для багов 1 ч.
  Экзамен: worker/ в SRC_PARTS и Dockerfile, pytest --continue-on-collection-errors, базовые падения → record_exam.
  «Исправь эту ошибку» → intent "fix" → dispatch.start_work → bugs.fix_from_text.
- **Контекст чата**: awareness.task_details (задачи по #N / диалогу / последняя упавшая), Memory.elsewhere (другие
  чаты), recent_dialog 20 реплик ≤14000 символов, авто-память каждые 6 реплик (LEARN_PROMPT, add_learned).
  Веб-чат: неизвестная веб-команда из Telegram → web.telegram_command (обработчик бота с CaptureBot).
- **Claude Code выкл/лимит**: `/claude off` или лимит подписки (отдых 5 ч, `claude_rest_until`) → `cli_agents.successor`
  отдаёт работу Antigravity → Codex → бесплатным; `/upgrade agent auto|claude|agy|gpt|free`.
- **Ноутбук владельца** (docs/13-laptop.md, `worker/install-laptop.ps1`, `agent.py --laptop`): info.personal;
  `WorkerHub.policy/grant/may_use/undecided` (настройки `worker_policy:<name>`, `worker_grants:<name>`);
  `lease` даёт личной машине только разрешённые задачи; `RemoteRunner._ensure_worker` сначала спрашивает
  approvals `use:<name>`, «Нет» → Azure VM. Агент: низкий приоритет, пауза на батарее. /laptop on|ask|off.
  Задания можно привязать к машине: `payload.only` (фильтр json_extract в `lease`); /pc выбирает экран через
  `desktop.target` и закрепляет `checkpoint.machine`; /trailer пишет на `<сборщик>-desktop`.
- Тесты: `.venv/bin/python -m pytest -q` (194 проходят). Перед коммитом — все тесты зелёные.

- **Параллельная работа и режимы (06.12.2026, `app/parallel.py`).** Исполнитель держит пул из 16 воркеров, но
  перед каждой задачей спрашивает `Parallel.limit()`: тяжёлые задачи (видео, браузер, агенты, GPU, самоулучшение)
  занимают 2 места, обычные 1, чат 0 (ответ владельцу никогда не ждёт). Режимы (Настройки → «Режим работы»):
  `auto` (по очереди, ядрам ×1.5, памяти контейнера / 256 МБ, свободным облачным моделям; шторм 429 — вдвое
  меньше; потолок 2–16), `fixed` N, `max` (все места + сильные модели на каждом шаге), `economy` (2 задачи,
  сильные только для сложных шагов), `quiet` (самоулучшение, bug finder, KARA Bench на паузе; канарейка идёт).
  Планировщик (`manager.handle_plan`) помечает шаги easy|medium|hard → `parallel.step_call`: hard — сильная
  модель, easy — быстрая. Память по умолчанию: studio 4g, sandbox 2g / 512 pids.
- **Самоулучшение «подряд»** (`upgrade_continuous`, Настройки → Самоулучшение, 06.12.2026): следующий цикл
  сразу после предыдущего — пункты плана, а при пустом плане KARA придумывает сам. Несколько циклов разом
  (`upgrade.cycles_allowed`: по слотам `parallel`, до 3), выкатка по одному (`deploy_blocker`: идущая выкатка и, в
  «подряд», наблюдение 30 мин за прошлой правкой); правка, которую обогнала другая выкатка, перекладывается на
  свежий код и сдаёт экзамен заново (этап `_rebase`, счётчик `upgrade_gen`), не ложится — пункт в очередь. Шаги
  разбитой задачи и серии не идут параллельно (`_waits_for_earlier`). Кончился суточный бюджет агентов — код пишут
  бесплатные модели (`writer_choice`). У каждого набора зависимостей свой venv экзамена.
- **Срочное исправление ошибок** (`bugs.hotfix`, `bugfix_hotfix`, по умолчанию вкл.): задача упала на исключении в
  коде KARA → сразу цикл исправления (приоритет 1, может идти рядом с другим циклом), задача ждёт его
  (`checkpoint.hotfix`, `waiting_on`) и продолжает на исправленном коде; не вышло или дольше 2 ч — обычные повторы.
  Не для чата и не для задач самоулучшения. Сбой цикла на синхронизации/подготовке/выкатке тоже записывается как
  ошибка (`source=upgrade`) — так ловится «шесть циклов подряд упали одинаково».
- **Локальная модель (colibri) по умолчанию выключена** (`local_model_on`, Настройки): `router.local_on()`;
  тесты со своим роутером оставляют её включённой (`local_default`). В Azure локальной модели нет.
- **Имя помощника** (`app/persona.py`, Настройки → «Имя помощника»): веб-страница заменяет «KARA» на него,
  в системный промпт добавляется строка; внутри системы всё по-прежнему KARA.
- **Веб-приложение без эмодзи и без нижней панели вкладок** (`tests/test_webui_style.py` следит), меню с
  разделами, новые вкладки «Сводка» (`/api/home`) и «Файлы» (`/api/files`: все результаты задач), в «Лимитах»
  карточки «Остаток у каждой модели».
- **Сторож обновлений:** если образ не изменился (коммиты только в ops/, docs), бот не перезапускается — это
  успех, а не «не запустилась за 4 минуты» (05.12 из-за этого самоулучшение падало каждые 5 минут).
- **Провайдеры:** Mistral и Z.AI владелец убрал 05.12.2026 (Mistral требовал подписку, Z.AI — регистрацию). DeepSeek
  подключён, но платный: при бюджете $0 в веб-приложении он помечен «выключена: платная, бюджет $0».
- **KARA работает на Oracle A1** (с 04.12.2026; бесплатно навсегда, Франкфурт): VM.Standard.A1.Flex 4 OCPU /
  24 ГБ, aarch64, IP 130.61.170.124, Tailscale 100.118.221.5, пользователь ubuntu, вход
  `ssh -i a1_ssh ubuntu@130.61.170.124`. Docker Compose (`studio`, `sandbox`), репозиторий на ветке
  `claude/quirky-thompson-kfy9b6`, службы `wayne-update.path` и `wayne-host.path` установлены.
  В `.env`: WORKER_API_BIND=100.118.221.5, MAX_PARALLEL_TASKS=5, STUDIO_MEM_LIMIT=12g.
- **AWS** (EC2 c7i-flex.large, Сидней, IP 52.62.207.124, кредиты до ~середины января): бот там ОСТАНОВЛЕН
  (`docker compose stop`), данные на 04.12 сохранены — это запасной сервер. Идеи использования — docs/20-freedom-plan.md.
  **Временная пересылка рабочих:** служба `bruce-relay.service` (socat 100.87.101.81:8787 → 100.118.221.5:8787)
  нужна только рабочим со старым адресом ядра. Когда все рабочие на агенте v5 и видят A1 напрямую — пересылку
  и AWS можно удалить (`sudo systemctl disable --now bruce-relay`).
- **Рабочие следуют за ядром (агент v5, 05.12):** каждый ответ `/worker/*` несёт заголовки `X-Bruce-Core`
  (адрес ядра: CORE_URL или WORKER_API_BIND:порт) и `X-Bruce-Agent` (версия `worker/agent.py`). Агент v5 между
  заданиями: если адрес новый и отвечает — переписывает CORE_URL у себя в .env и переключается; если версия
  новее — скачивает `GET /worker/agent`, проверяет компиляцию и версию и перезапускается (неудача — повтор
  через час). Старым Windows-агентам (<5) ядро само ставит одно задание обновления (`agent_update_job`);
  на личной машине (ноутбук) такое задание идёт как `maintenance` и разрешено даже при политике «off/ask».
- **Мост Claude Code → серверы**: ops/README.md (GitHub Actions, окружение `servers`, секрет SSH_KEY).
- **Старый Oracle** (E2.1.Micro, 1 ГБ, ubuntu@wayne, 92.6.134.216): бот там остановлен; крутится `a1hunter`
  (`scripts/oci_a1_retry.py`, профиль compose `a1`) — ловит бесплатный Oracle A1 (лесенка размеров 4/24 → 3/18 → 2/12 → 1/6 в каждой зоне, берёт самый большой свободный) и пишет в
  Telegram. Когда найдёт — перенести KARA туда (как в `deploy/AWS.md`, шаг 4) и удалить AWS.
- **Azure Windows-ВМ** (университетский тенант, без GPU, x64) — для Unity/Blender/GIMP. Рабочий установлен
  (`C:\wayne-worker`, задача WayneWorker; с 05.12 агент v5 и ядро A1 100.118.221.5:8787 напрямую), умеет blender, gimp, shell, unity.
  Идут живые проверки /win, /image, /blender, /unity.
- Ключи моделей в .env на AWS: Gemini, Groq, Cerebras, GitHub Models. Antigravity (Google One) — вход выполнен.
- Ресурсы владельца: Google One, бесплатный ChatGPT (без Codex), GitHub Student Pack (появится 04–05.12),
  Google Colab, Kaggle, Hugging Face, Google Cloud (без карты нельзя), AWS Free plan.

## Что делать дальше (по порядку)
1. ✅ **Ресурсы для Unity-игр сделаны** (`app/remote.py`: `_assets_step`, `_start_assets`, `_collect_assets`):
   модель игры перечисляет до 6 ассетов → дочерние задачи `blender` (.fbx) и `image` (.png) без повторного «Да» →
   файлы передаются рабочему в payload (base64) в `Assets/Resources/Models|Images`; код игры грузит их через
   `Resources.Load` с запасным вариантом из примитивов. Арт-директор (`_review_assets`): модель с компетенцией
   `vision` (Gemini Flash, GPT-4.1 в data/models.yaml; роутер не шлёт картинки моделям без vision) оценивает превью,
   ниже 6/10 — один повторный заказ с замечаниями. Судьи со зрением также у собранной Unity-игры
   (`_review_build`: слабый скриншот → ещё раунд доработки в пределах 3 сборок) и у этапов /deep (`studio._judge`
   отправляет скриншот плейтеста модели vision, без неё — судит по коду и цифрам). Если в Unity установлен модуль
   WebGL Build Support, рабочий собирает и веб-копию (`WayneBuild.BuildWebGL`), ядро играет её в Chromium через
   локальный HTTP (`playtest(serve=True)`): ошибки, FPS, скриншот — не нужен открытый рабочий стол на ВМ.
2. ✅ Рабочий на Azure-ВМ установлен. Дальше — живые проверки /win, /image, /blender, /unity и исправление
   найденного (после изменений ядра — `/update` в Telegram, когда служба обновления установлена).
3. GitHub Student Pack → Copilot как ещё один агент в `cli_agents.py`.
4. ✅ GPU Kaggle сделан (/gen, /music, увеличь, субтитры). Нужна настройка ключей (docs/10-gpu.md) и живая проверка.
5. ✅ Computer use на ВМ сделан (/pc). Нужна живая проверка: перезапустить install.ps1 на ВМ.
6. (в самом конце, по просьбе владельца) Фриланс: поиск заказов на биржах (Kwork, FL.ru и др.) с оценкой,
   подборкой в Telegram и черновиком отклика; отклики и переписка — только после «Да»; аккаунты владелец
   регистрирует сам (проверка личности, правила бирж), KARA помогает заполнить профиль и портфолио.
7. Самоулучшение (свой веб-интерфейс, правка своего кода через PR и «Да» владельца) — владелец отложил.

## Известные факты (проверено в декабре 2026)
Gemini CLI для личных аккаунтов больше не бесплатен; Antigravity CLI `agy -p --output-format json` разрешён;
DaVinci Resolve без GPU не работает, Colab/Kaggle для GUI не подходят; Photoshop платный (замена — GIMP 3).
**Lightning AI нет и не будет** (владелец, 05.12.2026): код удалён, не подключать. **Camber — вторая видеокарта**
(05.12.2026, `CamberGPU` в app/gpu.py, через `camber` CLI; docs/10-gpu.md). Пока аккаунт на бесплатном тарифе —
Camber отказывает в заданиях, и KARA просит владельца включить студенческий план (просьба `camber_plan`).
**Просьбы владельцу** (app/owner_requests.py): всё, что KARA и агенты не могут получить сами (ключ, логин и
пароль, действие, ответ, выбор) — `owner_requests.ask/need`, инструмент агентов `ask_owner`, вкладка «🙋 Просьбы»,
/req в Telegram. Ключи уходят в .env через app/host.py, в базу и чат не попадают.
Самоулучшение: при стоп-флаге `upgrade.off` циклы не стартуют вовсе (сторож всё равно не примет правку), а если
шаг разбитой задачи провалился, следующие шаги снимаются («предыдущий шаг не вышел»), а не запускаются вслепую.
**Режим «Максимум»** (app/parallel.py, 06.12.2026): берёт все 16 слотов, а не потолок «Авто». Раньше при потолке 2
тяжёлая задача, которая занимает 2 слота, шла одна, а остальные ждали. Задачи владельца не ждут самоулучшения
(`Executor.owner_first`). Длинный запрос из нескольких частей (`wants_split`) становится планом: независимые шаги
идут одновременно. Роутер ставит модели, у которых провайдер сейчас занят, в конец очереди (`ModelRouter.spread_out`).
ChatGPT и Antigravity получают не больше 2 частей сразу (`BRAIN_PARALLEL_MAX`), остальные части уходят сильным
бесплатным моделям.
**Авто-согласие** (app/approvals.py, «Настройки → Режим работы»): `auto_approve` бывает трёх видов. `off` — спрашивать.
`safe` — «Да» на всё, кроме оплаты, покупок, заказов и переводов денег. `all` — «Да» на всё. Каждое авто-«Да»
записывается в историю задачи и в журнал аудита. Если включить режим, когда вопросы уже ждут в «Мониторе», они
получат ответ сразу.
**Выключатель локальной ИИ на Kaggle** (app/kaggle_llm.py, «Настройки → Режим работы»). Настройка
`kaggle_llm_on` (по умолчанию включено). Если выключить, роутер перестаёт обращаться к Qwen на Kaggle, а `/kaggle start`
и инструмент агентов отвечают отказом. Видеокарту, занятую только этой моделью, KARA выключает, чтобы не тратить
недельную квоту. Если на видеокарте идёт другая работа (видео, картинки), она остаётся включённой.
**Агенты в «Максимуме» работают параллельно** (app/cli_agents.py `spread`, 06.12.2026). Раньше задачи с кодом и
проектами перебирали агентов строго по списку, и все параллельные задачи доставались первому свободному (у владельца —
только Copilot). Теперь в «Максимуме» задачу берёт наименее занятый агент. Агент, у которого уже
`agent_parallel_max` задач (настройка «Одному агенту одновременно», по умолчанию 2, от 1 до 8), её не получает: она
уходит другому агенту, а когда заняты все — сильным бесплатным моделям. Агент, выбранный владельцем для задачи,
участвует всегда. Роутер в «Максимуме» тоже отдаёт следующий вопрос провайдеру, который сейчас ничего не отвечает.
**Режим самоулучшений «подряд» без суточного лимита агентов** (app/upgrade.py `budget_spent`). Бюджет
`upgrade_agent_daily` действует только на циклы по расписанию. В «подряд» сильные агенты работают, пока их
собственные лимиты подписок это позволяют.
**Версия в ссылках на app.js и app.css** (app/web.py `index_html`). После /update браузер больше не держит старый
скрипт из кэша. Из-за этого у владельца не появлялся выключатель Kaggle.
