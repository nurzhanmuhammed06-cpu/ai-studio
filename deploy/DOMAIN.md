# Свой домен для веб-приложения KARA

Зачем: веб открывается напрямую по HTTPS с любого устройства, без Tailscale (через Tailscale он тормозил).
Наружу выходит только веб-приложение (вход по паролю, блокировка после 5 ошибок с одного адреса). Канал рабочих
`/worker/*` снаружи закрыт (404) и по-прежнему идёт через Tailscale.

1. Домен (GitHub Student Pack → Name.com или Namecheap). В DNS две записи A: `@` и `www` → `130.61.170.124`.
2. Порты 80 и 443 открыты в Oracle (Networking → VCN → Security List → Ingress: TCP 80 и 443 из 0.0.0.0/0)
   и в iptables сервера (`scripts/open_web_ports.sh`). Сделано 05.12.2026.
3. В `.env`: `KARA_DOMAIN=ваш-домен`, затем
   `sudo docker compose --profile domain up -d caddy`.
   Caddy сам получит сертификат Let's Encrypt за минуту после того, как DNS указывает на сервер.
4. Проверка: `https://ваш-домен` открывает KARA; `https://ваш-домен/worker/heartbeat` отвечает 404.

Пока своего домена нет, работает временный адрес **https://130-61-170-124.sslip.io** (sslip.io бесплатно
превращает IP в имя, сертификат настоящий). Переход на свой домен: поменять `KARA_DOMAIN` в `.env` и
`sudo docker compose --profile domain up -d --force-recreate caddy`.
