"""Attachment rules shared by the MCP tools and the HTTP upload route."""

from __future__ import annotations

import base64

import pytest

from obsidian_mcp.tools import canonical as c
from obsidian_mcp.tools.attachments import AttachmentTooLargeError, write_attachment_bytes


def _encoded(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _paths() -> list[str]:
    return [item["path"] for item in c.list_page(attachment=True)["attachments"]]


def test_listing_finds_images_but_not_markdown(tmp_path, vault_factory):
    vault_factory({"note.md": "content"})
    (tmp_path / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    [item] = c.list_page(attachment=True)["attachments"]
    assert item["path"] == "image.png"
    assert item["mimeType"] == "image/png"


def test_binary_round_trip(tmp_path, vault_factory):
    vault_factory({})
    raw = b"PDF-CONTENT-\x00\x01\x02"
    c.add_attachment("docs/file.pdf", _encoded(raw))
    assert (tmp_path / "docs" / "file.pdf").read_bytes() == raw
    assert base64.b64decode(c.read_attachment("docs/file.pdf")["contentBase64"]) == raw


@pytest.mark.parametrize(
    "path",
    [
        "note.md",
        ".env",
        ".hidden/file.png",
        "extensionless",
        "script.py",
        "script.sh",
        "config.yaml",
    ],
)
def test_writes_reject_hidden_or_unsafe_names(path, vault_factory):
    vault_factory({})
    with pytest.raises(ValueError):
        c.add_attachment(path, _encoded(b"not-an-attachment"))
    with pytest.raises(ValueError):
        write_attachment_bytes(path, b"not-an-attachment")
    assert _paths() == []


def test_invalid_base64(vault_factory):
    vault_factory({})
    with pytest.raises(c.Problem, match="base64"):
        c.add_attachment("file.png", "not-valid-base64!!!")


def test_configured_size_limit(vault_factory, monkeypatch):
    monkeypatch.setenv("MAX_ATTACHMENT_BYTES", "3")
    vault_factory({})
    with pytest.raises(c.Problem) as exc:
        c.add_attachment("file.png", _encoded(b"1234"))
    assert exc.value.code == "too_large"
    with pytest.raises(AttachmentTooLargeError):
        write_attachment_bytes("file.png", b"1234")
    assert _paths() == []
