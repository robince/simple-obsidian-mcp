"""Tests for _build_auth() (server.py) — API key + GitHub OAuth composition."""
from __future__ import annotations

from obsidian_mcp.server import _build_auth


def test_api_key_only(monkeypatch):
    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.delenv("OAUTH_GITHUB_CLIENT_ID", raising=False)
    monkeypatch.delenv("OAUTH_GITHUB_CLIENT_SECRET", raising=False)

    auth = _build_auth()

    assert auth is not None
    assert type(auth).__name__ == "_APIKeyAuthProvider"


def test_api_key_and_oauth_combined_clears_required_scopes(monkeypatch):
    """Regression test: MultiAuth defaults required_scopes to the GitHub
    provider's (["user"]) and enforces it across every verifier — including
    _APIKeyAuthProvider, whose tokens carry scopes=[]. Without clearing
    required_scopes, every API-key request fails with 403 insufficient_scope
    even though the key itself is valid (this broke a real deployment)."""
    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.setenv("OAUTH_GITHUB_CLIENT_ID", "dummy-id")
    monkeypatch.setenv("OAUTH_GITHUB_CLIENT_SECRET", "dummy-secret")
    monkeypatch.setenv("OAUTH_GITHUB_ALLOWED_LOGINS", "octocat")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.com")

    auth = _build_auth()

    assert type(auth).__name__ == "MultiAuth"
    assert auth.required_scopes == []


async def test_github_allowlist_is_used_by_the_provider(monkeypatch):
    """The allowlist replaces a private FastMCP attribute. Check that the
    provider's own token path still goes through it after an upgrade."""
    from types import SimpleNamespace

    from fastmcp.server.auth import AccessToken

    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("OBSIDIAN_MCP_API_KEY", raising=False)
    monkeypatch.setenv("OAUTH_GITHUB_CLIENT_ID", "dummy-id")
    monkeypatch.setenv("OAUTH_GITHUB_CLIENT_SECRET", "dummy-secret")
    monkeypatch.setenv("OAUTH_GITHUB_ALLOWED_LOGINS", "octocat")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.com")
    provider = _build_auth()
    provider.set_mcp_path("/mcp")

    async def load(login):
        async def github(_token):
            return AccessToken(
                token="upstream", client_id="github", scopes=["user"], claims={"login": login}
            )

        monkeypatch.setattr(provider._token_validator._base, "verify_token", github)
        stored = SimpleNamespace(
            access_token="upstream",
            refresh_token=None,
            expires_at=9_999_999_999,
            upstream_token_id="id",
            upstream_claims=None,
            scope="user",
        )

        async def get(key):
            return stored

        async def missing(key):
            return None

        monkeypatch.setattr(
            provider, "_jti_mapping_store", SimpleNamespace(get=get), raising=True
        )
        monkeypatch.setattr(
            provider, "_upstream_token_store", SimpleNamespace(get=get), raising=True
        )
        monkeypatch.setattr(
            provider, "_ended_grant_store", SimpleNamespace(get=missing), raising=True
        )
        token = provider.jwt_issuer.issue_access_token(
            client_id="client", scopes=["user"], jti="jti"
        )
        return await provider.load_access_token(token)

    assert (await load("octocat")).claims["login"] == "octocat"
    assert await load("intruder") is None
