"""Behaviour contracts for raw Markdown and LiveSync-shaped discovery."""

from __future__ import annotations

import base64
import os

import pytest

from obsidian_mcp.config import get_config
from obsidian_mcp.domain.models import RevisionConflictError
from obsidian_mcp.storage.audit import read_entries
from obsidian_mcp.tools import canonical as c


@pytest.fixture
def writable(vault_factory, monkeypatch):
    monkeypatch.setenv("READ_ONLY", "false")
    monkeypatch.setenv("WRITE_PATHS", "")
    return vault_factory


def test_raw_roundtrip_and_literal_edits(writable, tmp_path):
    idx = writable({})
    raw = "\ufeff---\r\n# comment\r\ntags: [a, b]\r\n---\r\n\r\nBody 😀\r\n\r\n"
    created = c.create_file("new/n.md", raw, idx)
    assert c.read_file("new/n.md")["content"] == raw
    assert (tmp_path / "new/n.md").read_bytes() == raw.encode()
    with pytest.raises(RevisionConflictError):
        c.create_file("new/n.md", "overwrite", idx)
    c.edit_file("new/n.md", "bare", created["revision"], idx)
    assert c.read_file("new/n.md")["content"] == "bare"
    c.append_file("new/n.md", "\n  extra  \n\n", index=idx)
    assert c.read_file("new/n.md")["content"] == "bare\n  extra  \n\n"
    c.patch_file("new/n.md", "extra", r"C:\new\1", index=idx)
    assert r"C:\new\1" in c.read_file("new/n.md")["content"]


def test_preconditions_ambiguous_and_missing(writable):
    idx = writable({"n.md": "same same"})
    rev = c.read_file("n.md")["revision"]
    with pytest.raises(c.Problem, match="exactly once"):
        c.patch_file("n.md", "same", "other", index=idx)
    result = c.patch_file("n.md", "same", "other", replaceAll=True, index=idx)
    assert result["replacements"] == 2
    with pytest.raises(RevisionConflictError):
        c.append_file("n.md", "stale", expectedRevision=rev, index=idx)
    with pytest.raises(c.Problem):
        c.edit_file("n.md", "x", "", idx)
    for call in [
        lambda: c.edit_file("missing.md", "x", rev),
        lambda: c.append_file("missing.md", "x"),
    ]:
        with pytest.raises(FileNotFoundError):
            call()
    with pytest.raises(c.Problem):
        c.patch_file("n.md", "", "x")
    with pytest.raises(c.Problem):
        c.patch_file("n.md", "absent", "x")


def test_append_lost_response(writable):
    writable({"n.md": "first"})
    rev = c.read_file("n.md")["revision"]
    c.append_file("n.md", "\nsecond", rev)
    with pytest.raises(RevisionConflictError):
        c.append_file("n.md", "\nsecond", rev)
    assert c.read_file("n.md")["content"] == "first\nsecond"


def test_frontmatter_preserves_body_replaces_arrays_removes(writable):
    writable({"n.md": "---\ntags: [a, b]\nremove_me: yes\nkeep: 2026-01-01\n---\n\nBody\n\n"})
    result = c.patch_frontmatter("n.md", {"tags": ["a"], "nullable": None}, ["remove_me"])
    fm = c.read_frontmatter("n.md")["frontmatter"]
    assert fm == {"tags": ["a"], "keep": "2026-01-01", "nullable": None}
    assert result["removed"] == ["remove_me"]
    assert c.read_file("n.md")["content"].endswith("---\n\nBody\n\n")
    with pytest.raises(c.Problem):
        c.patch_frontmatter("n.md", {"tags": []}, ["tags"])


@pytest.mark.parametrize("yaml", ["tags: [unfinished", "a: 1\na: 2", "- a", "a: &x [*x]", "a: 1"])
def test_malformed_yaml_and_missing_delimiter(writable, yaml):
    raw = f"---\n{yaml}\n" + ("body" if yaml == "a: 1" else "---\nBody")
    writable({"n.md": raw})
    with pytest.raises(c.Problem):
        c.patch_frontmatter("n.md", {"status": "done"})
    assert c.read_file("n.md")["content"] == raw


def test_outline_and_ranges(writable):
    raw = "---\ntitle: example\n---\n# Top\nintro\n```\n# Fake\n```\n## Sub\nx\n# Top\nend\n"
    writable({"n.md": raw, "empty.md": ""})
    outline = c.get_file_outline("n.md")
    assert [(h["text"], h["startLine"], h["endLine"]) for h in outline["headings"]] == [
        ("Top", 4, 10),
        ("Sub", 9, 10),
        ("Top", 11, 12),
    ]
    read = c.read_file("n.md", 9, 10, outline["revision"])
    assert read["content"] == "## Sub\nx\n" and read["partial"]
    c.append_file("n.md", "new")
    with pytest.raises(RevisionConflictError):
        c.read_file("n.md", 9, 10, outline["revision"])
    assert c.read_file("empty.md")["content"] == ""
    assert c.get_file_outline("empty.md")["totalLines"] == 0
    with pytest.raises(c.Problem):
        c.read_file("empty.md", 1)
    with pytest.raises(ValueError):
        c.read_file("n.md", 4, 2)


def test_batch_budget_errors_and_later_small_file(writable, monkeypatch):
    writable({"large.md": "L" * 400, "small.md": "ok"})
    monkeypatch.setattr(c, "MAX_BATCH", 1100)
    batch = c.read_files([c.ReadRequest(path=p) for p in ["large.md", "small.md", "missing.md"]])
    assert batch["files"][0]["result"].get("omitted")
    assert batch["files"][1]["result"]["data"]["content"] == "ok"
    assert batch["files"][2]["result"]["error"]["code"] == "not_found"
    assert c.wire_size(batch) <= c.MAX_BATCH


def test_limits_and_invalid_encoding(writable, tmp_path):
    writable({})
    (tmp_path / "bad.md").write_bytes(b"bad\xff")
    (tmp_path / "large.md").write_bytes(b"x" * (c.MAX_READ + 1))
    for path, code in [("bad.md", "unsupported"), ("large.md", "too_large")]:
        with pytest.raises(c.Problem) as e:
            c.read_file(path)
        assert e.value.code == code
    with pytest.raises(c.Problem):
        c.create_file("new.md", "😀" * (c.MAX_WRITE // 4 + 1))


def exhaust_list(**kwargs):
    result = c.list_page(**kwargs)
    paths = [r["path"] for r in result["files"]]
    while "cursor" in result:
        result = c.list_page(**kwargs, cursor=result["cursor"])
        paths += [r["path"] for r in result["files"]]
    return paths


def test_listing_prefix_keyset_and_cursor_validation(writable):
    writable({f"Projects/{i:02}.md": "text" for i in range(7)} | {"Projectship.md": "x"})
    assert len(exhaust_list(prefix="Projects/", limit=2)) == 7
    assert len(exhaust_list(prefix="Project", limit=2)) == 8
    first = c.list_page("Projects/", 2)
    second = c.list_page("Projects/", 3, first["cursor"])
    assert second["files"][0]["path"] == "Projects/02.md"
    with pytest.raises(c.Problem) as exc:
        c.list_page("Other/", 2, first["cursor"])
    assert exc.value.code == "invalid_input"
    with pytest.raises(c.Problem):
        c.list_page(cursor="garbage")
    assert c.list_page(prefix="Absent/")["files"] == []


def test_search_filters_pagination_change_detection(writable):
    writable(
        {
            f"n{i}.md": f"---\nstatus: active\nscore: {i}\ntags: [one, two]\n---\nMeeting budget"
            for i in range(7)
        }
    )
    filters = [
        c.ValueFilter(property="status", operator="eq", value="active"),
        c.OrderedFilter(property="score", operator="gte", type="number", value=2),
    ]
    first = c.search_files("meeting budget", filters, ["score"], limit=2)
    second = c.search_files("meeting budget", filters, ["score"], limit=3, cursor=first["cursor"])
    assert len(first["results"]) == 2 and len(second["results"]) == 3 and not second["truncated"]
    assert first["results"][0]["properties"] == {"score": 2}
    with pytest.raises(c.Problem) as exc:
        c.search_files("changed", filters, ["score"], cursor=first["cursor"])
    assert exc.value.code == "invalid_input"
    c.append_file("n0.md", "changed non-result")
    with pytest.raises(c.Problem) as exc:
        c.search_files("meeting budget", filters, ["score"], cursor=first["cursor"])
    assert exc.value.code == "cursor_expired"
    assert c.search_files(
        filters=[c.ValueFilter(property="tags", operator="contains", value="#one")]
    )["results"]


@pytest.mark.parametrize(
    ("fm", "op", "value", "expected"),
    [
        ({}, "ne", None, False),
        ({"x": None}, "eq", None, True),
        ({"x": True}, "eq", 1, False),
        ({"x": 1}, "eq", 1.0, True),
        ({"x": [1]}, "contains", True, False),
        ({"x": [1]}, "contains", 1, True),
        ({"x": [1]}, "ne", 2, False),
        ({"x": "1"}, "eq", 1, False),
    ],
)
def test_typed_scalar_filters(fm, op, value, expected):
    assert c.matches(fm, c.ValueFilter(property="x", operator=op, value=value)) is expected


def test_search_coverage_and_budget(writable, tmp_path, monkeypatch):
    writable({"good.md": "---\nx: 1\n---\ntopic", "yaml.md": "---\nx: [\n---\ntopic"})
    (tmp_path / "bad.md").write_bytes(b"\xff")
    text = c.search_files("topic")
    assert len(text["results"]) == 2 and text["unindexedFiles"] == 1
    props = c.search_files("topic", properties=["x"])
    assert len(props["results"]) == 1 and props["unqueryableFiles"] == 1 and props["incomplete"]
    monkeypatch.setattr(c, "MAX_SEARCH_RESPONSE", 100)
    with pytest.raises(c.Problem) as exc:
        c.search_files("topic")
    assert exc.value.code == "too_large"


def test_attachment_create_only_and_base64(writable):
    writable({})
    encoded = base64.b64encode(b"hello").decode()
    c.add_attachment("files/a.txt", encoded)
    assert c.read_attachment("files/a.txt")["contentBase64"] == encoded
    with pytest.raises(RevisionConflictError):
        c.add_attachment("files/a.txt", encoded)
    assert c.list_page(attachment=True)["attachments"][0]["path"] == "files/a.txt"


def test_readonly_and_cursor_policy_binding(vault_factory, monkeypatch):
    monkeypatch.setenv("READ_ONLY", "true")
    vault_factory({"a.md": "x", "b.md": "x"})
    first = c.list_page(limit=1)
    with pytest.raises(PermissionError):
        c.create_file("new.md", "x")
    import obsidian_mcp.config as cfg

    monkeypatch.setenv("DENY_READ_PATHS", "b.md")
    cfg._config = None
    with pytest.raises(c.Problem):
        c.list_page(limit=1, cursor=first["cursor"])
    assert [r["path"] for r in c.search_files("x")["results"]] == ["a.md"]


def test_typed_dates_and_exists(writable):
    writable({"n.md": "---\nwhen: 2026-09-05\nnullable: null\n---\nbody"})
    conditions = [
        c.OrderedFilter(property="when", operator="gte", type="date", value="2026-09-05T00:00:00Z"),
        c.ExistsFilter(property="nullable", operator="exists", value=True),
        c.ExistsFilter(property="absent", operator="exists", value=False),
    ]
    assert len(c.search_files(filters=conditions)["results"]) == 1
    for value in ["yesterday", "2026-02-30", "2026-09-05T12:00:00"]:
        with pytest.raises(ValueError):
            c.OrderedFilter(property="when", operator="gte", type="date", value=value)


def test_search_pages_have_no_omissions_and_restart_after_insert(writable):
    writable({f"n{i:02}.md": "topic" for i in range(13)})
    page = c.search_files("topic", limit=3)
    first_cursor = page["cursor"]
    paths = [r["path"] for r in page["results"]]
    while page.get("cursor"):
        page = c.search_files("topic", limit=3, cursor=page["cursor"])
        paths.extend(r["path"] for r in page["results"])
    assert paths == [f"n{i:02}.md" for i in range(13)]
    c.create_file("added.md", "topic")
    with pytest.raises(c.Problem) as exc:
        c.search_files("topic", cursor=first_cursor)
    assert exc.value.code == "cursor_expired"


def test_symlinks_and_paths_are_not_readable(writable, tmp_path):
    writable({"n.md": "topic"})
    (tmp_path / "link.md").symlink_to(tmp_path / "n.md")
    with pytest.raises(ValueError):
        c.read_file("link.md")
    assert [item["path"] for item in c.list_page()["files"]] == ["n.md"]
    for path in ["../escape.md", "/absolute.md"]:
        with pytest.raises(ValueError):
            c.create_file(path, "x")


def test_strict_nested_requests_reject_unknown_fields():
    with pytest.raises(ValueError):
        c.ReadRequest(path="n.md", operation="delete")
    with pytest.raises(ValueError):
        c.ValueFilter(property="x", operator="regex", value=".*")


def test_unrelated_yaml_properties_and_noop_preserve_exact_text(writable):
    raw = "---\r\n# comment\r\nx: 1\r\ny: [a, b]\r\n---\r\n\r\nBody  \r\n"
    writable({"n.md": ""})
    c.create_file("crlf.md", raw)
    before = c.read_file("crlf.md")
    result = c.patch_frontmatter("crlf.md", {"x": 1})
    assert not result["updated"]
    assert c.read_file("crlf.md") == before
    c.patch_frontmatter("crlf.md", {"x": 2})
    assert c.read_file("crlf.md")["content"].endswith("---\r\n\r\nBody  \r\n")
    assert c.read_frontmatter("crlf.md")["frontmatter"]["y"] == ["a", "b"]


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_remove_final_frontmatter_key_leaves_empty_block(writable, newline):
    writable({})
    body = f"{newline}Body  {newline}"
    c.create_file("note.md", f"---{newline}last: value{newline}---{newline}{body}")
    result = c.patch_frontmatter("note.md", {}, ["last"])
    assert result["removed"] == ["last"]
    assert c.read_file("note.md")["content"] == f"---{newline}---{newline}{body}"
    assert c.read_frontmatter("note.md")["frontmatter"] == {}


def test_attachment_error_offers_encoded_http_recovery(vault_factory, tmp_path):
    vault_factory({})
    path = "a #?.pdf"
    (tmp_path / path).write_bytes(b"x" * (c.MAX_READ + 1))
    with pytest.raises(c.Problem) as exc:
        c.read_attachment(path)
    assert exc.value.code == "too_large"
    assert "512000" in str(exc.value)
    assert "authenticated GET /attachments/a%20%23%3F.pdf" in str(exc.value)
    assert "Use HTTPS for remote transfers" in str(exc.value)


def test_large_attachment_revision_hashes_in_bounded_memory(vault_factory, tmp_path):
    import hashlib
    import tracemalloc

    vault_factory({})
    chunk = b"x" * (1024 * 1024)
    digest = hashlib.sha256()
    path = tmp_path / "large.mp4"
    with path.open("wb") as stream:
        for _ in range(12):
            stream.write(chunk)
            digest.update(chunk)
        stream.write(b"end")
        digest.update(b"end")
    tracemalloc.start()
    try:
        revision = c.VaultStorage.from_config().revision("large.mp4")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert revision.token == "sha256:" + digest.hexdigest()
    assert revision.size == 12 * len(chunk) + 3
    assert revision.mtime_ns == path.stat().st_mtime_ns
    assert peak < 4 * 1024 * 1024


@pytest.mark.parametrize("attachment", [False, True])
def test_listings_do_not_read_content(attachment, vault_factory, tmp_path, monkeypatch):
    import os

    vault_factory({})
    path = tmp_path / ("large.pdf" if attachment else "large.md")
    path.write_bytes(b"x" * (5 * 1024 * 1024))
    info = path.stat()

    def unexpected_read(*args, **kwargs):
        pytest.fail("Listing must not read file content")

    monkeypatch.setattr(os, "read", unexpected_read)
    monkeypatch.setattr(c.VaultStorage, "revision", unexpected_read)
    result = c.list_page(attachment=attachment)
    item = result["attachments" if attachment else "files"][0]
    assert item["path"] == path.name
    assert item["sizeBytes"] == info.st_size
    assert item["modifiedAt"] == info.st_mtime_ns // 1_000_000
    assert "revision" not in item
    if attachment:
        assert item["mimeType"] == "application/pdf"


@pytest.mark.parametrize("reader", [c.read_file, c.read_frontmatter, c.get_file_outline])
def test_readers_return_canonical_paths(reader, vault_factory):
    vault_factory({"Notes/a.md": "---\ntags: [one]\n---\n# Heading\n"})
    assert reader("Notes/./a.md")["path"] == "Notes/a.md"


def test_read_file_constructs_storage_once(vault_factory, monkeypatch):
    from unittest.mock import Mock

    vault_factory({"a.md": "hello"})
    factory = Mock(wraps=c.VaultStorage.from_config)
    monkeypatch.setattr(c.VaultStorage, "from_config", factory)
    assert c.read_file("a.md")["content"] == "hello"
    factory.assert_called_once_with()


@pytest.mark.parametrize("tags", ['"#a, #b"', '["#a", "b"]'])
def test_search_projects_original_tags_while_normalizing_filters(tags, vault_factory):
    vault_factory({"a.md": f"---\ntags: {tags}\n---\nHello"})
    expected = c.read_frontmatter("a.md")["frontmatter"]["tags"]
    result = c.search_files(
        filters=[c.ValueFilter(property="tags", operator="contains", value="#a")],
        properties=["tags"],
    )
    assert result["results"][0]["properties"]["tags"] == expected


UNTOUCHED = """# leading comment
start: 12:30
zip: 01234
answer: yes
id: 1_000
version: 1.10   # keep me
when: 2026-01-02T10:00:00+02:00
aliases: [ "One",  'Two' ]
summary: |
  # not a comment
  text

# about status
"""


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_patch_frontmatter_leaves_other_properties_exactly_as_written(writable, tmp_path, newline):
    writable({})
    note = tmp_path / "n.md"

    def text(status, extra=""):
        return f"---\n{UNTOUCHED}{status}# trailing\n{extra}---\nBody\n".replace("\n", newline)

    note.write_bytes(text("status: draft\n").encode())
    c.patch_frontmatter("n.md", {"status": "done", "due": "12:30"})
    assert note.read_bytes().decode() == text("status: done\n", "due: '12:30'\n")
    c.patch_frontmatter("n.md", {}, ["status", "due"])
    assert note.read_bytes().decode() == text("")


def test_frontmatter_scalars_follow_yaml_1_2(writable):
    writable({"n.md": f"---\n{UNTOUCHED}hex: 0x1F\nsmall: 1e3\non: true\nn: -5\nnone: ~\n---\n"})
    fm = c.read_frontmatter("n.md")["frontmatter"]
    assert (fm["start"], fm["zip"], fm["answer"], fm["id"]) == ("12:30", "01234", "yes", "1_000")
    assert (fm["version"], fm["hex"], fm["small"], fm["on"]) == (1.1, 31, 1000.0, True)
    assert (fm["n"], fm["none"]) == (-5, None)
    found = c.search_files(
        filters=[c.ValueFilter(property="start", operator="eq", value="12:30")]
    )
    assert [r["path"] for r in found["results"]] == ["n.md"]


@pytest.mark.parametrize(
    "source",
    ["{a: 12:30, b: 1}", "{\na: '12:30',\nb: 1}", "  a: 12:30\n  b: 1", "? a\n: 12:30\n? b\n: 1"],
)
def test_patch_frontmatter_keeps_values_in_unusual_layouts(writable, source):
    writable({"n.md": f"---\n{source}\n---\nBody"})
    c.patch_frontmatter("n.md", {"b": 2, "c": ["x"]})
    assert c.read_frontmatter("n.md")["frontmatter"] == {"a": "12:30", "b": 2, "c": ["x"]}
    assert c.read_file("n.md")["content"].endswith("---\nBody")


@pytest.mark.parametrize(
    "value",
    ["12:30", "01234", "yes", "1e3", "0o17", "0x1F", "1_000", "2026-01-02", "null", "~", "a: b",
     "# x", "", " pad ", "two\nlines", "x" * 200, "ü😀", 1.5, 10**20, True, None, [], {}, [{"a": "no"}]],
)
def test_patched_values_read_back_unchanged(writable, value):
    writable({"n.md": "---\na: 1\nb: 2\n---\n"})
    c.patch_frontmatter("n.md", {"a": value})
    assert c.read_frontmatter("n.md")["frontmatter"] == {"a": value, "b": 2}


def test_temporary_conditions_are_reported_as_retryable():
    from obsidian_mcp.domain.index import IndexBuildingError
    from obsidian_mcp.storage.locking import LockTimeoutError

    for exc in [LockTimeoutError("Could not acquire lock"), IndexBuildingError("still being built")]:
        data = c.error_data(exc)
        assert data["code"] == "unavailable"
        assert str(exc) in data["message"]


@pytest.mark.parametrize(
    "value",
    [
        '"hello\n# not a comment"',
        "'hello\n# not a comment'",
        '["a", "b\n# not a comment"]',
        '{k: "b\n# not a comment"}',
        '\n  - x\n  - "b\n# not a comment"',
        '\n  k: "b\n# not a comment"',
    ],
)
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_patch_frontmatter_leaves_nothing_behind_from_multiline_values(
    writable, tmp_path, value, newline
):
    writable({})
    note = tmp_path / "n.md"
    after = "\n# about next\nnext: 1\n---\n".replace("\n", newline)
    before = f"---\ndesc: {value}\n".replace("\n", newline)
    note.write_bytes((before + after).encode())
    c.patch_frontmatter("n.md", {"desc": "new"})
    assert note.read_bytes().decode() == f"---{newline}desc: new{newline}" + after
    note.write_bytes((before + after).encode())
    c.patch_frontmatter("n.md", {}, ["desc"])
    assert note.read_bytes().decode() == f"---{newline}" + after


@pytest.mark.parametrize("value", ["[a]", "\n  - a", "\n- a", "|\n  text", ">\n  text\n", "", "x"])
def test_patch_frontmatter_keeps_comments_after_an_edited_value(writable, value):
    writable({"n.md": f"---\na: {value}\n\n# about b\nb: 1\n---\n"})
    c.patch_frontmatter("n.md", {}, ["a"])
    assert c.read_file("n.md")["content"].endswith("\n# about b\nb: 1\n---\n")


def test_outline_ignores_headings_inside_quotes_and_lists(writable):
    writable({"n.md": "# A\ntext\n> # Quoted\n\n- # Listed\n\nmore\n# B\n"})
    headings = c.get_file_outline("n.md")["headings"]
    assert [(h["text"], h["startLine"], h["endLine"]) for h in headings] == [
        ("A", 1, 7),
        ("B", 8, 8),
    ]


def test_edits_without_a_change_do_not_write(writable, tmp_path):
    writable({"n.md": "---\na: 1\n---\nBody\n"})
    note = tmp_path / "n.md"
    os.utime(note, (1, 1))
    log = get_config().audit_log_path
    before = read_entries(log)
    raw = c.read_file("n.md")
    revision = raw["revision"]
    result = c.patch_frontmatter("n.md", {"a": 1}, ["missing"], revision)
    assert result == {"path": "n.md", "revision": revision, "updated": [], "removed": []}
    assert c.edit_file("n.md", raw["content"], revision)["revision"] == revision
    assert c.patch_file("n.md", "Body", "Body")["replacements"] == 1
    assert note.stat().st_mtime == 1
    assert read_entries(log) == before
    with pytest.raises(c.RevisionConflictError):
        c.patch_frontmatter("n.md", {"a": 1}, None, "sha256:" + "0" * 64)


def test_no_op_edit_still_needs_write_access(vault_factory, monkeypatch):
    monkeypatch.setenv("READ_ONLY", "true")
    vault_factory({"n.md": "---\na: 1\n---\n"})
    with pytest.raises(PermissionError):
        c.patch_frontmatter("n.md", {"a": 1})


def test_search_skips_a_note_replaced_by_a_symlink(writable, tmp_path, monkeypatch):
    writable({"a.md": "word", "b.md": "word"})
    original = c.raw_read

    def swap(path, *args):
        if path == "b.md":
            (tmp_path / "b.md").unlink()
            (tmp_path / "b.md").symlink_to(tmp_path / "a.md")
        return original(path, *args)

    monkeypatch.setattr(c, "raw_read", swap)
    found = c.search_files("word")
    assert [r["path"] for r in found["results"]] == ["a.md"]
    assert found["incomplete"] and found["unindexedFiles"] == 1


def test_batch_read_logs_internal_errors(writable, monkeypatch, caplog):
    writable({"n.md": "x"})

    def fail(*args, **kwargs):
        raise RuntimeError("private detail")

    monkeypatch.setattr(c, "raw_read", fail)
    data = c.read_files([c.ReadRequest(path="n.md")])
    assert data["files"][0]["result"]["error"] == {"code": "internal", "message": "Operation failed"}
    assert "private detail" in caplog.text


def test_reading_a_directory_is_invalid_input(writable, tmp_path):
    writable({})
    (tmp_path / "dir.png").mkdir()
    with pytest.raises(IsADirectoryError) as exc:
        c.read_attachment("dir.png")
    assert c.error_data(exc.value) == {
        "code": "invalid_input",
        "message": "Path is a directory, not a file",
    }
