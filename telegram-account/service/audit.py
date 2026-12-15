"""Metadata-only JSONL audit logger (never writes message texts, files, passwords, or secrets)."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

ALLOWED_AUDIT_FIELDS = frozenset({
    "ts",
    "actor_user_id",
    "attempt_id",
    "mode",
    "connection_id",
    "action",
    "chat_id",
    "topic_id",
    "outcome",
    "reason",
})


class AuditLogger:
    def __init__(self, log_path: Path):
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    def record(
        self,
        *,
        actor_user_id: int | None,
        action: str,
        outcome: str,
        mode: str | None = None,
        attempt_id: str | None = None,
        connection_id: str | None = None,
        chat_id: int | None = None,
        topic_id: int | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "ts": int(time.time() * 1000),
            "actor_user_id": actor_user_id,
            "attempt_id": attempt_id,
            "mode": mode,
            "connection_id": connection_id,
            "action": str(action)[:64],
            "chat_id": chat_id,
            "topic_id": topic_id,
            "outcome": str(outcome)[:32],
            "reason": (str(reason)[:160] if reason else None),
        }
        # Belt-and-suspenders filter so only metadata fields are ever serialized.
        safe_entry = {k: v for k, v in entry.items() if k in ALLOWED_AUDIT_FIELDS and v is not None}
        line = json.dumps(safe_entry, ensure_ascii=False, separators=(",", ":")) + "\n"
        fd = os.open(str(self.log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
        return safe_entry
