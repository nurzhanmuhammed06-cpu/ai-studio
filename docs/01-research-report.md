# Phase 0 · Research Report

Дата исследования: **1 декабря 2026**. Все лимиты бесплатных тарифов меняются часто: перед тем как на них опираться, система (Resource Manager) должна перепроверить их на официальной странице. Где факт взят из вторичного источника, это отмечено.

Легенда статусов: ✅ подтверждено официальной документацией · ⚠️ вторичный источник / требует проверки · ❓ не удалось подтвердить.

---

## 1. OpenClaw и альтернативные агентные системы

**Что это.** OpenClaw (ранее Clawdbot → Moltbot) — open-source (MIT) персональный AI-агент на TypeScript/Node.js 22+, который подключает LLM к мессенджерам (Telegram, WhatsApp, Discord, Slack, Signal и др. — 20+ каналов) и умеет выполнять действия: файлы, shell, браузер, API. Архитектура: локальный Gateway (порт 18789, bind 127.0.0.1), агентный runtime с файлами `SOUL.md / AGENTS.md / TOOLS.md`, память в Markdown + SQLite, «skills» как папки с `SKILL.md`, публичный реестр ClawHub (3000+ навыков), sandbox через Docker. ⚠️

**Плюсы.** Огромное сообщество (250k–370k звёзд по разным оценкам), готовые каналы, мульти-провайдер моделей, компаньон-приложения для Android/iOS.

**Риски (решающие для нас).** ⚠️
- «Not secure by default»: открытые Gateway находят и атакуют за минуты; в феврале 2026 насчитывали 135 000+ публично доступных инстансов, 63 % без аутентификации.
- Кампания **ClawHavoc** (фев. 2026): сотни вредоносных навыков в ClawHub (кража паролей, macOS-стилер).
- Prompt injection + доступ к shell и личным данным («toxic flow trifecta»). Thoughtworks Radar — статус «Caution».
- Проект молодой, документация и hardening отстают от роста.

**Альтернативы.** Hermes Agent (Nous Research, Python, цикл самообучения навыкам), OpenHuman; фреймворки для собственной системы: LangGraph, PydanticAI, CrewAI, Claude Agent SDK, OpenAI Agents SDK.

**Решение.** Не брать OpenClaw ядром. Строим **собственное компактное ядро на Python** (Telegram + Task Engine + Model Router + собственная модель прав), потому что мастер-промпт требует строгой модели разрешений, аудита, Claude Code Reserve, Trial Manager и финансовой безопасности — всё это в OpenClaw пришлось бы надстраивать поверх небезопасной по умолчанию базы. Идеи заимствуем: формат навыков в виде Markdown-файлов, Gateway только на localhost, Docker-sandbox для исполнения кода. Сторонние навыки из публичных реестров не устанавливаем без ревью.

## 2. Бесплатные и студенческие облачные ресурсы

| Платформа | Что даёт | Карта | Ограничения | Статус |
|---|---|---|---|---|
| **Oracle Cloud Always Free** | Ampere A1: **2 OCPU + 12 GB RAM** суммарно (урезано с 4/24 с 15.06.2026); 2× AMD micro (1/8 OCPU, 1 GB); 200 GB block storage; 20 GB object storage; 10 TB/мес исходящего трафика; 2 Autonomous DB | ❓ (обычно требуется для верификации) | VM только в домашнем регионе; «Out of capacity» на A1; **idle reclaim**: если 7 дней CPU p95 < 20 %, сеть < 20 % и RAM < 20 % — инстанс могут забрать | ✅ лимиты, ⚠️ дата сокращения |
| **Google Cloud Free Trial** | $300 на 90 дней | Да | С 16.11.2026 кредит **не покрывает Gemini/Vertex AI**; нет GPU; после окончания ресурсы останавливаются, 30 дней grace, затем удаление; **автоперехода на платный тариф нет** | ✅ |
| **Google Cloud Free Tier** | 1× e2-micro (us-west1/us-central1/us-east1), 30 GB диск, Cloud Run 2M запросов/мес, Firestore 1 GiB, Cloud Build 2500 мин | Нужен billing-аккаунт | e2-micro — 1 GB RAM, только для лёгких задач | ✅ |
| **Azure for Students** | $100 на 12 месяцев | **Нет** | 18+, очная учёба, верификация через университетскую почту; при исчерпании подписка отключается; 90 дней неактивности — ресурсы могут удалить; бесплатные часы B1s не подтверждены | ✅ / ❓ B1s |
| **GitHub Student Developer Pack** | GitHub Pro, Copilot Pro для студентов, Codespaces-часы, кредиты партнёров (DigitalOcean, Azure и др.), JetBrains, домены | Нет | Состав пакета меняется; верификация студентства | ⚠️ проверить на education.github.com/pack |
| **GitHub Actions** | 2000 мин/мес для приватных репо (Pro — 3000) | Нет | Задачи до 6 ч; не для постоянных процессов | ⚠️ |
| **Cloudflare** | Workers/Tunnel/DNS бесплатно | Нет | Tunnel позволяет не открывать порты | ⚠️ |

**Вывод.** Лучший вариант для круглосуточного ядра — **Oracle Cloud Always Free A1 (2 OCPU / 12 GB, Ubuntu ARM)**: единственный бесплатный вариант с достаточной RAM и без срока действия. Резерв/второй узел — Azure for Students (не нужна карта) или GCP e2-micro. GCP $300 стоит активировать **позже**, под конкретную задачу (например, тяжёлые вычисления на 90 дней), а не сразу, чтобы не сжечь срок впустую. Подробно — [03-infrastructure-and-costs.md](03-infrastructure-and-costs.md).

## 3. Подключение Claude Code

- `claude -p` (headless) и Claude Agent SDK работают на сервере; при входе через подписку они **расходуют лимиты подписки Claude Pro**. Анонсированное на 15.06.2026 выделение отдельного пула для программного использования было **приостановлено** (обновление на support.claude.com от 15.06.2026, страница от 30.10.2026). ✅
- Режим `--bare` использует только `ANTHROPIC_API_KEY` (платный API, Console), подписку не читает. ✅
- Claude Pro ≠ Anthropic API: API-кредитов Pro не даёт. ✅
- Политика использования подписок в сторонних «обвязках» менялась в 2026 году (вторичный источник The Register). ⚠️ Поэтому Claude Code используем **только как официальный CLI** (`claude -p`), запущенный самим пользователем на его сервере, для его собственных задач, без перепродажи и без доступа третьих лиц.
- Реализация: модуль **Claude Code Reserve** (раздел 17) — режимы RESERVE/BALANCED/UNRESTRICTED, приоритеты P0–P3, журнал использования, ручное `/claude_approve`. Лимиты подписки не обходим; гарантий по часам/токенам не даём.

## 4. Универсальный Model Router

Почти все бесплатные провайдеры поддерживают **OpenAI-совместимый Chat Completions API**, поэтому один адаптер покрывает большинство. Бесплатные лимиты (по сводке OpenRouter, обновлено 24.09.2026, ⚠️ вторичный источник, проверять):

| Провайдер | Бесплатный лимит | Модели | Карта | Оговорки |
|---|---|---|---|---|
| Google AI Studio (Gemini API) | 5–15 RPM, 20–1500 RPD, контекст до 1M | Gemini Flash, Gemma | Нет | Вне EU промпты могут использоваться для улучшения продуктов |
| Groq | 30 RPM, ~1000 RPD | Llama 3.3 70B и др. | Нет | Очень быстрый |
| Cerebras | 30 RPM, ~1M токенов/день | Llama 3.3 70B и др. | Нет | Хорош для пакетной работы |
| OpenRouter `:free` | 20 RPM, 50 RPD (1000 RPD после разового пополнения $10) | Qwen3-Coder, gpt-oss-120b, Llama | Нет | Пополнение — платное действие, только с подтверждения |
| Mistral (Experiment) | ~1B токенов/мес | Codestral, Mistral Small/Large | Нет | Требует согласия на обучение на данных |
| GitHub Models | 15 RPM, 150–1000 RPD | модели OpenAI и др. | Нет | Привязка к GitHub-аккаунту |
| Cloudflare Workers AI | ~10K neurons/день | 20+ open-моделей | Нет | Маленький контекст |
| NVIDIA NIM | ~1000 RPD | Nemotron, Llama | Нет | |
| Ollama (локально) | без лимитов | Qwen, Llama, Gemma и др. | — | На Oracle A1 (12 GB, CPU) реально только модели до ~7–8B в Q4, медленно |

**Решение.** Router с режимами QUALITY_FIRST (по умолчанию) / BALANCED / COST_OPTIMIZED / LOCAL_FIRST / CLOUD_FIRST, учётом RPM/RPD на провайдера, автоматическим fallback и журналом использования. Специализация моделей — по результатам собственных бенчмарков, а не по названию. Чувствительные данные (финансы, личные переписки, психологические темы) по умолчанию **не отправляются** провайдерам, которые обучаются на промптах.

## 5. Параллельные AI-задачи

asyncio-очередь с семафорами на провайдера (лимиты одновременных запросов), приоритетами, retries с экспоненциальным backoff, дедупликацией по хэшу запроса, отменой и бюджетом на задачу. Состояние в SQLite, чтобы задачи переживали перезапуск. Отдельный брокер (Redis/Celery) на старте не нужен — добавим, если появятся несколько worker-VM.

## 6. Telegram Control Center

Telegram Bot API — бесплатный, официальный, без ограничений по платформам; long polling не требует домена и открытых портов (идеально для Oracle за NAT). Лимиты: ~30 сообщений/с глобально, ~1 сообщение/с в один чат, файлы через Bot API до 20 MB на скачивание и 50 MB на отправку (больше — через локальный Bot API server). Библиотека — **aiogram 3** (async, активно поддерживается). Доступ — только по whitelist Telegram ID владельца.

## 7. Discord и социальные сети

- **Discord**: официальный бот через Developer Portal; читать сообщения можно только на серверах, куда бот добавлен администратором, с привилегированным intent **Message Content** (для ботов < 100 серверов включается в настройках без ревью). **Self-bots (автоматизация пользовательского аккаунта) запрещены** ToS — не используем.
- **Reddit**: официальный API, бесплатный некоммерческий доступ с лимитами; публичные обсуждения.
- **YouTube Data API v3**: 10 000 единиц квоты/день бесплатно.
- **X/Twitter**: бесплатный уровень API почти бесполезен для чтения; не закладываемся.
- **Instagram/Facebook/TikTok/LinkedIn**: чтение чужих данных через официальные API практически закрыто; только собственные бизнес-аккаунты. Скрейпинг не используем.

## 8. WhatsApp и Android Companion

- **WhatsApp Business Platform (Cloud API)** с **15 января 2026** запрещает «general-purpose AI chatbots» (ChatGPT, Perplexity и т. п. ушли с платформы). ⚠️ Подходит только для бизнес-сценариев, и это отдельный номер, а не личный аккаунт.
- **Личный WhatsApp не имеет API.** Неофициальные клиенты (whatsapp-web.js, Baileys) нарушают ToS и грозят баном — не используем.
- Реальный путь: **Android Companion** (своё приложение на Kotlin) с `NotificationListenerService` — видит только текст уведомлений, не историю чатов и не вложения; плюс Android Share Sheet для пересылки файлов/сообщений вручную. Также ручная пересылка в Telegram.

## 9. Автоматизация университетских заданий

Входящие задания: пересылка в Telegram-бот (файлы PDF/DOCX/PPTX/XLSX/фото) → извлечение текста (pypdf, python-docx, python-pptx, openpyxl, OCR через Tesseract или vision-модель) → классификация (предмет, номер, дедлайн) → папка задания → план → выполнение в sandbox (код запускается и проверяется) → отчёт DOCX/PDF → архив → отправка пользователю. Сдача преподавателю — только самим пользователем; система не утверждает, что работа отправлена. Режимы TUTOR/EXAM для обучения, а не только SOLUTION — по требованию академической добросовестности.

## 10. Личное планирование и календарь

Google Calendar API — бесплатный, OAuth 2.0 (нужен Google Cloud проект, но **не нужен** billing). Альтернатива без OAuth — CalDAV или собственный календарь в SQLite с экспортом `.ics`. Напоминания — планировщик внутри ядра (APScheduler или собственный цикл по SQLite).

## 11. Управление финансами

- **Kaspi.kz** публикует API только для продавцов (Kaspi Магазин); публичного API для личных счетов нет. ⚠️ Национальный банк РК развивает Open Banking (НПЦК), но потребительского доступа для частных разработчиков пока не найдено. ❓
- Реальные пути: (1) импорт выписок Kaspi/Halyk в PDF → парсинг; (2) Android Companion читает банковские push-уведомления (с согласия); (3) ручной ввод голосом/текстом в Telegram.
- Система **никогда** не инициирует платежи и переводы.

## 12. Психологическая поддержка

Реализуем как поддерживающий компаньон (check-in, рефлексия, баланс нагрузки), а не как терапевта. Обязательно: распознавание кризисных сигналов и немедленная выдача контактов помощи (в Казахстане — телефон доверия **150**, экстренные службы **112**), без манипуляций и без создания эмоциональной зависимости. Такие диалоги идут только через провайдеров без обучения на данных, хранятся в зашифрованном разделе.

## 13. Самосовершенствование

AI Evolution Manager работает по циклу: анализ метрик и ошибок → предложение → ветка в git → тесты в CI (GitHub Actions) → сравнение «до/после» → PR → слияние **с подтверждения** пользователя → возможность отката. Система не меняет собственные политики безопасности без подтверждения.

## 14. Безопасное управление аккаунтами

Credential Broker: секреты в `.env` с правами 600 на сервере (позже — `sops`/age или Vault), каждому модулю только нужные ключи, OAuth-токены с минимальными scope, OTP не пишутся в логи и удаляются после использования. Не обходим CAPTCHA, 2FA, биометрию. Подробно — [05-security-plan.md](05-security-plan.md).

## 15. Бюджет

Цель — **$0/мес** на старте. См. [03-infrastructure-and-costs.md](03-infrastructure-and-costs.md).

## 16. Круглосуточная работа без личного компьютера

Ядро на Oracle A1 в Docker Compose с `restart: unless-stopped`, автозапуск после перезагрузки, healthcheck, ежедневный бэкап SQLite в Object Storage/приватный репозиторий, внешний мониторинг (UptimeRobot/Healthchecks.io — бесплатно), heartbeat в Telegram. Защита от idle reclaim: лёгкая полезная фоновая нагрузка не нужна, если система реально работает; при простое — мониторинг метрик и предупреждение.

---

## Источники

- OpenClaw: [TechRadar](https://www.techradar.com/pro/what-is-openclaw), [agentic-ai docs](https://agentic-ai.readthedocs.io/en/latest/AgentPlatforms/openclaw/)
- Oracle: [Always Free Resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/resourceref.htm), [InfoQ, 03.07.2026](https://infoq.com/news/2026/07/oracle-cloud-free-tier-limits/)
- Google Cloud: [Free features and trial](https://docs.cloud.google.com/free)
- Azure: [Azure for Students FAQ](https://azure.microsoft.com/free/free-account-students-faq/)
- GitHub: [Student Developer Pack](https://education.github.com/pack)
- Claude: [Agent SDK with your plan](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan), [Headless docs](https://code.claude.com/docs/en/headless.md), [The Register, 14.05.2026](https://www.theregister.com/ai-ml/2026/05/14/anthropic-tosses-agents-into-the-api-billing-pool/5240748)
- Free LLM APIs: [OpenRouter comparison](https://openrouter.ai/blog/tutorials/free-llm-apis-compared/)
- WhatsApp: [TechCrunch, 18.10.2025](https://techcrunch.com/2025/10/18/whatssapp-changes-its-terms-to-bar-general-purpose-chatbots-from-its-platform/), [respond.io](https://respond.io/blog/whatsapp-general-purpose-chatbots-ban)
- Kaspi: [Kaspi Shop API](https://guide.kaspi.kz/partner/ru/shop/api), [НПЦК Open Banking](https://npck.kz/open-banking-system/)
