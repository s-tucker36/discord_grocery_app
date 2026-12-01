import re
import sqlite3

import pytest

from grocery_sync import db
from grocery_sync.categorize import CATEGORIES

CREATED_AT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "sub" / "grocery.db")


@pytest.fixture
def conn(db_path):
    c = db.connect(db_path)
    db.init_schema(c)
    yield c
    c.close()


def add(conn, name="milk", *, mid=None, category="Other", **kw):
    fields = dict(name=name, quantity=1, size=None, category=category,
                  discord_message_id=mid, added_by="Sam")
    fields.update(kw)
    return db.insert_item(conn, **fields)


def set_created_at(conn, item_id, ts):
    with conn:
        conn.execute("UPDATE items SET created_at = ? WHERE id = ?", (ts, item_id))


# --- connection & schema ---------------------------------------------------

def test_pragmas_set_and_parent_dir_created(db_path, conn):
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.row_factory is sqlite3.Row


def test_connect_uses_database_path_env(tmp_path, monkeypatch):
    path = tmp_path / "env" / "x.db"
    monkeypatch.setenv("DATABASE_PATH", str(path))
    c = db.connect()
    db.init_schema(c)
    c.close()
    assert path.exists()


def test_init_schema_is_idempotent(conn):
    add(conn, mid="1")
    db.init_schema(conn)
    db.init_schema(conn)
    assert len(db.list_items(conn)) == 1


# --- insert / get ----------------------------------------------------------

def test_insert_get_roundtrip(conn):
    item = db.insert_item(conn, name="2% milk", quantity=2, size="1 gal",
                          category="Dairy", discord_message_id="1312345678901234567",
                          added_by="Sam")
    assert set(item) == {"id", "name", "quantity", "size", "category",
                         "discord_message_id", "added_by", "created_at"}
    assert isinstance(item["id"], int)
    assert CREATED_AT_RE.match(item["created_at"])
    assert item["discord_message_id"] == "1312345678901234567"
    assert db.get_item(conn, item["id"]) == item
    assert db.get_item_by_message_id(conn, "1312345678901234567") == item
    assert type(db.get_item(conn, item["id"])) is dict


def test_get_missing(conn):
    assert db.get_item(conn, 999) is None
    assert db.get_item_by_message_id(conn, "999") is None


def test_ids_not_reused_after_delete(conn):
    a = add(conn, mid="1")
    b = add(conn, mid="2")
    assert db.delete_item(conn, b["id"]) is True
    c = add(conn, mid="3")
    assert c["id"] > b["id"] > a["id"]


def test_check_constraint_raises_integrity_error(conn):
    with pytest.raises(sqlite3.IntegrityError):
        add(conn, quantity=0)
    with pytest.raises(sqlite3.IntegrityError):
        add(conn, name="")
    assert db.list_items(conn) == []


def test_duplicate_message_id_raises(conn):
    add(conn, mid="42")
    with pytest.raises(sqlite3.IntegrityError):
        add(conn, "eggs", mid="42")
    assert len(db.list_items(conn)) == 1


def test_int_message_id_raises_type_error(conn):
    with pytest.raises(TypeError):
        add(conn, mid=42)
    with pytest.raises(TypeError):
        db.get_item_by_message_id(conn, 42)
    with pytest.raises(TypeError):
        db.delete_by_message_ids(conn, ["1", 2])
    assert db.list_items(conn) == []


# --- list ordering ---------------------------------------------------------

def test_list_items_ordering(conn):
    t1, t2 = "2026-01-01T00:00:01.000Z", "2026-01-01T00:00:02.000Z"
    other = add(conn, "mystery", category="Other", mid="1")
    weird = add(conn, "unknown-cat", category="Zzz Legacy", mid="2")
    dairy_late = add(conn, "cheese", category="Dairy", mid="3")
    dairy_early = add(conn, "milk", category="Dairy", mid="4")
    produce = add(conn, "apples", category="Produce", mid="5")
    tie_a = add(conn, "bread", category="Bakery", mid="6")
    tie_b = add(conn, "bagels", category="Bakery", mid="7")
    set_created_at(conn, dairy_late["id"], t2)
    set_created_at(conn, dairy_early["id"], t1)
    set_created_at(conn, produce["id"], t2)
    set_created_at(conn, other["id"], t1)
    set_created_at(conn, weird["id"], t1)
    set_created_at(conn, tie_a["id"], t1)
    set_created_at(conn, tie_b["id"], t1)

    names = [i["name"] for i in db.list_items(conn)]
    assert names == ["apples", "milk", "cheese", "bread", "bagels",
                     "mystery", "unknown-cat"]


# --- update_category -------------------------------------------------------

def test_update_category_valid(conn):
    item = add(conn, mid="1")
    updated = db.update_category(conn, item["id"], "Dairy")
    assert updated == {**item, "category": "Dairy"}
    assert db.get_item(conn, item["id"])["category"] == "Dairy"


def test_update_category_unknown(conn):
    item = add(conn, mid="1")
    with pytest.raises(ValueError):
        db.update_category(conn, item["id"], "Candy")
    assert db.get_item(conn, item["id"])["category"] == "Other"


def test_update_category_missing_item(conn):
    assert db.update_category(conn, 999, "Dairy") is None


# --- deletes ---------------------------------------------------------------

def test_delete_item_missing(conn):
    assert db.delete_item(conn, 999) is False


def test_delete_by_message_ids_some_match(conn):
    for mid in ("1", "2", "3"):
        add(conn, mid=mid)
    assert db.delete_by_message_ids(conn, ["1", "3", "404"]) == 2
    assert db.all_message_ids(conn) == {"2"}


def test_delete_by_message_ids_none_match(conn):
    add(conn, mid="1")
    assert db.delete_by_message_ids(conn, ["8", "9"]) == 0
    assert db.all_message_ids(conn) == {"1"}


def test_delete_by_message_ids_empty(conn):
    add(conn, mid="1")
    assert db.delete_by_message_ids(conn, []) == 0
    assert db.delete_by_message_ids(conn, iter(())) == 0
    assert db.all_message_ids(conn) == {"1"}


def test_delete_by_message_ids_large_generator(conn):
    for i in range(1200):
        add(conn, mid=str(i))
    assert db.delete_by_message_ids(conn, (str(i) for i in range(1100))) == 1100
    assert len(db.all_message_ids(conn)) == 100


# --- reconcile helpers -----------------------------------------------------

def test_oldest_created_at_and_all_message_ids(conn):
    assert db.oldest_created_at(conn) is None
    assert db.all_message_ids(conn) == set()
    a = add(conn, mid="10")
    b = add(conn, mid="20")
    add(conn, mid=None)
    set_created_at(conn, a["id"], "2026-02-01T00:00:00.000Z")
    set_created_at(conn, b["id"], "2026-01-01T00:00:00.000Z")
    assert db.oldest_created_at(conn) == "2026-01-01T00:00:00.000Z"
    assert db.all_message_ids(conn) == {"10", "20"}


# --- multiple connections --------------------------------------------------

def test_write_visible_on_second_connection(db_path, conn):
    other = db.connect(db_path)
    try:
        item = add(conn, mid="1")
        assert db.get_item(other, item["id"]) == item
        db.delete_by_message_ids(other, ["1"])
        assert db.get_item(conn, item["id"]) is None
    finally:
        other.close()


import threading  # noqa: E402


def test_simultaneous_connects_to_a_new_database(tmp_path):
    # Regression: two processes opening a database that isn't in WAL mode yet
    # used to fail with "database is locked" (seen in ~1 of 10 runs of the
    # migration test above). Repeat to make a race likely.
    for attempt in range(30):
        path = str(tmp_path / f"new-{attempt}.db")
        sqlite3.connect(path).execute("CREATE TABLE t (x)").connection.close()  # rollback-journal db
        errors, barrier = [], threading.Barrier(6, timeout=10)

        def open_it():
            try:
                barrier.wait()
                db.connect(path).close()
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)

        threads = [threading.Thread(target=open_it) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == [], f"attempt {attempt}: {errors}"
        c = sqlite3.connect(path)
        assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        c.close()
