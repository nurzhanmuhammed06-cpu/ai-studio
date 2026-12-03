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

### Автоповтор A1 24/7 (если «Out of capacity»)

Пока A1 не даётся, Wayne живёт на маленьком сервере, а там же в Docker круглосуточно крутится охотник за A1.
Как только Oracle даст место — создаёт сервер: в каждой зоне пробует 4/24, 3/18, 2/12, 1/6 (OCPU/ГБ) и берёт самый большой из свободных (границы — `A1_OCPUS` / `A1_MEMORY` / `A1_MIN_OCPUS` в `.env`), **пишет в Telegram** (IP и команда входа) и
останавливается. Всё в пределах Always Free: больше лимита он создать не может.

1. Консоль Oracle → профиль → **My profile → API keys → Add API key → Generate** → скачайте приватный ключ.
   Скопируйте «Configuration file preview».
2. На сервере Wayne:
   ```bash
   mkdir -p ~/ai-studio/var/oci && cd ~/ai-studio/var/oci
   nano oci_api_key.pem     # вставить содержимое скачанного ключа
   nano config              # вставить preview; строку key_file заменить на: key_file=/oci/oci_api_key.pem
   ssh-keygen -t ed25519 -f a1_ssh -N ""     # ключ для входа на будущий сервер
   sudo chown -R 10001 . && chmod 600 oci_api_key.pem a1_ssh
   cd ~/ai-studio && sudo docker compose --profile a1 up -d --build a1hunter
   sudo docker compose logs -f a1hunter      # Ctrl+C — выйти из логов, охотник продолжит
   ```
   В Telegram сразу придёт «🔎 Ищу свободный Oracle A1…», а при успехе — «✅ Нашёл!» с IP.
   Войти на новый сервер: `ssh -i ~/ai-studio/var/oci/a1_ssh ubuntu@IP` (ключ лежит на сервере Wayne).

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

Claude Code использует вашу подписку Pro и по умолчанию работает в режиме RESERVE (только P0-задачи или после `/claude_approve ID`).

```bash
mkdir -p var/claude && sudo chown -R 10001:10001 var/claude
INSTALL_CLAUDE=1 docker compose build
docker compose run --rm -it studio claude        # один раз войти своим аккаунтом, затем /exit
# в .env: CLAUDE_ENABLED=true и INSTALL_CLAUDE=1
docker compose up -d
```

Вход хранится в `var/claude` на сервере и в git не попадает.

## 8. Мониторинг снаружи

Бесплатно: Healthchecks.io или UptimeRobot. Ядро само шлёт в Telegram предупреждения о диске, памяти и отсутствии провайдеров раз в час.

## Защита от idle reclaim

Oracle может забрать инстанс, если 7 дней подряд CPU, сеть и RAM ниже 20 %. Ядро с Ollama обычно держит RAM выше порога. Если система простаивает, бот предупредит (Phase 2: метрика простоя).
