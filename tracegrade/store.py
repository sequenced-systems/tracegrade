"""Run history.

A single score is close to useless. "Macro F1 0.82" answers no question anyone
has. The questions people actually have are "is this better than last week",
"what did that prompt change cost us", and "which mode regressed" — and all
three need history.

SQLite, one file, no server, committed nowhere. The schema is verified on open
rather than assumed, because a query against a column that was never added
fails silently at the worst moment and looks like a scoring change.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from typing import Any

from .runner import Result

TABLE = """
CREATE TABLE IF NOT EXISTS runs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL    NOT NULL,
    label      TEXT    NOT NULL,
    judge      TEXT    NOT NULL,
    macro_f1   REAL    NOT NULL,
    cases      INTEGER NOT NULL,
    detail     TEXT    NOT NULL
);
"""

# Created only after the columns are verified. Creating an index on a column an
# older table does not have raises a bare sqlite error, which buries the useful
# message underneath a stack trace about indexes.
INDEX = "CREATE INDEX IF NOT EXISTS runs_created_at ON runs (created_at);"

REQUIRED_COLUMNS = {"id", "created_at", "label", "judge", "macro_f1", "cases", "detail"}


def connect(path: str) -> sqlite3.Connection:
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(TABLE)
    _verify_schema(conn)
    conn.executescript(INDEX)
    return conn


def _verify_schema(conn: sqlite3.Connection) -> None:
    """Fail loudly now rather than quietly at query time."""
    present = {row["name"] for row in conn.execute("PRAGMA table_info(runs)")}
    missing = REQUIRED_COLUMNS - present
    if missing:
        raise RuntimeError(
            f"results database is missing columns {sorted(missing)}. "
            "Delete the file to recreate it, or migrate it deliberately."
        )


def record(conn: sqlite3.Connection, result: Result, label: str, cases: int) -> int:
    detail = {
        mode_id: score.as_dict() for mode_id, score in result.by_mode().items()
    }
    cursor = conn.execute(
        "INSERT INTO runs (created_at, label, judge, macro_f1, cases, detail) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            time.time(),
            label,
            result.judge_name,
            result.macro_f1(),
            cases,
            json.dumps(detail),
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)


def latest(conn: sqlite3.Connection, label: str | None = None) -> dict[str, Any] | None:
    if label:
        row = conn.execute(
            "SELECT * FROM runs WHERE label = ? ORDER BY created_at DESC LIMIT 1",
            (label,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM runs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    return _row_to_dict(row)


def history(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
    ).fetchall()
    return [_row_to_dict(r) for r in rows if r is not None]


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    data = dict(row)
    data["detail"] = json.loads(data["detail"])
    return data
