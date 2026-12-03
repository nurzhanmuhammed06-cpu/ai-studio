# Ваш ноутбук как рабочий (/laptop)

Ноутбук помогает Bruce только с вашего разрешения:
- **на ноутбуке**: рабочий работает, только пока вы его включили ярлыком «Bruce - allow laptop»; ярлык
  «Bruce - stop laptop» выключает. С Windows сам не стартует (только если при установке указать `-AutoStart`).
  Работает с низким приоритетом (ноутбук не тормозит) и сам встаёт на паузу, когда ноутбук на батарее.
  Экраном ноутбука не управляет никогда;
- **в Telegram**: `/laptop ask` (по умолчанию) — перед каждой задачей бот спрашивает «Можно взять ваш
  компьютер?» с кнопками Да/Нет; «Нет» — задача уйдёт на Windows-машину Azure; `/laptop on` — брать без
  вопросов; `/laptop off` — не трогать, даже если он включён.

Пока ноутбук включён и разрешён, Bruce не будит Windows-машину Azure (кредит не тратится). Что умеет
ноутбук: команды PowerShell (/win), а также Blender, GIMP 3 и Unity — если они установлены на ноутбуке
(рабочий находит их сам при запуске).

## Установка (один раз, на ноутбуке)
1. Установите Tailscale (https://tailscale.com/download/windows) и войдите тем же аккаунтом, что на сервере.
2. В PowerShell (администратор не нужен):
```
irm https://raw.githubusercontent.com/nurzhanmuhammed06-cpu/ai-studio/claude/fervent-cerf-3az1e7/worker/install-laptop.ps1 -OutFile $env:TEMP\bruce-laptop.ps1
powershell -ExecutionPolicy Bypass -File $env:TEMP\bruce-laptop.ps1 -Core http://<Tailscale-IP сервера>:8787 -Token <WORKER_TOKEN из .env сервера>
```
3. В Telegram: `/workers` — ноутбук зелёный, `/laptop` — режим.

## Дальше
Следующий шаг — отдавать ноутбуку рендер монтажа (/edit): у процессоров Intel есть аппаратное кодирование
видео (Quick Sync), это быстрее двух ядер сервера.
