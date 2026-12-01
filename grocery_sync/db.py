"""SQLite access for grocery-sync (SPEC.md §2).

This is the only module in the project that runs SQL. The bot and the API
import it and call these functions; they never write SQL of their own.

Every function takes the connection as its first argument. Each write
commits on its own; a caller that needs several calls in one transaction
manages that itself.

Threading: a connection belongs to one process, or to one request. It must
NOT be shared across threads. Open a new one with ``connect()`` instead.

Snowflakes (``discord_message_id``) are strings end to end. Passing an int
raises ``TypeError``. Constraint failures (CHECKs, duplicate
``discord_message_id``) are raised as ``sqlite3.IntegrityError`` unchanged;
callers decide what to do with them.
"""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Iterable
from pathlib import Path
from typing import TypedDict

from grocery_sync.categorize import CATEGORIES

DEFAULT_DATABASE_PATH = "/data/grocery.db"

# §2.1, verbatim.
SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    name                TEXT    NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    quantity            INTEGER NOT NULL DEFAULT 1 CHECK (quantity BETWEEN 1 AND 999),
    size                TEXT    NULL     CHECK (size IS NULL OR length(size) BETWEEN 1 AND 32),
    category            TEXT    NOT NULL DEFAULT 'Other',
    discord_message_id  TEXT    NULL     UNIQUE,
    added_by            TEXT    NOT NULL CHECK (length(added_by) BETWEEN 1 AND 64),
    created_at          TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_items_category_created ON items (category, created_at);
"""

_COLUMNS = "id, name, quantity, size, category, discord_message_id, added_by, created_at"

# Keeps each DELETE ... IN (...) well under SQLite's bound-parameter limit.
_DELETE_CHUNK = 500


class Item(TypedDict):
    """One row of ``items``; the §5.1 Item shape."""

    id: int
    name: str
    quantity: int
    size: str | None
    category: str
    discord_message_id: str | None
    added_by: str
    created_at: str


def connect(path: str | None = None) -> sqlite3.Connection:
    """Open a connection with the §2 pragmas set.

    ``path`` defaults to ``$DATABASE_PATH``, then ``/data/grocery.db``. The
    parent directory is created if missing. Rows come back as
    ``sqlite3.Row``, so ``dict(row)`` works.
    """
    if path is None:
        path = os.environ.get("DATABASE_PATH") or DEFAULT_DATABASE_PATH
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    _enable_wal(conn)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _enable_wal(conn: sqlite3.Connection, timeout: float = 5.0) -> None:
    """Switch to WAL, retrying while another connection holds the database.

    Switching a database that isn't in WAL mode yet needs an exclusive lock,
    and SQLite returns "database is locked" right away (it doesn't use the
    busy timeout) when another connection is open at the same moment. That
    happens when the bot and the API start together on a new database.
    Once the file is in WAL mode, this pragma doesn't need the lock.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def init_schema(conn: sqlite3.Connection) -> None:
    """Create the table and index if they don't exist. Safe to run repeatedly."""
    with conn:
        conn.executescript(SCHEMA)


def _check_message_id(message_id: object) -> None:
    if not isinstance(message_id, str):
        raise TypeError(
            f"discord message ids must be str, got {type(message_id).__name__}"
        )


def _to_item(row: sqlite3.Row | None) -> Item | None:
    return None if row is None else Item(**dict(row))  # type: ignore[typeddict-item]


def insert_item(
    conn: sqlite3.Connection,
    *,
    name: str,
    quantity: int,
    size: str | None,
    category: str,
    discord_message_id: str | None,
    added_by: str,
) -> Item:
    """Insert one item and return the stored row (with its id and created_at)."""
    if discord_message_id is not None:
        _check_message_id(discord_message_id)
    with conn:
        row = conn.execute(
            f"""INSERT INTO items (name, quantity, size, category, discord_message_id, added_by)
                VALUES (?, ?, ?, ?, ?, ?)
                RETURNING {_COLUMNS}""",
            (name, quantity, size, category, discord_message_id, added_by),
        ).fetchone()
    item = _to_item(row)
    assert item is not None
    return item


def get_item(conn: sqlite3.Connection, item_id: int) -> Item | None:
    row = conn.execute(f"SELECT {_COLUMNS} FROM items WHERE id = ?", (item_id,)).fetchone()
    return _to_item(row)


def get_item_by_message_id(conn: sqlite3.Connection, message_id: str) -> Item | None:
    _check_message_id(message_id)
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM items WHERE discord_message_id = ?", (message_id,)
    ).fetchone()
    return _to_item(row)


def list_items(conn: sqlite3.Connection) -> list[Item]:
    """All items, ordered by position in CATEGORIES, then created_at, then id.

    A category not in CATEGORIES sorts after all known ones.
    """
    whens = " ".join("WHEN ? THEN ?" for _ in CATEGORIES)
    params: list[object] = []
    for pos, cat in enumerate(CATEGORIES):
        params += [cat, pos]
    params.append(len(CATEGORIES))
    rows = conn.execute(
        f"""SELECT {_COLUMNS} FROM items
            ORDER BY CASE category {whens} ELSE ? END, created_at, id""",
        params,
    ).fetchall()
    return [Item(**dict(r)) for r in rows]  # type: ignore[typeddict-item]


def update_category(conn: sqlite3.Connection, item_id: int, category: str) -> Item | None:
    """Set an item's category. ValueError if unknown; None if the item doesn't exist."""
    if category not in CATEGORIES:
        raise ValueError(f"unknown category: {category!r}")
    with conn:
        row = conn.execute(
            f"UPDATE items SET category = ? WHERE id = ? RETURNING {_COLUMNS}",
            (category, item_id),
        ).fetchone()
    return _to_item(row)


def delete_item(conn: sqlite3.Connection, item_id: int) -> bool:
    """Delete by id. True if a row was deleted."""
    with conn:
        cur = conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
    return cur.rowcount > 0


def delete_by_message_ids(conn: sqlite3.Connection, message_ids: Iterable[str]) -> int:
    """Delete every item whose discord_message_id is in ``message_ids``.

    Returns the number of rows deleted. Unknown ids are ignored; an empty
    iterable is a no-op. Used for single, bulk and reconcile deletes (§4.4, §4.7).
    """
    ids = list(dict.fromkeys(message_ids))  # dedupe, keep order, consume generators
    for mid in ids:
        _check_message_id(mid)
    if not ids:
        return 0
    deleted = 0
    with conn:
        for start in range(0, len(ids), _DELETE_CHUNK):
            chunk = ids[start : start + _DELETE_CHUNK]
            marks = ",".join("?" * len(chunk))
            cur = conn.execute(
                f"DELETE FROM items WHERE discord_message_id IN ({marks})", chunk
            )
            deleted += cur.rowcount
    return deleted


def ping(conn: sqlite3.Connection) -> None:
    """Raise if the database can't be read (used by GET /api/health)."""
    conn.execute("SELECT 1 FROM items LIMIT 1").fetchall()


def oldest_created_at(conn: sqlite3.Connection) -> str | None:
    """created_at of the oldest item, or None if the list is empty (§4.7)."""
    return conn.execute("SELECT MIN(created_at) FROM items").fetchone()[0]


def all_message_ids(conn: sqlite3.Connection) -> set[str]:
    """Every non-NULL discord_message_id currently stored (§4.7)."""
    rows = conn.execute(
        "SELECT discord_message_id FROM items WHERE discord_message_id IS NOT NULL"
    ).fetchall()
    return {r[0] for r in rows}
