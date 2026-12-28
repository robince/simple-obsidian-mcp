from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from ..config import get_config
from ..domain.index import VaultIndex
from ..domain.parser import parse_note
from ..storage.filesystem import VaultStorage
from ..storage.policy import VaultAccessPolicy


def _load_note(vault_path, note_path: str):
    """Read and parse a single note. Thin helper to avoid repetition."""
    return parse_note(VaultStorage.from_config().read_text(note_path), path=note_path)


def _readable(paths: Iterable[str]) -> list[str]:
    """Keep the indexed paths the calling identity may read.

    The index is shared by every identity and holds everything the vault's own
    policy allows, so anything answered from it needs this filter.
    """
    policy = VaultAccessPolicy.from_config(get_config())
    return [path for path in paths if policy.permits_read(path)]


def get_backlinks(path: str, index: VaultIndex) -> list[str]:
    return _readable(index.get_backlinks(path))


def get_vault_conventions() -> str:
    cfg = get_config()
    storage = VaultStorage.from_config(cfg)
    try:
        raw = storage.read_text("_AI_INSTRUCTIONS.md")
    except (FileNotFoundError, PermissionError):
        return ""
    return raw


def _is_iso_day(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def get_tasks(
    index: VaultIndex,
    status: str = "open",
    folder: str = "",
    tag: str | None = None,
    due_before: str | None = None,
    due_after: str | None = None,
) -> list[dict]:
    """due_before/due_after: 'YYYY-MM-DD', inclusive, compared against each
    task's 📅 due date (tasks without a due date never match either filter)."""
    if status not in {"open", "done", "all"}:
        raise ValueError("status must be open, done or all")
    for name, value in (("due_before", due_before), ("due_after", due_after)):
        if value is not None and not _is_iso_day(value):
            raise ValueError(f"{name} must be a valid YYYY-MM-DD date")
    tag = tag.removeprefix("#") if tag else None
    cfg = get_config()
    results: list[dict] = []

    for note_path in sorted(_readable(index.get_all_notes())):
        if folder and not note_path.startswith(folder.rstrip("/") + "/"):
            continue
        try:
            note = _load_note(cfg.vault_path, note_path)
            if tag and tag not in note.tags:
                continue
            for task in note.tasks:
                if status == "open" and task.done:
                    continue
                if status == "done" and not task.done:
                    continue
                if (due_before or due_after) and not task.due:
                    continue
                if due_before and task.due > due_before:
                    continue
                if due_after and task.due < due_after:
                    continue
                results.append({
                    "text": task.text,
                    "done": task.done,
                    "source": note_path,
                    "line": task.line,
                    "due": task.due,
                    "recurrence": task.recurrence,
                    "priority": task.priority,
                    "done_date": task.done_date,
                })
        except Exception:
            pass
    return results
