"""An identity with narrowed rules, tried against everything the server exposes.

These go through the real MCP dispatch and HTTP route, so they also cover the
middleware that publishes the calling identity.
"""

from __future__ import annotations

import base64
import json

import httpx2 as httpx
import pytest
from fastmcp import Client
from fastmcp.server.auth import AccessToken
from mcp.shared.exceptions import MCPError

import obsidian_mcp.config as cfg_mod
from obsidian_mcp import server
from obsidian_mcp.config import ConfigError, load_vaults_file
from obsidian_mcp.domain.index import VaultIndex
from obsidian_mcp.storage.policy import VaultAccessPolicy

ZERO = "sha256:" + "0" * 64
PNG = base64.b64encode(b"new").decode()
FILES = {
    "Shared/a.md": "---\nkind: note\n---\n# A\ntopic [[b]]\n- [ ] visible task\n",
    "Shared/b.md": "---\nkind: note\n---\n# B\ntopic\n",
    "Shared/pic.png": "visible picture",
    "Shared/Drafts/d.md": "---\nkind: note\n---\n# SENTINEL\ntopic [[b]]\n- [ ] SENTINEL\n",
    "Secret/s.md": "---\nkind: note\n---\n# SENTINEL\ntopic [[b]]\n- [ ] SENTINEL\n",
    "Secret/pic.png": "SENTINEL picture",
}
# Two ways to hide the same files: an allowlist and a denylist. Neither names
# write rules, so hiding a file must be enough to protect it from changes.
HIDDEN_RULES = {
    "sk-allow": {"read_paths": ["Shared/"], "deny_read_paths": ["Shared/Drafts/"]},
    "sk-deny": {"deny_read_paths": ["Secret/", "Shared/Drafts/"]},
}
HIDDEN_NOTES = ("Secret/s.md", "Shared/Drafts/d.md")

# Every tool that takes a note path, with otherwise valid arguments.
NOTE_CALLS = {
    "read_file": {},
    "get_file_outline": {},
    "read_frontmatter": {},
    "get_backlinks": {},
    "create_file": {"content": "x"},
    "edit_file": {"content": "x", "expectedRevision": ZERO},
    "append_file": {"content": "x"},
    "patch_file": {"oldText": "topic", "newText": "x"},
    "patch_frontmatter": {"updates": {"x": 1}},
    "move_file": {"newPath": "Shared/moved.md"},
    "delete_file": {"expectedRevision": ZERO},
}
ATTACHMENT_CALLS = {"read_attachment": {}, "add_attachment": {"contentBase64": PNG}}
DISCOVERY_CALLS = {
    "list_vaults": {},
    "list_files": {},
    "list_attachments": {},
    "search_files": {"query": "topic", "properties": ["kind"]},
    "read_files": {"files": [{"path": path} for path in ("Shared/a.md", *HIDDEN_NOTES)]},
    "get_tasks": {"status": "all"},
}


class Vault:
    def __init__(self, root, monkeypatch):
        self.root = root
        self._monkeypatch = monkeypatch

    def login(self, key):
        token = AccessToken(token=key, client_id=key, scopes=[])
        self._monkeypatch.setattr(server, "get_access_token", lambda: token)

    async def call(self, key, tool, **arguments):
        self.login(key)
        async with Client(server.mcp) as client:
            result = await client.call_tool(tool, arguments, raise_on_error=False)
        return result.structured_content

    async def resource(self, key, path):
        self.login(key)
        async with Client(server.mcp) as client:
            uri = "vault://notes/" + path.replace("/", "%2F")
            return (await client.read_resource(uri))[0].text

    async def http(self, key, method, path, **kwargs):
        transport = httpx.ASGITransport(app=server.mcp.http_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.request(
                method,
                f"/attachments/{path}",
                headers={"Authorization": f"Bearer {key}"},
                **kwargs,
            )

    def snapshot(self):
        return {
            str(path.relative_to(self.root)): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }


@pytest.fixture
def vault(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    for name, content in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(content, encoding="utf-8")
    overrides = {
        **HIDDEN_RULES,
        "sk-write": {"write_paths": ["Shared/"], "deny_write_paths": ["Shared/b.md"]},
        "sk-readonly": {"read_only": True},
    }
    identities = [{"type": "api_key", "value": "sk-full", "vaults": ["main"]}] + [
        {"type": "api_key", "value": key, "vaults": {"main": rules}}
        for key, rules in overrides.items()
    ]
    config = tmp_path / "vaults.json"
    config.write_text(
        json.dumps({"vaults": {"main": {"path": str(root)}}, "identities": identities})
    )
    monkeypatch.setenv("VAULTS_CONFIG", str(config))
    monkeypatch.setenv("TRANSPORT", "http")
    monkeypatch.setenv("LOCK_PATH", str(tmp_path / "locks"))
    monkeypatch.setattr(cfg_mod, "_config", None)
    cfg = cfg_mod.get_config()
    index = VaultIndex(
        root, policy=VaultAccessPolicy.from_config(cfg, apply_identity_overrides=False)
    )
    index.build()
    monkeypatch.setattr(server, "_indices", {"main": index})
    keys = [identity["value"] for identity in identities]
    monkeypatch.setattr(server.mcp, "auth", server._APIKeyAuthProvider(keys))
    return Vault(root, monkeypatch)


def test_matrix_covers_every_tool():
    covered = {*NOTE_CALLS, *ATTACHMENT_CALLS, *DISCOVERY_CALLS}
    assert covered == set(server._canonical_arguments)
    assert len(covered) == 19


@pytest.mark.asyncio
@pytest.mark.parametrize("key", HIDDEN_RULES)
@pytest.mark.parametrize("tool", [*NOTE_CALLS, *ATTACHMENT_CALLS])
async def test_path_tools_reject_hidden_files(vault, key, tool):
    before = vault.snapshot()
    if tool in NOTE_CALLS:
        arguments, paths = NOTE_CALLS[tool], (*HIDDEN_NOTES, "Secret/missing.md")
    else:
        arguments, paths = ATTACHMENT_CALLS[tool], ("Secret/pic.png", "Secret/missing.png")

    for path in paths:
        data = await vault.call(key, tool, path=path, **arguments)
        # Existing and missing paths look the same, so existence stays hidden.
        assert data["error"]["code"] == "permission_denied", (tool, path)
        assert "SENTINEL" not in json.dumps(data)
    assert vault.snapshot() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("key", HIDDEN_RULES)
@pytest.mark.parametrize(
    ("tool", "arguments", "path_argument", "paths"),
    [
        ("delete_file", {}, "path", ("Secret/pic.png", "Secret/missing.png")),
        (
            "move_file",
            {"newPath": "Shared/moved.png"},
            "path",
            ("Secret/pic.png", "Secret/missing.png"),
        ),
        ("move_file", {"path": "Shared/a.md"}, "newPath", (*HIDDEN_NOTES, "Secret/missing.md")),
        (
            "move_file",
            {"path": "Shared/pic.png"},
            "newPath",
            ("Secret/pic.png", "Secret/missing.png"),
        ),
    ],
    ids=["delete-attachment", "move-attachment", "move-note-onto", "move-attachment-onto"],
)
async def test_move_and_delete_do_not_reveal_hidden_files(
    vault, key, tool, arguments, path_argument, paths
):
    before = vault.snapshot()
    answers = set()
    for path in paths:
        data = await vault.call(key, tool, **arguments, **{path_argument: path})
        assert data["error"]["code"] == "permission_denied", path
        answers.add(json.dumps(data).replace(path, "<path>"))
    # Apart from the path the caller sent, existing and missing files answer alike.
    assert len(answers) == 1
    assert "SENTINEL" not in answers.pop()
    assert vault.snapshot() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("key", HIDDEN_RULES)
async def test_move_reports_only_readable_links_to_update(vault, key):
    move = {"path": "Shared/b.md", "newPath": "Shared/c.md"}
    full = await vault.call("sk-full", "move_file", **move)
    assert set(full["linksToUpdate"]) == {"Shared/a.md", *HIDDEN_NOTES}
    await vault.call("sk-full", "move_file", path="Shared/c.md", newPath="Shared/b.md")

    data = await vault.call(key, "move_file", **move)
    assert data["path"] == "Shared/c.md"
    assert data["linksToUpdate"] == ["Shared/a.md"]
    assert "Secret/" not in json.dumps(data) and "Drafts/" not in json.dumps(data)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", HIDDEN_RULES)
@pytest.mark.parametrize("tool", DISCOVERY_CALLS)
async def test_discovery_tools_leave_out_hidden_files(vault, key, tool):
    full = json.dumps(await vault.call("sk-full", tool, **DISCOVERY_CALLS[tool]))
    data = await vault.call(key, tool, **DISCOVERY_CALLS[tool])

    if tool == "read_files":
        visible, *hidden = [item["result"] for item in data["files"]]
        assert visible["ok"]
        assert [item["error"]["code"] for item in hidden] == ["permission_denied"] * 2
        assert "SENTINEL" in full and "SENTINEL" not in json.dumps(data)
    elif tool != "list_vaults":
        assert "Secret/" in full
        assert "Secret/" not in json.dumps(data) and "Drafts/" not in json.dumps(data)
        assert "Shared/" in json.dumps(data)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", HIDDEN_RULES)
async def test_backlinks_leave_out_hidden_sources(vault, key):
    full = await vault.call("sk-full", "get_backlinks", path="Shared/b.md")
    data = await vault.call(key, "get_backlinks", path="Shared/b.md")

    assert set(full["backlinks"]) == {"Shared/a.md", *HIDDEN_NOTES}
    assert data["backlinks"] == ["Shared/a.md"]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", HIDDEN_RULES)
@pytest.mark.parametrize(
    ("tool", "arguments", "items"),
    [("list_files", {}, "files"), ("search_files", {"query": "topic"}, "results")],
)
async def test_cursors_stay_inside_the_identity_rules(vault, key, tool, arguments, items):
    paths, cursor = [], {}
    while True:
        page = await vault.call(key, tool, limit=1, **arguments, **cursor)
        paths += [item["path"] for item in page[items]]
        if "cursor" not in page:
            break
        cursor = {"cursor": page["cursor"]}
    assert paths == ["Shared/a.md", "Shared/b.md"]

    # A cursor from an identity with different rules is refused.
    other = await vault.call("sk-full", tool, limit=1, **arguments)
    data = await vault.call(key, tool, limit=1, **arguments, cursor=other["cursor"])
    assert data["error"]["code"] == "invalid_input"


@pytest.mark.asyncio
@pytest.mark.parametrize("key", HIDDEN_RULES)
async def test_resource_rejects_hidden_notes(vault, key):
    assert "SENTINEL" in await vault.resource("sk-full", "Secret/s.md")
    assert "visible task" in await vault.resource(key, "Shared/a.md")
    for path in (*HIDDEN_NOTES, "Secret/missing.md"):
        with pytest.raises(MCPError, match="Access denied"):
            await vault.resource(key, path)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", HIDDEN_RULES)
async def test_attachment_route_rejects_hidden_files(vault, key):
    before = vault.snapshot()
    for path in ("Secret/pic.png", "Secret/missing.png", *HIDDEN_NOTES):
        assert (await vault.http(key, "GET", path)).status_code == 403
    for path in ("Secret/pic.png", "Secret/new.png", "Shared/Drafts/new.png"):
        assert (await vault.http(key, "PUT", path, content=b"x")).status_code == 403
    assert vault.snapshot() == before

    assert (await vault.http("sk-full", "GET", "Secret/pic.png")).status_code == 200
    assert (await vault.http(key, "GET", "Shared/pic.png")).content == b"visible picture"
    assert (await vault.http(key, "PUT", "Shared/pic.png", content=b"x")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "path"),
    [("sk-write", "Secret/s.md"), ("sk-write", "Shared/b.md"), ("sk-readonly", "Shared/a.md")],
)
async def test_write_rules_block_changes_but_not_reads(vault, key, path):
    before = vault.snapshot()
    revision = (await vault.call(key, "read_file", path=path))["revision"]
    for tool, arguments in NOTE_CALLS.items():
        if tool in {"read_file", "get_file_outline", "read_frontmatter", "get_backlinks"}:
            continue
        if "expectedRevision" in arguments:
            arguments = {**arguments, "expectedRevision": revision}
        data = await vault.call(key, tool, path=path, **arguments)
        assert data["error"]["code"] == "permission_denied", tool
    # A readable, and for sk-write also writable, note cannot be moved there either.
    for new_path in (path, "Secret/new.md"):
        data = await vault.call(key, "move_file", path="Shared/a.md", newPath=new_path)
        assert data["error"]["code"] == "permission_denied", new_path
    data = await vault.call(key, "add_attachment", path="Secret/new.png", contentBase64=PNG)
    assert data["error"]["code"] == "permission_denied"
    assert (await vault.http(key, "PUT", "Secret/pic.png", content=b"x")).status_code == 403
    assert vault.snapshot() == before


@pytest.mark.asyncio
async def test_narrowed_write_keeps_the_shared_index_complete(vault):
    data = await vault.call("sk-allow", "append_file", path="Shared/b.md", content="more\n")
    assert "revision" in data

    full = await vault.call("sk-full", "get_backlinks", path="Shared/b.md")
    assert set(full["backlinks"]) == {"Shared/a.md", *HIDDEN_NOTES}


@pytest.mark.asyncio
async def test_list_form_identity_keeps_the_vault_rules(vault):
    """No override, so nothing is hidden and writes still work everywhere."""
    listed = await vault.call("sk-full", "list_files")
    assert [f["path"] for f in listed["files"]] == sorted(p for p in FILES if p.endswith(".md"))
    assert "revision" in await vault.call(
        "sk-full", "append_file", path="Secret/s.md", content="more\n"
    )
    assert (await vault.http("sk-full", "PUT", "Secret/pic.png", content=b"x")).status_code == 200


def test_hidden_by_the_vault_itself_can_still_be_write_only(tmp_path):
    """Only an override's own narrowing blocks writes to files it hides."""
    override = cfg_mod.PolicyOverride(deny_read_paths=("Secret/",))
    identity = cfg_mod.Identity("api_key", "k", ("main",), overrides=(("main", override),))
    policy = VaultAccessPolicy(tmp_path, vault_name="main", deny_read_paths=["drop/"])

    assert policy.can_write("drop/x.png", identity=identity)
    assert not policy.can_write("Secret/x.png", identity=identity)
    assert policy.can_write("Secret/x.png", identity=None)


@pytest.mark.parametrize(
    "rules",
    [
        {"deny_read_paths": ("Priv\u00e9/salaries/",)},
        {"read_paths": ("Priv\u00e9/public/",)},
    ],
)
@pytest.mark.parametrize("folder", ["Priv\u00e9", "Prive\u0301", "PRIV\u00c9"])
def test_hidden_files_stay_protected_under_a_vault_allowlist(tmp_path, rules, folder):
    """The vault's own read_paths match one spelling, but macOS opens them all."""
    identity = cfg_mod.Identity(
        "api_key", "k", ("main",), overrides=(("main", cfg_mod.PolicyOverride(**rules)),)
    )
    policy = VaultAccessPolicy(tmp_path, vault_name="main", read_paths=["Priv\u00e9/"])

    assert not policy.can_write(f"{folder}/salaries/x.pdf", identity=identity)
    assert policy.can_write("Priv\u00e9/public/x.pdf", identity=identity)


@pytest.mark.parametrize(
    "vaults",
    [
        "main",
        [],
        ["unknown"],
        {"main": []},
        {"main": {"read_only": "yes"}},
        {"main": {"read_paths": []}},
        {"main": {"write_paths": ["Other/"]}},
        {"main": {"typo": True}},
    ],
)
def test_config_errors_do_not_print_api_keys(tmp_path, vaults):
    (tmp_path / "vault").mkdir()
    config = tmp_path / "vaults.json"

    def error_for(kind):
        identity = {"type": kind, "value": "sensitive", "vaults": vaults}
        vault = {"path": str(tmp_path / "vault"), "write_paths": ["Shared/"]}
        config.write_text(json.dumps({"vaults": {"main": vault}, "identities": [identity]}))
        with pytest.raises(ConfigError) as error:
            load_vaults_file(str(config))
        return str(error.value)

    assert "sensitive" not in error_for("api_key")
    assert "Identity 1 (api_key)" in error_for("api_key")
    assert "'sensitive'" in error_for("github_login")  # a login name is not a secret


@pytest.mark.parametrize("narrowed_first", [True, False])
def test_repeated_identity_with_an_override_is_refused(tmp_path, narrowed_first):
    """Only one entry would apply, which could silently drop the override."""
    (tmp_path / "vault").mkdir()
    entries = [
        {"type": "github_login", "value": "Someone", "vaults": {"main": {"read_only": True}}},
        {"type": "github_login", "value": "someone", "vaults": ["main"]},
    ]
    config = tmp_path / "vaults.json"
    config.write_text(
        json.dumps(
            {
                "vaults": {"main": {"path": str(tmp_path / "vault")}},
                "identities": entries if narrowed_first else entries[::-1],
            }
        )
    )
    with pytest.raises(ConfigError, match="more than once"):
        load_vaults_file(str(config))
