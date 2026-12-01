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
                         "discord_message_id", "added_by", "created_at", "store"}
    assert item["store"] is None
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



# =========================================================================
# v2: stores and remembered preferences (SPEC §11)
# =========================================================================

import threading  # noqa: E402

V1_SCHEMA = db.SCHEMA  # v1 had exactly this schema and user_version 0


def make_v1_db(path):
    """A database as v1 left it: items table only, user_version 0."""
    c = sqlite3.connect(path)
    c.executescript(V1_SCHEMA)
    c.execute("INSERT INTO items (name, quantity, category, discord_message_id, added_by) "
              "VALUES ('milk', 2, 'Dairy', '111', 'Sam')")
    c.commit()
    c.close()


# --- §11.6 migration ----------------------------------------------------------

def test_fresh_database_is_v2(conn):
    assert db.schema_version(conn) == db.SCHEMA_VERSION == 2
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"items", "stores", "item_preferences"} <= tables


def test_v1_database_upgrades_in_place(tmp_path):
    path = str(tmp_path / "v1.db")
    make_v1_db(path)
    c = db.connect(path)
    assert db.schema_version(c) == 0
    db.init_schema(c)
    assert db.schema_version(c) == 2
    [item] = db.list_items(c)
    assert (item["name"], item["quantity"], item["category"], item["store"]) == ("milk", 2, "Dairy", None)
    db.init_schema(c)  # idempotent
    assert db.schema_version(c) == 2
    c.close()


def test_concurrent_startup_migrates_exactly_once(tmp_path):
    # The bot and the API both run init_schema at startup (§11.6).
    path = str(tmp_path / "v1.db")
    make_v1_db(path)
    errors, barrier = [], threading.Barrier(4, timeout=10)  # fail, don't hang

    def start():
        try:
            c = db.connect(path)
            barrier.wait()
            db.init_schema(c)
            c.close()
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=start) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    c = db.connect(path)
    assert db.schema_version(c) == 2
    cols = [r["name"] for r in c.execute("PRAGMA table_info(items)")]
    assert cols.count("store_id") == 1
    assert len(db.list_items(c)) == 1
    c.close()


# --- §11.3 name key -----------------------------------------------------------

@pytest.mark.parametrize("name, key", [
    ("Bananas", "banana"), ("banana", "banana"), ("Paper Towels", "paper towel"),
    ("Glass", "glass"), ("2% Milk", "2% milk"), ("  Paper   towels ", "paper towel"),
    ("s", "s"), ("tomatoes", "tomatoe"), ("tomato", "tomato"),
])
def test_name_key(name, key):
    assert db.name_key(name) == key


# --- stores -------------------------------------------------------------------

def test_store_crud_and_alphabetical_order(conn):
    costco = db.create_store(conn, "  Costco ")
    aldi = db.create_store(conn, "aldi")
    assert costco == {"id": costco["id"], "name": "Costco", "item_count": 0}
    assert [s["name"] for s in db.list_stores(conn)] == ["aldi", "Costco"]
    assert db.rename_store(conn, aldi["id"], "ALDI")["name"] == "ALDI"
    assert db.rename_store(conn, 999, "x") is None
    assert db.delete_store(conn, costco["id"]) is True
    assert db.delete_store(conn, costco["id"]) is False
    assert [s["name"] for s in db.list_stores(conn)] == ["ALDI"]


def test_store_names_are_case_insensitively_unique(conn):
    db.create_store(conn, "Costco")
    with pytest.raises(sqlite3.IntegrityError):
        db.create_store(conn, "COSTCO")
    other = db.create_store(conn, "Aldi")
    with pytest.raises(sqlite3.IntegrityError):
        db.rename_store(conn, other["id"], "costco")


@pytest.mark.parametrize("bad", ["", "   ", "x" * 41])
def test_store_name_validation(conn, bad):
    with pytest.raises(ValueError):
        db.create_store(conn, bad)


def test_item_count(conn):
    s = db.create_store(conn, "Costco")
    a = add(conn, mid="1")
    add(conn, mid="2")
    db.update_item(conn, a["id"], store_id=s["id"])
    assert db.get_store(conn, s["id"])["item_count"] == 1


# --- update_item --------------------------------------------------------------

def test_update_item_store_and_category(conn):
    s = db.create_store(conn, "Costco")
    item = add(conn, mid="1")
    updated = db.update_item(conn, item["id"], store_id=s["id"], category="Dairy")
    assert updated["store"] == {"id": s["id"], "name": "Costco"}
    assert updated["category"] == "Dairy"
    assert db.update_item(conn, item["id"], store_id=None)["store"] is None
    assert db.update_item(conn, item["id"], category="Bakery")["category"] == "Bakery"


def test_update_item_validation(conn):
    item = add(conn, mid="1")
    with pytest.raises(ValueError):
        db.update_item(conn, item["id"], store_id=999)
    with pytest.raises(ValueError):
        db.update_item(conn, item["id"], category="Candy")
    with pytest.raises(ValueError):
        db.update_item(conn, item["id"])
    assert db.update_item(conn, 999, category="Dairy") is None


def test_store_name_shows_on_items_and_follows_renames(conn):
    s = db.create_store(conn, "Costco")
    item = add(conn, mid="1")
    db.update_item(conn, item["id"], store_id=s["id"])
    db.rename_store(conn, s["id"], "Costco Wholesale")
    assert db.get_item(conn, item["id"])["store"]["name"] == "Costco Wholesale"
    assert db.list_items(conn)[0]["store"]["name"] == "Costco Wholesale"
    assert db.get_item_by_message_id(conn, "1")["store"]["name"] == "Costco Wholesale"


# --- §11.4 remembered choices -------------------------------------------------

def parsed(name, quantity=1, size=None):
    return {"name": name, "quantity": quantity, "size": size}


def test_create_item_without_memory_uses_categorize(conn):
    item = db.create_item(conn, parsed("Bananas"), discord_message_id="1", added_by="Sam")
    assert item["category"] == "Produce"
    assert item["store"] is None


def test_create_item_applies_remembered_store_and_category(conn):
    s = db.create_store(conn, "Costco")
    db.remember(conn, "bananas", updated_by="Sam", store_id=s["id"], category="Snacks")
    item = db.create_item(conn, parsed("Banana", 3, "2 lb"), discord_message_id="1", added_by="Alex")
    assert (item["category"], item["store"]["name"]) == ("Snacks", "Costco")
    assert (item["quantity"], item["size"], item["added_by"]) == (3, "2 lb", "Alex")


def test_remember_updates_only_given_fields(conn):
    s = db.create_store(conn, "Costco")
    db.remember(conn, "Gloves", updated_by="Sam", category="Household")
    db.remember(conn, "gloves", updated_by="Alex", store_id=s["id"])
    assert db.get_preference(conn, "GLOVES") == {"store_id": s["id"], "category": "Household"}
    db.remember(conn, "gloves", updated_by="Alex", store_id=None)
    assert db.get_preference(conn, "gloves") == {"store_id": None, "category": "Household"}
    db.remember(conn, "gloves", updated_by="Alex")  # nothing given: no-op
    item = db.create_item(conn, parsed("gloves"), discord_message_id="1", added_by="Sam")
    assert (item["category"], item["store"]) == ("Household", None)


def test_remembered_store_only_keeps_categorize(conn):
    s = db.create_store(conn, "Aldi")
    db.remember(conn, "milk", updated_by="Sam", store_id=s["id"])
    item = db.create_item(conn, parsed("Milk"), discord_message_id="1", added_by="Sam")
    assert (item["category"], item["store"]["name"]) == ("Dairy", "Aldi")


def test_deleting_a_store_falls_back_to_any_store(conn):
    s = db.create_store(conn, "Costco")
    db.remember(conn, "milk", updated_by="Sam", store_id=s["id"], category="Dairy")
    item = db.create_item(conn, parsed("milk"), discord_message_id="1", added_by="Sam")
    assert item["store"]["name"] == "Costco"
    db.delete_store(conn, s["id"])
    assert db.get_item(conn, item["id"])["store"] is None
    assert db.get_preference(conn, "milk") == {"store_id": None, "category": "Dairy"}
    assert db.create_item(conn, parsed("milk"), discord_message_id="2", added_by="Sam")["store"] is None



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
