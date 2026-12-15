#!/bin/bash
# Is this machine's IP one the AWS host's ssh allows (security group analystai-ssh, us-east-2)?
# Exit 0 when a rule lets it in on port 22 (any CIDR holding it, any port range or protocol
# covering 22); else 1 and the commands that swap it, for the user to confirm and run (retro
# 1b-3b-2-3: from home the ssh timed out, the group allowing the office IP). Exit 2: no answer.
#   bash scripts/aws_ip.sh
set -euo pipefail
r=us-east-2
ip=$(curl -fsS https://checkip.amazonaws.com || true)
# a proxy's or captive portal's reply never reaches a command the user is asked to run
[[ $ip =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || { echo "checkip gave no IPv4: '$ip'" >&2; exit 2; }
sg=$(aws ec2 describe-security-groups --region $r --filters Name=group-name,Values=analystai-ssh \
  --query 'SecurityGroups[0].GroupId' --output text)
[[ $sg == sg-* ]] || { echo "no security group analystai-ssh in $r" >&2; exit 2; }
perms=$(aws ec2 describe-security-groups --region $r --group-ids "$sg" \
  --query 'SecurityGroups[0].IpPermissions' --output json)
# the port-22 CIDRs, one a line; "allowed" first when one holds this IP
ssh=$(python3 -c 'import ipaddress, json, sys
ip = ipaddress.ip_address(sys.argv[1])
cidrs = [r["CidrIp"] for p in json.loads(sys.argv[2])
         if p["IpProtocol"] == "-1" or p.get("FromPort", 0) <= 22 <= p.get("ToPort", 65535)
         for r in p.get("IpRanges", [])]
print("\n".join((["allowed"] if any(ip in ipaddress.ip_network(c) for c in cidrs) else []) + cidrs))' "$ip" "$perms")
[ "$(head -1 <<< "$ssh")" = allowed ] && { echo "ssh allowed from $ip"; exit 0; }
echo "ssh allows ${ssh:-nothing}; this machine is $ip. To swap (confirm first):" | tr '\n' ' '; echo
echo "  aws ec2 authorize-security-group-ingress --region $r --group-id $sg --protocol tcp --port 22 --cidr $ip/32"
for cidr in $ssh; do
  echo "  aws ec2 revoke-security-group-ingress --region $r --group-id $sg --protocol tcp --port 22 --cidr $cidr"
done
exit 1
