"""SQLite access for grocery-sync (SPEC.md §2, §11).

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
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TypedDict

from grocery_sync.categorize import CATEGORIES, categorize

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

SCHEMA_VERSION = 2

# §11.2, applied by _migrate_to_v2 (v1 databases have user_version 0).
_V2_TABLES = """
CREATE TABLE IF NOT EXISTS stores (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL UNIQUE COLLATE NOCASE CHECK (length(name) BETWEEN 1 AND 40),
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS item_preferences (
    name_key    TEXT    PRIMARY KEY,
    store_id    INTEGER NULL REFERENCES stores(id) ON DELETE SET NULL,
    category    TEXT    NULL,
    updated_by  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
"""

_ITEM_SELECT = """
SELECT items.id, items.name, items.quantity, items.size, items.category,
       items.discord_message_id, items.added_by, items.created_at,
       items.store_id, stores.name AS store_name
FROM items LEFT JOIN stores ON stores.id = items.store_id
"""

# Sentinel for "field not given" in update functions, distinct from None ("set to NULL").
UNSET: object = object()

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
    store: Store | None


class Store(TypedDict):
    """A store, as nested in an Item (§11.5)."""

    id: int
    name: str


class StoreRow(TypedDict):
    """A store, as listed by ``GET /api/stores`` (§11.5)."""

    id: int
    name: str
    item_count: int


class Preference(TypedDict):
    """What someone last chose for an item name (§11.4). None = not remembered."""

    store_id: int | None
    category: str | None


def connect(path: str | None = None, *, check_same_thread: bool = True) -> sqlite3.Connection:
    """Open a connection with the §2 pragmas set.

    ``check_same_thread=False`` lets a connection be used and closed by
    different threads *one after another* (never at the same time). The API
    needs it: FastAPI may close a request's connection on another worker
    thread than the one that opened it.

    ``path`` defaults to ``$DATABASE_PATH``, then ``/data/grocery.db``. The
    parent directory is created if missing. Rows come back as
    ``sqlite3.Row``, so ``dict(row)`` works.
    """
    if path is None:
        path = os.environ.get("DATABASE_PATH") or DEFAULT_DATABASE_PATH
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=check_same_thread)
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
    """Create or upgrade the schema to SCHEMA_VERSION. Safe to run repeatedly.

    Both processes call this at startup, possibly at the same moment. The
    upgrade runs inside BEGIN IMMEDIATE, so exactly one of them migrates and
    the other waits (busy_timeout), then sees the new user_version (§11.6).
    """
    with conn:
        conn.executescript(SCHEMA)
    _migrate_to_v2(conn)


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _migrate_to_v2(conn: sqlite3.Connection) -> None:
    if schema_version(conn) >= 2:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        if schema_version(conn) < 2:  # re-check: another process may have just done it
            for stmt in _V2_TABLES.split(";"):
                if stmt.strip():
                    conn.execute(stmt)
            columns = {r["name"] for r in conn.execute("PRAGMA table_info(items)")}
            if "store_id" not in columns:
                conn.execute(
                    "ALTER TABLE items ADD COLUMN store_id INTEGER NULL "
                    "REFERENCES stores(id) ON DELETE SET NULL"
                )
            conn.execute("PRAGMA user_version = 2")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _check_message_id(message_id: object) -> None:
    if not isinstance(message_id, str):
        raise TypeError(
            f"discord message ids must be str, got {type(message_id).__name__}"
        )


def _to_item(row: sqlite3.Row | None) -> Item | None:
    if row is None:
        return None
    r = dict(row)
    store_id, store_name = r.pop("store_id"), r.pop("store_name")
    store = None if store_id is None else Store(id=store_id, name=store_name)
    return Item(**r, store=store)  # type: ignore[typeddict-item]


def _select_item(conn: sqlite3.Connection, item_id: int) -> Item | None:
    return _to_item(conn.execute(f"{_ITEM_SELECT} WHERE items.id = ?", (item_id,)).fetchone())


def insert_item(
    conn: sqlite3.Connection,
    *,
    name: str,
    quantity: int,
    size: str | None,
    category: str,
    discord_message_id: str | None,
    added_by: str,
    store_id: int | None = None,
) -> Item:
    """Insert one item and return the stored row (with its id and created_at).

    Low level: the category and store are used as given. To create an item
    the way §11.4 says (remembered choices first), use ``create_item``.
    """
    if discord_message_id is not None:
        _check_message_id(discord_message_id)
    with conn:
        item_id = conn.execute(
            """INSERT INTO items (name, quantity, size, category, discord_message_id, added_by, store_id)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               RETURNING id""",
            (name, quantity, size, category, discord_message_id, added_by, store_id),
        ).fetchone()[0]
    item = _select_item(conn, item_id)
    assert item is not None
    return item


def create_item(
    conn: sqlite3.Connection,
    parsed: Mapping[str, object],
    *,
    discord_message_id: str | None,
    added_by: str,
) -> Item:
    """Create an item from a parsed line, applying remembered choices (§11.4).

    category = remembered category, else categorize(name);
    store    = remembered store, else Any store.
    """
    name = str(parsed["name"])
    pref = get_preference(conn, name)
    category = (pref and pref["category"]) or categorize(name)
    store_id = pref["store_id"] if pref else None
    return insert_item(
        conn,
        name=name,
        quantity=int(parsed["quantity"]),  # type: ignore[arg-type]
        size=parsed["size"],  # type: ignore[arg-type]
        category=category,
        discord_message_id=discord_message_id,
        added_by=added_by,
        store_id=store_id,
    )


def get_item(conn: sqlite3.Connection, item_id: int) -> Item | None:
    return _select_item(conn, item_id)


def get_item_by_message_id(conn: sqlite3.Connection, message_id: str) -> Item | None:
    _check_message_id(message_id)
    row = conn.execute(f"{_ITEM_SELECT} WHERE items.discord_message_id = ?", (message_id,)).fetchone()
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
        f"""{_ITEM_SELECT}
            ORDER BY CASE items.category {whens} ELSE ? END, items.created_at, items.id""",
        params,
    ).fetchall()
    return [_to_item(r) for r in rows]  # type: ignore[misc]


def update_item(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    category: str | object = UNSET,
    store_id: int | None | object = UNSET,
) -> Item | None:
    """Change an item's category and/or store. Fields left UNSET are unchanged.

    ValueError for an unknown category or store (or nothing to change);
    None if the item doesn't exist.
    """
    sets: list[str] = []
    params: list[object] = []
    if category is not UNSET:
        if category not in CATEGORIES:
            raise ValueError(f"unknown category: {category!r}")
        sets.append("category = ?")
        params.append(category)
    if store_id is not UNSET:
        if store_id is not None and get_store(conn, store_id) is None:  # type: ignore[arg-type]
            raise ValueError(f"unknown store: {store_id!r}")
        sets.append("store_id = ?")
        params.append(store_id)
    if not sets:
        raise ValueError("nothing to update")
    with conn:
        cur = conn.execute(f"UPDATE items SET {', '.join(sets)} WHERE id = ?", (*params, item_id))
    return _select_item(conn, item_id) if cur.rowcount else None


def update_category(conn: sqlite3.Connection, item_id: int, category: str) -> Item | None:
    """Set an item's category. ValueError if unknown; None if the item doesn't exist."""
    return update_item(conn, item_id, category=category)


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


# --- §11.3 name key ------------------------------------------------------------


def name_key(name: str) -> str:
    """Key for remembered choices: lowercase, single-spaced, one trailing "s"
    dropped from the last word unless it ends in "ss" (§11.3)."""
    key = " ".join(name.lower().split())
    if key.endswith("s") and not key.endswith("ss") and len(key.rsplit(" ", 1)[-1]) > 1:
        key = key[:-1]
    return key


# --- §11.4 remembered choices ---------------------------------------------------


def get_preference(conn: sqlite3.Connection, name: str) -> Preference | None:
    row = conn.execute(
        "SELECT store_id, category FROM item_preferences WHERE name_key = ?", (name_key(name),)
    ).fetchone()
    return None if row is None else Preference(store_id=row["store_id"], category=row["category"])


def remember(
    conn: sqlite3.Connection,
    name: str,
    *,
    updated_by: str,
    category: str | object = UNSET,
    store_id: int | None | object = UNSET,
) -> None:
    """Record a manual choice for an item name. Only the given fields change."""
    if category is UNSET and store_id is UNSET:
        return
    key = name_key(name)
    cols = ["name_key", "updated_by"]
    vals: list[object] = [key, updated_by]
    updates = ["updated_by = excluded.updated_by",
               "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"]
    if category is not UNSET:
        cols.append("category"); vals.append(category); updates.append("category = excluded.category")
    if store_id is not UNSET:
        cols.append("store_id"); vals.append(store_id); updates.append("store_id = excluded.store_id")
    with conn:
        conn.execute(
            f"""INSERT INTO item_preferences ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})
                ON CONFLICT(name_key) DO UPDATE SET {', '.join(updates)}""",
            vals,
        )


# --- §11.2 stores ----------------------------------------------------------------


def normalize_store_name(name: str) -> str:
    """Trim and collapse whitespace. ValueError unless 1–40 characters remain."""
    clean = " ".join(name.split())
    if not 1 <= len(clean) <= 40:
        raise ValueError("Store names must be 1–40 characters.")
    return clean


def list_stores(conn: sqlite3.Connection) -> list[StoreRow]:
    """Every store, alphabetical (case-insensitive), with how many items it has."""
    rows = conn.execute(
        """SELECT stores.id, stores.name, COUNT(items.id) AS item_count
           FROM stores LEFT JOIN items ON items.store_id = stores.id
           GROUP BY stores.id
           ORDER BY stores.name COLLATE NOCASE, stores.id"""
    ).fetchall()
    return [StoreRow(id=r["id"], name=r["name"], item_count=r["item_count"]) for r in rows]


def get_store(conn: sqlite3.Connection, store_id: int) -> StoreRow | None:
    row = conn.execute(
        """SELECT stores.id, stores.name, COUNT(items.id) AS item_count
           FROM stores LEFT JOIN items ON items.store_id = stores.id
           WHERE stores.id = ? GROUP BY stores.id""",
        (store_id,),
    ).fetchone()
    return None if row is None else StoreRow(id=row["id"], name=row["name"], item_count=row["item_count"])


def create_store(conn: sqlite3.Connection, name: str) -> StoreRow:
    """Add a store. ValueError for a bad name; IntegrityError if the name exists."""
    clean = normalize_store_name(name)
    with conn:
        store_id = conn.execute("INSERT INTO stores (name) VALUES (?) RETURNING id", (clean,)).fetchone()[0]
    store = get_store(conn, store_id)
    assert store is not None
    return store


def rename_store(conn: sqlite3.Connection, store_id: int, name: str) -> StoreRow | None:
    """Rename a store. ValueError for a bad name; IntegrityError if taken; None if missing."""
    clean = normalize_store_name(name)
    with conn:
        cur = conn.execute("UPDATE stores SET name = ? WHERE id = ?", (clean, store_id))
    return get_store(conn, store_id) if cur.rowcount else None


def delete_store(conn: sqlite3.Connection, store_id: int) -> bool:
    """Delete a store. Its items and remembered choices fall back to Any store."""
    with conn:
        cur = conn.execute("DELETE FROM stores WHERE id = ?", (store_id,))
    return cur.rowcount > 0
