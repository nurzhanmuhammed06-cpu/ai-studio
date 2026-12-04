#!/usr/bin/env bash
# Runs ops/job.sh on the hosts named in its "# hosts:" line (a1, aws, old), prints the output encrypted for the
# Claude session only. Never prints anything in clear but the host names and exit codes.
set -uo pipefail
AGE_RECIPIENT="age1nrxgrxk4e6pc0crluvt9mym2mw20humdnp9aq5733fe8cqv6ne2qkk239s"
declare -A IP=([a1]=130.61.170.124 [aws]=52.62.207.124 [old]=92.6.134.216)
[ -n "${SSH_KEY:-}" ] || { echo "no SSH_KEY secret in the environment 'servers'"; exit 1; }
mkdir -p ~/.ssh && printf '%s\n' "$SSH_KEY" > ~/.ssh/k && chmod 600 ~/.ssh/k
hosts="$(sed -n 's/^# hosts: *//p' ops/job.sh | head -1)"; hosts="${hosts:-a1}"
: > out.txt
if [ "$hosts" = "runner" ]; then  # the job itself runs here and reaches several hosts (e.g. copies AWS → A1)
  export S="ssh -i $HOME/.ssh/k -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=20 -o ServerAliveInterval=30"
  export A1=ubuntu@${IP[a1]} AWS=ubuntu@${IP[aws]} OLD=ubuntu@${IP[old]}
  bash ops/job.sh >> out.txt 2>&1
  echo "runner: exit $?"; echo "===== runner exit =====" >> out.txt
  hosts=""
fi
for h in $hosts; do
  ip="${IP[$h]:-}"; [ -n "$ip" ] || { echo "unknown host $h"; continue; }
  echo "===== $h ($ip) =====" >> out.txt
  ssh -i ~/.ssh/k -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=20 \
      -o ServerAliveInterval=30 "ubuntu@$ip" 'bash -s' < ops/job.sh >> out.txt 2>&1
  code=$?
  echo "===== $h exit $code =====" >> out.txt
  echo "$h: exit $code"
done
rm -f ~/.ssh/k
echo "-----BEGIN BRIDGE OUTPUT-----"
age -r "$AGE_RECIPIENT" -a out.txt
echo "-----END BRIDGE OUTPUT-----"
