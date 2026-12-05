# hosts: a1
# 2026-12-05T11:44:39Z
cd ~/ai-studio
lsblk -o NAME,SIZE,TYPE,MOUNTPOINT /dev/sda | head; findmnt -no FSTYPE /
sudo growpart /dev/sda 1; sudo resize2fs /dev/sda1 2>&1 | tail -1
df -h / | tail -1
echo "## installer"; sudo bash scripts/install_updater.sh 2>&1 | tail -3; grep -c "image prune" /usr/local/lib/wayne/wayne_updater.sh
echo "## camber tasks"
sudo docker compose exec -T studio python -c "
from app.config import get_settings
from app.services import build_services
s=build_services(get_settings())
rows=s.db.all(\"SELECT id,kind,status,substr(request,1,160) r,substr(coalesce(error,''),1,300) e,substr(coalesce(result,''),1,600) res,created_at FROM tasks ORDER BY id DESC LIMIT 12\")
for r in rows: print(dict(r)); print()
" </dev/null 2>&1 | sed -E 's/(sk-|gsk_|AIza|ghp_|github_pat_|csk-)[A-Za-z0-9_-]+/\1***/g' | tail -40
