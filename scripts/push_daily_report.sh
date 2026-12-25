#!/usr/bin/env bash
# Разовая выгрузка суточного отчёта в witness-репо (10-02).
cd /opt/zophiel/data/llm_triage || exit 1
mkdir -p protocol
cp /opt/zophiel/docs/daily_report_2026-10-01_02.md protocol/
git add protocol/daily_report_2026-10-01_02.md
git commit -qm "daily report 01-02 oct (protocol snapshot)"
git push 2>&1 | tail -1
