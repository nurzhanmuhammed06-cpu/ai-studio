#!/usr/bin/env bash
# Bruce's hands on the server (outside Docker). Started by systemd (wayne-host.path) when the bot writes a
# request into var/host/<id>.req.json; answers in var/host/<id>.out.json. Installed by scripts/install_updater.sh.
#   cmd    — run a command as the server's user in the repository folder (the bot already asked the owner's «Да»
#            where it is needed and masks keys in the output);
#   setenv — write the owner's key into .env: the value comes in a separate 0600 file, which is deleted.
# Usage: bruce_host.sh REPO OWNER
set -uo pipefail

main() {
  local REPO="$1" OWNER="$2"
  local H="$REPO/var/host"
  [ -d "$H" ] || exit 0
  local req
  for req in "$H"/*.req.json; do
    [ -f "$req" ] || continue
    local work="${req%.req.json}.work.json"
    mv "$req" "$work" 2>/dev/null || continue  # taken by another run
    REPO="$REPO" OWNER="$OWNER" H="$H" python3 - "$work" <<'PY'
import json, os, re, subprocess, sys, time

work = sys.argv[1]
e = os.environ
repo, owner, h = e["REPO"], e["OWNER"], os.path.realpath(e["H"])
try:
    r = json.load(open(work, encoding="utf-8"))
except Exception:
    r = {}
rid = re.sub(r"[^0-9a-z-]", "", str(r.get("id") or "x"))
out_path = os.path.join(h, f"{rid}.out.json")


def answer(**data):
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"id": rid, "at": time.time(), **data}, f, ensure_ascii=False)
    os.chown(tmp, 10001, 10001)
    os.replace(tmp, out_path)


kind = r.get("kind")
if kind == "cmd":
    cmd = str(r.get("cmd") or "")
    timeout = max(5, min(int(r.get("timeout") or 120), 1800))
    try:
        p = subprocess.run(["runuser", "-u", owner, "--", "bash", "-lc", cmd], cwd=repo, capture_output=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
        out = (p.stdout + p.stderr).decode("utf-8", "replace")
        answer(code=p.returncode, output=out[-20000:])
    except subprocess.TimeoutExpired as x:
        out = ((x.stdout or b"") + (x.stderr or b"")).decode("utf-8", "replace")
        answer(code=-9, output=out[-20000:] + f"\n(остановлено: дольше {timeout} с)")
elif kind == "setenv":
    name = str(r.get("name") or "")
    secret = os.path.realpath(os.path.join(h, str(r.get("secret") or "")))
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", name) or not secret.startswith(os.path.join(h, "pending") + os.sep) \
            or not os.path.isfile(secret):
        answer(ok=False, output="неверное имя или нет значения")
    else:
        value = open(secret, encoding="utf-8").read().strip()
        os.unlink(secret)
        if not value or any(c.isspace() for c in value):
            answer(ok=False, output="пустое значение или пробелы в нём")
        else:
            env = os.path.join(repo, ".env")
            lines = open(env, encoding="utf-8").read().splitlines() if os.path.exists(env) else []
            done, new = False, []
            for line in lines:
                if re.match(rf"^\s*{name}\s*=", line):
                    if not done:
                        new.append(f"{name}={value}")
                        done = True
                    continue
                new.append(line)
            if not done:
                new.append(f"{name}={value}")
            tmp = env + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("\n".join(new) + "\n")
            st = os.stat(env) if os.path.exists(env) else None
            if st:
                os.chown(tmp, st.st_uid, st.st_gid)
            os.chmod(tmp, 0o600)
            os.replace(tmp, env)
            answer(ok=True, output=f"{name} записан")
            if r.get("restart"):
                open(work + ".restart", "w").close()
else:
    answer(code=-1, ok=False, output="неизвестный запрос")
PY
    if [ -f "$work.restart" ]; then
      rm -f "$work.restart"
      (cd "$REPO" && sleep 3 && docker compose up -d studio >/dev/null 2>&1) &
    fi
    rm -f "$work"
  done
  wait
}

main "$@"
exit 0
