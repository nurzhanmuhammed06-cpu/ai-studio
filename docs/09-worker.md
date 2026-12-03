# Рабочий на Windows-машине: Unity, Blender, Photoshop/GIMP

Wayne (на сервере) раздаёт задания, рабочий (`worker/agent.py`) на Azure Windows-машине их выполняет:
собирает игры в Unity, моделирует и рендерит в Blender, рисует в Photoshop или бесплатном GIMP, выполняет
команды PowerShell. Связь идёт через **Tailscale** — бесплатную частную сеть. Наружу порты не открываются.

Wayne **сам включает** машину, когда задаче она нужна, и **сам выключает** её через 20 минут без работы,
чтобы не тратить кредит Azure. Ваша часть — один раз настроить.

## 1. Сервер Wayne (через SSH)
```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
```
Откройте ссылку, которую покажет `tailscale up`, и войдите (подойдёт аккаунт Google). Затем:
```bash
tailscale ip -4
```
Это адрес сервера в частной сети (вида `100.x.y.z`). Включите API для рабочих:
```bash
cd ~/ai-studio && echo "WORKER_TOKEN=$(openssl rand -hex 24)" | sudo tee -a .env && echo "WORKER_API_BIND=$(tailscale ip -4)" | sudo tee -a .env && sudo docker compose up -d --force-recreate studio
```
Строку для Windows-машины покажет команда (в ней уже адрес и токен):
```bash
cd ~/ai-studio && echo "powershell -ExecutionPolicy Bypass -File \$env:TEMP\wayne.ps1 -Core http://$(tailscale ip -4):8787 -Token $(sudo grep -oP '^WORKER_TOKEN=\K.*' .env)"
```

## Проще всего: /workers add
Напишите Bruce `/workers add имя` (в Telegram или веб-чате). Он пришлёт одну строку для PowerShell (от администратора) на новой машине, с одноразовым кодом: код действует 1 час и только один раз. Токен воркера в чат не попадает. Шаг 1 (Tailscale и WORKER_TOKEN на сервере) нужен один раз.

## 2. Windows-машина (через RDP, PowerShell от администратора)
```powershell
irm https://raw.githubusercontent.com/nurzhanmuhammed06-cpu/ai-studio/claude/fervent-cerf-3az1e7/worker/install.ps1 -OutFile $env:TEMP\wayne.ps1
```
Затем вставьте строку из шага 1. Скрипт:
- поставит Tailscale и попросит войти тем же аккаунтом, что и на сервере;
- скачает портативный Python и рабочего в `C:\wayne-worker`;
- попросит пароль пользователя Windows: рабочий будет стартовать при включении машины, до входа в систему.

Проверка: в Telegram `/workers` — рабочий 🟢.

## 3. Программы
- **Unity**: Unity Hub → войти (бесплатная лицензия Personal) → установить редактор Unity 6 с модулем
  **WebGL Build Support** (по желанию, но тогда Wayne сам проверяет игру в браузере и присылает скриншоты).
- **Blender**: https://www.blender.org/download/
- **GIMP 3** (бесплатная замена Photoshop): https://www.gimp.org/downloads/
- **Photoshop** — если у вас есть подписка Adobe, рабочий найдёт его сам и будет предпочитать GIMP.

После установки новых программ перезапустите рабочего (или машину):
`Stop-ScheduledTask WayneWorker; Start-ScheduledTask WayneWorker`.

## Как пользоваться
- «сделай игру в юнити …» или `/unity …` — код игры → «Да» → сборка → архив с .exe и скриншот;
- «сделай в блендере …» или `/blender …` — рендер PNG, модель .glb, файл .blend;
- «нарисуй в фотошопе …» или `/image …` — PNG (и PSD в Photoshop); если GIMP не справился или Windows-машины
  нет, Wayne нарисует картинку запасным способом прямо на сервере (SVG в браузере);
- `/win команда` — PowerShell на машине; `/workers` — рабочие и задания;
- «открой на windows-машине …» или `/pc …` — Wayne работает на экране как человек: смотрит снимок экрана,
  кликает и печатает. Важные шаги (покупка, удаление, отправка, установка) спрашивает «Да», пароли не вводит.

## Управление экраном (/pc)
`install.ps1` ставит второго рабочего `WayneDesktop` — он запускается при входе пользователя в Windows, в
видимом сеансе, — и включает автоматический вход (Sysinternals Autologon, пароль хранится зашифрованным).
Поэтому когда Wayne сам включает машину, рабочий стол уже открыт, RDP не нужен. В `/workers` появится
рабочий `azure-win-desktop`.

Если вы зашли по RDP, выходите ярлыком **«Wayne - disconnect, keep screen»** на рабочем столе, а не крестиком:
крестик блокирует экран, и Wayne его не видит (тогда поможет перезагрузка машины).

## Ограничения
- У студенческой Azure-машины нет видеокарты: Blender рендерит на процессоре (минуты, не секунды),
  DaVinci Resolve без GPU не работает.
- Скриншот игры Unity снимает основной рабочий (без экрана); если в Unity есть WebGL Build Support, Wayne
  проверяет веб-копию игры в браузере на сервере и присылает скриншот оттуда.
