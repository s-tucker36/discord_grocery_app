"""Tests for grocery_sync.api (SPEC §5, §11.5). Discord REST is faked; the
database is the real grocery_sync.db on a temp file, with failure switches.
The real parser and categorizer are used.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient


from grocery_sync import api, db, discord_rest
from grocery_sync.categorize import CATEGORIES


# -- fakes -------------------------------------------------------------------


def _is_closed(conn) -> bool:
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


class TestDB:
    """The real grocery_sync.db on a temp file, with failure switches for tests."""

    __test__ = False  # not a pytest test class

    def __init__(self, path):
        self.path = path
        self.fail_connect = False
        self.fail_insert = False
        self.connections: list[sqlite3.Connection] = []

    def _open(self):
        c = _real_connect(self.path)
        c.row_factory = sqlite3.Row
        return c

    @property
    def schema_initialized(self) -> bool:
        c = self._open()
        try:
            return db.schema_version(c) == db.SCHEMA_VERSION
        finally:
            c.close()

    @property
    def rows(self) -> dict[int, dict]:
        c = self._open()
        try:
            return {it["id"]: it for it in db.list_items(c)}
        finally:
            c.close()

    def all_closed(self) -> bool:
        return all(_is_closed(c) for c in self.connections)


_real_connect = db.connect
_real_create_item = db.create_item


class FakeDiscord:
    def __init__(self):
        self.posted: list[tuple[str, str]] = []
        self.deleted: list[str] = []
        self.existing: set[str] = set()
        self.next_id = 1312345678901234567  # > 2**53, must stay a string
        self.fail_post_after: int | None = None
        self.fail_delete_status: int | None = None

    def post_message(self, content):
        if self.fail_post_after is not None and len(self.posted) >= self.fail_post_after:
            raise discord_rest.DiscordError("Could not reach Discord: ConnectError.")
        mid = str(self.next_id)
        self.next_id += 1
        self.posted.append((mid, content))
        self.existing.add(mid)
        return mid

    def delete_message(self, message_id):
        if self.fail_delete_status is not None:
            raise discord_rest.DiscordError("Discord returned HTTP 500.", self.fail_delete_status)
        self.deleted.append(message_id)
        if message_id in self.existing:
            self.existing.discard(message_id)
            return True
        return False


@pytest.fixture
def fake_db(tmp_path, monkeypatch):
    t = TestDB(str(tmp_path / "grocery.db"))

    def connect(path=None, **kwargs):
        if t.fail_connect:
            raise RuntimeError("disk on fire")
        c = _real_connect(t.path, **kwargs)
        t.connections.append(c)
        return c

    def create_item(*args, **kwargs):
        if t.fail_insert:
            raise RuntimeError("insert failed")
        return _real_create_item(*args, **kwargs)

    monkeypatch.setattr(api.db, "connect", connect)
    monkeypatch.setattr(api.db, "create_item", create_item)
    return t


@pytest.fixture
def discord(monkeypatch):
    fake = FakeDiscord()
    monkeypatch.setattr(api.discord_rest, "post_message", fake.post_message)
    monkeypatch.setattr(api.discord_rest, "delete_message", fake.delete_message)
    return fake


@pytest.fixture
def client(fake_db, discord, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", "/tmp/unused.db")
    with TestClient(api.app, raise_server_exceptions=False) as c:
        yield c


JSON = {"Content-Type": "application/json"}


def add(client, text, headers=None):
    return client.post("/api/items", json={"text": text}, headers=headers or {})


def assert_error(resp, status, code):
    assert resp.status_code == status, resp.text
    body = resp.json()
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]
    return body


# -- startup / health / misc -------------------------------------------------


def test_startup_initializes_schema(client, fake_db):
    assert fake_db.schema_initialized


def test_connections_are_closed(client, fake_db):
    client.get("/api/items")
    add(client, "milk")
    assert fake_db.connections and fake_db.all_closed()


def test_health_ok(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "db": "ok"}


def test_health_degraded(client, fake_db):
    fake_db.fail_connect = True
    r = client.get("/api/health")
    assert r.status_code == 503
    assert r.json() == {"status": "degraded", "db": "error"}


def test_home_hub_link_uses_public_url(client, monkeypatch):
    monkeypatch.setenv("HUB_URL", " https://home.example.ts.net ")
    monkeypatch.setenv("HUB_REGISTRATION_TOKEN", "private-registration-token")
    assert client.get("/api/home-hub").json() == {"url": "https://home.example.ts.net/"}


@pytest.mark.parametrize("url", [None, "http://home-hub:8000", "https://", "javascript:alert(1)",
                                "https://user:secret@home.example.ts.net",
                                "https://home.example.ts.net/?token=secret",
                                "https://home.example.ts.net/#secret"])
def test_home_hub_link_hides_unusable_urls(client, monkeypatch, url):
    if url is None:
        monkeypatch.delenv("HUB_URL", raising=False)
    else:
        monkeypatch.setenv("HUB_URL", url)
    assert client.get("/api/home-hub").json() == {"url": None}


def test_categories(client):
    r = client.get("/api/categories")
    assert r.status_code == 200
    cats = r.json()["categories"]
    assert cats == list(CATEGORIES)
    assert cats[0] == "Produce" and cats[-1] == "Other" and len(cats) == 11


def test_unknown_api_path_uses_error_shape(client):
    assert_error(client.get("/api/nope"), 404, "not_found")


# -- identity (§5.2) ---------------------------------------------------------


def test_me_tailscale_wins(client):
    r = client.get("/api/me", headers={"Tailscale-User-Name": "Sam Smith", "X-Display-Name": "Kitchen"})
    assert r.json() == {"name": "Sam Smith", "source": "tailscale"}


def test_me_display_name_header(client):
    r = client.get("/api/me", headers={"X-Display-Name": "  Kitchen  "})
    assert r.json() == {"name": "Kitchen", "source": "header"}


def test_me_default(client):
    assert client.get("/api/me").json() == {"name": "app", "source": "default"}


def test_me_display_name_too_long_falls_back(client):
    r = client.get("/api/me", headers={"X-Display-Name": "x" * 65})
    assert r.json() == {"name": "app", "source": "default"}


def test_me_tailscale_name_truncated_to_64(client):
    r = client.get("/api/me", headers={"Tailscale-User-Name": "y" * 80})
    assert r.json() == {"name": "y" * 64, "source": "tailscale"}


def test_me_tailscale_rfc2047_name(client):
    r = client.get("/api/me", headers={"Tailscale-User-Name": "=?utf-8?q?Zo=C3=AB?="})
    assert r.json() == {"name": "Zoë", "source": "tailscale"}


def test_me_utf8_header_bytes(client):
    r = client.get("/api/me", headers={"X-Display-Name": "Zoë".encode("utf-8")})
    assert r.json() == {"name": "Zoë", "source": "header"}


# -- POST /api/items (§5.3, §5.4) --------------------------------------------


def test_post_single_item(client, discord, fake_db):
    r = add(client, "2 milk", headers={"Tailscale-User-Name": "Sam"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["skipped"] == []
    [item] = body["items"]
    assert item["name"] == "milk"
    assert item["quantity"] == 2
    assert item["category"] == "Dairy"
    assert item["added_by"] == "Sam"
    mid, content = discord.posted[0]
    assert item["discord_message_id"] == mid
    assert isinstance(item["discord_message_id"], str)
    assert content == "2 milk\n-# added by Sam via app"
    assert set(item) == {"id", "name", "quantity", "size", "category", "discord_message_id",
                         "added_by", "created_at", "store"}
    assert item["store"] is None


def test_post_multiline_with_skipped_and_blanks(client, discord):
    r = add(client, "milk\n\n   \n2\r\neggs 12\n")
    assert r.status_code == 201
    body = r.json()
    assert [i["name"] for i in body["items"]] == ["milk", "eggs"]
    assert body["items"][1]["quantity"] == 12
    assert body["skipped"] == ["2"]
    assert len(discord.posted) == 2
    assert all(c.endswith("\n-# added by app via app") for _, c in discord.posted)


def test_post_nothing_parsed(client, discord):
    body = assert_error(add(client, "2\n  \n"), 422, "nothing_parsed")
    assert discord.posted == []
    assert body["skipped"] == ["2"]


def test_post_whitespace_only_is_nothing_parsed(client):
    assert_error(add(client, "   "), 422, "nothing_parsed")


@pytest.mark.parametrize("payload", [{"text": ""}, {"text": "x" * 2001}, {}, {"text": 5}, [1]])
def test_post_validation(client, payload):
    assert_error(client.post("/api/items", json=payload), 422, "validation_error")


def test_post_invalid_json(client):
    assert_error(client.post("/api/items", content=b"{nope", headers=JSON), 422, "validation_error")


def test_post_text_2000_chars_ok(client):
    assert add(client, "a" * 2000).status_code == 201


@pytest.mark.parametrize("ctype", [None, "text/plain", "application/x-www-form-urlencoded",
                                   "multipart/form-data; boundary=x"])
def test_post_requires_json_content_type(client, discord, ctype):
    headers = {"Content-Type": ctype} if ctype else {}
    r = client.post("/api/items", content=b'{"text":"milk"}', headers=headers)
    assert_error(r, 415, "unsupported_media_type")
    assert discord.posted == []


def test_post_json_with_charset_ok(client):
    r = client.post("/api/items", content=b'{"text":"milk"}',
                    headers={"Content-Type": "application/json; charset=utf-8"})
    assert r.status_code == 201


def test_post_discord_fails_partway(client, discord, fake_db):
    discord.fail_post_after = 1
    r = add(client, "milk\neggs\nbread")
    body = assert_error(r, 502, "discord_unavailable")
    assert [i["name"] for i in body["items"]] == ["milk"]
    assert len(fake_db.rows) == 1


def test_post_discord_fails_first(client, discord, fake_db):
    discord.fail_post_after = 0
    body = assert_error(add(client, "milk"), 502, "discord_unavailable")
    assert body["items"] == []
    assert fake_db.rows == {}


def test_post_insert_fails_deletes_discord_message(client, discord, fake_db):
    fake_db.fail_insert = True
    assert_error(add(client, "milk"), 500, "internal")
    assert discord.deleted == [discord.posted[0][0]]


# -- GET /api/items ----------------------------------------------------------


def test_list_sorted_by_category_order_then_created(client, fake_db):
    add(client, "bread")      # Other (stand-in) / Bakery (real)
    add(client, "milk")       # Dairy
    add(client, "oat milk")   # Dairy
    items = client.get("/api/items").json()["items"]
    order = {c: i for i, c in enumerate(CATEGORIES)}
    keys = [(order[i["category"]], i["created_at"]) for i in items]
    assert keys == sorted(keys)
    dairy = [i["name"] for i in items if i["category"] == "Dairy"]
    assert dairy[:2] == ["milk", "oat milk"]


def test_list_etag_and_304(client):
    add(client, "milk")
    r1 = client.get("/api/items")
    assert r1.status_code == 200
    etag = r1.headers["ETag"]
    assert etag.startswith('"') and etag.endswith('"')

    r2 = client.get("/api/items", headers={"If-None-Match": etag})
    assert r2.status_code == 304
    assert r2.content == b""
    assert r2.headers["ETag"] == etag

    assert client.get("/api/items", headers={"If-None-Match": f'"other", W/{etag}'}).status_code == 304

    add(client, "eggs")
    r3 = client.get("/api/items", headers={"If-None-Match": etag})
    assert r3.status_code == 200
    assert r3.headers["ETag"] != etag
    assert len(r3.json()["items"]) == 2


def test_list_etag_changes_on_category_patch(client):
    item = add(client, "milk").json()["items"][0]
    etag = client.get("/api/items").headers["ETag"]
    client.patch(f"/api/items/{item['id']}", json={"category": "Frozen"})
    assert client.get("/api/items", headers={"If-None-Match": etag}).status_code == 200


def test_list_empty(client):
    r = client.get("/api/items")
    assert r.json() == {"items": []}


# -- GET /api/items/{id} -----------------------------------------------------


def test_get_item(client):
    item = add(client, "milk").json()["items"][0]
    r = client.get(f"/api/items/{item['id']}")
    assert r.status_code == 200
    assert r.json() == item


def test_get_item_404(client):
    body = assert_error(client.get("/api/items/42"), 404, "not_found")
    assert body["error"]["message"] == "Item 42 does not exist."


def test_get_item_bad_id(client):
    assert_error(client.get("/api/items/abc"), 422, "validation_error")


# -- PATCH -------------------------------------------------------------------


def test_patch_category(client, discord):
    item = add(client, "milk").json()["items"][0]
    posts_before = len(discord.posted)
    r = client.patch(f"/api/items/{item['id']}", json={"category": "Frozen"})
    assert r.status_code == 200
    assert r.json() == {**item, "category": "Frozen"}
    assert len(discord.posted) == posts_before  # nothing to update in Discord


def test_patch_unknown_category(client):
    item = add(client, "milk").json()["items"][0]
    assert_error(client.patch(f"/api/items/{item['id']}", json={"category": "Candy"}), 422, "validation_error")


def test_patch_only_category_changes(client):
    item = add(client, "milk").json()["items"][0]
    r = client.patch(f"/api/items/{item['id']}", json={"category": "Frozen", "name": "beer", "quantity": 9})
    assert r.status_code == 200
    assert r.json()["name"] == "milk" and r.json()["quantity"] == item["quantity"]


def test_patch_404(client):
    assert_error(client.patch("/api/items/99", json={"category": "Dairy"}), 404, "not_found")


def test_patch_requires_json(client):
    item = add(client, "milk").json()["items"][0]
    r = client.patch(f"/api/items/{item['id']}", content=b'{"category":"Dairy"}',
                     headers={"Content-Type": "text/plain"})
    assert_error(r, 415, "unsupported_media_type")


# -- DELETE ------------------------------------------------------------------


def test_delete_removes_discord_message_then_row(client, discord, fake_db):
    item = add(client, "milk").json()["items"][0]
    r = client.delete(f"/api/items/{item['id']}")
    assert r.status_code == 204
    assert r.content == b""
    assert discord.deleted == [item["discord_message_id"]]
    assert fake_db.rows == {}
    assert_error(client.get(f"/api/items/{item['id']}"), 404, "not_found")


def test_delete_discord_404_counts_as_success(client, discord, fake_db):
    item = add(client, "milk").json()["items"][0]
    discord.existing.clear()  # message already gone
    assert client.delete(f"/api/items/{item['id']}").status_code == 204
    assert fake_db.rows == {}


def test_delete_discord_failure_keeps_item(client, discord, fake_db):
    item = add(client, "milk").json()["items"][0]
    discord.fail_delete_status = 500
    assert_error(client.delete(f"/api/items/{item['id']}"), 502, "discord_unavailable")
    assert item["id"] in fake_db.rows


def test_delete_404(client, discord):
    assert_error(client.delete("/api/items/7"), 404, "not_found")
    assert discord.deleted == []


def test_delete_needs_no_content_type(client):
    item = add(client, "milk").json()["items"][0]
    assert client.delete(f"/api/items/{item['id']}", headers={"Content-Type": "text/plain"}).status_code == 204


def test_no_cors_headers(client):
    r = client.options("/api/items", headers={"Origin": "https://evil.example",
                                               "Access-Control-Request-Method": "DELETE"})
    assert "access-control-allow-origin" not in {k.lower() for k in r.headers}



# -- v2: stores and remembered preferences (§11.5) ---------------------------


def store(client, name):
    r = client.post("/api/stores", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


def test_stores_crud(client):
    assert client.get("/api/stores").json() == {"stores": []}
    costco = store(client, "  Costco  ")
    assert costco == {"id": costco["id"], "name": "Costco", "item_count": 0}
    store(client, "aldi")
    assert [s["name"] for s in client.get("/api/stores").json()["stores"]] == ["aldi", "Costco"]
    r = client.patch(f"/api/stores/{costco['id']}", json={"name": "Costco Wholesale"})
    assert r.status_code == 200 and r.json()["name"] == "Costco Wholesale"
    assert client.delete(f"/api/stores/{costco['id']}").status_code == 204
    assert [s["name"] for s in client.get("/api/stores").json()["stores"]] == ["aldi"]


def test_store_errors(client):
    s = store(client, "Costco")
    assert_error(client.post("/api/stores", json={"name": "COSTCO"}), 409, "conflict")
    assert_error(client.post("/api/stores", json={"name": "   "}), 422, "validation_error")
    assert_error(client.post("/api/stores", json={"name": "x" * 41}), 422, "validation_error")
    assert_error(client.post("/api/stores", json={}), 422, "validation_error")
    assert_error(client.post("/api/stores", content=b'{"name":"A"}'), 415, "unsupported_media_type")
    other = store(client, "Aldi")
    assert_error(client.patch(f"/api/stores/{other['id']}", json={"name": "costco"}), 409, "conflict")
    assert_error(client.patch("/api/stores/999", json={"name": "x"}), 404, "not_found")
    assert_error(client.delete("/api/stores/999"), 404, "not_found")
    assert client.get("/api/stores").json()["stores"][1]["id"] == s["id"]


def test_patch_item_store(client):
    s = store(client, "Costco")
    item = add(client, "milk").json()["items"][0]
    r = client.patch(f"/api/items/{item['id']}", json={"store_id": s["id"]})
    assert r.status_code == 200
    assert r.json()["store"] == {"id": s["id"], "name": "Costco"}
    assert r.json()["category"] == "Dairy"  # unchanged
    r = client.patch(f"/api/items/{item['id']}", json={"store_id": None})
    assert r.json()["store"] is None
    assert client.get("/api/stores").json()["stores"][0]["item_count"] == 0


def test_patch_item_store_and_category_together(client):
    s = store(client, "Costco")
    item = add(client, "gloves").json()["items"][0]
    r = client.patch(f"/api/items/{item['id']}", json={"store_id": s["id"], "category": "Household"})
    assert (r.json()["store"]["name"], r.json()["category"]) == ("Costco", "Household")


def test_patch_item_errors(client):
    item = add(client, "milk").json()["items"][0]
    assert_error(client.patch(f"/api/items/{item['id']}", json={}), 422, "validation_error")
    assert_error(client.patch(f"/api/items/{item['id']}", json={"store_id": 999}), 422, "validation_error")
    assert_error(client.patch(f"/api/items/{item['id']}", json={"store_id": "3"}), 422, "validation_error")
    assert_error(client.patch(f"/api/items/{item['id']}", json={"category": None}), 422, "validation_error")
    assert_error(client.patch("/api/items/999", json={"store_id": None}), 404, "not_found")


def test_manual_choices_are_remembered_for_new_items(client, discord):
    s = store(client, "Costco")
    item = add(client, "Bananas").json()["items"][0]
    assert item["category"] == "Produce" and item["store"] is None
    client.patch(f"/api/items/{item['id']}", json={"store_id": s["id"], "category": "Snacks"})
    client.delete(f"/api/items/{item['id']}")

    again = add(client, "2 banana").json()["items"][0]
    assert (again["store"]["name"], again["category"], again["quantity"]) == ("Costco", "Snacks", 2)
    # Bot posts don't mention stores (§11.1).
    assert discord.posted[-1][1] == "2 banana\n-# added by app via app"
    # A different item is unaffected.
    assert add(client, "apples").json()["items"][0]["store"] is None


def test_remembered_by_is_the_requester(client, fake_db):
    s = store(client, "Costco")
    item = add(client, "milk").json()["items"][0]
    client.patch(f"/api/items/{item['id']}", json={"store_id": s["id"]},
                 headers={"Tailscale-User-Name": "Alex"})
    c = sqlite3.connect(fake_db.path)
    assert c.execute("SELECT updated_by FROM item_preferences").fetchone() == ("Alex",)
    c.close()


def test_store_rename_changes_items_etag(client):
    s = store(client, "Costco")
    item = add(client, "milk").json()["items"][0]
    client.patch(f"/api/items/{item['id']}", json={"store_id": s["id"]})
    etag = client.get("/api/items").headers["ETag"]
    client.patch(f"/api/stores/{s['id']}", json={"name": "Aldi"})
    r = client.get("/api/items", headers={"If-None-Match": etag})
    assert r.status_code == 200
    assert r.json()["items"][0]["store"]["name"] == "Aldi"


def test_deleting_store_moves_items_to_any_store(client):
    s = store(client, "Costco")
    item = add(client, "milk").json()["items"][0]
    client.patch(f"/api/items/{item['id']}", json={"store_id": s["id"]})
    client.delete(f"/api/stores/{s['id']}")
    assert client.get(f"/api/items/{item['id']}").json()["store"] is None
    assert add(client, "milk").json()["items"][0]["store"] is None


def test_request_connection_can_be_closed_on_another_thread(tmp_path, monkeypatch):
    # Regression: FastAPI may finish a yield dependency on another worker
    # thread. sqlite3 then refused to close the connection ("SQLite objects
    # created in a thread can only be used in that same thread"), which was
    # logged as an unhandled error and leaked the connection.
    import threading

    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "g.db"))
    gen = api.get_conn()
    opened = {}
    t = threading.Thread(target=lambda: opened.setdefault("conn", next(gen)))
    t.start()
    t.join()
    gen.close()  # runs the finally: conn.close() on this (different) thread
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened["conn"].execute("SELECT 1")
