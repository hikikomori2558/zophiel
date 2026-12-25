#!/bin/sh
set -eu

# The native nftables hooks are the enforcement layer.  The iptables rules are
# a Docker-aware, independently checked second line of defence.

NFT_TABLE=intelligence_egress_guard
NFT_FORWARD_CHAIN=forward_guard
NFT_INPUT_CHAIN=input_guard
IPTABLES_EGRESS_CHAIN=INTELLIGENCE-EGRESS
IPTABLES_DISPATCH_CHAIN=INTELLIGENCE-DISPATCH
IPTABLES_HOST_CHAIN=INTELLIGENCE-HOST-GUARD
DEFAULT_CONFIG=/etc/intelligence-egress-guard.conf

usage() {
  cat >&2 <<'EOF'
usage: intelligence-egress-guard ACTION [CONFIG]

ACTION is one of:
  validate       validate CONFIG without changing the host
  check-network  validate an existing Docker network without creating it
  apply-native   atomically install the early nftables forward/input guards
  apply-docker   verify/create the Docker network and refresh iptables guards
  remove         remove only rules owned by this guard (network is retained)
EOF
  exit 2
}

die() {
  echo "egress guard: FAIL: $*" >&2
  exit 1
}

require_root() {
  [ "$(id -u)" -eq 0 ] || die "ACTION must run as root"
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || die "required command is missing: $1"
}

load_config() {
  config_path=$1
  [ -f "$config_path" ] || die "config not found: $config_path"

  if config_mode=$(stat -c '%a' "$config_path" 2>/dev/null); then
    config_owner=$(stat -c '%u' "$config_path")
  elif config_mode=$(stat -f '%Lp' "$config_path" 2>/dev/null); then
    config_owner=$(stat -f '%u' "$config_path")
  else
    die "cannot stat config: $config_path"
  fi

  [ "$config_mode" = 600 ] \
    || die "config mode must be exactly 0600: $config_path"
  expected_owner=$(id -u)
  [ "$config_owner" -eq "$expected_owner" ] \
    || die "config must be owned by the invoking user (root for privileged actions)"

  # shellcheck disable=SC1090
  . "$config_path"

  : "${EGRESS_SUBNET:?EGRESS_SUBNET is required}"
  : "${PROXY_CORE_IP:?PROXY_CORE_IP is required}"
  : "${PROXY_PORTS:?PROXY_PORTS is required}"
  : "${DOCKER_NETWORK:?DOCKER_NETWORK is required}"
  : "${BRIDGE_NAME:?BRIDGE_NAME is required}"
  : "${BACKPLANE_BRIDGE:?BACKPLANE_BRIDGE is required}"
  : "${EGRESS_INTERFACE:?EGRESS_INTERFACE is required}"
}

validate_config() {
  require_command python3

  case "$DOCKER_NETWORK" in
    *[!A-Za-z0-9_.-]*|'') die "unsafe Docker network name" ;;
  esac
  for interface_name in "$BRIDGE_NAME" "$BACKPLANE_BRIDGE" "$EGRESS_INTERFACE"; do
    case "$interface_name" in
      *[!A-Za-z0-9_.-]*|'') die "unsafe interface name" ;;
    esac
    [ "${#interface_name}" -le 15 ] \
      || die "Linux interface name exceeds 15 characters"
  done
  [ "$BRIDGE_NAME" != "$BACKPLANE_BRIDGE" ] \
    || die "egress and backplane bridges must be different"
  [ "$BRIDGE_NAME" != "$EGRESS_INTERFACE" ] \
    || die "egress bridge and approved host interface must be different"
  [ "$BACKPLANE_BRIDGE" != "$EGRESS_INTERFACE" ] \
    || die "backplane bridge and approved host interface must be different"

  normalized=$(python3 - "$EGRESS_SUBNET" "$PROXY_CORE_IP" "$PROXY_PORTS" <<'PY'
import ipaddress
import sys

try:
    subnet = ipaddress.ip_network(sys.argv[1], strict=True)
    proxy = ipaddress.ip_address(sys.argv[2])
    ports = [int(item.strip()) for item in sys.argv[3].split(",")]
except (TypeError, ValueError) as exc:
    raise SystemExit(f"invalid address or port configuration: {exc}")

if subnet.version != 4 or proxy.version != 4:
    raise SystemExit("egress subnet and Proxy Core address must be IPv4")
if proxy in subnet:
    raise SystemExit("Proxy Core must be reached through the approved host interface")
if not ports or len(ports) != len(set(ports)):
    raise SystemExit("proxy ports must be a non-empty unique list")
if len(ports) > 15:
    raise SystemExit("iptables multiport supports at most 15 proxy ports")
if any(port < 1 or port > 65535 for port in ports):
    raise SystemExit("proxy port is outside 1..65535")

ports.sort()
print(subnet)
print(proxy)
print(",".join(str(port) for port in ports))
print(", ".join(str(port) for port in ports))
PY
  ) || die "configuration validation failed"

  EGRESS_SUBNET=$(printf '%s\n' "$normalized" | sed -n '1p')
  PROXY_CORE_IP=$(printf '%s\n' "$normalized" | sed -n '2p')
  IPTABLES_PORTS=$(printf '%s\n' "$normalized" | sed -n '3p')
  NFT_PORTS=$(printf '%s\n' "$normalized" | sed -n '4p')
}

apply_native() {
  require_root
  require_command nft
  require_command mktemp

  rules_file=$(mktemp /run/intelligence-egress-guard.XXXXXX)
  trap 'rm -f "$rules_file"' EXIT HUP INT TERM
  chmod 0600 "$rules_file"

  if nft list table inet "$NFT_TABLE" >/dev/null 2>&1; then
    printf 'delete table inet %s\n' "$NFT_TABLE" >>"$rules_file"
  fi

  cat >>"$rules_file" <<EOF
add table inet $NFT_TABLE
add chain inet $NFT_TABLE $NFT_FORWARD_CHAIN { type filter hook forward priority -150; policy accept; }
add chain inet $NFT_TABLE $NFT_INPUT_CHAIN { type filter hook input priority -150; policy accept; }
add rule inet $NFT_TABLE $NFT_FORWARD_CHAIN iifname "$BACKPLANE_BRIDGE" oifname "$BACKPLANE_BRIDGE" counter accept comment "intelligence-backplane-same-bridge"
add rule inet $NFT_TABLE $NFT_FORWARD_CHAIN iifname "$BACKPLANE_BRIDGE" counter reject with icmpx type admin-prohibited comment "intelligence-backplane-reject-out"
add rule inet $NFT_TABLE $NFT_FORWARD_CHAIN oifname "$BACKPLANE_BRIDGE" counter reject with icmpx type admin-prohibited comment "intelligence-backplane-reject-in"
add rule inet $NFT_TABLE $NFT_FORWARD_CHAIN iifname "$BRIDGE_NAME" ip saddr $EGRESS_SUBNET oifname "$EGRESS_INTERFACE" ip daddr $PROXY_CORE_IP tcp dport { $NFT_PORTS } counter accept comment "intelligence-egress-allow-v4"
add rule inet $NFT_TABLE $NFT_FORWARD_CHAIN iifname "$BRIDGE_NAME" counter reject with icmpx type admin-prohibited comment "intelligence-egress-reject-bridge"
add rule inet $NFT_TABLE $NFT_FORWARD_CHAIN ip saddr $EGRESS_SUBNET oifname "$EGRESS_INTERFACE" ip daddr $PROXY_CORE_IP tcp dport { $NFT_PORTS } counter accept comment "intelligence-egress-allow-source-fallback"
add rule inet $NFT_TABLE $NFT_FORWARD_CHAIN ip saddr $EGRESS_SUBNET counter reject with icmpx type admin-prohibited comment "intelligence-egress-reject-source-fallback"
add rule inet $NFT_TABLE $NFT_INPUT_CHAIN iifname { "$BRIDGE_NAME", "$BACKPLANE_BRIDGE" } ct state established,related counter accept comment "intelligence-host-allow-replies"
add rule inet $NFT_TABLE $NFT_INPUT_CHAIN iifname { "$BRIDGE_NAME", "$BACKPLANE_BRIDGE" } ct state new counter reject with icmpx type admin-prohibited comment "intelligence-host-reject-new"
EOF

  # A single nft transaction validates and replaces the project-owned table.
  # On a syntax error the previous working table remains intact.
  nft -f "$rules_file"
  trap - EXIT HUP INT TERM
  rm -f "$rules_file"
  echo "egress guard: native nftables layers applied"
}

verify_network() {
  docker network inspect "$DOCKER_NETWORK" >/dev/null 2>&1 \
    || die "Docker network does not exist: $DOCKER_NETWORK"

  actual_subnets=$(docker network inspect \
    --format '{{range .IPAM.Config}}{{println .Subnet}}{{end}}' \
    "$DOCKER_NETWORK")
  printf '%s\n' "$actual_subnets" | grep -Fxq "$EGRESS_SUBNET" \
    || die "Docker network subnet mismatch; refusing to rewrite it"

  actual_bridge=$(docker network inspect \
    --format '{{index .Options "com.docker.network.bridge.name"}}' \
    "$DOCKER_NETWORK")
  [ "$actual_bridge" = "$BRIDGE_NAME" ] \
    || die "Docker network bridge mismatch; expected $BRIDGE_NAME, got ${actual_bridge:-unset}"

  actual_icc=$(docker network inspect \
    --format '{{index .Options "com.docker.network.bridge.enable_icc"}}' \
    "$DOCKER_NETWORK")
  [ "$actual_icc" = false ] \
    || die "Docker egress network must set inter-container communication to false"

  enable_ipv6=$(docker network inspect --format '{{.EnableIPv6}}' "$DOCKER_NETWORK")
  [ "$enable_ipv6" = false ] \
    || die "Docker network has IPv6 enabled; refusing an ambiguous configuration"
}

check_existing_network() {
  require_command docker
  if docker network inspect "$DOCKER_NETWORK" >/dev/null 2>&1; then
    verify_network
  fi
}

create_network_if_missing() {
  if ! docker network inspect "$DOCKER_NETWORK" >/dev/null 2>&1; then
    docker network create \
      --driver bridge \
      --subnet "$EGRESS_SUBNET" \
      --opt "com.docker.network.bridge.name=$BRIDGE_NAME" \
      --opt "com.docker.network.bridge.enable_icc=false" \
      "$DOCKER_NETWORK" >/dev/null
  fi
  verify_network
}

iptables_chain_exists() {
  iptables -w 5 -n -L "$1" >/dev/null 2>&1
}

ensure_iptables_chain() {
  if ! iptables_chain_exists "$1"; then
    iptables -w 5 -N "$1"
  fi
}

delete_exact_rule_all() {
  delete_chain=$1
  shift
  while iptables -w 5 -C "$delete_chain" "$@" >/dev/null 2>&1; do
    iptables -w 5 -D "$delete_chain" "$@"
  done
}

delete_owned_jumps() {
  if iptables_chain_exists DOCKER-USER; then
    delete_exact_rule_all DOCKER-USER -j "$IPTABLES_DISPATCH_CHAIN"
    # Exact legacy jumps from the previous revision are ours as well.
    delete_exact_rule_all DOCKER-USER -i "$BRIDGE_NAME" -j "$IPTABLES_EGRESS_CHAIN"
    delete_exact_rule_all DOCKER-USER -s "$EGRESS_SUBNET" -j "$IPTABLES_EGRESS_CHAIN"
  fi
  if iptables_chain_exists INPUT; then
    delete_exact_rule_all INPUT -i "$BRIDGE_NAME" -j "$IPTABLES_HOST_CHAIN"
    delete_exact_rule_all INPUT -i "$BACKPLANE_BRIDGE" -j "$IPTABLES_HOST_CHAIN"
  fi
}

apply_docker() {
  require_root
  require_command iptables
  require_command docker

  # Refuse an incompatible existing network before changing active policy.
  check_existing_network
  apply_native
  create_network_if_missing

  iptables_chain_exists DOCKER-USER \
    || die "DOCKER-USER is unavailable; Docker firewall integration is required"
  iptables_chain_exists INPUT || die "iptables INPUT chain is unavailable"

  ensure_iptables_chain "$IPTABLES_EGRESS_CHAIN"
  ensure_iptables_chain "$IPTABLES_DISPATCH_CHAIN"
  ensure_iptables_chain "$IPTABLES_HOST_CHAIN"

  delete_owned_jumps
  iptables -w 5 -F "$IPTABLES_EGRESS_CHAIN"
  iptables -w 5 -F "$IPTABLES_DISPATCH_CHAIN"
  iptables -w 5 -F "$IPTABLES_HOST_CHAIN"

  iptables -w 5 -A "$IPTABLES_EGRESS_CHAIN" \
    -s "$EGRESS_SUBNET" -d "$PROXY_CORE_IP/32" -o "$EGRESS_INTERFACE" \
    -p tcp -m multiport --dports "$IPTABLES_PORTS" -j RETURN
  iptables -w 5 -A "$IPTABLES_EGRESS_CHAIN" -j REJECT

  iptables -w 5 -A "$IPTABLES_DISPATCH_CHAIN" \
    -i "$BACKPLANE_BRIDGE" -o "$BACKPLANE_BRIDGE" -j RETURN
  iptables -w 5 -A "$IPTABLES_DISPATCH_CHAIN" \
    -i "$BACKPLANE_BRIDGE" -j REJECT
  iptables -w 5 -A "$IPTABLES_DISPATCH_CHAIN" \
    -o "$BACKPLANE_BRIDGE" -j REJECT
  iptables -w 5 -A "$IPTABLES_DISPATCH_CHAIN" \
    -i "$BRIDGE_NAME" -j "$IPTABLES_EGRESS_CHAIN"
  iptables -w 5 -A "$IPTABLES_DISPATCH_CHAIN" \
    -s "$EGRESS_SUBNET" -j "$IPTABLES_EGRESS_CHAIN"

  iptables -w 5 -A "$IPTABLES_HOST_CHAIN" \
    -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
  iptables -w 5 -A "$IPTABLES_HOST_CHAIN" \
    -m conntrack --ctstate NEW -j REJECT
  iptables -w 5 -A "$IPTABLES_HOST_CHAIN" -j REJECT

  iptables -w 5 -I DOCKER-USER 1 -j "$IPTABLES_DISPATCH_CHAIN"
  # Insert backplane first so egress becomes rule 1 after the second insert.
  iptables -w 5 -I INPUT 1 -i "$BACKPLANE_BRIDGE" -j "$IPTABLES_HOST_CHAIN"
  iptables -w 5 -I INPUT 1 -i "$BRIDGE_NAME" -j "$IPTABLES_HOST_CHAIN"

  echo "egress guard: Docker and host defense-in-depth layers applied"
}

delete_owned_chain() {
  owned_chain=$1
  if iptables_chain_exists "$owned_chain"; then
    iptables -w 5 -F "$owned_chain"
    iptables -w 5 -X "$owned_chain"
  fi
}

remove_owned_rules() {
  require_root
  require_command nft
  require_command iptables

  delete_owned_jumps
  delete_owned_chain "$IPTABLES_DISPATCH_CHAIN"
  delete_owned_chain "$IPTABLES_EGRESS_CHAIN"
  delete_owned_chain "$IPTABLES_HOST_CHAIN"
  if nft list table inet "$NFT_TABLE" >/dev/null 2>&1; then
    nft delete table inet "$NFT_TABLE"
  fi
  echo "egress guard: owned firewall rules removed; Docker network retained"
}

[ "$#" -ge 1 ] && [ "$#" -le 2 ] || usage
action=$1
config_path=${2:-$DEFAULT_CONFIG}

load_config "$config_path"
validate_config

case "$action" in
  validate) echo "egress guard: configuration OK" ;;
  check-network)
    require_root
    check_existing_network
    echo "egress guard: existing Docker network is compatible (or absent)"
    ;;
  apply-native) apply_native ;;
  apply-docker) apply_docker ;;
  remove) remove_owned_rules ;;
  *) usage ;;
esac
