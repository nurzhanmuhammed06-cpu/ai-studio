# Архитектура Autonomous AI Studio

Принцип: **модульный монолит** на старте (один процесс Python + SQLite), с чёткими границами модулей, чтобы позже вынести worker-процессы на другие VM без переписывания. Микросервисов на старте нет (требование раздела 2).

## Диаграмма

```mermaid
flowchart TB
    U[📱 Пользователь<br/>Telegram на Android] -->|сообщения, файлы, команды| TG

    subgraph Core["Ядро · Oracle A1 (Docker Compose)"]
        TG[Telegram Control Center<br/>aiogram 3, owner whitelist]
        MGR[AI Manager<br/>разбор намерения → план задач]
        TE[Task Engine<br/>SQLite, статусы, checkpoints, recovery]
        PEM[Parallel Execution Manager<br/>очереди, приоритеты, семафоры, retries]
        MR[Model Router<br/>режимы, fallback, лимиты]
        AR[Account & Model Registry]
        CCR[Claude Code Reserve<br/>P0–P3, режимы, журнал]
        RM[Resource Manager<br/>ресурсы, trials, бюджет]
        SEC[Security Manager<br/>права, аудит, режимы, emergency stop]
        MEM[Persistent Memory<br/>13 разделов, чувствительное — отдельно]
        MON[Monitoring & Self-Healing<br/>health, heartbeat, бэкапы]
        DEPT[Отделы: Education · GameDev · Freelance ·<br/>YouTube · Life · Finance · Wellbeing · Decisions]
        CONN[Connector Registry<br/>Gmail · Discord · Calendar · Companion]
        EVO[AI Evolution Manager]
    end

    TG <--> MGR
    MGR --> TE
    TE --> PEM
    PEM --> DEPT
    DEPT --> MR
    MR --> AR
    MR --> CCR
    MR -->|OpenAI-совместимый API| P1[(Gemini · Groq · Cerebras ·<br/>OpenRouter · Mistral · GitHub Models)]
    MR -->|локально| OL[(Ollama)]
    CCR -->|claude -p| CC[(Claude Code CLI)]
    DEPT --> CONN
    CONN --> EXT[(Внешние API)]
    SEC -.контролирует.-> TE
    SEC -.контролирует.-> CONN
    RM -.бюджеты.-> MR
    MON -.-> TG
    EVO -->|PR| GH[(GitHub + Actions CI)]
    AC[📱 Android Companion<br/>уведомления, share sheet] -->|HTTPS через Cloudflare Tunnel| CONN
    PC[💻 Личный ПК<br/>доп. worker, когда включён] -. Tailscale .-> PEM
```

## Модули и где они в коде

| # | Компонент (раздел 2) | Модуль | Фаза |
|---|---|---|---|
| 1 | AI Manager | `app/manager.py` | 1 (простой), 2 (планировщик) |
| 2 | Agent Factory | `app/agents/` | 10 |
| 3 | Model Router | `app/router/` | 2 (базовый уже в Phase 1) |
| 4 | Account Registry | `app/registry.py` | 2 |
| 5 | Task Engine | `app/tasks.py` | 1 |
| 6 | Parallel Execution | `app/executor.py` | 1–2 |
| 7 | Resource Manager | `app/resources.py` + `data/resources.yaml` | 1 (реестр), 3 (поиск) |
| 8 | Browser Automation | `app/connectors/browser.py` (Playwright) | 4 |
| 9 | File Management | `app/files.py` | 3 |
| 10 | Communications Hub | `app/connectors/` | 4 |
| 11 | Social Media Intelligence | `app/departments/growth/` | 5 |
| 12 | CRM | `app/departments/crm/` | 5 |
| 13 | Education | `app/departments/education/` | 3 |
| 14 | Development | `app/departments/dev/` | 3 |
| 15 | Life Management | `app/departments/life/` | 6 |
| 16 | Financial Intelligence | `app/departments/finance/` | 7 |
| 17 | Psychological Support | `app/departments/wellbeing/` | 8 |
| 18 | Decision Intelligence | `app/departments/decisions/` | 8 |
| 19 | AI Evolution Manager | `app/evolution/` | 10 |
| 20 | Quality Assurance | `app/qa.py` | 3 |
| 21 | Security Manager | `app/security.py` | 1 |
| 22 | Telegram Control Center | `app/bot/` | 1 |
| 23 | Persistent Memory | `app/memory.py` | 2 |
| 24 | Monitoring & Self-Healing | `app/health.py` + `deploy/` | 1 |

## Поток обработки запроса

1. Пользователь пишет в Telegram естественным языком или командой.
2. Security Manager проверяет, что это владелец, и что система не в EMERGENCY STOP.
3. AI Manager создаёт задачу в Task Engine (статус `pending`) и, если нужно, разбивает её на подзадачи с зависимостями (Task Graph).
4. Parallel Execution Manager берёт готовые подзадачи, учитывая приоритет, лимиты провайдеров и бюджет.
5. Отдел выполняет работу; Model Router выбирает модель по режиму и компетенции, при сбое — fallback.
6. QA проверяет результат по критериям готовности; при ошибке — ограниченный цикл исправлений.
7. Результат и использованные ресурсы записываются в задачу; пользователь получает ответ в Telegram.
8. Каждое действие с побочным эффектом пишется в журнал аудита.

## Модель данных (SQLite, Phase 1)

- `tasks` — id, parent_id, request, goal, priority (P0–P3), status, department, model, result, error, attempts, checkpoint (JSON), budget_usd, cost_usd, created/updated.
- `task_events` — история изменений статуса.
- `audit_log` — кто, что, уровень права (READ/WRITE/EXECUTE/DELETE/ADMIN), результат.
- `usage` — провайдер, модель, токены, стоимость, время, успех.
- `kv_settings` — режимы (model_mode, claude_mode, system_mode).

## Режимы системы

- **System**: FULL_AUTONOMY (по умолчанию, только для разрешённых обратимых действий) · SAFE_MODE · MAINTENANCE · EMERGENCY_STOP.
- **Model Router**: QUALITY_FIRST (по умолчанию) · BALANCED · COST_OPTIMIZED · LOCAL_FIRST · CLOUD_FIRST.
- **Claude Code**: RESERVE (по умолчанию) · BALANCED · UNRESTRICTED.

## Integration Matrix

Статусы: S — SUPPORTED, P — PARTIALLY, N — NOT SUPPORTED, RP — REQUIRES ADDITIONAL PERMISSION, R — RESTRICTED BY PLATFORM.

| Платформа | Официальный путь | Чтение | Поиск | Отправка | Файлы | Webhook/события | Фаза | Ограничения |
|---|---|---|---|---|---|---|---|---|
| Telegram (бот) | Bot API | S | P (только то, что видел бот) | S | S (20/50 MB) | S | 1 | Бот не читает личные чаты пользователя |
| Telegram (личный аккаунт) | MTProto (Telethon) | RP | RP | RP | RP | S | 4 | Только с явного согласия; риск ограничений аккаунта; по умолчанию READ ONLY |
| Discord | Bot API + Message Content intent | RP | P | RP | S | S | 4 | Только серверы, куда бот добавлен; self-bots запрещены |
| Gmail | Gmail API (OAuth) | S | S | RP | S | S (Pub/Sub) | 4 | Чувствительные scope требуют верификации приложения или режима «testing» (до 100 тестеров) |
| Google Calendar | Calendar API (OAuth) | S | S | S | — | S | 6 | — |
| WhatsApp личный | нет | R | R | R | R | R | — | Только через уведомления Android Companion (текст) |
| WhatsApp Business | Cloud API | S | N | S | S | S | позже | Запрет general-purpose AI-ботов с 15.01.2026, отдельный номер |
| Instagram/Facebook | Graph API | P (свои бизнес-аккаунты) | N | P | P | P | 5 | Чужие данные закрыты |
| Reddit | Reddit API | S | S | RP | — | N | 5 | Лимиты, правила сабреддитов |
| YouTube | Data API v3 | S | S | RP | RP | N | 3/5 | 10 000 units/день |
| X/Twitter | API | R | R | P | — | N | — | Бесплатный уровень почти без чтения |
| Kaspi / банки РК | нет публичного API | R | — | N | — | — | 7 | Импорт PDF-выписок, уведомления через Companion |
| Android Companion | собственное приложение | P (уведомления) | — | S (команды) | S (share sheet) | S | 4 | Нет истории чатов, только видимые уведомления |
| GitHub | REST API / gh | S | S | S | S | S | 1 | — |
| Claude Code | `claude -p` | — | — | — | — | — | 2 | Лимиты подписки Pro |
