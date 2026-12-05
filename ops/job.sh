# hosts: a1
# 2026-12-05T23:03:12Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
mkdir -p ~/.kara-inbox && chmod 700 ~/.kara-inbox
[ -f ~/.kara-inbox/key.pem ] || openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out ~/.kara-inbox/key.pem 2>/dev/null
chmod 600 ~/.kara-inbox/key.pem
openssl pkey -in ~/.kara-inbox/key.pem -pubout
