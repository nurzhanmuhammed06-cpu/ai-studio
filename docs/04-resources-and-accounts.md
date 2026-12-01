# Resource Audit и реестр аккаунтов

**Правило:** ни один аккаунт, кредит или тариф не считается активным, пока пользователь это не подтвердил. Все статусы ниже — «не подтверждено», кроме явно отмеченных. Машиночитаемая версия — [`data/resources.yaml`](../data/resources.yaml), её читает Resource Manager и бот (`/resources`, `/trials`).

## Реестр аккаунтов (Account Registry)

| Провайдер | Тип доступа | Авторизация | Статус | Что нужно от пользователя |
|---|---|---|---|---|
| Claude Pro + Claude Code | coding-agent subscription | вход `claude` на сервере (OAuth) | заявлено, не проверено | Подтвердить, что подписка активна; один раз залогиниться в `claude` на сервере |
| Anthropic API | API | API key (Console) | нет | Не нужен на старте (платный) |
| GitHub (Student Pack) | student license | OAuth / PAT | аккаунт есть (`nurzhanmuhammed06-cpu`), пакет не проверен | Проверить статус на education.github.com |
| Google AI Studio (Gemini API) | API, free tier | API key | нет | Создать ключ на aistudio.google.com (бесплатно, без карты) |
| Groq | API, free tier | API key | нет | Создать ключ на console.groq.com |
| Cerebras | API, free tier | API key | нет | Создать ключ на cloud.cerebras.ai |
| OpenRouter | API, free models | API key | нет | Создать ключ; пополнение $10 — только по решению пользователя |
| Mistral | API, Experiment | API key | нет | Опционально (требует согласия на обучение на данных) |
| GitHub Models | API, free | GitHub PAT (`models:read`) | нет | Создать fine-grained PAT |
| Telegram | Bot API | bot token от @BotFather | нет | Создать бота, прислать токен **в `.env` на сервере**, не в чат |
| Oracle Cloud | cloud, Always Free | аккаунт | нет | Зарегистрироваться, создать A1 VM (инструкция в [deploy/ORACLE.md](../deploy/ORACLE.md)) |
| Azure for Students | cloud credit | аккаунт ЕНУ | нет | Проверить активацию по университетской почте |
| Google Cloud | trial $300 | аккаунт + карта | нет | Не активировать пока |
| Discord | Bot | bot token | нет | Phase 4 |
| Gmail / Calendar | OAuth | Google Cloud проект (без billing) | нет | Phase 4/6 |

## Бесплатные ресурсы (Resource Registry)

| Ресурс | Категория | Лимиты | Срок | Карта | Платные последствия | Следующая проверка |
|---|---|---|---|---|---|---|
| Oracle Always Free A1 | VM | 2 OCPU / 12 GB, 200 GB диск | бессрочно | ❓ | только при апгрейде в PAYG | 2027-01-01 |
| Oracle Object Storage | хранилище | 20 GB | бессрочно | — | нет | 2027-01-01 |
| GCP Free Tier e2-micro | VM | 1 GB RAM, 30 GB диск | бессрочно | да | при превышении лимитов | 2027-01-01 |
| GCP Free Trial | кредит | $300 | 90 дней с активации | да | нет автоперехода | при активации |
| Azure for Students | кредит | $100 | 12 мес. | нет | нет | при активации |
| GitHub Student Pack | пакет | Copilot Pro, Codespaces, партнёры | пока студент | нет | зависит от партнёра | 2027-01-01 |
| GitHub Actions | CI | 2000–3000 мин/мес (приватные) | бессрочно | нет | блокировка сверх лимита без карты | 2027-01-01 |
| Google AI Studio | LLM API | 5–15 RPM, 20–1500 RPD | бессрочно | нет | нет | 2027-01-01 |
| Groq | LLM API | 30 RPM, ~1000 RPD | бессрочно | нет | нет | 2027-01-01 |
| Cerebras | LLM API | 30 RPM, ~1M ток/день | бессрочно | нет | нет | 2027-01-01 |
| OpenRouter free | LLM API | 20 RPM, 50 RPD | бессрочно | нет | нет | 2027-01-01 |
| GitHub Models | LLM API | 15 RPM, 150–1000 RPD | бессрочно | нет | нет | 2027-01-01 |
| Cloudflare (Tunnel, DNS, Workers) | сеть | щедрые бесплатные | бессрочно | нет | нет | 2027-01-01 |
| Tailscale Personal | сеть | до 100 устройств | бессрочно | нет | нет | 2027-01-01 |
| UptimeRobot / Healthchecks.io | мониторинг | 50 / 20 проверок | бессрочно | нет | нет | 2027-01-01 |
| Ollama | локальные модели | ограничено железом | — | — | — | — |

## Trial Manager

Для каждого ресурса с датой окончания бот напоминает за **7 дней, 3 дня и 24 часа**. Даты заполняются только после того, как пользователь подтвердит активацию (`/trials`).
