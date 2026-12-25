from __future__ import annotations

import pytest

from scraper_orchestration.api.auth import ADMIN_SCOPE, TokenAuthenticator


def test_legacy_api_token_gets_admin_scope() -> None:
    auth = TokenAuthenticator(legacy_admin_token="secret-token", token_spec=None)

    principal = auth.authenticate("secret-token", required_scope="dlq:requeue")

    assert principal is not None
    assert ADMIN_SCOPE in principal.scopes


def test_scoped_token_allows_declared_scope() -> None:
    auth = TokenAuthenticator(
        legacy_admin_token=None,
        token_spec="submit-token:tasks:write,streams:read",
    )

    assert auth.authenticate("submit-token", required_scope="tasks:write") is not None
    assert auth.authenticate("submit-token", required_scope="dlq:requeue") is None


def test_empty_token_spec_disables_authenticator() -> None:
    auth = TokenAuthenticator(legacy_admin_token=None, token_spec=None)

    assert auth.is_enabled() is False


@pytest.mark.parametrize(
    "token_spec",
    [
        "token",
        ":tasks:write",
        "token:",
        "token:unknown",
        "token:tasks:write;;other:streams:read",
        "token:tasks:write;token:streams:read",
    ],
)
def test_malformed_scoped_token_specs_are_rejected(token_spec: str) -> None:
    with pytest.raises(ValueError):
        TokenAuthenticator(legacy_admin_token=None, token_spec=token_spec)


def test_token_fingerprint_does_not_embed_secret_fragments() -> None:
    token = "beginning-super-secret-ending"
    auth = TokenAuthenticator(legacy_admin_token=token, token_spec=None)

    principal = auth.resolve(token)

    assert principal is not None
    assert "beginning" not in principal.token_id
    assert "ending" not in principal.token_id


def test_approval_scopes_are_accepted_and_kept_separate() -> None:
    auth = TokenAuthenticator(
        legacy_admin_token=None,
        token_spec=(
            "requester:challenges:request-approval;"
            "operator:approvals:approve,approvals:deny,approvals:revoke;"
            "resumer:challenges:resume"
        ),
    )

    assert auth.authenticate(
        "requester",
        required_scope="challenges:request-approval",
    ) is not None
    assert auth.authenticate("requester", required_scope="approvals:approve") is None
    assert auth.authenticate("operator", required_scope="approvals:revoke") is not None
    assert auth.authenticate("operator", required_scope="approvals:deny") is not None
    assert auth.authenticate("resumer", required_scope="challenges:resume") is not None
