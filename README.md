# Autonomous AI Studio

Личная AI-система, которая работает круглосуточно на сервере и управляется через Telegram со смартфона. Строится поэтапно по мастер-промпту v5.0.

## Phase 0 — исследование и аудит (готово 01.12.2026)

| Документ | Что внутри |
|---|---|
| [01 · Research Report](docs/01-research-report.md) | Исследование по 16 направлениям раздела 36: OpenClaw и альтернативы, облака, Claude Code, AI-провайдеры, Telegram, Discord, WhatsApp, учёба, календарь, финансы, поддержка, самоулучшение, безопасность, бюджет, 24/7 |
| [02 · Архитектура](docs/02-architecture.md) | Диаграмма, модули, поток запроса, модель данных, режимы, Integration Matrix |
| [03 · Инфраструктура и расходы](docs/03-infrastructure-and-costs.md) | Сравнение вариантов, лучший вариант, оценка расходов ($0/мес) |
| [04 · Ресурсы и аккаунты](docs/04-resources-and-accounts.md) | Реестр аккаунтов, бесплатные ресурсы, Trial Manager |
| [05 · Security Plan](docs/05-security-plan.md) | Угрозы, права, подтверждения, режимы |
| [06 · План разработки](docs/06-roadmap.md) | Фазы 0–11, сроки, план первого прототипа, покрытие acceptance-тестов |
| [07 · Ограничения и риски](docs/07-constraints-and-risks.md) | Ограничения платформ, риски и меры |

Ключевые решения: собственное ядро на Python (не OpenClaw — из-за проблем безопасности), основной сервер Oracle Cloud Always Free A1, Telegram через long polling, Model Router по бесплатным OpenAI-совместимым API с fallback, Claude Code в резерве.

## Phase 1 — ядро (Telegram, задачи, модели)

Что уже работает:
- **Telegram Control Center** только для владельца: любое сообщение становится задачей, результат приходит в чат. Команды: `/status /health /tasks /queue /task /cancel /pause /resume_task /stop /resume /emergency_stop /models /providers /model_mode /usage /claude_* /resources /trials /budget`.
- **Task Engine** на SQLite: приоритеты P0–P3, зависимости, дедупликация, история, checkpoints, восстановление после перезапуска (необратимые шаги повторно не выполняются).
- **Parallel Execution Manager**: несколько задач одновременно, повторы с экспоненциальной задержкой, отмена.
- **Model Router**: режимы QUALITY_FIRST / BALANCED / COST_OPTIMIZED / LOCAL_FIRST / CLOUD_FIRST, лимиты RPM/RPD, автоматический fallback, учёт использования, бюджет $0 блокирует платные модели, чувствительные запросы не уходят провайдерам, обучающимся на данных. Реестр моделей — [`data/models.yaml`](data/models.yaml).
- **Надёжность и деградация** ([аудит](docs/AUDIT.md)): ошибки провайдеров классифицируются (лимит, квота, ключ, сбой), паузы переживают рестарт; режимы FULL_AUTONOMY → LOCAL_INTELLIGENCE → LOW_INTELLIGENCE → SAFE_STANDBY; без моделей задачи не падают, а ждут и продолжаются сами, когда модель вернётся.
- **Сервер Oracle**: [`scripts/oci_a1_retry.py`](scripts/oci_a1_retry.py) ловит свободный бесплатный A1 (только в пределах Always Free).
- **Claude Code Reserve**: RESERVE / BALANCED / UNRESTRICTED, `/claude_approve ID`.
- **Security**: whitelist владельца, режимы FULL_AUTONOMY / SAFE_MODE / MAINTENANCE / EMERGENCY_STOP, журнал аудита, маскирование секретов в логах.
- **Resource & Trial Manager**: реестр [`data/resources.yaml`](data/resources.yaml), напоминания за 7 / 3 / 1 день.
- **Monitoring**: диск, RAM, нагрузка, ежедневный бэкап базы, предупреждения в Telegram.

## Phase 2 — AI Core

- **Память** (13 разделов из мастер-промпта): `/memory`, `/remember [раздел:] текст`, `/forget ID`. Финансы, личное, переписки и CRM помечены 🔒 и уходят только к провайдерам, которые не обучаются на данных. Пароли, коды, ключи и номера карт сохранять отказывается.
- **Контекст диалога**: бот помнит последние сообщения, `/new` начинает заново.
- **Планировщик**: `!plan …` или длинный список пунктов → модель разбивает задачу на шаги с зависимостями, независимые шаги выполняются параллельно, затем отдельная задача собирает итог. Если шаг не удался, зависимые от него задачи помечаются как неудачные, а не висят.
- **Реестр аккаунтов** `/accounts`: какие провайдеры подключены (ключи замаскированы).
- **Claude Code в Docker**: опциональная сборка с CLI, вход хранится в `var/claude` на сервере.

### Запуск

Сервер: [deploy/ORACLE.md](deploy/ORACLE.md). Локально для проверки:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest -q          # 32 теста
cp .env.example .env         # токен бота, ваш Telegram ID, хотя бы один ключ модели
python -m app.main
```

### Структура

```
app/        ядро: bot, manager, executor, tasks, router/, claude_reserve, security, resources, health
data/       реестры моделей и ресурсов (YAML, без секретов)
docs/       документы Phase 0
deploy/     инструкции по развёртыванию
tests/      автотесты (acceptance-тесты 1, 3, 4, 5, 7, 13, 14 на уровне кода)
```

## Windows-машина Azure (/vm)

`/vm` показывает состояние машины, `/vm start` запускает, `/vm stop` останавливает с освобождением
(deallocate), чтобы кредит не тратился. Если машина работает дольше `AZURE_VM_REMINDER_H` часов, Wayne
напоминает её выключить. Нужен сервисный аккаунт Azure с ролью «Virtual Machine Contributor» только
на группу ресурсов машины; переменные `AZURE_*` см. в `.env.example`.

Если бот падает (например, пропал интернет при запуске), `python -m app.main` сам перезапускает его
с нарастающей паузой (до 5 минут).
