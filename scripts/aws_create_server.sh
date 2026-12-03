#!/usr/bin/env bash
# Create Wayne's temporary AWS server from AWS CloudShell (no clicking through the EC2 wizard).
# In the AWS console (any region; the server goes to Frankfurt) open CloudShell and run:
#   curl -fsSL https://raw.githubusercontent.com/nurzhanmuhammed06-cpu/ai-studio/claude/fervent-cerf-3az1e7/scripts/aws_create_server.sh | bash -s -- "ssh-ed25519 AAAA... "
# The argument is the public key from the old server (cat ~/.ssh/aws_wayne.pub). The new server installs
# swap, Docker and the code by itself (scripts/bootstrap_server.sh) in the first ~5 minutes.
set -euo pipefail
# A new free-plan account may be locked to the region it opened in (e.g. ap-southeast-2): then pass REGION=that.
PUBKEY="${1:?usage: aws_create_server.sh \"ssh-ed25519 AAAA...\"}"
TYPE="${TYPE:-c7i-flex.large}"
# CloudShell sets the region of the console page (it may be Sydney); Wayne lives in Frankfurt unless REGION is given.
export AWS_DEFAULT_REGION="${REGION:-eu-central-1}" AWS_REGION="${REGION:-eu-central-1}"
BOOT="https://raw.githubusercontent.com/nurzhanmuhammed06-cpu/ai-studio/claude/fervent-cerf-3az1e7/scripts/bootstrap_server.sh"

if aws ec2 describe-instances --filters Name=tag:Name,Values=wayne Name=instance-state-name,Values=pending,running,stopped \
     --query 'Reservations[].Instances[].InstanceId' --output text | grep -q i-; then
  echo "Сервер wayne уже есть:"; aws ec2 describe-instances --filters Name=tag:Name,Values=wayne \
    --query 'Reservations[].Instances[].[InstanceId,State.Name,PublicIpAddress]' --output table; exit 0
fi

echo "== ключ"
aws ec2 describe-key-pairs --key-names wayne >/dev/null 2>&1 || {
  printf '%s\n' "$PUBKEY" > /tmp/wayne.pub
  aws ec2 import-key-pair --key-name wayne --public-key-material fileb:///tmp/wayne.pub >/dev/null; }

echo "== доступ по SSH"
VPC=$(aws ec2 describe-vpcs --filters Name=is-default,Values=true --query 'Vpcs[0].VpcId' --output text)
SG=$(aws ec2 describe-security-groups --filters Name=group-name,Values=wayne-ssh Name=vpc-id,Values="$VPC" \
       --query 'SecurityGroups[0].GroupId' --output text)
if [ "$SG" = "None" ]; then
  SG=$(aws ec2 create-security-group --group-name wayne-ssh --description "SSH for Wayne" --vpc-id "$VPC" \
         --query GroupId --output text)
  aws ec2 authorize-security-group-ingress --group-id "$SG" --protocol tcp --port 22 --cidr 0.0.0.0/0 >/dev/null
fi

echo "== образ Ubuntu 24.04"
AMI=$(aws ssm get-parameter --name /aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id \
        --query Parameter.Value --output text)

cat > /tmp/wayne-userdata.sh <<UD
#!/bin/bash
sudo -u ubuntu -i bash -c "curl -fsSL $BOOT | bash" > /var/log/wayne-bootstrap.log 2>&1
UD

echo "== сервер $TYPE"
ID=$(aws ec2 run-instances --image-id "$AMI" --instance-type "$TYPE" --key-name wayne --security-group-ids "$SG" \
       --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=30,VolumeType=gp3,DeleteOnTermination=true}' \
       --user-data file:///tmp/wayne-userdata.sh \
       --tag-specifications 'ResourceType=instance,Tags=[{Key=Name,Value=wayne}]' \
       --query 'Instances[0].InstanceId' --output text)
aws ec2 wait instance-running --instance-ids "$ID"
IP=$(aws ec2 describe-instances --instance-ids "$ID" --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)
echo
echo "✅ Сервер создан ($AWS_DEFAULT_REGION): $ID, IP: $IP"
echo "Через ~5 минут на нём будут Docker и код (лог: /var/log/wayne-bootstrap.log)."
