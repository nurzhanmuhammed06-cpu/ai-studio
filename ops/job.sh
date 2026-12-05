# hosts: a1
# 2026-12-05T11:13:46Z
K='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIG/wJK06nwtrI875khziCLmGD8OnvxHdK1UQPGXNboOo owner-laptop'
mkdir -p ~/.ssh && chmod 700 ~/.ssh && touch ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys
grep -q 'AAAAIG/wJK06nwtrI875khziCLmGD8OnvxHdK1UQPGXNboOo' ~/.ssh/authorized_keys || echo "$K" >> ~/.ssh/authorized_keys
echo "keys: $(wc -l < ~/.ssh/authorized_keys)"; grep -c owner-laptop ~/.ssh/authorized_keys
whoami; sudo sshd -T 2>/dev/null | grep -E '^(passwordauthentication|pubkeyauthentication|listenaddress)'
