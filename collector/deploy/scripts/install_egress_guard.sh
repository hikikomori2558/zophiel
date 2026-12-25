#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
SOURCE_HELPER=$SCRIPT_DIR/apply_egress_guard.sh
INSTALL_HELPER=/usr/local/sbin/intelligence-egress-guard
CONFIG_PATH=/etc/intelligence-egress-guard.conf
UNIT_PATH=/etc/systemd/system/intelligence-egress-guard.service
DOCKER_DROPIN_DIR=/etc/systemd/system/docker.service.d
DOCKER_DROPIN_PATH=$DOCKER_DROPIN_DIR/90-intelligence-egress-guard.conf
BACKUP_ROOT=/var/lib/intelligence-egress-guard/backups

EGRESS_SUBNET=172.31.240.0/24
PROXY_CORE_IP=TAILNET_PROXY_IP
PROXY_PORTS=8080,8081
DOCKER_NETWORK=intelligence-egress
BRIDGE_NAME=br-intel-egress
BACKPLANE_BRIDGE=br-intel-back
EGRESS_INTERFACE=tailscale0
mode=install
remove_network=false
confirmed_unprotected=false

usage() {
  cat >&2 <<'EOF'
usage: install_egress_guard.sh [OPTIONS]

Install/update options:
  --subnet CIDR          guarded Docker IPv4 subnet (default 172.31.240.0/24)
  --proxy-ip IP          only allowed destination (default TAILNET_PROXY_IP)
  --ports P1,P2          allowed TCP ports (default 8080,8081)
  --network NAME         external Docker network (default intelligence-egress)
  --bridge NAME          fixed Linux bridge (default br-intel-egress)
  --backplane-bridge IF  internal backplane bridge (default br-intel-back)
  --egress-interface IF  approved host route (default tailscale0)

Rollback options:
  --uninstall
  --confirm-unprotected-egress
                         required with --uninstall; stop workers first
  --remove-network       also remove the Docker network if it is unused

The installer never restarts Docker. It creates the egress bridge with IPv6 and
inter-container communication disabled, applies protection to an active daemon,
and installs a Docker ExecStartPost hook for every future daemon start.
EOF
  exit 2
}

die() {
  echo "egress guard installer: FAIL: $*" >&2
  exit 1
}

require_root() {
  [ "$(id -u)" -eq 0 ] || die "run as root"
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || die "required command is missing: $1"
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --subnet)
      [ "$#" -ge 2 ] || usage
      EGRESS_SUBNET=$2
      shift 2
      ;;
    --proxy-ip)
      [ "$#" -ge 2 ] || usage
      PROXY_CORE_IP=$2
      shift 2
      ;;
    --ports)
      [ "$#" -ge 2 ] || usage
      PROXY_PORTS=$2
      shift 2
      ;;
    --network)
      [ "$#" -ge 2 ] || usage
      DOCKER_NETWORK=$2
      shift 2
      ;;
    --bridge)
      [ "$#" -ge 2 ] || usage
      BRIDGE_NAME=$2
      shift 2
      ;;
    --backplane-bridge)
      [ "$#" -ge 2 ] || usage
      BACKPLANE_BRIDGE=$2
      shift 2
      ;;
    --egress-interface)
      [ "$#" -ge 2 ] || usage
      EGRESS_INTERFACE=$2
      shift 2
      ;;
    --uninstall)
      mode=uninstall
      shift
      ;;
    --confirm-unprotected-egress)
      confirmed_unprotected=true
      shift
      ;;
    --remove-network)
      remove_network=true
      shift
      ;;
    -h|--help) usage ;;
    *) usage ;;
  esac
done

require_root
require_command install
require_command systemctl
require_command mktemp
require_command stat
[ -f "$SOURCE_HELPER" ] || die "runtime helper is missing: $SOURCE_HELPER"

# Rollback must use the values that were actually installed, not defaults from
# a newer release. The helper validates permissions and content before this
# root-owned config is sourced.
if [ "$mode" = uninstall ] && [ -f "$CONFIG_PATH" ]; then
  sh "$SOURCE_HELPER" validate "$CONFIG_PATH"
  # shellcheck disable=SC1090
  . "$CONFIG_PATH"
fi

work_dir=$(mktemp -d /tmp/intelligence-egress-installer.XXXXXX)
trap 'rm -rf "$work_dir"' EXIT HUP INT TERM
umask 077

write_config() {
  output=$1
  {
    printf "EGRESS_SUBNET='%s'\n" "$EGRESS_SUBNET"
    printf "PROXY_CORE_IP='%s'\n" "$PROXY_CORE_IP"
    printf "PROXY_PORTS='%s'\n" "$PROXY_PORTS"
    printf "DOCKER_NETWORK='%s'\n" "$DOCKER_NETWORK"
    printf "BRIDGE_NAME='%s'\n" "$BRIDGE_NAME"
    printf "BACKPLANE_BRIDGE='%s'\n" "$BACKPLANE_BRIDGE"
    printf "EGRESS_INTERFACE='%s'\n" "$EGRESS_INTERFACE"
  } >"$output"
}

make_backup() {
  timestamp=$(date -u '+%Y%m%dT%H%M%SZ')
  backup_dir=$BACKUP_ROOT/$timestamp-$$
  install -d -o root -g root -m 0700 "$backup_dir"

  if command -v nft >/dev/null 2>&1; then
    nft list ruleset >"$backup_dir/nft-ruleset.txt" 2>&1 || true
  fi
  if command -v iptables-save >/dev/null 2>&1; then
    iptables-save >"$backup_dir/iptables-save.txt" 2>&1 || true
  fi
  if command -v docker >/dev/null 2>&1 \
      && docker network inspect "$DOCKER_NETWORK" >/dev/null 2>&1; then
    docker network inspect "$DOCKER_NETWORK" \
      >"$backup_dir/docker-network.json" 2>&1 || true
  fi

  for path in "$CONFIG_PATH" "$UNIT_PATH" "$DOCKER_DROPIN_PATH" "$INSTALL_HELPER"; do
    if [ -e "$path" ]; then
      safe_name=$(printf '%s' "$path" | tr '/' '_')
      cp -p "$path" "$backup_dir/$safe_name"
    fi
  done

  {
    printf 'created_utc=%s\n' "$timestamp"
    printf 'action=%s\n' "$mode"
    printf 'egress_subnet=%s\n' "$EGRESS_SUBNET"
    printf 'proxy_core_ip=%s\n' "$PROXY_CORE_IP"
    printf 'proxy_ports=%s\n' "$PROXY_PORTS"
    printf 'docker_network=%s\n' "$DOCKER_NETWORK"
    printf 'bridge_name=%s\n' "$BRIDGE_NAME"
    printf 'backplane_bridge=%s\n' "$BACKPLANE_BRIDGE"
    printf 'egress_interface=%s\n' "$EGRESS_INTERFACE"
  } >"$backup_dir/metadata.txt"
  echo "$backup_dir"
}

install_guard() {
  require_command nft
  require_command iptables
  require_command docker

  write_config "$work_dir/intelligence-egress-guard.conf"
  # Validate before replacing any root-owned file.
  chmod 0600 "$work_dir/intelligence-egress-guard.conf"
  sh "$SOURCE_HELPER" validate "$work_dir/intelligence-egress-guard.conf"

  # A stale external network with an autogenerated bridge is a hard gate. Do
  # this before replacing the active policy so an upgrade retains its previous
  # working guard on failure.
  sh "$SOURCE_HELPER" check-network "$work_dir/intelligence-egress-guard.conf"

  backup_dir=$(make_backup)
  echo "egress guard installer: backup saved to $backup_dir"

  install -o root -g root -m 0750 "$SOURCE_HELPER" "$INSTALL_HELPER"
  install -o root -g root -m 0600 \
    "$work_dir/intelligence-egress-guard.conf" "$CONFIG_PATH"

  [ "$(stat -c '%u:%g:%a' "$INSTALL_HELPER")" = 0:0:750 ] \
    || die "installed helper ownership/mode verification failed"
  [ "$(stat -c '%u:%g:%a' "$CONFIG_PATH")" = 0:0:600 ] \
    || die "installed config ownership/mode verification failed"

  cat >"$work_dir/intelligence-egress-guard.service" <<EOF
[Unit]
Description=Fail-closed native nftables forward/input guard for intelligence egress
Documentation=file://$CONFIG_PATH
DefaultDependencies=no
After=local-fs.target nftables.service
Before=network-pre.target docker.service
Wants=network-pre.target

[Service]
Type=oneshot
ExecStart=$INSTALL_HELPER apply-native $CONFIG_PATH
ExecReload=$INSTALL_HELPER apply-native $CONFIG_PATH
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF

  cat >"$work_dir/90-intelligence-egress-guard.conf" <<EOF
[Unit]
Requires=intelligence-egress-guard.service
After=intelligence-egress-guard.service

[Service]
ExecStartPost=$INSTALL_HELPER apply-docker $CONFIG_PATH
EOF

  install -o root -g root -m 0644 \
    "$work_dir/intelligence-egress-guard.service" "$UNIT_PATH"
  install -d -o root -g root -m 0755 "$DOCKER_DROPIN_DIR"
  install -o root -g root -m 0644 \
    "$work_dir/90-intelligence-egress-guard.conf" "$DOCKER_DROPIN_PATH"

  systemctl daemon-reload
  systemctl enable intelligence-egress-guard.service >/dev/null
  systemctl restart intelligence-egress-guard.service

  if systemctl is-active --quiet docker.service; then
    "$INSTALL_HELPER" apply-docker "$CONFIG_PATH"
  else
    echo "egress guard installer: Docker is stopped; its next start will apply DOCKER-USER"
  fi

  echo "egress guard installer: installed without restarting Docker"
}

uninstall_guard() {
  [ "$confirmed_unprotected" = true ] \
    || die "--uninstall requires --confirm-unprotected-egress"

  backup_dir=$(make_backup)
  echo "egress guard installer: pre-rollback backup saved to $backup_dir"

  if [ -x "$INSTALL_HELPER" ] && [ -f "$CONFIG_PATH" ]; then
    "$INSTALL_HELPER" remove "$CONFIG_PATH"
  else
    write_config "$work_dir/rollback.conf"
    chmod 0600 "$work_dir/rollback.conf"
    sh "$SOURCE_HELPER" remove "$work_dir/rollback.conf"
  fi

  systemctl disable --now intelligence-egress-guard.service >/dev/null 2>&1 || true
  rm -f "$DOCKER_DROPIN_PATH" "$UNIT_PATH" "$CONFIG_PATH" "$INSTALL_HELPER"
  rmdir "$DOCKER_DROPIN_DIR" >/dev/null 2>&1 || true
  systemctl daemon-reload

  if [ "$remove_network" = true ]; then
    if systemctl is-active --quiet docker.service; then
      docker network rm "$DOCKER_NETWORK" >/dev/null \
        || die "guard removed, but Docker network is still in use and was retained"
    else
      die "guard removed, but Docker is stopped; network was retained"
    fi
  fi

  echo "egress guard installer: rollback complete"
}

case "$mode" in
  install) install_guard ;;
  uninstall) uninstall_guard ;;
  *) usage ;;
esac

trap - EXIT HUP INT TERM
rm -rf "$work_dir"
