"""Stage 1 of docs/20-freedom-plan.md: the foundations agents' freedom stands on."""
import pytest

from app import host
from app.services import merge_handlers
from app.upgrade import review_verdict


def test_every_task_kind_has_exactly_one_handler(make_services):
    s, _ = make_services([])
    h = s.executor.handlers
    assert h["video"].__self__ is s.videos          # the slideshow film of /video, not the GPU
    assert h["gpu_video"].__self__ is s.gpu
    with pytest.raises(ValueError, match="video"):
        merge_handlers({"video": 1}, {"video": 2})


DANGEROUS = ["sudo find / -name x -delete", "find var -exec rm -rf {} +", "docker inspect studio",
             "cat var/codex/auth.json", "git diff --output=app/main.py", "journalctl --vacuum-time=1s",
             "sudo df -h", "tail -f var/update/last.log", "grep -r . var", "grep -R key /home",
             "cat var/agy-home/settings.json", "ls var", "cat /proc/1/environ", "cat ~/.git-credentials .netrc"]
LOOKING = ["docker compose logs --tail 50 studio", "df -h", "ls var/projects", "tail -n 100 var/update/last.log",
           "git log --oneline -5", 'find var/projects -name "*.py"', "grep -n error app/bot.py",
           "systemctl status wayne-update.path", "free -m", "du -sh var/projects", "docker compose ps"]


@pytest.mark.parametrize("cmd", DANGEROUS)
def test_server_commands_that_change_or_read_keys_ask_the_owner(cmd):
    assert not host.is_look(cmd)


@pytest.mark.parametrize("cmd", LOOKING)
def test_looking_around_on_the_server_runs_without_asking(cmd):
    assert host.is_look(cmd)


@pytest.mark.parametrize("raw,verdict", [
    ('{"verdict":"ship","notes":"ok"}', "ship"),
    ('Итог:\n```json\n{"verdict": "reject", "notes": "ломает запуск"}\n```', "reject"),
    ("выглядит хорошо, можно выкатывать", "reject"),        # no JSON: never ship unreviewed
    ('{"notes":"забыл вердикт"}', "reject"),
    ('{"verdict":"maybe"}', "reject"),
    ("", "reject"),
])
def test_only_an_explicit_ship_ships(raw, verdict):
    assert review_verdict(raw)["verdict"] == verdict
