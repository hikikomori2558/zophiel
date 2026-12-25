"""Доставка оперативных пакетов (ТЗ-расширение): Telegram Bot API / SMTP / outbox.

Токены/учётки читаются из env (см. settings.yaml -> notification). Пока канал не
настроен, пакет остаётся в outbox/ — механизм включается добавлением env без правок кода.
"""

from __future__ import annotations

import json
import os
import smtplib
from pathlib import Path
from typing import List, Optional

from . import config
from . import secrets as _sec  # загружает .secrets/zophiel.env при первом обращении


def _s(key_env: str) -> Optional[str]:
    _sec.load()  # подхватить .secrets если ещё не загружено
    return os.environ.get(config.settings()["notification"].get(key_env, "")) or None


def send_telegram(text: str, document: Optional[Path] = None) -> str:
    token = _s("telegram_bot_token_env")
    chat = _s("telegram_chat_id_env")
    if not token or not chat:
        return "skip: ZOPHIEL_TG_TOKEN/ZOPHIEL_TG_CHAT_ID не заданы"
    import subprocess
    import tempfile

    proxy = os.environ.get("ZOPHIEL_TG_PROXY", "")
    base = f"https://api.telegram.org/bot{token}"
    # curl через xray SOCKS5 (httpx[socks] недоступен на Python 3.13)
    cmd = ["curl", "-s", "--max-time", "30"]
    if proxy:
        cmd += ["--proxy", proxy]

    if document and Path(document).exists():
        cmd += ["-X", "POST", f"{base}/sendDocument",
                "-F", f"chat_id={chat}",
                "-F", f"caption={text[:1000]}",
                "-F", f"document=@{document}"]
    else:
        payload = json.dumps({"chat_id": chat, "text": text[:4000]})
        cmd += ["-X", "POST", f"{base}/sendMessage",
                "-H", "Content-Type: application/json",
                "-d", payload]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
        ok = "\"ok\":true" in r.stdout
        return f"telegram: {'OK' if ok else r.stdout[:100]}"
    except Exception as e:
        return f"telegram: err {type(e).__name__}"


def send_email(subject: str, body: str, attachment: Optional[Path] = None) -> str:
    host = _s("smtp_host_env")
    user = _s("smtp_user_env")
    pw = _s("smtp_pass_env")
    to = _s("smtp_to_env")
    if not (host and user and pw and to):
        return "skip: SMTP env не заданы"
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["From"] = _s("smtp_from_env") or user
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body, charset="utf-8")
    if attachment and Path(attachment).exists():
        data = Path(attachment).read_bytes()
        msg.add_attachment(data, maintype="application", subtype="zip",
                           filename=Path(attachment).name)
    import ssl

    ctx = ssl.create_default_context()
    with smtplib.SMTP(host, 587, timeout=60) as s:
        s.starttls(context=ctx)
        s.login(user, pw)
        s.send_message(msg)
    return f"email: отправлено на {to}"


def deliver(summary_text: str, subject: str, package_zip: Path) -> List[str]:
    """Все включённые каналы; неотключённый минимум — outbox уже содержит файл."""
    results = [send_telegram(summary_text, package_zip),
               send_email(subject, summary_text, package_zip)]
    return results
