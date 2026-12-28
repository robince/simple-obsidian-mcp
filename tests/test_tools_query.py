"""Task queries behind the get_tasks tool."""

from __future__ import annotations

import pytest

from obsidian_mcp.tools import canonical as c
from obsidian_mcp.tools.query import get_tasks


def test_get_tasks_open(vault_factory):
    idx = vault_factory({"tasks.md": "- [ ] Open task\n- [x] Done task\n"})
    open_tasks = get_tasks(idx, status="open")
    assert len(open_tasks) == 1
    assert open_tasks[0]["text"] == "Open task"
    assert open_tasks[0]["done"] is False


def test_get_tasks_done(vault_factory):
    idx = vault_factory({"tasks.md": "- [ ] Open\n- [x] Done\n"})
    done_tasks = get_tasks(idx, status="done")
    assert len(done_tasks) == 1
    assert done_tasks[0]["done"] is True


def test_get_tasks_all(vault_factory):
    idx = vault_factory({"tasks.md": "- [ ] Open\n- [x] Done\n"})
    all_tasks = get_tasks(idx, status="all")
    assert len(all_tasks) == 2


def test_get_tasks_includes_marker_fields(vault_factory):
    idx = vault_factory({"tasks.md": "- [ ] Ship it ⏫ 📅 2026-08-10 🔁 every week\n"})
    task = get_tasks(idx, status="open")[0]
    assert task["due"] == "2026-08-10"
    assert task["priority"] == "high"
    assert task["recurrence"] == "every week"
    assert task["done_date"] is None


def test_get_tasks_due_before_filters_out_later_and_unset(vault_factory):
    idx = vault_factory({
        "tasks.md": (
            "- [ ] Due soon 📅 2026-08-05\n"
            "- [ ] Due later 📅 2026-09-01\n"
            "- [ ] No due date\n"
        )
    })
    results = get_tasks(idx, status="open", due_before="2026-08-10")
    assert [t["text"] for t in results] == ["Due soon"]


def test_get_tasks_due_after_filters_out_earlier_and_unset(vault_factory):
    idx = vault_factory({
        "tasks.md": (
            "- [ ] Overdue 📅 2026-07-01\n"
            "- [ ] Upcoming 📅 2026-09-01\n"
            "- [ ] No due date\n"
        )
    })
    results = get_tasks(idx, status="open", due_after="2026-08-01")
    assert [t["text"] for t in results] == ["Upcoming"]


def test_get_tasks_due_range_is_inclusive(vault_factory):
    idx = vault_factory({"tasks.md": "- [ ] Exactly on date 📅 2026-08-10\n"})
    results = get_tasks(idx, status="open", due_before="2026-08-10", due_after="2026-08-10")
    assert len(results) == 1


@pytest.mark.parametrize(
    "arguments",
    [
        {"status": "bogus"},
        {"due_before": "garbage"},
        {"due_after": "2026-13-01"},
        {"due_before": "20260810"},
        {"due_before": ""},
    ],
)
def test_get_tasks_rejects_invalid_filters(vault_factory, arguments):
    idx = vault_factory({"tasks.md": "- [ ] Task 📅 2026-08-10\n"})
    with pytest.raises(ValueError, match="must be"):
        get_tasks(idx, **arguments)


@pytest.mark.parametrize(
    "raw",
    [
        "- [ ] Task\n",
        "\n\n- [ ] Task\n",
        "---\nstatus: a\ntags: [x]\n---\n# Title\n\n- [ ] Task\n\n",
        "---\r\nstatus: a\r\n---\r\n\r\nText\r\n- [ ] Task\r\n",
        "---\nbroken: [\n---\n- [ ] Task\n",
    ],
)
def test_task_line_can_be_used_with_a_ranged_read(vault_factory, tmp_path, raw):
    idx = vault_factory({})
    (tmp_path / "tasks.md").write_bytes(raw.encode())
    idx.build()
    line = get_tasks(idx)[0]["line"]
    assert c.read_file("tasks.md", line, line)["content"].strip() == "- [ ] Task"


@pytest.mark.parametrize("tag", ["work", "#work"])
def test_get_tasks_accepts_a_tag_with_or_without_hash(vault_factory, tag):
    idx = vault_factory({"a.md": "#work\n- [ ] One\n", "b.md": "- [ ] Two\n"})
    assert [t["text"] for t in get_tasks(idx, tag=tag)] == ["One"]
