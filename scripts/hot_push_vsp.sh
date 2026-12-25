#!/usr/bin/env bash
# Мгновенная доставка hot-переходов на vsp (вызывается hot_cycle при переходах).
set -u
D=$(date -u +%Y-%m-%d)
ssh -o BatchMode=yes -o ConnectTimeout=15 -i /root/.ssh/id_ed25519 \
  root@TAILNET_VSP_IP "mkdir -p /opt/vsp/zophiel-inbox/$D/hot" 2>/dev/null
rsync -az --ignore-existing -e "ssh -o BatchMode=yes -i /root/.ssh/id_ed25519" \
  /opt/zophiel/data/hot_feed.jsonl \
  "root@TAILNET_VSP_IP:/opt/vsp/zophiel-inbox/$D/hot/" 2>/dev/null
