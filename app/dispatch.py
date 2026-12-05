"""Start the right kind of work for a plain message (used by the bot and by the chat handler)."""
from __future__ import annotations

from .intent import find_project
from .security import Permission
from .tasks import Status

ACCEPTED = {
    "deep": "Делаю как студия: дизайн-документ → этапы → после каждого этапа плейтест в браузере, проверка и "
            "доработка. Сначала пришлю концепцию на «Да», потом скриншот после каждого этапа. Это часы, не минуты.",
    "mega": "Беру как долгий проект на дни: архитектура и фазы на ваше «Да», дальше фаза за фазой — этапы с "
            "тестами, проверкой и доработкой, git-история и журнал docs/PROGRESS.md. Не больше 8 этапов в день, "
            "чтобы ваши задачи и лимиты подписок шли первыми; отчёт после каждого этапа.",
    "project": "Делаю проект на бесплатных моделях (без Claude): спланирую файлы, напишу, проверю, пришлю архив "
               "и скриншот. Обычно 10–30 минут.",
    "video": "Делаю ролик: сценарий, озвучка, слайды, монтаж. Обычно 5–15 минут.",
    "web": "Работаю в браузере. Перед важными нажатиями спрошу «Да» кнопками, пароли не ввожу.",
    "project_edit": "Дорабатываю проект, пришлю обновлённый архив.",
    "unity": "Делаю игру на Unity: напишу код, покажу концепцию на «Да», затем сам включу Windows-машину, "
             "соберу игру (ошибки сборки исправлю сам) и пришлю архив с .exe. Машину выключу после работы.",
    "blender": "Делаю в Blender: напишу скрипт сцены, после вашего «Да» запущу на Windows-машине (включу её сам) "
               "и пришлю рендер, модель .glb и файл .blend.",
    "image": "Делаю картинку: скрипт для Photoshop (если он стоит на машине) или бесплатного GIMP, после вашего "
             "«Да» запущу на Windows-машине и пришлю результат.",
    "edit": "Монтирую: изучу материал (речь, паузы, кадры), режиссёр составит план, соберу ролик с субтитрами, "
            "титрами, музыкой и цветом, шеф-редактор проверит и при необходимости переделаю. Обычно 10–40 минут.",
    "gen": "Рисую нейросетью: сначала Gemini (если Google открыл картинки на бесплатном тарифе), иначе SDXL на бесплатной видеокарте Kaggle (запущу её сам, первый раз 5–10 минут).",
    "music": "Сочиняю музыку: Google Lyria (бесплатно, без видеокарты), а если она недоступна — MusicGen на видеокарте Kaggle.",
    "upscale": "Увеличиваю в 4 раза (Real-ESRGAN) на видеокарте Kaggle.",
    "subs": "Делаю субтитры (Whisper) на видеокарте Kaggle; для видео пришлю и копию с вшитыми субтитрами.",
    "desktop": "Работаю на Windows-машине как человек: смотрю на экран, кликаю и печатаю. После вашего «Да» "
               "включу её сам; важные шаги спрошу отдельно, пароли не ввожу.",
    "code": "Работаю как программист: пишу код, запускаю, тестирую и исправляю в песочнице. Пришлю итог и архив.",
}


def start_work(s, chat_id: int, kind: str, text: str, priority: int = 2, project_hint: str | None = None,
               actor: str = "core") -> str:
    """Create the task(s) and return a short message for the owner."""
    if kind == "fix":  # a bug in KARA himself: bug control (app/bugs.py), not a task of its own
        from .bugs import fix_from_text
        msg = fix_from_text(s, chat_id, text)
        s.memory.add_turn(chat_id, "user", text)
        s.memory.add_turn(chat_id, "assistant", msg)
        return msg
    if kind == "improve":  # a change to KARA himself: upgrade control (app/upgrade.py)
        from .upgrade import improve_from_text
        msg = improve_from_text(s, chat_id, text)
        s.memory.add_turn(chat_id, "user", text)
        s.memory.add_turn(chat_id, "assistant", msg)
        return msg
    if kind == "project_edit":
        pid, zip_path = find_project(s.tasks, s.settings.data_dir / "imports", text, project_hint)
        if pid is None and zip_path is not None:
            pid = s.tasks.create(f"Импорт проекта {zip_path.stem}", kind="project", goal=f"Проект {zip_path.stem}",
                                 chat_id=chat_id)
            plan = s.projects.import_zip(zip_path, pid)
            s.tasks.set_status(pid, Status.COMPLETED, result=plan["summary"])
        if pid is None:
            names = [z.stem for z in sorted((s.settings.data_dir / "imports").glob("*.zip"))] \
                if (s.settings.data_dir / "imports").exists() else []
            return ("Не понял, какой проект менять. Напишите его название"
                    + (f" (есть: {', '.join(names)})" if names else "") + " или номер: «улучши #12 …».")
        tid = s.tasks.create(text, kind="project_edit", goal=f"Правка проекта #{pid}", chat_id=chat_id,
                             priority=priority)
        s.tasks.checkpoint(tid, {"project": pid})
        msg = f"🕓 #{tid}: правка проекта #{pid}. {ACCEPTED['project_edit']}"
    elif kind == "edit":
        from .editor import bin_clear, bin_files
        files = bin_files(s.db, chat_id)
        tid = s.tasks.create(text, kind="edit", goal=f"Монтаж: {text[:140]}", chat_id=chat_id, priority=priority)
        s.tasks.checkpoint(tid, {"files": files})
        bin_clear(s.db, chat_id)
        msg = (f"🕓 #{tid} принята: монтаж из {len(files)} файлов"
               + (" и ссылок из текста" if "http" in text else "") + f". {ACCEPTED['edit']}")
    else:
        tid = s.tasks.create(text, kind=kind, goal=text[:150], chat_id=chat_id, priority=priority, dedupe=True)
        msg = f"🕓 #{tid} принята. {ACCEPTED.get(kind, '')}".rstrip()
    s.db.audit(actor, "task_create", Permission.WRITE, str(tid), "ok")
    s.memory.add_turn(chat_id, "user", text)
    s.memory.add_turn(chat_id, "assistant", msg)
    s.executor.wake()
    return msg + "\nХод работы: /task " + str(tid)
