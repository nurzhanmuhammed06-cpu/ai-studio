# Временный сервер на AWS (Free plan)

Пока охотник на Oracle ловит бесплатный A1 (deploy/ORACLE.md), Wayne живёт на AWS.

## Сколько это стоит
Новый аккаунт AWS получает **Free plan**: $100 сразу + до $100 за простые задания в консоли, на 6 месяцев.
Деньги с карты **не списываются**: когда кредиты или 6 месяцев кончаются, сервер останавливается, пока вы сами
не перейдёте на платный план. Кредиты тратятся по часам работы сервера:

| Тип | CPU / RAM | ≈ в месяц | $200 хватит на |
|---|---|---|---|
| m7i-flex.large | 2 / 8 GB | ~$80 | ~2,5 месяца |
| c7i-flex.large | 2 / 4 GB | ~$70 | ~3 месяца |
| t3.small | 2 / 2 GB | ~$20 | все 6 месяцев |

Берём **c7i-flex.large**: 4 GB + подкачка 4 GB хватает на браузер и игры, кредитов хватает дольше
(m7i-flex.large с 8 GB — если кредитов много). Плюс $20 за каждое задание «Explore AWS» (запуск EC2, бюджет и др.). Когда найдётся A1 — переезжаем и удаляем AWS.

## 1. Аккаунт
https://aws.amazon.com/free → Create account → план **Free**. Нужны карта (проверка $1, вернут) и телефон.
Регион справа сверху: **Europe (Frankfurt) eu-central-1**.

## 2. Ключ для переноса (на старом сервере Oracle)
```bash
ssh-keygen -t ed25519 -f ~/.ssh/aws_wayne -N "" && cat ~/.ssh/aws_wayne.pub
```
Скопируйте строку `ssh-ed25519 …`. AWS → EC2 → Key pairs → Actions → **Import key pair** → имя `wayne`, вставить.

## 3. Сервер
EC2 → **Launch instance**:
- Name `wayne`; образ **Ubuntu Server 24.04** (64-bit x86);
- Instance type **c7i-flex.large** (с пометкой Free tier eligible);
- Key pair **wayne**;
- Network: Allow SSH from **Anywhere** (боту входящие порты не нужны, только SSH);
- Storage **30 GB gp3** → Launch.
Откройте сервер → **Connect → EC2 Instance Connect → Connect** (терминал прямо в браузере) и выполните:
```bash
curl -fsSL https://raw.githubusercontent.com/nurzhanmuhammed06-cpu/ai-studio/claude/fervent-cerf-3az1e7/scripts/bootstrap_server.sh | bash
```

## 4. Перенос (на старом сервере Oracle)
`IP` — Public IPv4 нового сервера из консоли AWS.
```bash
cd ~/ai-studio && sudo docker compose stop studio sandbox
sudo tar czf - --exclude=var/oci .env var | ssh -i ~/.ssh/aws_wayne -o StrictHostKeyChecking=accept-new ubuntu@IP 'cd ~/ai-studio && sudo tar xzf -'
```
Бот на Oracle остановлен (два бота с одним токеном мешают друг другу). Охотник `a1hunter` на Oracle продолжает работать.

## 5. Запуск (в терминале AWS)
```bash
cd ~/ai-studio && sed -i 's/^MAX_PARALLEL_TASKS=.*/MAX_PARALLEL_TASKS=2/' .env && sudo docker compose up -d --build
```
Первая сборка ~10–15 минут. Потом в Telegram придёт «🟢 Wayne запущен». Логи: `sudo docker compose logs -f studio`.

## 6. Бюджет
AWS → Billing → **Free plan / Credits** — сколько осталось. Когда охотник напишет «✅ Нашёл!», переносим Wayne на A1
тем же шагом 4 и удаляем сервер AWS (EC2 → Instance state → Terminate).
