#!/bin/bash
# A mutation record on a fresh AWS host, end to end, in one call (retro 1b-3d-1: ~12 hand-typed
# steps, a missing `main` lost a cycle). Ask the user before running it: it spends their money.
#   bash scripts/aws_record.sh <out-dir> <mutation.py args...>
#   e.g. bash scripts/aws_record.sh $SCRATCH follows_rows follows_problems --lines <sha> --record
# Launches an m6a.xlarge (AWS_TYPE to change it) from scripts/aws_host.sh, opens ssh to this
# machine's IP, ships HEAD's branch as a bundle, runs mutation.py under run.sh, and copies back
# <out>/record.log, <out>/gate.json (apply it to docs/mutation/gate.json with Edit: repo files
# change through the editor) and <out>/hours.txt. On any exit it terminates the host and revokes
# the ssh rule it added; a rule that was already there is left.
set -euo pipefail
out=${1:?usage: aws_record.sh <out-dir> <mutation.py args...>}; shift
[ $# -gt 0 ] || { echo "usage: aws_record.sh <out-dir> <mutation.py args...>" >&2; exit 2; }
mkdir -p "$out"
r=us-east-2; key=~/.ssh/analystai-aws.pem; kind=${AWS_TYPE:-m6a.xlarge}; wait_s=${AWS_WAIT_S:-10}
root=$(git rev-parse --show-toplevel); branch=$(git rev-parse --abbrev-ref HEAD)
O=(-i "$key" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10)
sg=$(aws ec2 describe-security-groups --region $r --filters Name=group-name,Values=analystai-ssh \
  --query 'SecurityGroups[0].GroupId' --output text)
ip=$(curl -fsS https://checkip.amazonaws.com)
[[ $ip =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || { echo "checkip gave no IPv4: '$ip'" >&2; exit 2; }
id=""; added=""; host=""
cleanup() {
  rc=$?
  # shellcheck disable=SC2088  # the host's ~, expanded there
  [ -n "$host" ] && ssh "${O[@]}" "ubuntu@$host" '~/hours.sh' < /dev/null > "$out/hours.txt" 2>&1 || true
  [ -n "$id" ] && aws ec2 terminate-instances --region $r --instance-ids "$id" --output text > /dev/null \
    && echo "aws_record: terminated $id" || { [ -z "$id" ] || echo "aws_record: TERMINATE $id BY HAND" >&2; }
  [ -n "$added" ] && aws ec2 revoke-security-group-ingress --region $r --group-id "$sg" --protocol tcp \
    --port 22 --cidr "$ip/32" > /dev/null && echo "aws_record: ssh rule for $ip revoked" || true
  exit $rc
}
trap cleanup EXIT
if aws ec2 authorize-security-group-ingress --region $r --group-id "$sg" --protocol tcp --port 22 \
     --cidr "$ip/32" > /dev/null 2>&1; then added=1; fi
ami=$(aws ec2 describe-images --region $r --owners 099720109477 --filters \
  "Name=name,Values=ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*" \
  --query 'sort_by(Images,&CreationDate)[-1].ImageId' --output text)
id=$(aws ec2 run-instances --region $r --image-id "$ami" --instance-type "$kind" --key-name analystai-aws \
  --security-group-ids "$sg" --instance-initiated-shutdown-behavior stop \
  --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=60,VolumeType=gp3,DeleteOnTermination=true}' \
  --user-data "file://$root/scripts/aws_host.sh" --query 'Instances[0].InstanceId' --output text)
echo "aws_record: launched $id ($kind)"
aws ec2 wait instance-running --region $r --instance-ids "$id"
host=$(aws ec2 describe-instances --region $r --instance-ids "$id" \
  --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)
for _ in $(seq 60); do ssh "${O[@]}" "ubuntu@$host" true < /dev/null 2>/dev/null && break; sleep "$wait_s"; done
ssh "${O[@]}" "ubuntu@$host" 'cloud-init status --wait > /dev/null' < /dev/null
git -C "$root" bundle create "$out/repo.bundle" --all 2> /dev/null
scp -q "${O[@]}" "$out/repo.bundle" "ubuntu@$host:repo.bundle"
ssh "${O[@]}" "ubuntu@$host" "git clone -q -b $branch repo.bundle repo && cd repo && git config user.name aws \
  && git config user.email aws@localhost && bash ~/sync.sh > ~/sync.log 2>&1" < /dev/null
ssh "${O[@]}" "ubuntu@$host" "cd repo && source ~/env.sh && ~/run.sh ~/record.log 600 uv run python \
  scripts/mutation.py $(printf '%q ' "$@")" < /dev/null
until ssh "${O[@]}" "ubuntu@$host" 'test -f ~/record.log.rc' < /dev/null 2>/dev/null; do sleep 60; done
scp -q "${O[@]}" "ubuntu@$host:record.log" "$out/record.log"
scp -q "${O[@]}" "ubuntu@$host:repo/docs/mutation/gate.json" "$out/gate.json"
rc=$(ssh "${O[@]}" "ubuntu@$host" 'cat ~/record.log.rc' < /dev/null)
echo "aws_record: mutation.py exit $rc; $out/record.log, $out/gate.json"
exit "$rc"
