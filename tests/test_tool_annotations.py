"""Every tool's annotations, checked on the wire and against what the tool really does."""

from __future__ import annotations

import importlib

import pytest
from fastmcp import Client

import obsidian_mcp.config as cfg_mod
import obsidian_mcp.server as server_mod

FLAGS = ("ENABLE_CANVAS", "ENABLE_BASES")

# (readOnlyHint, destructiveHint, idempotentHint)
READ = (True, False, True)
ADD = (False, False, False)
ADD_ONCE = (False, False, True)
CHANGE = (False, True, False)
CHANGE_ONCE = (False, True, True)

VAULT = {
    "n.md": "---\nk: 1\n---\na [[b]]\n- [ ] task\n",
    "b.md": "b",
    "f.pdf": "pdf",
    "c.canvas": '{"nodes": [], "edges": []}',
    "q.base": "views:\n- type: table\n  name: t\n",
}
REVISION = object()  # replaced with the current revision of n.md

# Arguments are the worst case: optional revision checks are left out.
TOOLS = {
    "list_vaults": (READ, {}),
    "list_files": (READ, {}),
    "list_attachments": (READ, {}),
    "search_files": (READ, {"query": "task"}),
    "read_file": (READ, {"path": "n.md"}),
    "read_files": (READ, {"files": [{"path": "n.md"}]}),
    "get_file_outline": (READ, {"path": "n.md"}),
    "read_frontmatter": (READ, {"path": "n.md"}),
    "read_attachment": (READ, {"path": "f.pdf"}),
    "get_backlinks": (READ, {"path": "b.md"}),
    "get_tasks": (READ, {}),
    "create_file": (ADD_ONCE, {"path": "new.md", "content": "x"}),
    "add_attachment": (ADD_ONCE, {"path": "new.pdf", "contentBase64": "eA=="}),
    "append_file": (ADD, {"path": "n.md", "content": "x"}),
    "edit_file": (CHANGE_ONCE, {"path": "n.md", "content": "x", "expectedRevision": REVISION}),
    "patch_file": (
        CHANGE,
        {"path": "n.md", "oldText": "a", "newText": "aa", "replaceAll": True},
    ),
    "patch_frontmatter": (
        CHANGE_ONCE,
        {"path": "n.md", "updates": {"when": "2026-01-01", "tags": ["x"]}, "remove": ["k"]},
    ),
    "move_file": (CHANGE_ONCE, {"path": "n.md", "newPath": "moved.md"}),
    "delete_file": (CHANGE_ONCE, {"path": "f.pdf"}),
    "list_canvases_tool": (READ, {}),
    "read_canvas_tool": (READ, {"path": "c.canvas"}),
    "write_canvas_tool": (CHANGE, {"path": "c.canvas", "nodes": [{"type": "text", "text": "x"}]}),
    "patch_canvas_tool": (
        CHANGE,
        {"path": "c.canvas", "add_nodes": [{"type": "text", "text": "x"}]},
    ),
    "list_bases_tool": (READ, {}),
    "read_base_tool": (READ, {"path": "q.base"}),
    "write_base_tool": (CHANGE_ONCE, {"path": "q.base", "formulas": {"f": "1"}}),
    "patch_base_tool": (CHANGE, {"path": "q.base", "add_views": [{"type": "table"}]}),
}


@pytest.fixture
def server(monkeypatch):
    """The server module with every optional tool group registered."""
    with monkeypatch.context() as environment:
        for flag in FLAGS:
            environment.setenv(flag, "true")
        environment.setenv("READ_ONLY", "false")
        cfg_mod._config = None
        yield importlib.reload(server_mod)
    cfg_mod._config = None
    importlib.reload(server_mod)


def contents(root):
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


async def test_every_tool_declares_its_annotations(server):
    async with Client(server.mcp) as client:
        listed = {
            tool.name: tool.model_dump(by_alias=True, mode="json")
            for tool in await client.list_tools()
        }
    assert listed.keys() == TOOLS.keys()
    for name, ((read_only, destructive, idempotent), _) in TOOLS.items():
        hints = {k: v for k, v in listed[name]["annotations"].items() if v is not None}
        assert hints == {
            "readOnlyHint": read_only,
            "destructiveHint": destructive,
            "idempotentHint": idempotent,
            "openWorldHint": False,
        }, name
    titles = [tool["title"] for tool in listed.values()]
    assert all(titles) and len(set(titles)) == len(titles)


@pytest.mark.parametrize("name", TOOLS)
async def test_annotations_match_behaviour(name, server, vault_factory, tmp_path, monkeypatch):
    (read_only, destructive, idempotent), arguments = TOOLS[name]
    monkeypatch.setattr(server, "_indices", {"default": vault_factory(VAULT)})
    async with Client(server.mcp) as client:
        revision = (await client.call_tool("read_file", {"path": "n.md"})).structured_content[
            "revision"
        ]
        arguments = {k: revision if v is REVISION else v for k, v in arguments.items()}
        before = contents(tmp_path)
        await client.call_tool(name, arguments)
        once = contents(tmp_path)
        # The repeat may fail, for example because the file already exists.
        await client.call_tool(name, arguments, raise_on_error=False)
        twice = contents(tmp_path)

    assert (once == before) == read_only
    assert (twice == once) == idempotent
    if not destructive:
        # Additive: every old file is still there with all of its lines.
        for path, data in before.items():
            assert set(data.splitlines()) <= set(twice[path].splitlines())
