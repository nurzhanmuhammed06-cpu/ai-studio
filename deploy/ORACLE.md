# Развёртывание на Oracle Cloud Always Free

Время: ~30 минут. Стоимость: $0, если аккаунт остаётся **Always Free** (не переводите его в Pay-As-You-Go).

## 1. Подготовка (со смартфона или ПК)

1. Бот: в Telegram откройте @BotFather → `/newbot` → сохраните токен. Свой числовой ID узнайте у @userinfobot.
2. Хотя бы один бесплатный ключ модели: Google AI Studio (https://aistudio.google.com/apikey) и/или Groq (https://console.groq.com/keys). Карта не нужна.

## 2. Виртуальная машина

1. Зарегистрируйтесь на https://www.oracle.com/cloud/free/ (домашний регион выбирается один раз; ближайшие к Астане — Frankfurt, Stockholm, Mumbai, Jeddah).
2. Compute → Instances → Create:
   - Image: **Ubuntu 24.04** (aarch64).
   - Shape: **VM.Standard.A1.Flex**, 2 OCPU, 12 GB RAM.
   - Boot volume: 100 GB.
   - Добавьте свой SSH-ключ.
   - Если пишет «Out of capacity» — попробуйте другой Availability Domain или повторите позже.
3. Входящие правила VCN не открывайте: боту не нужны входящие порты (Telegram long polling).

## 3. Сервер

```bash
ssh ubuntu@<IP>
sudo apt update && sudo apt -y upgrade
sudo apt -y install docker.io docker-compose-v2 git unattended-upgrades fail2ban
sudo usermod -aG docker ubuntu && newgrp docker

git clone https://github.com/nurzhanmuhammed06-cpu/ai-studio.git && cd ai-studio
cp .env.example .env && chmod 600 .env && nano .env      # токен, ваш ID, ключи
mkdir -p var && sudo chown 10001:10001 var                # пользователь внутри контейнера
docker compose up -d --build
docker compose logs -f studio                             # в Telegram придёт «🟢 AI Studio запущена»
```

`restart: unless-stopped` поднимает систему после перезагрузки VM автоматически.

## 4. Обновление

```bash
cd ~/ai-studio && git pull && docker compose up -d --build
```

## 5. Бэкапы и восстановление

- Ядро делает копию базы раз в сутки в `var/backups/` и хранит 14 последних.
- Восстановление: `docker compose stop studio && cp var/backups/<файл>.db var/studio.db && docker compose start studio`.
- Внешняя копия (рекомендуется): Oracle Object Storage (20 GB бесплатно) через `rclone` по cron.

## 6. Локальная модель (необязательно)

```bash
# в .env: OLLAMA_BASE_URL=http://ollama:11434/v1
docker compose --profile local up -d
docker compose exec ollama ollama pull qwen2.5:7b-instruct-q4_K_M
```

На 2 OCPU без GPU ответ занимает десятки секунд — это запасной вариант и режим для приватных данных, а не основной.

## 7. Claude Code (по желанию)

Claude Code использует вашу подписку Pro. Установите CLI на сервер по официальной инструкции, один раз войдите (`claude`), затем в `.env` поставьте `CLAUDE_ENABLED=true`. В Phase 1 контейнер не содержит CLI — запуск ядра вне Docker (`python -m app.main` в venv) или образ с CLI появятся в Phase 2. По умолчанию режим RESERVE: Claude Code используется только для P0-задач или после `/claude_approve ID`.

## 8. Мониторинг снаружи

Бесплатно: Healthchecks.io или UptimeRobot. Ядро само шлёт в Telegram предупреждения о диске, памяти и отсутствии провайдеров раз в час.

## Защита от idle reclaim

Oracle может забрать инстанс, если 7 дней подряд CPU, сеть и RAM ниже 20 %. Ядро с Ollama обычно держит RAM выше порога. Если система простаивает, бот предупредит (Phase 2: метрика простоя).
