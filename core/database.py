"""Async SQLite persistence layer for design tasks."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite

from core.config import settings


CREATE_TASKS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    preset_id TEXT NOT NULL,
    status TEXT NOT NULL,
    version INTEGER DEFAULT 0,
    history_json TEXT,
    design_json TEXT,
    output_file TEXT,
    clarify_question TEXT,
    critic_report TEXT,
    error TEXT,
    created_at TEXT,
    updated_at TEXT
);
"""


def _utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def _db_file(db_path: Path | None = None) -> Path:
    """Resolve and ensure database directory exists."""
    target = (db_path or settings.db_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _json_dumps(data: Any) -> str:
    """Serialize Python object as UTF-8 JSON without ASCII escaping."""
    return json.dumps(data, ensure_ascii=False)


def _row_to_dict(row: aiosqlite.Row | None) -> dict[str, Any] | None:
    """Convert an aiosqlite.Row into a plain dictionary with decoded JSON fields."""
    if row is None:
        return None
    record = dict(row)
    history_raw = record.get("history_json")
    design_raw = record.get("design_json")
    try:
        record["history"] = json.loads(history_raw) if history_raw else []
    except json.JSONDecodeError:
        record["history"] = []
    try:
        record["design"] = json.loads(design_raw) if design_raw else None
    except json.JSONDecodeError:
        record["design"] = None
    return record


async def _connect(db_path: Path | None = None) -> aiosqlite.Connection:
    """Open an async SQLite connection configured for UTF-8 and Row mapping."""
    conn = await aiosqlite.connect(str(_db_file(db_path)))
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA encoding = 'UTF-8';")
    await conn.execute("PRAGMA journal_mode = WAL;")
    return conn


async def init_db(db_path: Path | None = None) -> None:
    """Initialize SQLite database schema."""
    conn = await _connect(db_path)
    try:
        await conn.execute(CREATE_TASKS_TABLE_SQL)
        await conn.commit()
    finally:
        await conn.close()


async def create_task(
    task_id: str,
    preset_id: str,
    instruction: str,
    files: list[str] | None = None,
    status: str = "pending",
    brand_kit_id: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Insert a new task record with version=0 and initial history entry."""
    now = _utc_now_iso()
    initial_history = [
        {
            "role": "user",
            "type": "create",
            "content": instruction,
            "files": files or [],
            "brand_kit_id": (brand_kit_id or "").strip(),
            "timestamp": now,
        }
    ]
    conn = await _connect(db_path)
    try:
        await conn.execute(
            """
            INSERT INTO tasks (
                task_id, preset_id, status, version,
                history_json, design_json, output_file,
                clarify_question, critic_report, error,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task_id,
                preset_id,
                status,
                0,
                _json_dumps(initial_history),
                None,
                None,
                None,
                None,
                None,
                now,
                now,
            ),
        )
        await conn.commit()
    finally:
        await conn.close()

    created = await get_task(task_id, db_path=db_path)
    assert created is not None
    return created


async def get_task(task_id: str, db_path: Path | None = None) -> dict[str, Any] | None:
    """Fetch a single task by task_id."""
    conn = await _connect(db_path)
    try:
        async with conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)) as cursor:
            row = await cursor.fetchone()
            return _row_to_dict(row)
    finally:
        await conn.close()


async def update_task(
    task_id: str,
    db_path: Path | None = None,
    **fields: Any,
) -> dict[str, Any] | None:
    """Update allowed columns on an existing task."""
    allowed_columns = {
        "preset_id",
        "status",
        "version",
        "history_json",
        "design_json",
        "output_file",
        "clarify_question",
        "critic_report",
        "error",
    }
    updates: dict[str, Any] = {}
    for key, value in fields.items():
        if key not in allowed_columns:
            continue
        if key in {"history_json", "design_json"} and value is not None and not isinstance(value, str):
            updates[key] = _json_dumps(value)
        else:
            updates[key] = value

    if not updates:
        return await get_task(task_id, db_path=db_path)

    updates["updated_at"] = _utc_now_iso()
    assignments = ", ".join(f"{col} = ?" for col in updates.keys())
    params = list(updates.values()) + [task_id]

    conn = await _connect(db_path)
    try:
        await conn.execute(f"UPDATE tasks SET {assignments} WHERE task_id = ?", params)
        await conn.commit()
    finally:
        await conn.close()

    return await get_task(task_id, db_path=db_path)


async def append_history(
    task_id: str,
    entry: dict[str, Any],
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Append an event dictionary to a task's history_json array."""
    task = await get_task(task_id, db_path=db_path)
    if task is None:
        raise ValueError(f"Task not found: {task_id}")
    history: list[dict[str, Any]] = list(task.get("history") or [])
    record = dict(entry)
    record.setdefault("timestamp", _utc_now_iso())
    history.append(record)
    await update_task(task_id, db_path=db_path, history_json=_json_dumps(history))
    return history


async def list_tasks(
    limit: int = 50,
    status: str | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """List recent tasks ordered by creation time descending."""
    conn = await _connect(db_path)
    try:
        if status:
            sql = "SELECT * FROM tasks WHERE status = ? ORDER BY created_at DESC LIMIT ?"
            params: tuple[Any, ...] = (status, limit)
        else:
            sql = "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?"
            params = (limit,)
        async with conn.execute(sql, params) as cursor:
            rows = await cursor.fetchall()
            return [item for r in rows if (item := _row_to_dict(r)) is not None]
    finally:
        await conn.close()


async def delete_task(task_id: str, db_path: Path | None = None) -> bool:
    """Delete a task by task_id and return whether a row was removed."""
    conn = await _connect(db_path)
    try:
        cursor = await conn.execute("DELETE FROM tasks WHERE task_id = ?", (task_id,))
        await conn.commit()
        return cursor.rowcount > 0
    finally:
        await conn.close()
