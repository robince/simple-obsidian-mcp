from __future__ import annotations

from ..config import get_config
from ..storage import audit as audit_storage


def log_write(tool: str, path: str | None, summary: str) -> None:
    """Append one audit entry for a write-tool call. Best-effort: a logging
    failure must never block or fail the write it's recording."""
    try:
        cfg = get_config()
        vault = cfg.resolve_vault_name()
        audit_storage.append_entry(
            cfg.audit_log_path,
            cfg.lock_path,
            tool=tool,
            path=path,
            summary=summary,
            vault=vault,
        )
    except Exception:
        pass
