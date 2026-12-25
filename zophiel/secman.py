"""Секреты: только переменные окружения или .secrets/zophiel.env (chmod 600).

Ирония закрыта структурно: система, ищущая чужое «неявное доверие», не хранит
секреты плейнтекстом в конфигах/репозитории. Для клиентских развёртываний —
age/sops (см. docs/security_notes.md).

Использование: import zophiel.secrets -> secrets.load() один раз при старте
(вызывается из notify.py и будущего LLM-этапа). Плейнтекст-ключи в
config/*.yaml запрещены (аудит: grep sk-/ghp_/xox — чисто).
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

SECRETS_FILE = Path(__file__).resolve().parents[1] / ".secrets" / "zophiel.env"
_loaded = False


def load() -> None:
    """Дозагружает .secrets/zophiel.env в os.environ (не перезаписывая уже
    выставленное). Предупреждает, если права шире 600."""
    global _loaded
    if _loaded or not SECRETS_FILE.exists():
        _loaded = True
        return
    mode = stat.S_IMODE(SECRETS_FILE.stat().st_mode)
    if mode & 0o077:
        print(f"ВНИМАНИЕ: {SECRETS_FILE} права {oct(mode)} — сужу до 600 "
              "(плейнтекст-секрет не должен быть читаем кем-то ещё)",
              file=sys.stderr)
        try:
            os.chmod(SECRETS_FILE, 0o600)
        except OSError:
            pass
    for line in SECRETS_FILE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())
    _loaded = True


def get(name: str) -> str:
    load()
    return os.environ.get(name, "")
