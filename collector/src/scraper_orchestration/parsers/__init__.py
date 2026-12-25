"""Я собираю конкретные реализации парсеров."""

from __future__ import annotations

from scraper_orchestration.parsers.company_profile import (
    CompanyProfileRecord,
    CompanyProfileScraper,
)
from scraper_orchestration.parsers.registry import PARSER_REGISTRY, ParserSpec, build_worker

__all__ = [
    "CompanyProfileRecord",
    "CompanyProfileScraper",
    "PARSER_REGISTRY",
    "ParserSpec",
    "build_worker",
]
