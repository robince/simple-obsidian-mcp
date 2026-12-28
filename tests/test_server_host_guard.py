"""FastMCP's Host guard must accept the public hostname behind a local proxy."""

from __future__ import annotations

import httpx2 as httpx
import pytest

from obsidian_mcp import server


async def _status(host_header: str, public_base_url: str) -> int:
    app = server.mcp.http_app(
        host_origin_protection="auto", **server._host_guard_options(public_base_url)
    )
    # base_url makes the ASGI scope look like a server bound to loopback.
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        return (await client.get("/health", headers={"Host": host_header})).status_code


@pytest.mark.parametrize("public_base_url", ["https://obs.example.com", "https://obs.example.com:8443"])
async def test_public_hostname_is_allowed(public_base_url):
    assert await _status("obs.example.com", public_base_url) != 421
    assert await _status("127.0.0.1", public_base_url) != 421


async def test_other_hostnames_stay_blocked():
    assert await _status("evil.example.com", "https://obs.example.com") == 421
    assert await _status("obs.example.com", "") == 421


def test_environment_allowlist_is_kept(monkeypatch):
    monkeypatch.setattr(server.fastmcp.settings, "http_allowed_hosts", ["nas.local"])
    options = server._host_guard_options("https://obs.example.com")
    assert options["allowed_hosts"] == ["nas.local", "obs.example.com"]
    assert options["allowed_origins"] == ["https://obs.example.com"]
