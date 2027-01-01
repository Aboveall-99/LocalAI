"""SQLite persistence for resumable goals and reversible file operations."""

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def _default_db_path():
    base = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    return base / "Parrylex" / "state.sqlite3"


STATE_DB_PATH = _default_db_path()


def _timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


@contextmanager
def connect(db_path=None):
    path = Path(db_path or STATE_DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS goals (
            id TEXT PRIMARY KEY,
            goal TEXT NOT NULL,
            steps_json TEXT NOT NULL,
            next_step INTEGER NOT NULL DEFAULT 0,
            active_step INTEGER,
            status TEXT NOT NULL,
            last_error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS file_undo (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            summary TEXT NOT NULL,
            actions_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            undone_at TEXT
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS artifacts (
            path TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS goal_failed_calls (
            goal_id TEXT NOT NULL,
            step_index INTEGER NOT NULL,
            signature TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            error TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (goal_id, step_index, signature)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS semantic_memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            type TEXT NOT NULL,
            key TEXT NOT NULL DEFAULT '',
            value TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'user',
            evidence TEXT NOT NULL DEFAULT '',
            confidence REAL NOT NULL DEFAULT 1.0,
            importance INTEGER NOT NULL DEFAULT 3
                CHECK (importance BETWEEN 1 AND 5),
            valid_from TEXT NOT NULL,
            valid_until TEXT,
            is_core INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_accessed_at TEXT
        )
    """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS semantic_memories_active
        ON semantic_memories(valid_until, importance, updated_at)
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS episodic_memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            summary TEXT NOT NULL,
            occurred_at TEXT NOT NULL,
            topics_json TEXT NOT NULL DEFAULT '[]',
            importance INTEGER NOT NULL DEFAULT 3
                CHECK (importance BETWEEN 1 AND 5),
            created_at TEXT NOT NULL,
            last_accessed_at TEXT,
            consolidated_into INTEGER,
            consolidation_key TEXT UNIQUE
        )
    """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS episodic_memories_recent
        ON episodic_memories(occurred_at DESC, importance)
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS memory_embeddings (
            item_id TEXT PRIMARY KEY,
            model_name TEXT NOT NULL,
            vector_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    connection.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts
        USING fts5(item_id UNINDEXED, tier UNINDEXED, text)
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS memory_metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS working_memory (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    connection.commit()
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def create_goal(goal, steps, db_path=None):
    goal_id = uuid.uuid4().hex
    now = _timestamp()
    with connect(db_path) as connection:
        connection.execute(
            "UPDATE goals SET status = 'paused', updated_at = ? "
            "WHERE status = 'running'",
            (now,),
        )
        connection.execute(
            "INSERT INTO goals "
            "(id, goal, steps_json, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 'running', ?, ?)",
            (goal_id, str(goal), json.dumps(list(steps)), now, now),
        )
    return goal_id


def get_goal(goal_id, db_path=None):
    with connect(db_path) as connection:
        row = connection.execute(
            "SELECT * FROM goals WHERE id = ?", (goal_id,)
        ).fetchone()
    return _goal_dict(row) if row else None


def update_goal_steps(goal_id, steps, db_path=None):
    with connect(db_path) as connection:
        connection.execute(
            "UPDATE goals SET steps_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(list(steps)), _timestamp(), goal_id),
        )


def get_latest_resumable_goal(db_path=None):
    with connect(db_path) as connection:
        row = connection.execute(
            "SELECT * FROM goals WHERE status IN ('running', 'paused', 'failed') "
            "ORDER BY updated_at DESC, rowid DESC LIMIT 1"
        ).fetchone()
    return _goal_dict(row) if row else None


def list_goals(limit=10, db_path=None):
    limit = max(1, min(int(limit), 50))
    with connect(db_path) as connection:
        rows = connection.execute(
            "SELECT * FROM goals ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [_goal_dict(row) for row in rows]


def begin_goal_step(goal_id, step_index, db_path=None):
    with connect(db_path) as connection:
        connection.execute(
            "UPDATE goals SET active_step = ?, status = 'running', "
            "last_error = '', updated_at = ? WHERE id = ?",
            (int(step_index), _timestamp(), goal_id),
        )


def complete_goal_step(goal_id, step_index, db_path=None):
    with connect(db_path) as connection:
        connection.execute(
            "UPDATE goals SET next_step = ?, active_step = NULL, "
            "status = 'running', last_error = '', updated_at = ? WHERE id = ?",
            (int(step_index) + 1, _timestamp(), goal_id),
        )
        connection.execute(
            "DELETE FROM goal_failed_calls WHERE goal_id = ? AND step_index = ?",
            (goal_id, int(step_index)),
        )


def record_goal_failed_call(goal_id, step_index, signature, tool_name, error,
                            db_path=None):
    with connect(db_path) as connection:
        connection.execute(
            "INSERT OR IGNORE INTO goal_failed_calls "
            "(goal_id, step_index, signature, tool_name, error, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (str(goal_id), int(step_index), str(signature), str(tool_name),
             str(error)[:500], _timestamp()),
        )


def list_goal_failed_calls(goal_id, step_index, db_path=None):
    with connect(db_path) as connection:
        rows = connection.execute(
            "SELECT signature, tool_name, error FROM goal_failed_calls "
            "WHERE goal_id = ? AND step_index = ? ORDER BY created_at, rowid",
            (str(goal_id), int(step_index)),
        ).fetchall()
    return [dict(row) for row in rows]


def set_goal_status(goal_id, status, error="", db_path=None):
    if status not in {"running", "paused", "failed", "completed", "cancelled"}:
        raise ValueError(f"Unknown goal status: {status}")
    with connect(db_path) as connection:
        connection.execute(
            "UPDATE goals SET status = ?, last_error = ?, updated_at = ? "
            "WHERE id = ?",
            (status, str(error)[:1000], _timestamp(), goal_id),
        )


def _goal_dict(row):
    return {
        "id": row["id"],
        "goal": row["goal"],
        "steps": json.loads(row["steps_json"]),
        "next_step": row["next_step"],
        "active_step": row["active_step"],
        "status": row["status"],
        "last_error": row["last_error"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def record_file_undo(summary, actions, db_path=None):
    if not actions:
        return None
    with connect(db_path) as connection:
        cursor = connection.execute(
            "INSERT INTO file_undo (summary, actions_json, created_at) "
            "VALUES (?, ?, ?)",
            (str(summary), json.dumps(actions), _timestamp()),
        )
        return int(cursor.lastrowid)


def get_latest_file_undo(db_path=None):
    with connect(db_path) as connection:
        row = connection.execute(
            "SELECT * FROM file_undo WHERE undone_at IS NULL "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "summary": row["summary"],
        "actions": json.loads(row["actions_json"]),
        "created_at": row["created_at"],
    }


def mark_file_undo_done(undo_id, db_path=None):
    with connect(db_path) as connection:
        connection.execute(
            "UPDATE file_undo SET undone_at = ? WHERE id = ? AND undone_at IS NULL",
            (_timestamp(), int(undo_id)),
        )


def list_file_undo(limit=10, db_path=None):
    limit = max(1, min(int(limit), 50))
    with connect(db_path) as connection:
        rows = connection.execute(
            "SELECT id, summary, created_at FROM file_undo "
            "WHERE undone_at IS NULL ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def record_artifact(path, kind, tool_name, db_path=None):
    """Persist a path returned by a successful file-producing operation."""
    path = str(path).strip()
    if not path:
        return
    with connect(db_path) as connection:
        connection.execute(
            "INSERT INTO artifacts (path, kind, tool_name, updated_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(path) DO UPDATE SET kind = excluded.kind, "
            "tool_name = excluded.tool_name, updated_at = excluded.updated_at",
            (path, str(kind), str(tool_name), _timestamp()),
        )


def list_artifacts(limit=20, db_path=None):
    limit = max(1, min(int(limit), 100))
    with connect(db_path) as connection:
        rows = connection.execute(
            "SELECT path, kind, tool_name, updated_at FROM artifacts "
            "ORDER BY updated_at DESC, rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]
