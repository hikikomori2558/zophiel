#!/usr/bin/env bash
# Bootstrap Zophiel с нуля (docs/bootstrap_runbook.md).
# Проверено scratch-прогоном: чистая venv + чистая БД + один цикл сбора.
# Использование: bash scripts/bootstrap.sh [целевой_каталог]   # по умолчанию текущий
set -euo pipefail

TARGET="${1:-.}"
cd "$TARGET"
echo "== bootstrap Zophiel в $(pwd)"

echo "== 1/6: venv + зависимости"
python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

echo "== 2/6: инициализация БД (схема + индексы)"
.venv/bin/python scripts/init_db.py

echo "== 3/6: smoke: юнит-тесты"
.venv/bin/pip install -q pytest
.venv/bin/python -m pytest tests/ -q || { echo "ТЕСТЫ ПРОВАЛЕНЫ — bootstrap остановлен"; exit 1; }

echo "== 4/6: первый цикл сбора (интернет обязателен)"
.venv/bin/python scripts/run_collector.py --force || echo "  (часть источников может ошибаться — это не блокер)"

echo "== 5/6: векторы + новизна на первом корпусе"
.venv/bin/python scripts/embed_items.py
.venv/bin/python scripts/run_novelty.py

echo "== 6/6: проверка стенда"
(.venv/bin/python scripts/webui.py &) ; sleep 2
curl -s -o /dev/null -w "webui: HTTP %{http_code}\n" http://127.0.0.1:8787/ || true

echo "== bootstrap завершён. Регламент: bash scripts/maintain.py по cron каждые 2ч;"
echo "   fast_watch: bash scripts/install_fastwatch.sh; секреты: .secrets/zophiel.env (600)."
