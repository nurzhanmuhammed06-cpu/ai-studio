# hosts: old
# 2026-12-05T11:27:37Z
cd ~/ai-studio
sudo tar czf /tmp/old-wayne-var.tgz var .env 2>/dev/null; ls -la /tmp/old-wayne-var.tgz | awk '{print $5}'
sudo chown ubuntu /tmp/old-wayne-var.tgz
sudo cp var/oci/a1_ssh /tmp/k && sudo chown ubuntu /tmp/k && chmod 600 /tmp/k
ssh -i /tmp/k -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 ubuntu@100.118.221.5 'mkdir -p ~/old-wayne-backup && chmod 700 ~/old-wayne-backup' && \
scp -i /tmp/k -o ConnectTimeout=15 /tmp/old-wayne-var.tgz ubuntu@100.118.221.5:old-wayne-backup/ && \
ssh -i /tmp/k ubuntu@100.118.221.5 'chmod 600 ~/old-wayne-backup/*; ls -la ~/old-wayne-backup; tar tzf ~/old-wayne-backup/old-wayne-var.tgz | wc -l'
rm -f /tmp/k /tmp/old-wayne-var.tgz
