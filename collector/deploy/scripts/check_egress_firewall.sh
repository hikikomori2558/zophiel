#!/bin/sh
set -eu

if [ "$#" -lt 2 ] || [ "$#" -gt 7 ]; then
  echo "usage: $0 EGRESS_SUBNET PROXY_CORE_IP [DOCKER_NETWORK [EGRESS_BRIDGE [PORTS [BACKPLANE_BRIDGE [EGRESS_INTERFACE]]]]]" >&2
  exit 2
fi

egress_subnet=$1
proxy_core_ip=$2
network_name=${3:-intelligence-egress}
bridge_name=${4:-br-intel-egress}
proxy_ports=${5:-8080,8081}
backplane_bridge=${6:-br-intel-back}
egress_interface=${7:-tailscale0}
nft_table=intelligence_egress_guard
nft_forward_chain=forward_guard
nft_input_chain=input_guard
iptables_dispatch_chain=INTELLIGENCE-DISPATCH
iptables_egress_chain=INTELLIGENCE-EGRESS
iptables_host_chain=INTELLIGENCE-HOST-GUARD

fail() {
  echo "egress firewall: FAIL: $*" >&2
  exit 1
}

if [ "$(id -u)" -ne 0 ]; then
  fail "run this read-only check as root"
fi

for command_name in docker nft iptables ip python3; do
  command -v "$command_name" >/dev/null 2>&1 \
    || fail "required command is missing: $command_name"
done

for interface_name in "$bridge_name" "$backplane_bridge" "$egress_interface"; do
  case "$interface_name" in
    *[!A-Za-z0-9_.-]*|'') fail "unsafe interface name" ;;
  esac
done

normalized=$(python3 - "$egress_subnet" "$proxy_core_ip" "$proxy_ports" <<'PY'
import ipaddress
import sys

try:
    subnet = ipaddress.ip_network(sys.argv[1], strict=True)
    proxy = ipaddress.ip_address(sys.argv[2])
    raw_ports = [int(value.strip()) for value in sys.argv[3].split(",")]
except ValueError as exc:
    raise SystemExit(str(exc))
if subnet.version != 4 or proxy.version != 4 or not raw_ports:
    raise SystemExit("expected an IPv4 subnet, IPv4 proxy and non-empty ports")
if len(raw_ports) != len(set(raw_ports)):
    raise SystemExit("duplicate proxy port")
if any(port < 1 or port > 65535 for port in raw_ports):
    raise SystemExit("port outside 1..65535")
ports = sorted(raw_ports)
print(subnet)
print(proxy)
print(",".join(str(port) for port in ports))
print(", ".join(str(port) for port in ports))
PY
) || fail "invalid arguments"
egress_subnet=$(printf '%s\n' "$normalized" | sed -n '1p')
proxy_core_ip=$(printf '%s\n' "$normalized" | sed -n '2p')
proxy_ports=$(printf '%s\n' "$normalized" | sed -n '3p')
nft_ports=$(printf '%s\n' "$normalized" | sed -n '4p')

route_line=$(ip -4 route get "$proxy_core_ip" 2>/dev/null | sed -n '1p') \
  || fail "cannot resolve the Proxy Core route"
printf '%s\n' "$route_line" | grep -Fq " dev $egress_interface " \
  || fail "Proxy Core route does not use $egress_interface"

actual_subnets=$(docker network inspect \
  --format '{{range .IPAM.Config}}{{println .Subnet}}{{end}}' \
  "$network_name") || fail "cannot inspect Docker network $network_name"
printf '%s\n' "$actual_subnets" | grep -Fxq "$egress_subnet" \
  || fail "Docker network subnet mismatch"

actual_bridge=$(docker network inspect \
  --format '{{index .Options "com.docker.network.bridge.name"}}' \
  "$network_name")
[ "$actual_bridge" = "$bridge_name" ] \
  || fail "Docker bridge mismatch; expected $bridge_name, got ${actual_bridge:-unset}"

actual_icc=$(docker network inspect \
  --format '{{index .Options "com.docker.network.bridge.enable_icc"}}' \
  "$network_name")
[ "$actual_icc" = false ] \
  || fail "Docker egress network does not have ICC=false"

enable_ipv6=$(docker network inspect --format '{{.EnableIPv6}}' "$network_name")
[ "$enable_ipv6" = false ] || fail "Docker egress network has IPv6 enabled"

nft_forward=$(nft -nn list chain inet "$nft_table" "$nft_forward_chain") \
  || fail "native nftables forward guard is absent"
printf '%s\n' "$nft_forward" \
  | grep -Eq 'type filter hook forward priority (mangle|-150); policy accept;' \
  || fail "native forward chain is not an early hook at priority -150"

backplane_same=$(printf '%s\n' "$nft_forward" \
  | grep 'comment "intelligence-backplane-same-bridge"') \
  || fail "native backplane same-bridge rule is absent"
printf '%s\n' "$backplane_same" | grep -Fq "iifname \"$backplane_bridge\"" \
  || fail "native backplane same-bridge rule has wrong input"
printf '%s\n' "$backplane_same" | grep -Fq "oifname \"$backplane_bridge\"" \
  || fail "native backplane same-bridge rule has wrong output"
printf '%s\n' "$backplane_same" | grep -Fq ' accept ' \
  || fail "native backplane same-bridge rule is not accepting"

for direction in out in; do
  reject_line=$(printf '%s\n' "$nft_forward" \
    | grep "comment \"intelligence-backplane-reject-$direction\"") \
    || fail "native backplane cross-network reject-$direction is absent"
  printf '%s\n' "$reject_line" \
    | grep -Fq 'reject with icmpx type admin-prohibited' \
    || fail "native backplane reject-$direction has no terminal reject"
done

allow_line=$(printf '%s\n' "$nft_forward" \
  | grep 'comment "intelligence-egress-allow-v4"') \
  || fail "native IPv4 allow rule is absent"
for expected in \
  "iifname \"$bridge_name\"" \
  "ip saddr $egress_subnet" \
  "oifname \"$egress_interface\"" \
  "ip daddr $proxy_core_ip"; do
  printf '%s\n' "$allow_line" | grep -Fq "$expected" \
    || fail "native allow rule is missing: $expected"
done
printf '%s\n' "$allow_line" | grep -Fq "tcp dport { $nft_ports }" \
  || { [ "${proxy_ports#*,}" = "$proxy_ports" ] \
    && printf '%s\n' "$allow_line" | grep -Fq "tcp dport $proxy_ports"; } \
  || fail "native allow rule has the wrong TCP port set"

bridge_reject=$(printf '%s\n' "$nft_forward" \
  | grep 'comment "intelligence-egress-reject-bridge"') \
  || fail "native egress bridge reject rule is absent"
printf '%s\n' "$bridge_reject" | grep -Fq "iifname \"$bridge_name\"" \
  || fail "native egress bridge reject has wrong input"

fallback_allow=$(printf '%s\n' "$nft_forward" \
  | grep 'comment "intelligence-egress-allow-source-fallback"') \
  || fail "native source-subnet fallback allow is absent"
for expected in \
  "ip saddr $egress_subnet" \
  "oifname \"$egress_interface\"" \
  "ip daddr $proxy_core_ip"; do
  printf '%s\n' "$fallback_allow" | grep -Fq "$expected" \
    || fail "native source fallback is missing: $expected"
done
printf '%s\n' "$fallback_allow" | grep -Fq 'iifname ' \
  && fail "native source fallback must not depend on a bridge name"

fallback_reject=$(printf '%s\n' "$nft_forward" \
  | grep 'comment "intelligence-egress-reject-source-fallback"') \
  || fail "native source-subnet fallback reject is absent"
printf '%s\n' "$fallback_reject" | grep -Fq "ip saddr $egress_subnet" \
  || fail "native source fallback reject has wrong subnet"

nft_input=$(nft -nn list chain inet "$nft_table" "$nft_input_chain") \
  || fail "native nftables input guard is absent"
printf '%s\n' "$nft_input" \
  | grep -Eq 'type filter hook input priority (mangle|-150); policy accept;' \
  || fail "native input chain is not an early hook at priority -150"

reply_line=$(printf '%s\n' "$nft_input" \
  | grep 'comment "intelligence-host-allow-replies"') \
  || fail "native host established-reply rule is absent"
new_reject=$(printf '%s\n' "$nft_input" \
  | grep 'comment "intelligence-host-reject-new"') \
  || fail "native host NEW reject rule is absent"
for interface_name in "$bridge_name" "$backplane_bridge"; do
  printf '%s\n' "$reply_line" | grep -Fq "\"$interface_name\"" \
    || fail "native host reply rule omits $interface_name"
  printf '%s\n' "$new_reject" | grep -Fq "\"$interface_name\"" \
    || fail "native host NEW reject rule omits $interface_name"
done
printf '%s\n' "$reply_line" | grep -Fq 'ct state established,related' \
  || fail "native host reply rule has wrong conntrack states"
printf '%s\n' "$new_reject" | grep -Fq 'ct state new' \
  || fail "native host reject does not target NEW traffic"
printf '%s\n' "$new_reject" | grep -Fq 'reject with icmpx type admin-prohibited' \
  || fail "native host NEW rule has no terminal reject"

iptables -w 5 -C DOCKER-USER -j "$iptables_dispatch_chain" \
  || fail "DOCKER-USER does not enter the dispatch chain"
first_docker_user_rule=$(iptables -w 5 -S DOCKER-USER \
  | awk '$1 == "-A" { print; exit }')
[ "$first_docker_user_rule" = "-A DOCKER-USER -j $iptables_dispatch_chain" ] \
  || fail "project dispatch is not the exact first DOCKER-USER rule"

iptables -w 5 -C "$iptables_dispatch_chain" \
  -i "$backplane_bridge" -o "$backplane_bridge" -j RETURN \
  || fail "iptables same-backplane rule is absent"
iptables -w 5 -C "$iptables_dispatch_chain" -i "$backplane_bridge" -j REJECT \
  || fail "iptables backplane outbound reject is absent"
iptables -w 5 -C "$iptables_dispatch_chain" -o "$backplane_bridge" -j REJECT \
  || fail "iptables backplane inbound reject is absent"
iptables -w 5 -C "$iptables_dispatch_chain" \
  -i "$bridge_name" -j "$iptables_egress_chain" \
  || fail "iptables egress bridge dispatch is absent"
iptables -w 5 -C "$iptables_dispatch_chain" \
  -s "$egress_subnet" -j "$iptables_egress_chain" \
  || fail "iptables egress source fallback dispatch is absent"

dispatch_targets=$(iptables -w 5 -n -L "$iptables_dispatch_chain" --line-numbers \
  | awk '$1 ~ /^[0-9]+$/ { print $1 ":" $2 }')
[ "$dispatch_targets" = "$(printf '1:RETURN\n2:REJECT\n3:REJECT\n4:%s\n5:%s' \
    "$iptables_egress_chain" "$iptables_egress_chain")" ] \
  || fail "iptables dispatch rules are incomplete or out of order"

iptables -w 5 -C "$iptables_egress_chain" \
  -s "$egress_subnet" -d "$proxy_core_ip/32" -o "$egress_interface" \
  -p tcp -m multiport --dports "$proxy_ports" -j RETURN \
  || fail "iptables egress allow rule mismatch"
iptables -w 5 -C "$iptables_egress_chain" -j REJECT \
  || fail "iptables egress terminal reject is absent"
egress_targets=$(iptables -w 5 -n -L "$iptables_egress_chain" --line-numbers \
  | awk '$1 ~ /^[0-9]+$/ { print $1 ":" $2 }')
[ "$egress_targets" = "$(printf '1:RETURN\n2:REJECT')" ] \
  || fail "iptables egress chain must contain exact allow + reject"

iptables -w 5 -C INPUT -i "$bridge_name" -j "$iptables_host_chain" \
  || fail "INPUT does not guard the egress bridge"
iptables -w 5 -C INPUT -i "$backplane_bridge" -j "$iptables_host_chain" \
  || fail "INPUT does not guard the backplane bridge"
first_input_rules=$(iptables -w 5 -S INPUT \
  | awk '$1 == "-A" { print; count += 1; if (count == 2) exit }')
[ "$first_input_rules" = "$(printf '%s\n%s' \
    "-A INPUT -i $bridge_name -j $iptables_host_chain" \
    "-A INPUT -i $backplane_bridge -j $iptables_host_chain")" ] \
  || fail "host guards are not the exact first two INPUT rules"

iptables -w 5 -C "$iptables_host_chain" \
  -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN \
  || fail "iptables host guard does not allow established replies"
iptables -w 5 -C "$iptables_host_chain" \
  -m conntrack --ctstate NEW -j REJECT \
  || fail "iptables host guard does not reject NEW traffic"
iptables -w 5 -C "$iptables_host_chain" -j REJECT \
  || fail "iptables host guard has no terminal reject"
host_targets=$(iptables -w 5 -n -L "$iptables_host_chain" --line-numbers \
  | awk '$1 ~ /^[0-9]+$/ { print $1 ":" $2 }')
[ "$host_targets" = "$(printf '1:RETURN\n2:REJECT\n3:REJECT')" ] \
  || fail "iptables host guard rules are incomplete or out of order"

echo "egress firewall: OK (native forward/input enforcement + Docker/host defense)"
