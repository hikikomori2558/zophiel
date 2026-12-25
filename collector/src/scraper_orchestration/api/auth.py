from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass


ADMIN_SCOPE = "admin"
ALLOWED_SCOPES = frozenset(
    {
        ADMIN_SCOPE,
        "tasks:write",
        "streams:read",
        "workers:read",
        "dlq:read",
        "dlq:requeue",
        "challenges:read",
        "challenges:request-approval",
        "challenges:resume",
        "approvals:read",
        "approvals:approve",
        "approvals:deny",
        "approvals:revoke",
        "sources:read",
    }
)


@dataclass(frozen=True)
class Principal:
    token_id: str
    scopes: frozenset[str]

    def has_scope(self, required_scope: str) -> bool:
        return ADMIN_SCOPE in self.scopes or required_scope in self.scopes


class TokenAuthenticator:
    def __init__(self, *, legacy_admin_token: str | None, token_spec: str | None) -> None:
        self._tokens = self._parse_token_spec(token_spec)
        if legacy_admin_token:
            if not legacy_admin_token.strip():
                raise ValueError("API_TOKEN must not be blank")
            if legacy_admin_token in self._tokens:
                raise ValueError("API token is configured more than once")
            self._tokens[legacy_admin_token] = frozenset({ADMIN_SCOPE})

    def is_enabled(self) -> bool:
        return bool(self._tokens)

    def authenticate(self, token: str, *, required_scope: str) -> Principal | None:
        principal = self.resolve(token)
        if principal is None or not principal.has_scope(required_scope):
            return None
        return principal

    def resolve(self, token: str) -> Principal | None:
        for configured_token, scopes in self._tokens.items():
            if secrets.compare_digest(configured_token, token):
                return Principal(token_id=self._fingerprint(token), scopes=scopes)
        return None

    @staticmethod
    def _parse_token_spec(token_spec: str | None) -> dict[str, frozenset[str]]:
        tokens: dict[str, frozenset[str]] = {}
        if not token_spec:
            return tokens
        for raw_entry in token_spec.split(";"):
            entry = raw_entry.strip()
            if not entry:
                raise ValueError("API_TOKENS contains an empty entry")
            token, separator, scopes_raw = entry.partition(":")
            token = token.strip()
            if not separator or not token:
                raise ValueError("Each API_TOKENS entry must contain a token and scopes")
            scopes = frozenset(
                scope.strip()
                for scope in scopes_raw.split(",")
                if scope.strip()
            )
            if not scopes:
                raise ValueError("Each API_TOKENS entry must contain at least one scope")
            if not scopes.issubset(ALLOWED_SCOPES):
                raise ValueError("API_TOKENS contains an unknown scope")
            if token in tokens:
                raise ValueError("API token is configured more than once")
            tokens[token] = scopes
        return tokens

    @staticmethod
    def _fingerprint(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
