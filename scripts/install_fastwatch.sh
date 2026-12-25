#!/bin/bash
# Установка секундного контура Zophiel как системного сервиса macOS (launchd).
# Один раз:  bash scripts/install_fastwatch.sh
# Логи:       data/fastwatch.log
# Удаление:   launchctl bootout gui/$(id -u)/com.zophiel.fastwatch

set -e
cd "$(dirname "$0")/.."
PLIST="$HOME/Library/LaunchAgents/com.zophiel.fastwatch.plist"
mkdir -p "$HOME/Library/LaunchAgents"
cp scripts/com.zophiel.fastwatch.plist "$PLIST"
launchctl bootout "gui/$(id -u)/com.zophiel.fastwatch" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "OK: fast-watch сервис установлен (60с цикл, автоперезапуск, старт при загрузке)"
launchctl print "gui/$(id -u)/com.zophiel.fastwatch" | head -5
