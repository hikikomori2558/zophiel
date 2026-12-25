"""Я предоставляю управляющий HTTP API."""

from __future__ import annotations

from scraper_orchestration.api.app import create_app
from scraper_orchestration.api.auth import ADMIN_SCOPE, TokenAuthenticator

__all__ = ["ADMIN_SCOPE", "TokenAuthenticator", "create_app"]
