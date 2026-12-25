#!/usr/bin/env bash
# rpi_watchdog.sh — дежурит на debian: как только малина реально перезагрузится
# (tailscaled поднимется и начнёт отвечать в tailnet ИЛИ на ней станет доступен
# ssh с нашим ключом) — автоматически разворачивает роль лёгкого коллектора
# (rpi_setup.sh) и уходит. Запускать в фоне на debian.
set -u
LOG=/var/log/zophiel_rpi_watchdog.log
log() { echo "$(date -u +%FT%TZ) $*" >> "$LOG"; }
log "watchdog стартовал"

while true; do
  # 1) жив ли tailnet-канал до малины
  if /usr/bin/tailscale ping --c 1 --timeout 5s TAILNET_PROXY_IP 2>/dev/null | grep -q "pong\|from"; then
    log "TAILNET: малина отвечает — запускаю развёртывание"
    bash /opt/zophiel/scripts/rpi_setup.sh >> "$LOG" 2>&1
    break
  fi
  # 2) иногда tailscaled на малине оживают, но tailnet-ping идёт через LAN-ssh
  if timeout 10 ssh -o BatchMode=yes -o ConnectTimeout=8 \
      -o StrictHostKeyChecking=accept-new -i /root/.ssh/id_ed25519 \
      root@192.168.1.251 "echo ok" >/dev/null 2>&1; then
    log "LAN-SSH: наш ключ принят на малине — запускаю развёртывание"
    bash /opt/zophiel/scripts/rpi_setup.sh >> "$LOG" 2>&1
    break
  fi
  sleep 300
done
log "watchdog завершён (малина развёрнута)"
