#!/usr/bin/env python3
"""Неинтерактивный лаунчер Boterdrop-Solver для контейнера.
Читает /app/config.json, поднимает create_app() без interactive-промта."""
import json
import sys

sys.path.insert(0, "/app")

import uvicorn

from api_server import create_app

cfg = json.load(open("/app/config.json"))
app = create_app(
    headless=cfg.get("headless", True),
    thread=cfg.get("thread", 3),
    page_count=cfg.get("page_count", 2),
    proxy_support=cfg.get("proxy_support", False),
    proxy_file=cfg.get("proxy_file", "proxies.txt"),
    cleanup_interval_minutes=cfg.get("cleanup_interval_minutes", 10),
)
uvicorn.run(app, host=cfg.get("host", "127.0.0.1"),
            port=int(cfg.get("port", 64503)), log_level="info")
