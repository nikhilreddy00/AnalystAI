#!/bin/bash
# A mutation record on a fresh AWS host, end to end, in one call (retro 1b-3d-1: ~12 hand-typed
# steps, a missing `main` lost a cycle). Ask the user before running it: it spends their money.
#   bash scripts/aws_record.sh <out-dir> <mutation.py args...>
#   e.g. bash scripts/aws_record.sh $SCRATCH follows_rows follows_problems --lines <sha> --record
# Launches an m6a.xlarge (AWS_TYPE to change it) from scripts/aws_host.sh, opens ssh to this
# machine's IP, ships the committed branch as a bundle, runs mutation.py under run.sh, and copies
# back <out>/record.log, <out>/sync.log, <out>/hours.txt and, when the record passed,
# <out>/gate.json (apply it to docs/mutation/gate.json with Edit: repo files change through the
# editor). On any exit it keeps the host's hours, terminates the host (found by its tag if the
# launch was cut) and revokes the ssh rule it added; any of those failing is said and exits 1.
# The host's own timers terminate it too (shutdown behaviour terminate: a stopped one still bills).
set -euo pipefail
trap '' PIPE   # a dead `| tee` fails a write (set -e, then cleanup), never kills the script outright
out=${1:?usage: aws_record.sh <out-dir> <mutation.py args...>}; shift
[ $# -gt 0 ] || { echo "usage: aws_record.sh <out-dir> <mutation.py args...>" >&2; exit 2; }
r=us-east-2; key=~/.ssh/analystai-aws.pem; kind=${AWS_TYPE:-m6a.xlarge}
wait_s=${AWS_WAIT_S:-10}; poll_s=${AWS_POLL_S:-60}; limit=600   # run.sh's minutes
deadline_s=${AWS_DEADLINE_S:-$(( (limit + 20) * 60 ))}   # past it the host has terminated itself
root=$(git rev-parse --show-toplevel); branch=$(git rev-parse --abbrev-ref HEAD)
# before any money: a detached checkout has no branch to clone; uncommitted or untracked files
# (a new test never added) aren't shipped
[ "$branch" != HEAD ] || { echo "aws_record: a detached HEAD: check out a branch first" >&2; exit 2; }
[ -z "$(git status --porcelain)" ] \
  || { echo "aws_record: uncommitted edits would not reach the host: commit first" >&2; exit 2; }
# the host's base is GitHub's main as fetched now (the pre-push hook's refspec), never the Mac's
# local main, stale for days (D1-59); before any launch, so a failed fetch costs nothing
git -C "$root" fetch -q origin +refs/heads/main:refs/remotes/origin/main \
  || { echo "aws_record: can't fetch origin/main (git's error above): the host's base would be stale" >&2; exit 2; }
mkdir -p "$out"
O=(-i "$key" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10)
sg=$(aws ec2 describe-security-groups --region $r --filters Name=group-name,Values=analystai-ssh \
  --query 'SecurityGroups[0].GroupId' --output text)
[[ $sg == sg-* ]] || { echo "aws_record: no security group analystai-ssh in $r" >&2; exit 2; }
ip=$(curl -fsS https://checkip.amazonaws.com)
[[ $ip =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || { echo "aws_record: checkip gave no IPv4: '$ip'" >&2; exit 2; }
tag="aai-record-$(date +%s)-$$"; id=""; added=""; host=""; started=""
cleanup() {
  local rc=$1
  set +e   # a failed write (a dead pipe, a closed terminal) can't end the cleanup (audit 3)
  trap - EXIT
  trap '' INT TERM HUP   # a second signal (Ctrl-C, then the terminal closed) can't cut the terminate short
  # an abort keeps the log; ServerAlive ends a stalled copy in ~30 s
  [ -n "$started" ] && { scp -q "${O[@]}" -o ServerAliveInterval=10 -o ServerAliveCountMax=3 \
    "ubuntu@$host:record.log" "$out/record.log" 2>/dev/null \
    || echo "aws_record: the record's log could not be copied back" >&2; }
  # shellcheck disable=SC2088  # the host's ~, expanded there
  [ -n "$host" ] && { ssh "${O[@]}" "ubuntu@$host" '~/hours.sh' < /dev/null > "$out/hours.txt" 2>&1 \
    || echo "aws_record: the host's hours unread ($out/hours.txt)" >&2; }
  # a launch cut by a signal left no id: the tag finds it
  [ -n "$id" ] || id=$(aws ec2 describe-instances --region $r --filters "Name=tag:Name,Values=$tag" \
    --query 'Reservations[].Instances[].InstanceId' --output text 2>/dev/null || true)
  if [ -n "$id" ] && [ "$id" != None ]; then
    if aws ec2 terminate-instances --region $r --instance-ids $id --output text > /dev/null; then
      echo "aws_record: terminated $id"
    else echo "aws_record: TERMINATE $id BY HAND (it bills)" >&2; rc=1; fi
  fi
  if [ -n "$added" ]; then
    if aws ec2 revoke-security-group-ingress --region $r --group-id "$sg" --protocol tcp --port 22 \
         --cidr "$ip/32" > /dev/null; then echo "aws_record: ssh rule for $ip revoked"
    else echo "aws_record: REVOKE the ssh rule for $ip in $sg BY HAND" >&2; rc=1; fi
  fi
  exit "$rc"
}
trap 'cleanup $?' EXIT
trap 'cleanup 130' INT
trap 'cleanup 143' TERM
trap 'cleanup 129' HUP
if err=$(aws ec2 authorize-security-group-ingress --region $r --group-id "$sg" --protocol tcp \
           --port 22 --cidr "$ip/32" 2>&1 > /dev/null); then added=1
elif [[ $err != *InvalidPermission.Duplicate* ]]; then
  echo "aws_record: the ssh rule for $ip was refused: $err" >&2; exit 1
fi
ami=$(aws ec2 describe-images --region $r --owners 099720109477 --filters \
  "Name=name,Values=ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*" \
  --query 'sort_by(Images,&CreationDate)[-1].ImageId' --output text)
id=$(aws ec2 run-instances --region $r --image-id "$ami" --instance-type "$kind" --key-name analystai-aws \
  --security-group-ids "$sg" --instance-initiated-shutdown-behavior terminate \
  --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$tag}]" \
  --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=60,VolumeType=gp3,DeleteOnTermination=true}' \
  --user-data "file://$root/scripts/aws_host.sh" --query 'Instances[0].InstanceId' --output text)
echo "aws_record: launched $id ($kind, $tag); run.sh limit $limit min, deadline $deadline_s s"
aws ec2 wait instance-running --region $r --instance-ids "$id"
host=$(aws ec2 describe-instances --region $r --instance-ids "$id" \
  --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)
up=""
for _ in $(seq 60); do ssh "${O[@]}" "ubuntu@$host" true < /dev/null 2>/dev/null && { up=1; break; }; sleep "$wait_s"; done
[ -n "$up" ] || { echo "aws_record: ssh never came up on $host (bash scripts/aws_ip.sh)" >&2; exit 1; }
ssh "${O[@]}" "ubuntu@$host" 'cloud-init status --wait > /dev/null' < /dev/null
git -C "$root" bundle create "$out/repo.bundle" "$branch" refs/remotes/origin/main   # sync.sh fetches it
scp -q "${O[@]}" "$out/repo.bundle" "ubuntu@$host:repo.bundle"
ssh "${O[@]}" "ubuntu@$host" "git clone -q -b $(printf %q "$branch") repo.bundle repo && cd repo \
  && git config user.name aws && git config user.email aws@localhost && bash ~/sync.sh > ~/sync.log 2>&1" \
  < /dev/null || { scp -q "${O[@]}" "ubuntu@$host:sync.log" "$out/sync.log" || true
                   echo "aws_record: the host's install failed ($out/sync.log)" >&2; exit 1; }
started=1   # before the launch: an ssh cut after run.sh began still brings record.log back (audit 4)
ssh "${O[@]}" "ubuntu@$host" "cd repo && source ~/env.sh && ~/run.sh ~/record.log $limit uv run python \
  scripts/mutation.py $(printf '%q ' "$@")" < /dev/null
# bounded: past run.sh's limit the host has terminated itself; a run of failed ssh is said
deadline=$(( $(date +%s) + deadline_s )); misses=0
until ssh "${O[@]}" "ubuntu@$host" 'test -f ~/record.log.rc' < /dev/null 2>/dev/null; do
  # only a definite state stops the run: an API error or throttle (3 tries) reads unknown and the
  # misses and the deadline bound it (post-green audit: one failed call ended an hours-long record)
  state=unknown
  for _ in 1 2 3; do
    s=$(aws ec2 describe-instances --region $r --instance-ids "$id" \
      --query 'Reservations[0].Instances[0].State.Name' --output text 2>/dev/null) && [ -n "$s" ] && [ "$s" != None ] \
      && { state=$s; break; }
    sleep "$poll_s"
  done
  case $state in running|unknown) ;; *) echo "aws_record: the host is $state, no result" >&2; exit 1 ;; esac
  ssh "${O[@]}" "ubuntu@$host" true < /dev/null 2>/dev/null && misses=0 || misses=$((misses + 1))
  [ "$misses" -lt 10 ] || { echo "aws_record: 10 polls without ssh to $host (bash scripts/aws_ip.sh)" >&2; exit 1; }
  [ "$(date +%s)" -lt "$deadline" ] || { echo "aws_record: past the deadline, $deadline_s s" >&2; exit 1; }
  sleep "$poll_s"
done
scp -q "${O[@]}" "ubuntu@$host:record.log" "$out/record.log"
rc=$(ssh "${O[@]}" "ubuntu@$host" 'cat ~/record.log.rc' < /dev/null)
[[ $rc =~ ^[0-9]+$ ]] || { echo "aws_record: the record wrote no exit code ('$rc')" >&2; exit 1; }
if [ "$rc" = 0 ]; then
  scp -q "${O[@]}" "ubuntu@$host:repo/docs/mutation/gate.json" "$out/gate.json"
  echo "aws_record: mutation.py exit 0; $out/record.log, $out/gate.json"
else
  echo "aws_record: mutation.py exit $rc; $out/record.log (no gate.json: the record didn't pass)" >&2
fi
exit "$rc"
