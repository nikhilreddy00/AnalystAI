#!/bin/bash
# Is this machine's IP the one the AWS host's ssh allows (security group analystai-ssh, us-east-2)?
# Exit 0 when it is; else 1 and the two commands that swap it, for the user to confirm and run
# (retro 1b-3b-2-3: from home the ssh timed out, the group allowing the office IP).
#   bash scripts/aws_ip.sh
set -euo pipefail
r=us-east-2
ip=$(curl -fsS https://checkip.amazonaws.com || true)
# a proxy's or captive portal's reply never reaches a command the user is asked to run
[[ $ip =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || { echo "checkip gave no IPv4: '$ip'" >&2; exit 2; }
sg=$(aws ec2 describe-security-groups --region $r --filters Name=group-name,Values=analystai-ssh \
  --query 'SecurityGroups[0].GroupId' --output text)
allowed=$(aws ec2 describe-security-groups --region $r --group-ids "$sg" \
  --query 'SecurityGroups[0].IpPermissions[?ToPort==`22`].IpRanges[].CidrIp' --output text)
for cidr in $allowed; do
  [ "$cidr" = "$ip/32" ] && { echo "ssh allowed from $ip"; exit 0; }
done
echo "ssh allows ${allowed:-nothing}; this machine is $ip. To swap (confirm first):"
echo "  aws ec2 authorize-security-group-ingress --region $r --group-id $sg --protocol tcp --port 22 --cidr $ip/32"
for cidr in $allowed; do
  echo "  aws ec2 revoke-security-group-ingress --region $r --group-id $sg --protocol tcp --port 22 --cidr $cidr"
done
exit 1
