"""Append-only action journal (JSON Lines). Every input, guardrail decision, model call,
tool call and final reply is recorded, so a human can reconstruct exactly what the agent did
and why. Personal data is redacted *before* anything is written here."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class AuditLog:
    def __init__(self, log_dir: Path):
        self.path = Path(log_dir) / "actions.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.events: list[dict] = []  # in-memory copy for the current process (used by tests/reports)

    def record(self, conversation_id: str, event: str, **data: Any) -> dict:
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "event_id": uuid.uuid4().hex[:12],
            "conversation_id": conversation_id,
            "event": event,
            "data": data,
        }
        with self._lock:
            self.events.append(entry)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        return entry


def append_jsonl(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
