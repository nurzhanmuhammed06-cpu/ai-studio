# hosts: a1
# 2026-12-05T09:16:26Z
cd ~/ai-studio
git status --short | head -20
git log --oneline -3
git diff --stat | tail -5
sudo docker compose exec -T studio python -c "import app.deepnote as d, inspect; print('fullOutputs' in inspect.getsource(d))" </dev/null
sudo docker system df </dev/null | sed -n 2,5p
df -h / | tail -1
