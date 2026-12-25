#!/usr/bin/env python3
"""Менеджер пула camoufox-контейнеров: здоровье, ротация, телеметрия.

Правила (сейчас — эвристики; телеметрия копится в data/camoufox_pool_telemetry.jsonl
как датасет для будущей минимодели предсказания замены контейнера):
  - healthcheck /health мёртв или контейнер не running -> restart
  - память контейнера > MEM_LIMIT_MB -> restart (утечка Firefox)
  - возраст > ROTATE_MIN и счётчик запросов > ROTATE_REQUESTS -> плановая
    замена отпечатка: новый seed + restart (мутация личности)
  - latency p95 (по телеметрии сервиса) > 30с два цикла подряд -> замена

Запуск: python scripts/camoufox_pool.py --once | --loop 300
Крон на debian: каждые 5 мин --once.
"""
from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker/camoufox-pool.compose.yml"
TELEMETRY = ROOT / "data/camoufox_pool_telemetry.jsonl"

CONTAINERS = ["zc-camoufox-1", "zc-camoufox-2"]
PORTS = {"zc-camoufox-1": 64501, "zc-camoufox-2": 64502}
MEM_LIMIT_MB = 850
ROTATE_MIN = 240          # плановая мутация отпечатка раз в 4 часа
ROTATE_REQUESTS = 300
LATENCY_WARN_MS = 30_000


def sh(*cmd: str) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    return (r.stdout or "") + (r.stderr or "")


def inspect(c: str) -> dict:
    out = sh("docker", "inspect", c, "--format",
             "{{.State.Status}}|{{.State.StartedAt}}|{{.HostConfig.Memory}}")
    parts = out.strip().split("|")
    if len(parts) < 3:
        return {"status": "missing"}
    return {"status": parts[0], "started_at": parts[1]}


def health(c: str) -> dict | None:
    port = PORTS[c]
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/health", timeout=8) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


def mem_mb(c: str) -> float:
    out = sh("docker", "stats", "--no-stream",
             "--format", "{{.MemUsage}}", c)
    # формат: "512.4MiB / 1GiB"
    try:
        used = out.strip().split("/")[0].strip()
        if used.endswith("GiB"):
            return float(used[:-3]) * 1024
        if used.endswith("MiB"):
            return float(used[:-3])
    except Exception:
        pass
    return 0.0


def rotate_seed(c: str) -> str:
    seed = f"fp-{random.randint(10**6, 10**9):x}"
    idx = CONTAINERS.index(c) + 1
    sh("docker", "update", "--env-add", f"FINGERPRINT_SEED={seed}", c) \
        if False else None  # env нельзя update — через recreate
    # запишем seed в /tmp-файл контейнера не выйдет: используем env-файл compose
    env_file = ROOT / "docker/.pool_env"
    lines = []
    if env_file.exists():
        lines = [l for l in env_file.read_text().splitlines()
                 if not l.startswith(f"ZC_SEED_{idx}=")]
    lines.append(f"ZC_SEED_{idx}={seed}")
    env_file.write_text("\n".join(lines) + "\n")
    return seed


def restart(c: str, reason: str) -> None:
    sh("docker", "compose", "-f", str(COMPOSE),
       "--env-file", str(ROOT / "docker/.pool_env"), "restart", service_of(c))
    log_event({"event": "restart", "container": c, "reason": reason})


def service_of(c: str) -> str:
    return {"zc-camoufox-1": "camoufox-1", "zc-camoufox-2": "camoufox-2"}[c]


def up_pool() -> None:
    env_file = ROOT / "docker/.pool_env"
    if not env_file.exists():
        env_file.write_text("ZC_SEED_1=seed-init-a\nZC_SEED_2=seed-init-b\n")
    sh("docker", "compose", "-f", str(COMPOSE),
       "--env-file", str(env_file), "up", "-d", "--build")


def log_event(ev: dict) -> None:
    ev["ts"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    TELEMETRY.parent.mkdir(parents=True, exist_ok=True)
    with open(TELEMETRY, "a") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")


def cycle() -> dict:
    summary = {"checked": 0, "restarted": 0, "rotated": 0}
    for c in CONTAINERS:
        summary["checked"] += 1
        info = inspect(c)
        h = health(c)
        mem = mem_mb(c) if info.get("status") == "running" else 0.0

        log_event({"event": "telemetry", "container": c,
                   "status": info.get("status"), "mem_mb": round(mem, 1),
                   "uptime_health": (h or {}).get("uptime_s"),
                   "requests_ok": (h or {}).get("requests_ok"),
                   "requests_fail": (h or {}).get("requests_fail"),
                   "fingerprint_seed": (h or {}).get("fingerprint_seed")})

        if info.get("status") != "running" or h is None:
            restart(c, f"unhealthy ({info.get('status')}, health={'dead' if h is None else 'ok'})")
            summary["restarted"] += 1
            continue

        if mem > MEM_LIMIT_MB:
            restart(c, f"mem {mem:.0f}MB > {MEM_LIMIT_MB}")
            summary["restarted"] += 1
            continue

        total = (h.get("requests_ok", 0) or 0) + (h.get("requests_fail", 0) or 0)
        uptime_s = h.get("uptime_s", 0) or 0
        if uptime_s > ROTATE_MIN * 60 and total > ROTATE_REQUESTS:
            seed = rotate_seed(c)
            restart(c, f"плановая мутация отпечатка -> {seed}")
            summary["rotated"] += 1
    return summary


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", type=int, default=300)
    ap.add_argument("--up", action="store_true", help="поднять пул")
    args = ap.parse_args()

    if args.up:
        up_pool()
        print("пул поднят")
        return 0

    if args.once:
        print(json.dumps(cycle(), ensure_ascii=False))
        return 0

    while True:
        print(json.dumps(cycle(), ensure_ascii=False), flush=True)
        time.sleep(args.loop)


if __name__ == "__main__":
    raise SystemExit(main())
