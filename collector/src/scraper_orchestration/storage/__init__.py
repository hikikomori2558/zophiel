"""Я собираю реализации хранилища артефактов."""

from __future__ import annotations

from scraper_orchestration.storage.artifacts import (
    ArtifactPayload,
    ArtifactStoreBackend,
    LocalArtifactStore,
    S3ArtifactStore,
)

__all__ = [
    "ArtifactPayload",
    "ArtifactStoreBackend",
    "LocalArtifactStore",
    "S3ArtifactStore",
]
