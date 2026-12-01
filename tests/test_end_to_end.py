"""End-to-end: the real bot and the real API sharing one SQLite file (SPEC.md §9).

Nothing in grocery_sync is mocked. Only Discord is faked, by ``FakeDiscord``:

* the API's REST calls (``grocery_sync.discord_rest``) reach it through an
  ``httpx.MockTransport``, so the real HTTP client code runs;
* the bot sees it as its channel (send, history, delete, reactions), and it
  delivers gateway events (message create, delete, bulk delete, reaction
  add) to the bot's real handlers, including events for the bot's own posts.

The bot and the API each open their own connection to the same database
file, as the two containers do on the shared volume.

Acceptance criteria 9 and 10 (Docker and Tailscale on a real host) are out of
reach here; see tests/test_docker.py for the image smoke test.
"""

from __future__ import annotations

import itertools
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import SimpleNamespace

import discord
import httpx
import pytest
from fastapi.testclient import TestClient

from grocery_sync import api, db, discord_rest
from grocery_sync import bot as botmod
from grocery_sync.parser import format_line

CHANNEL_ID = 1300000000000000001
BOT_USER_ID = 1300000000000000002
TOKEN = "test-token"

ALICE = SimpleNamespace(id=1300000000000000010, display_name="Alice", name="alice", bot=False)
BOB = SimpleNamespace(id=1300000000000000011, display_name="Bob", name="bob", bot=False)
BOT_USER = SimpleNamespace(id=BOT_USER_ID, display_name="grocery-sync", name="grocery-sync", bot=True)


# --------------------------------------------------------------------------
# Fake Discord
# --------------------------------------------------------------------------


@dataclass
class Reaction:
    emoji: str
    me: bool


@dataclass
class Message:
    discord: FakeDiscord
    id: int
    content: str
    author: SimpleNamespace
    channel: FakeChannel
    reactions: list[Reaction] = field(default_factory=list)
    type: discord.MessageType = discord.MessageType.default
    webhook_id: int | None = None

    async def add_reaction(self, emoji: str) -> None:
        self.reactions.append(Reaction(emoji, me=True))

    async def delete(self) -> None:
        self.discord.delete(self.id)

    def bot_reactions(self) -> list[str]:
        return [r.emoji for r in self.reactions if r.me]


class FakeChannel:
    """What the bot holds as its channel object."""

    def __init__(self, discord_: FakeDiscord) -> None:
        self.id = CHANNEL_ID
        self.discord = discord_

    async def send(self, content: str, **kwargs) -> Message:
        assert kwargs.get("allowed_mentions") is not None, "bot posts must disable mentions (§4.1)"
        return self.discord.post(content, BOT_USER)

    async def history(self, limit: int, oldest_first: bool = False):
        msgs = sorted(self.discord.messages.values(), key=lambda m: m.id, reverse=not oldest_first)
        for m in msgs[:limit]:
            yield m

    def get_partial_message(self, message_id: int):
        discord_ = self.discord

        class Partial:
            async def delete(self) -> None:
                if message_id not in discord_.messages:
                    raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "gone")
                discord_.delete(message_id)

        return Partial()


class FakeDiscord:
    def __init__(self) -> None:
        self.messages: dict[int, Message] = {}
        self.channel = FakeChannel(self)
        self.events: list[tuple] = []
        self.online = True  # False: the bot is down, gateway events are lost
        self.rest_down = False  # True: the API can't reach Discord
        self._ids = itertools.count(1)

    # -- core ----------------------------------------------------------------

    def _snowflake(self) -> int:
        # Real-looking snowflakes: time-ordered and above 2**53.
        now = datetime.now(timezone.utc)
        return discord.utils.time_snowflake(now) + next(self._ids)

    def _emit(self, *event) -> None:
        if self.online:
            self.events.append(event)

    def post(self, content: str, author: SimpleNamespace) -> Message:
        msg = Message(self, self._snowflake(), content, author, self.channel)
        self.messages[msg.id] = msg
        self._emit("message", msg)
        return msg

    def delete(self, message_id: int) -> None:
        del self.messages[message_id]
        self._emit("delete", message_id)

    def bulk_delete(self, message_ids: list[int]) -> None:
        for mid in message_ids:
            del self.messages[mid]
        self._emit("bulk_delete", list(message_ids))

    def react(self, message_id: int, emoji: str, user: SimpleNamespace) -> None:
        self.messages[message_id].reactions.append(Reaction(emoji, me=False))
        self._emit("reaction", message_id, emoji, user)

    async def deliver(self, bot: botmod.GroceryBot) -> None:
        """Hand every pending gateway event to the bot, including ones its handlers cause."""
        while self.events:
            kind, *args = self.events.pop(0)
            if kind == "message":
                await bot.on_message(args[0])
            elif kind == "delete":
                await bot.on_raw_message_delete(
                    SimpleNamespace(channel_id=CHANNEL_ID, message_id=args[0])
                )
            elif kind == "bulk_delete":
                await bot.on_raw_bulk_message_delete(
                    SimpleNamespace(channel_id=CHANNEL_ID, message_ids=set(args[0]))
                )
            elif kind == "reaction":
                mid, emoji, user = args
                await bot.on_raw_reaction_add(
                    SimpleNamespace(
                        channel_id=CHANNEL_ID, message_id=mid, emoji=emoji,
                        user_id=user.id, member=user,
                    )
                )

    # -- Discord REST, as the API calls it -----------------------------------

    def rest(self, request: httpx.Request) -> httpx.Response:
        if self.rest_down:
            raise httpx.ConnectError("Discord is down", request=request)
        assert request.headers["Authorization"] == f"Bot {TOKEN}"
        path = request.url.path
        if request.method == "POST" and path == f"/api/v10/channels/{CHANNEL_ID}/messages":
            body = json.loads(request.content)
            assert body["allowed_mentions"] == {"parse": []}
            msg = self.post(body["content"], BOT_USER)
            return httpx.Response(200, json={"id": str(msg.id), "content": msg.content})
        m = re.fullmatch(rf"/api/v10/channels/{CHANNEL_ID}/messages/(\d+)", path)
        if request.method == "DELETE" and m:
            mid = int(m.group(1))
            if mid not in self.messages:
                return httpx.Response(404, json={"message": "Unknown Message", "code": 10008})
            self.delete(mid)
            return httpx.Response(204)
        return httpx.Response(404, json={"message": "404: Not Found"})

    # -- helpers for assertions ----------------------------------------------

    def bot_posts(self) -> list[Message]:
        return [m for m in self.messages.values() if m.author.id == BOT_USER_ID]


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------


@pytest.fixture
def fake_discord() -> FakeDiscord:
    return FakeDiscord()


@pytest.fixture
def db_path(tmp_path, monkeypatch) -> str:
    path = str(tmp_path / "data" / "grocery.db")
    monkeypatch.setenv("DATABASE_PATH", path)
    monkeypatch.setenv("DISCORD_TOKEN", TOKEN)
    monkeypatch.setenv("DISCORD_CHANNEL_ID", str(CHANNEL_ID))
    return path


@pytest.fixture
def app_client(db_path, fake_discord, monkeypatch):
    client = discord_rest.DiscordClient(
        TOKEN, str(CHANNEL_ID), transport=httpx.MockTransport(fake_discord.rest), sleep=lambda s: None
    )
    monkeypatch.setattr(discord_rest, "_default", client)
    with TestClient(api.app, headers={"Tailscale-User-Name": "Sam"}) as c:
        yield c
    client.close()


def start_bot(db_path: str, fake_discord: FakeDiscord) -> botmod.GroceryBot:
    """Build the bot the way main() does, with its own connection to the shared file."""
    config = botmod.Config.from_env()
    assert config.database_path == db_path
    conn = db.connect(config.database_path)
    db.init_schema(conn)
    bot = botmod.GroceryBot(config, conn)
    bot._connection.user = BOT_USER  # what bot.user returns once logged in
    bot.get_channel = lambda cid: fake_discord.channel if cid == CHANNEL_ID else None
    return bot


@pytest.fixture
async def bot(db_path, fake_discord, app_client):
    b = start_bot(db_path, fake_discord)
    await b.on_ready()  # startup check on an empty channel
    yield b
    b.conn.close()


def items(app_client) -> list[dict]:
    r = app_client.get("/api/items")
    assert r.status_code == 200
    return r.json()["items"]


def by_name(app_client) -> dict[str, dict]:
    return {it["name"]: it for it in items(app_client)}


# --------------------------------------------------------------------------
# Tests, numbered by SPEC.md §9 acceptance criterion
# --------------------------------------------------------------------------


async def test_2_single_line_message_creates_item_and_stays(bot, fake_discord, app_client):
    msg = fake_discord.post("2 2% milk 1 gal", ALICE)
    await fake_discord.deliver(bot)

    assert msg.id in fake_discord.messages, "single-line message stays in the channel"
    assert msg.bot_reactions() == ["✅"]
    [item] = items(app_client)
    assert item["name"] == "2% milk"
    assert item["quantity"] == 2
    assert item["size"] == "1 gal"
    assert item["category"] == "Dairy"
    assert item["added_by"] == "Alice"
    assert item["discord_message_id"] == str(msg.id)
    assert isinstance(item["discord_message_id"], str)


async def test_unparseable_message_gets_question_mark(bot, fake_discord, app_client):
    msg = fake_discord.post("2", ALICE)
    await fake_discord.deliver(bot)
    assert msg.bot_reactions() == ["❓"]
    assert items(app_client) == []


async def test_3_multi_line_message_is_replaced_by_bot_posts(bot, fake_discord, app_client):
    original = fake_discord.post("- bananas\n\n3 7up 2L\n500g ground beef", BOB)
    await fake_discord.deliver(bot)

    assert original.id not in fake_discord.messages, "multi-line original is deleted"
    posts = sorted(fake_discord.bot_posts(), key=lambda m: m.id)
    assert [p.content for p in posts] == [
        "bananas\n-# added by Bob",
        "3 2 L 7up\n-# added by Bob",
        "500 g ground beef\n-# added by Bob",
    ]
    got = by_name(app_client)
    assert set(got) == {"bananas", "7up", "ground beef"}
    assert {it["discord_message_id"] for it in got.values()} == {str(p.id) for p in posts}
    assert all(it["added_by"] == "Bob" for it in got.values())
    assert got["7up"]["quantity"] == 3 and got["7up"]["size"] == "2 L"
    # The bot saw its own three posts and created nothing extra from them.
    assert len(items(app_client)) == 3


async def test_4_deleting_in_discord_removes_items(bot, fake_discord, app_client):
    single = fake_discord.post("milk", ALICE)
    fake_discord.post("bread\neggs\ncoke\nchips", BOB)
    await fake_discord.deliver(bot)
    assert len(items(app_client)) == 5
    etag = app_client.get("/api/items").headers["ETag"]

    # By hand: the author deletes their own single-line message.
    fake_discord.delete(single.id)
    await fake_discord.deliver(bot)
    assert "milk" not in by_name(app_client)

    # The app's next poll sees the change.
    r = app_client.get("/api/items", headers={"If-None-Match": etag})
    assert r.status_code == 200

    # By 🗑️: a member reacts to a bot post, which they can't delete themselves.
    bread = next(p for p in fake_discord.bot_posts() if p.content.startswith("bread"))
    fake_discord.react(bread.id, "🗑️", ALICE)
    await fake_discord.deliver(bot)
    assert bread.id not in fake_discord.messages
    assert "bread" not in by_name(app_client)

    # In a bulk purge.
    rest = [p.id for p in fake_discord.bot_posts()]
    fake_discord.bulk_delete(rest)
    await fake_discord.deliver(bot)
    assert items(app_client) == []


async def test_trash_reaction_from_a_bot_is_ignored(bot, fake_discord, app_client):
    fake_discord.post("milk\neggs", ALICE)
    await fake_discord.deliver(bot)
    post = fake_discord.bot_posts()[0]
    other_bot = SimpleNamespace(id=1300000000000000099, display_name="x", name="x", bot=True)
    fake_discord.react(post.id, "🗑️", other_bot)
    await fake_discord.deliver(bot)
    assert post.id in fake_discord.messages
    assert len(items(app_client)) == 2


async def test_trash_reaction_on_a_message_with_no_item_is_ignored(bot, fake_discord, app_client):
    chatter = fake_discord.post("2", ALICE)  # ❓: no item
    await fake_discord.deliver(bot)
    fake_discord.react(chatter.id, "🗑️", BOB)
    await fake_discord.deliver(bot)
    assert chatter.id in fake_discord.messages


async def test_5_deleting_in_the_app_removes_the_discord_message(bot, fake_discord, app_client):
    fake_discord.post("milk", ALICE)
    await fake_discord.deliver(bot)
    [item] = items(app_client)

    r = app_client.delete(f"/api/items/{item['id']}")
    assert r.status_code == 204
    assert int(item["discord_message_id"]) not in fake_discord.messages
    # The bot then gets the delete event for that message: a no-op.
    await fake_discord.deliver(bot)
    assert items(app_client) == []
    assert app_client.get(f"/api/items/{item['id']}").status_code == 404


async def test_5_app_delete_keeps_item_when_discord_is_unreachable(bot, fake_discord, app_client):
    fake_discord.post("milk", ALICE)
    await fake_discord.deliver(bot)
    [item] = items(app_client)

    fake_discord.rest_down = True
    r = app_client.delete(f"/api/items/{item['id']}")
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "discord_unavailable"
    assert items(app_client) == [item]
    assert int(item["discord_message_id"]) in fake_discord.messages


async def test_5_app_delete_of_already_gone_message_succeeds(bot, fake_discord, app_client):
    fake_discord.post("milk", ALICE)
    await fake_discord.deliver(bot)
    [item] = items(app_client)
    fake_discord.online = False  # the delete event is lost, so the item lingers
    fake_discord.delete(int(item["discord_message_id"]))
    fake_discord.online = True

    assert app_client.delete(f"/api/items/{item['id']}").status_code == 204
    assert items(app_client) == []


async def test_6_app_add_posts_once_and_bot_does_not_duplicate(bot, fake_discord, app_client):
    r = app_client.post("/api/items", json={"text": "2 milk 1 gal\n\neggs\n2"})
    assert r.status_code == 201
    body = r.json()
    assert [it["name"] for it in body["items"]] == ["milk", "eggs"]
    assert body["skipped"] == ["2"]

    posts = sorted(fake_discord.bot_posts(), key=lambda m: m.id)
    assert [p.content for p in posts] == [
        "2 1 gal milk\n-# added by Sam via app",
        "eggs\n-# added by Sam via app",
    ]
    assert [it["discord_message_id"] for it in body["items"]] == [str(p.id) for p in posts]
    assert all(it["added_by"] == "Sam" for it in body["items"])

    await fake_discord.deliver(bot)  # the bot sees its own posts
    assert len(items(app_client)) == 2
    assert all(p.bot_reactions() == [] for p in posts)


async def test_6_bot_ignores_its_own_posts_even_when_other_bots_are_allowed(
    db_path, fake_discord, app_client, monkeypatch
):
    # §4.2: the self-ignore rule is what prevents echo loops, independently of
    # IGNORE_OTHER_BOTS (which would otherwise also hide the bot's own posts).
    monkeypatch.setenv("IGNORE_OTHER_BOTS", "false")
    bot = start_bot(db_path, fake_discord)
    assert bot.config.ignore_other_bots is False
    await bot.on_ready()

    app_client.post("/api/items", json={"text": "milk"})
    fake_discord.post("eggs\nbread", ALICE)  # the bot's reposts come back to it too
    await fake_discord.deliver(bot)
    assert sorted(by_name(app_client)) == ["bread", "eggs", "milk"]
    assert len(fake_discord.bot_posts()) == 3
    bot.conn.close()


async def test_6_app_add_partial_failure_returns_created_items(bot, fake_discord, app_client):
    calls = 0
    real = fake_discord.rest

    def flaky(request):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise httpx.ConnectError("blip", request=request)
        return real(request)

    discord_rest._default._http._transport = httpx.MockTransport(flaky)
    r = app_client.post("/api/items", json={"text": "milk\neggs\nbread"})
    assert r.status_code == 502
    body = r.json()
    assert body["error"]["code"] == "discord_unavailable"
    assert [it["name"] for it in body["items"]] == ["milk"]
    assert [it["name"] for it in items(app_client)] == ["milk"]


async def test_app_undo_re_adds_the_same_item(bot, fake_discord, app_client):
    # SPEC §6: Undo sends format_line(item) back to POST /api/items.
    fake_discord.post("pack of gum 2", ALICE)
    await fake_discord.deliver(bot)
    [item] = items(app_client)
    assert (item["name"], item["quantity"], item["size"]) == ("pack of gum", 2, None)

    assert app_client.delete(f"/api/items/{item['id']}").status_code == 204
    r = app_client.post("/api/items", json={"text": format_line(item)})
    assert r.status_code == 201
    [again] = r.json()["items"]
    assert (again["name"], again["quantity"], again["size"]) == ("pack of gum", 2, None)
    assert again["id"] != item["id"]


async def test_app_category_change_and_ordering(bot, fake_discord, app_client):
    fake_discord.post("chips\napples\nmystery box", ALICE)
    await fake_discord.deliver(bot)
    assert [it["category"] for it in items(app_client)] == ["Produce", "Snacks", "Other"]

    box = by_name(app_client)["mystery box"]
    r = app_client.patch(f"/api/items/{box['id']}", json={"category": "Household"})
    assert r.status_code == 200 and r.json()["category"] == "Household"
    assert [it["name"] for it in items(app_client)] == ["apples", "chips", "mystery box"]
    # Category isn't shown in Discord, so nothing was posted or edited.
    assert len(fake_discord.bot_posts()) == 3


def test_7_number_like_tokens_stay_in_the_name(app_client, fake_discord):
    r = app_client.post("/api/items", json={"text": "2% milk\n7up\n2024 calendar"})
    assert r.status_code == 201
    assert [it["name"] for it in r.json()["items"]] == ["2% milk", "7up", "2024 calendar"]
    assert all(it["quantity"] == 1 for it in r.json()["items"])


async def test_8_restart_catches_up_on_missed_adds_and_deletes(db_path, fake_discord, app_client):
    bot = start_bot(db_path, fake_discord)
    await bot.on_ready()
    kept = fake_discord.post("milk", ALICE)
    doomed = fake_discord.post("eggs", ALICE)
    fake_discord.post("bread\ncheese", BOB)
    app_client.post("/api/items", json={"text": "coffee"})
    await fake_discord.deliver(bot)
    assert len(items(app_client)) == 5
    bot.conn.close()

    # Bot goes down. Meanwhile: a delete, a single-line add, a multi-line add,
    # and an add from the app (whose bot post the bot must not turn into an item).
    fake_discord.online = False
    fake_discord.delete(doomed.id)
    late_single = fake_discord.post("3 lb chicken thighs", BOB)
    late_multi = fake_discord.post("butter\njam", ALICE)
    app_client.post("/api/items", json={"text": "tea"})
    fake_discord.online = True

    bot = start_bot(db_path, fake_discord)
    await bot.on_ready()
    await fake_discord.deliver(bot)

    names = set(by_name(app_client))
    assert names == {"milk", "bread", "cheese", "coffee", "chicken thighs", "butter", "jam", "tea"}
    assert late_single.bot_reactions() == ["✅"]
    assert late_multi.id not in fake_discord.messages
    assert kept.bot_reactions() == ["✅"]

    # A second restart changes nothing: every message is marked as handled.
    before = items(app_client)
    bot.conn.close()
    bot = start_bot(db_path, fake_discord)
    await bot.on_ready()
    await fake_discord.deliver(bot)
    assert items(app_client) == before
    bot.conn.close()


def test_health_and_identity(app_client):
    assert app_client.get("/api/health").json() == {"status": "ok", "db": "ok"}
    assert app_client.get("/api/me").json() == {"name": "Sam", "source": "tailscale"}
    r = app_client.get("/api/me", headers={"Tailscale-User-Name": "", "X-Display-Name": "Kitchen"})
    assert r.json() == {"name": "Kitchen", "source": "header"}


def test_web_app_is_served_from_the_same_origin(app_client):
    r = app_client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    for path in ("/app.js", "/sw.js", "/manifest.webmanifest", "/lib/format.js", "/lib/parse.js"):
        assert app_client.get(path).status_code == 200, path


def test_web_app_is_revalidated_on_every_load(app_client):
    # Without Cache-Control, browsers guess a freshness lifetime and an
    # installed app can run old JavaScript for days after a deploy.
    for path in ("/", "/app.js", "/sw.js", "/lib/api.js", "/manifest.webmanifest"):
        r = app_client.get(path)
        assert r.headers["cache-control"] == "no-cache", path
        etag = r.headers["etag"]
        again = app_client.get(path, headers={"If-None-Match": etag})
        assert again.status_code == 304, path  # unchanged: cheap revalidation
    # API responses keep their own headers.
    assert app_client.get("/api/items").headers["cache-control"] == "no-cache"
    assert "cache-control" not in app_client.get("/api/health").headers


# --------------------------------------------------------------------------
# v2: stores and remembered preferences (SPEC §11.8)
# --------------------------------------------------------------------------


async def test_v2_2_choice_made_in_app_applies_to_discord_adds(bot, fake_discord, app_client):
    costco = app_client.post("/api/stores", json={"name": "Costco"}).json()
    fake_discord.post("Bananas", ALICE)
    await fake_discord.deliver(bot)
    [item] = items(app_client)
    assert (item["category"], item["store"]) == ("Produce", None)

    r = app_client.patch(f"/api/items/{item['id']}", json={"store_id": costco["id"], "category": "Snacks"})
    assert r.status_code == 200
    assert app_client.delete(f"/api/items/{item['id']}").status_code == 204
    await fake_discord.deliver(bot)

    # Added again in Discord, different form of the name, by someone else.
    fake_discord.post("3 banana", BOB)
    await fake_discord.deliver(bot)
    [again] = items(app_client)
    assert (again["name"], again["quantity"]) == ("banana", 3)
    assert (again["store"]["name"], again["category"]) == ("Costco", "Snacks")
    # Discord shows nothing about stores (§11.1).
    assert fake_discord.messages[int(again["discord_message_id"])].content == "3 banana"


async def test_v2_3_corrected_category_is_remembered_only_for_that_item(bot, fake_discord, app_client):
    fake_discord.post("Gloves", ALICE)
    await fake_discord.deliver(bot)
    [gloves] = items(app_client)
    assert gloves["category"] == "Other"
    app_client.patch(f"/api/items/{gloves['id']}", json={"category": "Household"})

    fake_discord.post("gloves\nmop", BOB)
    await fake_discord.deliver(bot)
    got = {(it["name"], it["id"] == gloves["id"]): it["category"] for it in items(app_client)}
    assert got[("gloves", False)] == "Household"
    assert got[("mop", False)] == "Other"  # categorize() as before


async def test_v2_5_bot_and_api_start_together_on_a_v1_database(tmp_path, monkeypatch, fake_discord):
    import sqlite3 as _sqlite3
    import threading

    path = str(tmp_path / "data" / "grocery.db")
    (tmp_path / "data").mkdir()
    c = _sqlite3.connect(path)
    c.executescript(db.SCHEMA)  # exactly the v1 schema, user_version 0
    c.execute("INSERT INTO items (name, quantity, category, discord_message_id, added_by) "
              "VALUES ('milk', 2, 'Dairy', '1300000000000000500', 'Sam')")
    c.commit()
    c.close()
    monkeypatch.setenv("DATABASE_PATH", path)
    monkeypatch.setenv("DISCORD_TOKEN", TOKEN)
    monkeypatch.setenv("DISCORD_CHANNEL_ID", str(CHANNEL_ID))

    errors = []
    barrier = threading.Barrier(2, timeout=10)  # fail, don't hang

    def start_api():
        try:
            barrier.wait()
            with TestClient(api.app):
                pass
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    def start_bot_db():
        try:
            barrier.wait()
            conn = db.connect(path)
            db.init_schema(conn)  # what bot.main() does
            conn.close()
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=start_api), threading.Thread(target=start_bot_db)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []

    conn = db.connect(path)
    assert db.schema_version(conn) == 2
    [milk] = db.list_items(conn)
    assert (milk["name"], milk["quantity"], milk["store"]) == ("milk", 2, None)
    conn.close()
