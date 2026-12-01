# План разработки (Development Roadmap)

Сроки — ориентировочные, из расчёта, что пользователь учится и уделяет проекту несколько часов в неделю, а большую часть кода пишет Claude. Статус обновляется после каждого этапа.

| Фаза | Содержание | Срок | Статус | Что блокирует |
|---|---|---|---|---|
| **0. Research & Audit** | Исследование, архитектура, инфраструктура, расходы, интеграции, безопасность, ресурсы, план | 1 день | ✅ готово (01.12.2026) | — |
| **1. Core Infrastructure** | Telegram-бот (owner whitelist), Task Engine на SQLite с восстановлением, параллельный исполнитель, журнал аудита, режимы системы, health, логирование, бэкап, Docker Compose, CI | 1 неделя | ✅ код готов и протестирован; ⏳ развёртывание | Oracle VM и токен бота от пользователя |
| **2. AI Core** | Model/Account Registry, Model Router с fallback и лимитами, адаптеры (Gemini, Groq, Cerebras, OpenRouter, GitHub Models, Ollama), Claude Code Reserve, разбор естественного языка в задачи, память | 1–2 недели | ✅ код готов (память, планировщик Task Graph, /accounts, Claude Code в Docker); ⏳ бенчмарки моделей | API-ключи |
| **3. Basic Departments** | Education (файлы → решение → отчёт), GameDev (GDD, C#-код, ревью), Freelance (анализ заказа, оценка, отклик-черновик), YouTube (идеи, сценарии), Resource Manager (поиск и проверка ресурсов), QA | 2–3 недели | ⏳ | — |
| **4. Communications** | Unified Inbox, Gmail, Discord-бот, Android Companion (Kotlin, уведомления + share sheet), уровни автоответов 0–4 | 3–4 недели | ⏳ | OAuth Google, Discord-бот, сборка APK |
| **5. Social Media Intelligence** | Поиск сообществ (Reddit, Discord, YouTube), лиды, CRM, черновики outreach | 2 недели | ⏳ | — |
| **6. Life Management** | Календарь, план дня, напоминания, цели, привычки, check-in, недельный обзор | 2 недели | ⏳ | Google Calendar OAuth |
| **7. Financial Intelligence** | Импорт выписок, бюджет, прогноз, проектные бюджеты, доходные возможности | 2 недели | ⏳ | Выписки от пользователя |
| **8. Development & Decisions** | Wellbeing, поддержка, рефлексия, журнал решений, долгосрочное планирование | 1–2 недели | ⏳ | — |
| **9. Digital Business Operator** | Рынок, пользователи, бета-тесты, обратная связь, growth-аналитика | 2 недели | ⏳ | — |
| **10. Self-Evolution** | Self-audit, предложения улучшений через PR, Agent Factory, self-healing | 2 недели | ⏳ | — |
| **11. Optimization & Scaling** | Доп. worker-VM, Tailscale, PostgreSQL при необходимости, расширение моделей | постоянно | ⏳ | — |

Итого до полноценной системы (фазы 1–10): **примерно 4–5 месяцев**.

## План первого рабочего прототипа (MVP)

Цель: пользователь пишет в Telegram со смартфона, система принимает задачу, сохраняет её, выполняет через бесплатную модель с автоматическим fallback и возвращает результат — при выключенном компьютере.

Готово в коде (Phase 1 + начало Phase 2):
1. `/start /help /status /health` — состояние системы, режимы, очередь.
2. Любое текстовое сообщение → задача в SQLite → исполнитель → Model Router → ответ.
3. `/tasks /task ID /cancel ID /pause ID /resume_task ID` — управление задачами.
4. `/stop /resume /emergency_stop` — режимы.
5. `/model_mode`, `/models`, `/usage` — роутер и учёт.
6. `/claude_status /claude_reserve /claude_balanced /claude_unrestricted /claude_approve ID` — Claude Code Reserve.
7. `/resources /trials /budget` — реестр ресурсов.
8. Восстановление после перезапуска: задачи в статусе `running` возвращаются в очередь.
9. Docker Compose + healthcheck + ежедневный бэкап + CI на GitHub Actions.

Чтобы запустить, нужно от пользователя (только то, без чего нельзя):
1. Создать бота у @BotFather и узнать свой Telegram ID (@userinfobot).
2. Получить хотя бы один бесплатный ключ (рекомендую Google AI Studio и Groq — без карты).
3. Создать VM в Oracle Cloud (или временно запустить на ПК/в Codespaces для проверки).

## Acceptance tests (раздел 34) — покрытие по фазам

| Тест | Фаза | Статус |
|---|---|---|
| 1 Telegram Control | 1–2 | 🟡 автотест обработчиков; ручной тест после развёртывания |
| 2 Server Independence | 1 | ⏳ после развёртывания |
| 3 Parallel Execution | 1 | ✅ автотест |
| 4 Model Fallback | 2 | ✅ автотест |
| 5 Claude Code Reserve | 2 | ✅ автотест |
| 13 Recovery | 1 | ✅ автотест |
| 14 Security | 1 | ✅ автотест (whitelist, emergency stop, маскирование секретов) |
| 7 Trial Monitoring | 1 | ✅ автотест |
| остальные | 3–10 | ⏳ |
