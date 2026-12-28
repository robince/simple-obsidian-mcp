"""Cross-tool authorization matrix for Phase 1's single policy boundary."""

from __future__ import annotations

import base64

import httpx2 as httpx
import pytest
from fastmcp.exceptions import ResourceError

import obsidian_mcp.config as cfg_mod
from obsidian_mcp import server
from obsidian_mcp.storage.policy import ReadPermissionError, WritePermissionError
from obsidian_mcp.tools import canonical as c
from obsidian_mcp.tools.attachments import write_attachment_bytes
from obsidian_mcp.tools.bases import read_base, write_base
from obsidian_mcp.tools.canvas import read_canvas, write_canvas
from obsidian_mcp.tools.excalidraw import read_excalidraw, write_excalidraw
from obsidian_mcp.tools.kanban import create_kanban_board, read_kanban


def _configure_scoped_policy(monkeypatch, lock_path=None):
    monkeypatch.setenv("WRITE_PATHS", "allowed/")
    monkeypatch.setenv("DENY_READ_PATHS", "denied/,.trash/")
    monkeypatch.setenv("API_KEY", "matrix-key")
    if lock_path is not None:
        monkeypatch.setenv("LOCK_PATH", str(lock_path))
    cfg_mod._config = None


@pytest.mark.parametrize(
    ("name", "operation"),
    [
        ("create_file", lambda: c.create_file("outside-new.md", "# changed")),
        ("edit_file", lambda: c.edit_file("outside.md", "changed", "sha256:" + "0" * 64)),
        ("append_file", lambda: c.append_file("outside.md", "changed")),
        ("patch_file", lambda: c.patch_file("outside.md", "Heading", "changed")),
        ("patch_frontmatter", lambda: c.patch_frontmatter("outside.md", {"x": 1})),
        ("add_attachment", lambda: c.add_attachment("outside.pdf", base64.b64encode(b"x").decode())),
        ("delete_file", lambda: c.delete_file("outside.md", "sha256:" + "0" * 64)),
        ("move_file_from", lambda: c.move_file("outside.md", "allowed/new.md")),
        ("move_file_to", lambda: c.move_file("allowed/template.md", "outside-new.md")),
        ("http_upload", lambda: write_attachment_bytes("outside.pdf", b"x")),
        ("write_canvas", lambda: write_canvas("outside.canvas")),
        ("write_excalidraw", lambda: write_excalidraw("outside.excalidraw.md")),
        ("write_base", lambda: write_base("outside.base")),
        ("create_kanban_board", lambda: create_kanban_board("outside.md", ["Todo"])),
    ],
)
def test_every_mutation_group_rejects_out_of_scope_path(
    name, operation, tmp_path, vault_factory, monkeypatch
):
    vault_factory(
        {
            "outside.md": "# Heading\n",
            "allowed/template.md": "template",
        }
    )
    _configure_scoped_policy(monkeypatch, tmp_path.parent / f"{tmp_path.name}-locks")

    with pytest.raises(WritePermissionError, match="denied"):
        operation()


@pytest.mark.parametrize(
    ("name", "operation"),
    [
        ("read_file", lambda: c.read_file("denied/secret.md")),
        ("read_frontmatter", lambda: c.read_frontmatter("denied/secret.md")),
        ("get_file_outline", lambda: c.get_file_outline("denied/secret.md")),
        ("read_attachment", lambda: c.read_attachment("denied/secret.pdf")),
        ("read_canvas", lambda: read_canvas("denied/secret.canvas")),
        ("read_excalidraw", lambda: read_excalidraw("denied/secret.excalidraw.md")),
        ("read_base", lambda: read_base("denied/secret.base")),
        ("read_kanban", lambda: read_kanban("denied/secret.md")),
    ],
)
def test_every_read_group_rejects_denied_path(name, operation, tmp_path, vault_factory, monkeypatch):
    vault_factory(
        {
            "denied/secret.md": "# secret\n",
            "denied/secret.pdf": "not really a pdf",
            "denied/secret.canvas": "{}",
            "denied/secret.excalidraw.md": "# secret",
            "denied/secret.base": "views: []",
        }
    )
    _configure_scoped_policy(monkeypatch, tmp_path.parent / f"{tmp_path.name}-locks")

    with pytest.raises(ReadPermissionError, match="denied"):
        operation()


def test_discovery_and_resources_never_expose_denied_content(tmp_path, vault_factory, monkeypatch):
    vault_factory(
        {
            "denied/secret.md": "secret topic",
            "denied/secret.pdf": "secret",
            "allowed/public.md": "public topic",
            "allowed/empty.md": "",
        }
    )
    _configure_scoped_policy(monkeypatch, tmp_path.parent / f"{tmp_path.name}-locks")

    assert [f["path"] for f in c.list_page()["files"]] == ["allowed/empty.md", "allowed/public.md"]
    assert c.list_page(attachment=True)["attachments"] == []
    assert [r["path"] for r in c.search_files("topic")["results"]] == ["allowed/public.md"]
    batch = c.read_files([c.ReadRequest(path="denied/secret.md")])
    assert batch["files"][0]["result"]["error"]["code"] == "permission_denied"
    assert server.vault_note_resource("allowed/empty.md") == ""
    with pytest.raises(ResourceError, match="Access denied"):
        server.vault_note_resource("denied/secret.md")
    with pytest.raises(ResourceError, match="not found"):
        server.vault_note_resource("allowed/missing.md")


@pytest.mark.asyncio
async def test_attachment_http_auth_precedes_filesystem_policy(tmp_path, vault_factory, monkeypatch):
    vault_factory({"denied/secret.pdf": "secret"})
    _configure_scoped_policy(monkeypatch, tmp_path.parent / f"{tmp_path.name}-locks")
    transport = httpx.ASGITransport(app=server.mcp.http_app())

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        unauthenticated = await client.get(
            "/attachments/denied/secret.pdf",
            headers={"Authorization": "Bearer wrong-key"},
        )
        authenticated = await client.get(
            "/attachments/denied/secret.pdf",
            headers={"Authorization": "Bearer matrix-key"},
        )

    assert unauthenticated.status_code == 401
    assert authenticated.status_code == 403
