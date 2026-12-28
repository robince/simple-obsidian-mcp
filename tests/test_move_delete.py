"""delete_file and move_file: recoverable, conditional and never overwriting."""

from __future__ import annotations

import errno
import os
import stat

import pytest

from obsidian_mcp.config import get_config
from obsidian_mcp.domain.models import RevisionConflictError
from obsidian_mcp.storage import filesystem as fs
from obsidian_mcp.storage.audit import read_entries
from obsidian_mcp.storage.policy import (
    ProtectedPathError,
    ReadPermissionError,
    WritePermissionError,
)
from obsidian_mcp.tools import canonical as c


@pytest.fixture
def writable(vault_factory, monkeypatch):
    monkeypatch.setenv("READ_ONLY", "false")
    monkeypatch.setenv("WRITE_PATHS", "")
    return vault_factory


@pytest.fixture
def separate_mounts(monkeypatch):
    """Refuse links between directories, as Linux does between bind mounts."""
    real_link = os.link

    def link(src, dst, *, src_dir_fd, dst_dir_fd, **kwargs):
        if not os.path.samestat(os.fstat(src_dir_fd), os.fstat(dst_dir_fd)):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_link(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd, **kwargs)

    monkeypatch.setattr(fs.os, "link", link)


def revision(path):
    return c.read_file(path)["revision"]


def files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


# ── delete_file ──────────────────────────────────────────────────────────


def test_delete_moves_note_to_trash_and_updates_index(writable, tmp_path):
    idx = writable({"Notes/a.md": "body [[b]]", "b.md": "b"})
    result = c.delete_file("Notes/a.md", revision("Notes/a.md"), idx)
    assert result == {"path": "Notes/a.md", "trashPath": ".trash/a.md"}
    assert files(tmp_path) == [".trash/a.md", "b.md"]
    assert (tmp_path / ".trash/a.md").read_text() == "body [[b]]"
    assert idx.get_all_notes() == {"b.md"}
    assert idx.get_backlinks("b.md") == []
    assert read_entries(get_config().audit_log_path)[0]["tool"] == "delete_file"


def test_delete_requires_a_current_revision_for_markdown(writable, tmp_path):
    writable({"a.md": "one"})
    with pytest.raises(c.Problem, match="expectedRevision is required"):
        c.delete_file("a.md")
    stale = revision("a.md")
    (tmp_path / "a.md").write_text("two")
    with pytest.raises(RevisionConflictError):
        c.delete_file("a.md", stale)
    assert files(tmp_path) == ["a.md"]


def test_delete_keeps_every_trashed_file_with_the_same_name(writable, tmp_path):
    writable({"x/a.md": "first", "y/a.md": "second"})
    c.delete_file("x/a.md", revision("x/a.md"))
    second = c.delete_file("y/a.md", revision("y/a.md"))["trashPath"]
    assert second != ".trash/a.md" and second.endswith(".md")
    assert (tmp_path / ".trash/a.md").read_text() == "first"
    assert (tmp_path / second).read_text() == "second"


def test_delete_attachment_larger_than_the_read_limit(writable, tmp_path):
    # Its revision cannot be read through MCP, so none is required.
    writable({})
    (tmp_path / "big.pdf").write_bytes(b"x" * (c.MAX_READ + 1))
    assert c.delete_file("big.pdf")["trashPath"] == ".trash/big.pdf"


def test_delete_works_although_trash_itself_is_out_of_scope(writable, tmp_path, monkeypatch):
    writable({"allowed/a.md": "x"})
    monkeypatch.setenv("WRITE_PATHS", "allowed/")
    import obsidian_mcp.config as cfg_mod

    cfg_mod._config = None
    c.delete_file("allowed/a.md", revision("allowed/a.md"))
    with pytest.raises(ReadPermissionError):
        c.read_file(".trash/a.md")
    with pytest.raises(WritePermissionError):
        c.move_file(".trash/a.md", "allowed/a.md")


def test_delete_rejects_folders_missing_files_and_protected_paths(writable, tmp_path):
    writable({"Folder/a.md": "x", "_AI_INSTRUCTIONS.md": "rules"})
    with pytest.raises(IsADirectoryError):
        c.delete_file("Folder")
    with pytest.raises(FileNotFoundError):
        c.delete_file("missing.md", "sha256:" + "0" * 64)
    with pytest.raises(ProtectedPathError):
        c.delete_file("_AI_INSTRUCTIONS.md", revision("_AI_INSTRUCTIONS.md"))
    with pytest.raises(ValueError, match="Hidden"):
        c.delete_file(".hidden/x.txt")
    assert files(tmp_path) == ["Folder/a.md", "_AI_INSTRUCTIONS.md"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_unwritable_trash_is_reported_and_keeps_the_note(writable, tmp_path):
    writable({"a.md": "x"})
    (tmp_path / ".trash").mkdir(mode=0o500)
    with pytest.raises(WritePermissionError, match="nothing was deleted") as caught:
        c.delete_file("a.md", revision("a.md"))
    assert c.error_data(caught.value)["code"] == "permission_denied"
    assert files(tmp_path) == ["a.md"]


# ── move_file ────────────────────────────────────────────────────────────


def test_move_creates_parents_and_updates_index(writable, tmp_path):
    idx = writable({"a.md": "#tag"})
    before = revision("a.md")
    result = c.move_file("a.md", "New/Sub/a.md", before, idx)
    assert result == {
        "path": "New/Sub/a.md",
        "previousPath": "a.md",
        "revision": before,
        "linksToUpdate": [],
    }
    assert files(tmp_path) == ["New/Sub/a.md"]
    assert idx.get_all_notes() == {"New/Sub/a.md"}
    assert read_entries(get_config().audit_log_path)[0]["tool"] == "move_file"


def test_move_reports_only_the_links_it_breaks(writable):
    notes = {
        "Old/a.md": "---\naliases: [Alpha]\n---\nself [[Old/a]]",
        "by_name.md": "[[a]]",
        "by_path.md": "[[Old/a#Heading|text]]",
        "by_alias.md": "[[Alpha]]",
    }
    idx = writable(notes)
    moved = c.move_file("Old/a.md", "New/a.md", index=idx)
    assert moved["linksToUpdate"] == ["New/a.md", "by_path.md"]
    renamed = c.move_file("New/a.md", "New/b.md", index=idx)
    assert renamed["linksToUpdate"] == ["by_name.md"]


def test_move_reports_embeds_of_a_renamed_attachment(writable, tmp_path):
    idx = writable({"n.md": "![[pic.png]]"})
    (tmp_path / "pic.png").write_bytes(b"png")
    assert c.move_file("pic.png", "img/pic.png", index=idx)["linksToUpdate"] == []
    assert c.move_file("img/pic.png", "img/new.png", index=idx)["linksToUpdate"] == ["n.md"]


def test_moved_attachment_is_never_read_or_indexed_as_a_note(writable, tmp_path, monkeypatch):
    from obsidian_mcp.tools.query import get_tasks

    idx = writable({"n.md": "note"})
    (tmp_path / "list.txt").write_text("- [ ] not a note task #tag [[n]]")
    read = []
    real_read = fs.VaultStorage.read_text_with_revision
    monkeypatch.setattr(
        fs.VaultStorage,
        "read_text_with_revision",
        lambda self, path: read.append(path) or real_read(self, path),
    )
    c.move_file("list.txt", "files/list.txt", index=idx)
    assert read == []
    assert idx.get_all_notes() == {"n.md"}
    assert get_tasks(idx) == []
    assert idx.get_backlinks("n.md") == []


def test_move_never_overwrites(writable, tmp_path):
    writable({"a.md": "a", "b.md": "b"})
    with pytest.raises(c.Problem, match="already exists.*nothing was moved"):
        c.move_file("a.md", "b.md")
    assert (tmp_path / "a.md").read_text() == "a"
    assert (tmp_path / "b.md").read_text() == "b"


def test_move_rejects_bad_requests_without_changes(writable, tmp_path):
    writable({"a.md": "a", "Folder/b.md": "b"})
    stale = "sha256:" + "0" * 64
    for call, error in [
        (lambda: c.move_file("a.md", "a.txt"), c.Problem),
        (lambda: c.move_file("a.md", "Folder/"), c.Problem),
        (lambda: c.move_file("a.md", "./a.md"), c.Problem),
        (lambda: c.move_file("a.md", "../a.md"), ValueError),
        (lambda: c.move_file("Folder", "Renamed"), IsADirectoryError),
        (lambda: c.move_file("missing.md", "new.md"), FileNotFoundError),
        (lambda: c.move_file("a.md", "new.md", stale), RevisionConflictError),
        (lambda: c.move_file("a.md", ".trash/a.md"), PermissionError),
    ]:
        with pytest.raises(error):
            call()
    assert files(tmp_path) == ["Folder/b.md", "a.md"]


def test_move_waits_for_the_index_before_changing_anything(writable, tmp_path):
    from obsidian_mcp.domain.index import IndexBuildingError, VaultIndex

    writable({"a.md": "a"})
    with pytest.raises(IndexBuildingError):
        c.move_file("a.md", "b.md", index=VaultIndex(tmp_path))
    assert files(tmp_path) == ["a.md"]


def test_case_only_rename(writable, tmp_path):
    idx = writable({"Dir/note.md": "x"})
    c.move_file("Dir/note.md", "Dir/Note.md", index=idx)
    assert os.listdir(tmp_path / "Dir") == ["Note.md"]
    assert idx.get_all_notes() == {"Dir/Note.md"}


# ── separate mounts and concurrent changes ───────────────────────────────


def test_cross_mount_move_and_delete_copy_then_remove(writable, tmp_path, separate_mounts):
    writable({"One/a.md": "content", "Two/x.md": "x"})
    source = tmp_path / "One/a.md"
    source.chmod(0o640)
    os.utime(source, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    c.move_file("One/a.md", "Two/a.md")
    moved = (tmp_path / "Two/a.md").stat()
    assert stat.S_IMODE(moved.st_mode) == 0o640
    assert moved.st_mtime_ns == 1_700_000_000_000_000_000
    c.delete_file("Two/a.md", revision("Two/a.md"))
    assert (tmp_path / ".trash/a.md").read_text() == "content"
    assert files(tmp_path) == [".trash/a.md", "Two/x.md"]


def test_cross_mount_move_never_overwrites_or_leaves_temporaries(
    writable, tmp_path, separate_mounts
):
    writable({"One/a.md": "a", "Two/a.md": "b"})
    with pytest.raises(c.Problem, match="already exists"):
        c.move_file("One/a.md", "Two/a.md")
    assert (tmp_path / "Two/a.md").read_text() == "b"
    assert files(tmp_path) == ["One/a.md", "Two/a.md"]


def test_concurrent_replacement_is_kept_and_the_move_undone(writable, tmp_path, monkeypatch):
    writable({"a.md": "original"})
    real_link = os.link

    def link_then_sync_writes(*args, **kwargs):
        real_link(*args, **kwargs)
        (tmp_path / "incoming").write_text("synced edit")
        os.replace(tmp_path / "incoming", tmp_path / "a.md")

    monkeypatch.setattr(fs.os, "link", link_then_sync_writes)
    with pytest.raises(RevisionConflictError) as caught:
        c.move_file("a.md", "b.md")
    assert caught.value.path == "a.md"
    assert files(tmp_path) == ["a.md"]
    assert (tmp_path / "a.md").read_text() == "synced edit"


def test_failed_removal_leaves_only_the_original(writable, tmp_path, monkeypatch):
    writable({"a.md": "original"})
    real_unlink = os.unlink

    def unlink(path, *args, **kwargs):
        if path == "a.md":
            raise OSError(errno.EIO, "I/O error")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(fs, "_require_secure_platform", lambda: None)
    monkeypatch.setattr(fs.os, "unlink", unlink)
    with pytest.raises(OSError, match="I/O error"):
        c.move_file("a.md", "b.md")
    assert files(tmp_path) == ["a.md"]
