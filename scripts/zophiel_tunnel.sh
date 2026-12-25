#!/bin/bash
# zophiel-tunnel.sh — держит порт-форвард стенда и vsp через tailnet SOCKS.
# Стенд:  http://127.0.0.1:8788 -> debian 127.0.0.1:8787
# Любой локальный порт работает, пока tailned жив (userspace).
while true; do
  /opt/homebrew/bin/tailscale --socket=$HOME/.tailscale/tailscaled.sock status >/dev/null 2>&1 || {
    pgrep -f "tailscaled --tun=userspace" >/dev/null || {
      nohup /opt/homebrew/bin/tailscaled --tun=userspace-networking \
        --state=$HOME/.tailscale/tailscaled.state \
        --socket=$HOME/.tailscale/tailscaled.sock \
        --socks5-server=localhost:1055 > ~/.tailscale/daemon.log 2>&1 &
      sleep 5
    }
  }
  ssh -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ExitOnForwardFailure=yes \
      -o StrictHostKeyChecking=accept-new \
      -o ProxyCommand="nc -X 5 -x 127.0.0.1:1055 %h %p" \
      -i $HOME/.ssh/id_ed25519 -N -L 8788:127.0.0.1:8787 root@TAILNET_DEBIAN_IP
  sleep 10
done
