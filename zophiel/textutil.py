"""Текстовые/URL-утилиты: нормализация URL (ТЗ 3.2.1), вырезание HTML, ключ дедупа."""

from __future__ import annotations

import hashlib
import re
from html.parser import HTMLParser
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "utm_reader", "utm_social", "ref", "ref_src", "fbclid", "gclid",
    "mc_cid", "mc_eid", "spm", "scm",
}

_BLOCK_TAGS = {
    "p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
    "section", "article", "blockquote", "pre", "table", "ul", "ol", "hr",
}
_SKIP_TAGS = {"script", "style", "noscript"}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data):
        if self._skip_depth == 0:
            self._parts.append(data)

    def text(self) -> str:
        return "".join(self._parts)


def strip_html(html: str) -> str:
    if not html:
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(html)
        parser.close()
        text = parser.text()
    except Exception:
        text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def normalize_url(url: str) -> str:
    """Нижний регистр схемы/хоста, без фрагмента и трекинг-параметров,
    без трейлинг-слэша; параметры сортируются (ТЗ 3.2.1)."""
    s = urlsplit((url or "").strip())
    scheme = (s.scheme or "http").lower()
    netloc = s.netloc.lower()
    query = [
        (k, v)
        for k, v in parse_qsl(s.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_PARAMS
    ]
    query.sort()
    path = s.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return urlunsplit((scheme, netloc, path, urlencode(query), ""))


def title_key(title: str, body: str = "") -> str:
    """SHA-256 нормализованного заголовка + первых 200 символов текста (ТЗ 3.2.1, уровень 2)."""
    text = (title + " " + (body or "")[:200]).lower()
    text = re.sub(r"[^a-z0-9а-яё]+", " ", text).strip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_hex(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def truncate(text: str, limit: int) -> str:
    if not text or len(text) <= limit:
        return text or ""
    return text[:limit]
