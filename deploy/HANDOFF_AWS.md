# Задание для локального Claude Code: создать временный сервер Wayne на AWS

Контекст. Wayne — мой Telegram-бот (репозиторий github.com/nurzhanmuhammed06-cpu/ai-studio, ветка
`claude/fervent-cerf-3az1e7`). Сейчас он работает на слабом сервере Oracle (ubuntu@92.6.134.216, 1 ГБ памяти).
Переносим его на AWS, пока охотник за бесплатным Oracle A1 ищет большой сервер. Аккаунт AWS у меня уже есть:
бесплатный план Free, $100 кредитов, карта не списывается. Я в нём уже вошёл в браузере.

## Что сделать
1. В моём браузере открой консоль AWS (я уже вошёл). Регион не важен.
2. Открой **CloudShell** (значок `>_` вверху справа или «CloudShell» слева внизу) и дождись терминала.
3. Выполни в CloudShell ровно эту команду:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/nurzhanmuhammed06-cpu/ai-studio/claude/fervent-cerf-3az1e7/scripts/aws_create_server.sh | bash -s -- "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGELUdh7JpYDCdvLKUPaSg1qjeID8ZWCa0TuXLLq6EH2 ubuntu@wayne"
   ```
   Скрипт сам импортирует этот публичный ключ (ключ `wayne`), создаёт группу `wayne-ssh` с портом 22 и сервер
   `wayne` (Ubuntu 24.04, c7i-flex.large, 30 ГБ gp3) в регионе **eu-central-1 (Франкфурт)**. Сервер сам ставит
   Docker и код за ~5 минут.
4. Скажи мне строку **«✅ Сервер создан во Франкфурте: i-…, IP: …»** — мне нужен IP.

## Ограничения
- Ничего не меняй в плане и оплате: не нажимай Upgrade, не вводи данные карты, не создавай ничего, кроме
  того, что делает скрипт.
- Если скрипт выдал ошибку — не обходи её, покажи мне полный текст ошибки и остановись.
  Типичная: «c7i-flex.large is not eligible / unsupported» — тогда можно один раз повторить с
  `TYPE=t3.small` перед `bash`: `... | TYPE=t3.small bash -s -- "ключ"`.
- Не проси и не вводи мои пароли.

## Необязательно (только если я скажу «делай перенос» и у тебя есть мой SSH-доступ к Oracle)
На сервере Oracle (`ssh ubuntu@92.6.134.216`), вместо IP — адрес нового сервера:
```bash
cd ~/ai-studio && sudo docker compose stop studio sandbox
```
```bash
sudo tar czf - --exclude=var/oci .env var | ssh -i ~/.ssh/aws_wayne -o StrictHostKeyChecking=accept-new ubuntu@IP 'cd ~/ai-studio && sudo tar xzf -'
```
```bash
ssh -i ~/.ssh/aws_wayne ubuntu@IP 'cd ~/ai-studio && sudo docker compose up -d --build'
```
Через 10–15 минут в Telegram должно прийти «🟢 Wayne запущен». `.env` содержит секреты — не показывай его содержимое.
