"""Local receipts for recovering asynchronous tasks after a client disconnect."""

import hashlib
import os
from pathlib import Path
import sqlite3
from contextlib import closing


def _database() -> Path:
    state_home = os.getenv("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(state_home) / "mureka-mcp" / "tasks.sqlite3"


def _scope() -> str:
    # The service authorizes each query again. This digest isolates local
    # receipts when the user changes the configured key or API endpoint.
    key = os.getenv("MUREKA_API_KEY", "").strip()
    endpoint = (os.getenv("MUREKA_API_URL") or "https://api.mureka.ai").rstrip("/")
    return hashlib.sha256(f"{endpoint}\0{key}".encode()).hexdigest()


def record_task(task_id: str, capability: str) -> None:
    path = _database()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # SQLite uses the process umask when creating a database itself.
    descriptor = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
    os.close(descriptor)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS tasks (scope TEXT NOT NULL, "
            "task_id TEXT NOT NULL, capability TEXT NOT NULL, "
            "UNIQUE(scope, task_id, capability))"
        )
        connection.execute(
            "INSERT OR IGNORE INTO tasks (scope, task_id, capability) VALUES (?, ?, ?)",
            (_scope(), task_id, capability),
        )


def recent_tasks(limit: int = 20) -> list[dict]:
    """List local task IDs newest first, without contacting the service."""
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    path = _database()
    if not path.exists():
        return []
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        # A second client can open the file during initial creation.
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks'"
        ).fetchone():
            return []
        rows = connection.execute(
            "SELECT task_id, capability FROM tasks WHERE scope = ? "
            "ORDER BY rowid DESC LIMIT ?",
            (_scope(), limit),
        )
        return [{"task_id": task_id, "capability": capability} for task_id, capability in rows]
