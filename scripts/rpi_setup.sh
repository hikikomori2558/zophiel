#!/usr/bin/env bash
# rpi_setup.sh — развёртывание rpi3b как лёгкого коллектора Zophiel.
# ЗАПУСКАЕТСЯ С debian-server: bash /opt/zophiel/scripts/rpi_setup.sh [пароль_не_нужен]
# Требование: rpi3b перезагружена владельцем и tailscaled на ней переподключился.
set -uo pipefail
RPI=192.168.1.251
log() { echo "[rpi] $*"; }

echo "== 0. проверка доступности"
if ! ping -c 1 -W 3 $RPI >/dev/null 2>&1; then
  log "ОШИБКА: $RPI не пингуется из LAN"; exit 1
fi
log "малина в LAN доступна"

echo "== 1. добавляем ключ debian в authorized_keys малины"
# перебор типовых пользователей; после 29д простоя парольный вход обычно закрыт,
# но при ребуте владелец мог включить временный пароль
FOUND=""
for u in root pi admin debian; do
  if sshpass -p "" true 2>/dev/null; then :; fi
  for pw_candidate in 1; do :; done
  # сначала пробуем ключи debian (вдруг уже есть)
  if timeout 8 ssh -o BatchMode=yes -o ConnectTimeout=6 -o StrictHostKeyChecking=accept-new \
      -i /root/.ssh/id_ed25519 $u@$RPI "echo ok" >/dev/null 2>&1; then
    FOUND=$u; break
  fi
done
if [ -z "$FOUND" ]; then
  log "ключ debian не принят. Если включён парольный вход — укажите: bash $0 --user pi --pass '<пароль>'"
  exit 1
fi
RUSER=$FOUND
log "SSH-пользователь: $RUSER"

echo "== 2. перезапуск tailscaled на малине"
ssh -o BatchMode=yes $RUSER@$RPI "sudo systemctl restart tailscaled 2>/dev/null || sudo tailscaled --cleanup 2>/dev/null; sleep 5; sudo systemctl restart tailscaled 2>/dev/null; tailscale status | head -2" 2>&1 | head -3

echo "== 3. роль: лёгкий коллектор (RSS + префильтр), сторож debian"
ssh -o BatchMode=yes $RUSER@$RPI bash -s <<'REMOTE'
set -e
mkdir -p /opt/zophiel-agent /opt/zophiel-agent/inbox
# минимальный python (системный, без venv — pi не тянет тяжёлое)
python3 --version
# конфиг: какие лёгкие фиды тянуть (половина tier-2 RSS)
cat > /opt/zophiel-agent/feeds.yaml <<'YAML'
feeds:
  - name: bleepingcomputer
    url: https://www.bleepingcomputer.com/feed/
  - name: thehackernews
    url: https://feeds.feedburner.com/TheHackersNews
  - name: therecord
    url: https://therecord.media/feed
YAML
# коллектор: fetch + title/body в inbox (jsonl), раз в 10 минут
cat > /opt/zophiel-agent/collector.py <<'PYEOF'
#!/usr/bin/env python3
import json, time, hashlib, feedparser, pathlib, yaml
BASE = pathlib.Path("/opt/zophiel-agent")
seen = BASE / "seen.txt"
seen_set = set(seen.read_text().splitlines()[-50000:]) if seen.exists() else set()
out = BASE / "inbox" / (time.strftime("%Y-%m-%d") + ".jsonl")
feeds = yaml.safe_load((BASE / "feeds.yaml").read_text())["feeds"]
n = 0
for f in feeds:
    try:
        d = feedparser.parse(f["url"])
    except Exception:
        continue
    for e in d.entries[:30]:
        title = (e.get("title") or "")[:200]
        h = hashlib.sha256(title.lower().encode()).hexdigest()
        if h in seen_set:
            continue
        seen_set.add(h)
        body = (e.get("summary") or e.get("description") or "")[:3000]
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "a") as fh:
            fh.write(json.dumps({"source": f["name"], "title": title,
                                 "body": body,
                                 "url": e.get("link", ""),
                                 "published": e.get("published", "")},
                                ensure_ascii=False) + "\n")
        n += 1
with seen.open("a") as fh:
    fh.write("\n".join(list(seen_set)[-5000:]) + "\n")
print(f"collector: +{n} items")
PYEOF
# сторож debian
cat > /opt/zophiel-agent/watchdog.sh <<'WEOF'
#!/usr/bin/env bash
# пинг debian-server по tailnet; при 3 подряд неудачах — запись в сторож-лог
OK=0
for i in 1 2 3; do ping -c 1 -W 3 TAILNET_DEBIAN_IP >/dev/null 2>&1 && OK=1; sleep 5; done
[ $OK -eq 0 ] && echo "$(date -u +%FT%TZ) debian-server НЕДОСТУПЕН (3 пинга)" \
  >> /opt/zophiel-agent/watchdog.log
WEOF
REMOTE

echo "== 4. cron на малине: коллектор каждые 10 мин, сторож каждые 5 мин"
ssh -o BatchMode=yes $RUSER@$RPI '(crontab -l 2>/dev/null | grep -v zophiel-agent; echo "*/10 * * * * python3 /opt/zophiel-agent/collector.py >> /opt/zophiel-agent/collector.log 2>&1"; echo "*/5 * * * * bash /opt/zophiel-agent/watchdog.sh" ) | crontab -'

echo "== 5. debian забирает inbox малины (раз в час, добавлено в cron debian)"
cat > /opt/zophiel/scripts/pull_from_rpi.sh <<'PEOF'
#!/usr/bin/env bash
rsync -az -e "ssh -o BatchMode=yes" root@192.168.1.251:/opt/zophiel-agent/inbox/ \
  /opt/zophiel/data/rpi_inbox/ 2>/dev/null
PEOF
chmod +x /opt/zophiel/scripts/pull_from_rpi.sh
(crontab -l | grep -v pull_from_rpi; echo "40 * * * * /opt/zophiel/scripts/pull_from_rpi.sh >> /var/log/zophiel_rpi.log 2>&1") | crontab -
log "ГОТОВО: малина = лёгкий коллектор + сторож. inbox забирается debian'ем ежечасно."
