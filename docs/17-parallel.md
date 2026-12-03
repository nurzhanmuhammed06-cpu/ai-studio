# Улучшать Bruce параллельно: Claude Code и сам Bruce

Код меняют двое: вы через Claude Code (большие функции, коммиты на GitHub) и сам Bruce на сервере (upgrade control
и bug control: небольшие исправления с тестами, коммиты в копии на сервере). Чтобы они не мешали друг другу:

```
Claude Code ──push──► GitHub: claude/fervent-cerf-3az1e7 ──/update (git merge)──► сервер
     ▲                                                                              │
     └──── git merge ◄── GitHub: bruce/self-upgrades ◄──push после каждой своей правки┘
```

1. **Bruce сначала берёт свежий код.** Каждый цикл самоулучшения начинается с `/update`, поэтому Bruce улучшает
   тот же код, что и Claude Code, а не устаревшую копию.
2. **Свои правки Bruce отправляет на GitHub** в ветку `bruce/self-upgrades`: после выкатки, отката и слияния.
3. **Claude Code перед работой сливает эту ветку** (правило в CLAUDE.md) и проверяет всеми тестами. Тогда ваш
   следующий `/update` на сервере — простая перемотка, без конфликтов.
4. **Если обе стороны поменяли одно и то же место**, сервер не сливает сам (без человека это рискованно):
   работает на прежней версии, ставит самоулучшение на паузу и пишет вам. Скажите Claude Code «слей
   самоулучшения Bruce», он объединит обе версии с тестами и запушит, затем `/update` — пауза снимется сама.

Разделение работы, которое меньше всего конфликтует: Claude Code — новые функции и архитектура; Bruce — ошибки
(bug control) и мелкие улучшения из плана. Пока Claude Code делает большую переделку, можно поставить
самоулучшение на паузу: `/upgrade off`, после — `/upgrade on`.

## Настройка (один раз, на сервере AWS, пользователь ubuntu)
Серверу нужен ключ с правом записи только в этот репозиторий (deploy key) — не личный токен GitHub.
```
ssh-keygen -t ed25519 -f ~/.ssh/bruce_deploy -N "" -C bruce-server
cat ~/.ssh/bruce_deploy.pub
```
GitHub → репозиторий → Settings → Deploy keys → Add deploy key → вставить строку из `cat`, включить
**Allow write access** → Add key. Затем на сервере:
```
printf 'Host github-bruce\n  HostName github.com\n  User git\n  IdentityFile ~/.ssh/bruce_deploy\n  IdentitiesOnly yes\n' >> ~/.ssh/config
ssh -T git@github-bruce        # ответить yes; GitHub напишет, что доступ есть
cd ~/ai-studio && git remote set-url origin git@github-bruce:nurzhanmuhammed06-cpu/ai-studio.git
git fetch origin && sudo bash scripts/install_updater.sh
```
Последняя команда ставит новую версию сторожа (он живёт вне репозитория и сам не обновляется). Без ключа всё
работает, но правки Bruce остаются только на сервере, и конфликт придётся разбирать вручную.
