"""Bot handlers driven with fake Discord objects and a real in-memory SQLite DB."""

from __future__ import annotations

import discord
import pytest
from conftest import (
    BOT_USER_ID,
    CHANNEL_ID,
    FakeChannel,
    FakeMessage,
    FakeReaction,
    FakeUser,
    _Resp,
    ago,
)

from grocery_sync import bot as botmod
from grocery_sync import db

def items(conn):
    return db.list_items(conn)


# ---- config ---------------------------------------------------------------


def test_config_from_env_defaults():
    cfg = botmod.Config.from_env({"DISCORD_TOKEN": "t", "DISCORD_CHANNEL_ID": "123"})
    assert cfg.channel_id == 123
    assert cfg.database_path == "/data/grocery.db"
    assert cfg.ignore_other_bots is True
    assert cfg.reconcile_max_messages == 1000
    assert cfg.log_level == "INFO"


def test_config_from_env_overrides():
    cfg = botmod.Config.from_env(
        {
            "DISCORD_TOKEN": "t",
            "DISCORD_CHANNEL_ID": "123",
            "DATABASE_PATH": "/tmp/x.db",
            "IGNORE_OTHER_BOTS": "false",
            "RECONCILE_MAX_MESSAGES": "50",
            "LOG_LEVEL": "debug",
        }
    )
    assert (cfg.database_path, cfg.ignore_other_bots, cfg.reconcile_max_messages, cfg.log_level) == (
        "/tmp/x.db",
        False,
        50,
        "DEBUG",
    )


def test_config_requires_token_and_channel():
    with pytest.raises(RuntimeError, match="DISCORD_TOKEN"):
        botmod.Config.from_env({"DISCORD_CHANNEL_ID": "1"})


def test_split_lines():
    assert botmod.split_lines("  milk \n\n  \n- eggs\n") == ["milk", "- eggs"]


def test_bot_uses_spec_intents(client):
    i = client.intents
    assert i.guilds and i.guild_messages and i.message_content and i.guild_reactions


# ---- §4.3 single line -------------------------------------------------------


async def test_single_line_records_item_and_keeps_message(client, conn, channel):
    msg = FakeMessage("milk", channel, author=FakeUser(42, display_name="Sam"))
    await client.on_message(msg)

    [item] = items(conn)
    assert item["name"] == "milk"
    assert item["discord_message_id"] == str(msg.id)
    assert item["added_by"] == "Sam"
    assert msg.reacted() == ["✅"]
    msg.delete.assert_not_awaited()
    assert channel.sent == []


async def test_single_line_unparseable_reacts_question(client, conn, channel, monkeypatch):
    monkeypatch.setattr(botmod, "parse_line", lambda text: None)
    msg = FakeMessage("???", channel)
    await client.on_message(msg)
    assert items(conn) == []
    assert msg.reacted() == ["❓"]


async def test_single_line_sets_category(client, conn, channel, monkeypatch):
    monkeypatch.setattr(botmod, "categorize", lambda name: "Dairy")
    await client.on_message(FakeMessage("milk", channel))
    assert items(conn)[0]["category"] == "Dairy"


# ---- §4.3 multi line --------------------------------------------------------


async def test_multi_line_reposts_each_line_then_deletes_original(client, conn, channel):
    msg = FakeMessage("milk\n\n  eggs \nbread", channel, author=FakeUser(42, display_name="Ana"))
    await client.on_message(msg)

    assert [m.content for m in channel.sent] == [
        "milk\n-# added by Ana",
        "eggs\n-# added by Ana",
        "bread\n-# added by Ana",
    ]
    for m in channel.sent:
        mentions = m.send_kwargs["allowed_mentions"]
        assert not (mentions.everyone or mentions.users or mentions.roles)
    rows = items(conn)
    assert sorted(r["discord_message_id"] for r in rows) == sorted(str(m.id) for m in channel.sent)
    assert {r["added_by"] for r in rows} == {"Ana"}
    msg.delete.assert_awaited_once()
    assert msg.reacted() == []


async def test_multi_line_skips_unparseable_lines(client, conn, channel, monkeypatch):
    real = botmod.parse_line
    monkeypatch.setattr(botmod, "parse_line", lambda t: None if t == "2" else real(t))
    msg = FakeMessage("milk\n2\neggs", channel)
    await client.on_message(msg)
    assert len(channel.sent) == 2
    assert len(items(conn)) == 2


async def test_multi_line_nothing_parses_leaves_original(client, conn, channel, monkeypatch):
    monkeypatch.setattr(botmod, "parse_line", lambda t: None)
    msg = FakeMessage("a\nb", channel)
    await client.on_message(msg)
    assert channel.sent == [] and items(conn) == []
    assert msg.reacted() == ["❓"]
    msg.delete.assert_not_awaited()


async def test_multi_line_post_failure_keeps_created_items_and_original(client, conn, channel):
    channel.fail_send_after = 1
    msg = FakeMessage("milk\neggs\nbread", channel)
    await client.on_message(msg)
    assert len(channel.sent) == 1
    assert len(items(conn)) == 1
    msg.delete.assert_not_awaited()
    assert msg.reacted() == ["⚠️"]


async def test_multi_line_original_delete_failure_warns(client, conn, channel):
    msg = FakeMessage("milk\neggs", channel)
    msg.delete.side_effect = discord.Forbidden(_Resp(403), "no perms")
    await client.on_message(msg)
    assert len(items(conn)) == 2
    assert msg.reacted() == ["⚠️"]


async def test_multi_line_bullets_are_stripped(client, conn, channel):
    await client.on_message(FakeMessage("- milk\n• eggs", channel))
    assert sorted(r["name"] for r in items(conn)) == ["eggs", "milk"]


# ---- §4.2 ignored messages --------------------------------------------------


@pytest.mark.parametrize(
    "make",
    [
        lambda ch: FakeMessage("milk", ch, author=FakeUser(BOT_USER_ID, bot=True)),
        lambda ch: FakeMessage("milk", ch, author=FakeUser(5, bot=True)),
        lambda ch: FakeMessage("milk", ch, webhook_id=77),
        lambda ch: FakeMessage("milk", FakeChannel(222)),  # other channel / thread
        lambda ch: FakeMessage("", ch),  # attachment-only
        lambda ch: FakeMessage("milk", ch, type=discord.MessageType.pins_add),
    ],
    ids=["self", "other-bot", "webhook", "other-channel", "no-text", "system"],
)
async def test_ignored_messages(client, conn, channel, make):
    msg = make(channel)
    await client.on_message(msg)
    assert items(conn) == [] and channel.sent == []
    assert msg.reacted() == []


async def test_other_bots_allowed_when_configured(conn, channel):
    cfg = botmod.Config(token="x", channel_id=CHANNEL_ID, database_path="", ignore_other_bots=False)
    c = botmod.GroceryBot(cfg, conn)
    c._connection.user = FakeUser(BOT_USER_ID, bot=True)
    await c.on_message(FakeMessage("milk", channel, author=FakeUser(5, bot=True)))
    assert len(items(conn)) == 1
    # ...but never its own messages.
    await c.on_message(FakeMessage("eggs", channel, author=FakeUser(BOT_USER_ID, bot=True)))
    assert len(items(conn)) == 1


async def test_same_message_not_handled_twice(client, conn, channel):
    msg = FakeMessage("milk", channel)
    await client.on_message(msg)
    await client.on_message(msg)
    assert len(items(conn)) == 1


# ---- §4.4 deletes -----------------------------------------------------------


def _add(conn, mid, name="milk", backdate=True):
    """Insert an item. By default it is backdated so it predates any startup check."""
    item = db.insert_item(
        conn, name=name, quantity=1, size=None, category="Other",
        discord_message_id=str(mid), added_by="Sam",
    )
    if backdate:
        with conn:
            conn.execute(
                "UPDATE items SET created_at = '2020-01-01T00:00:00.000Z' WHERE id = ?",
                (item["id"],),
            )
    return item


async def test_raw_delete_removes_item(client, conn):
    _add(conn, 10)
    await client.on_raw_message_delete(
        discord.RawMessageDeleteEvent({"id": "10", "channel_id": str(CHANNEL_ID)})
    )
    assert items(conn) == []


async def test_raw_delete_other_channel_ignored(client, conn):
    _add(conn, 10)
    await client.on_raw_message_delete(
        discord.RawMessageDeleteEvent({"id": "10", "channel_id": "222"})
    )
    assert len(items(conn)) == 1


async def test_raw_delete_unknown_is_noop(client, conn):
    _add(conn, 10)
    await client.on_raw_message_delete(
        discord.RawMessageDeleteEvent({"id": "11", "channel_id": str(CHANNEL_ID)})
    )
    assert len(items(conn)) == 1


async def test_bulk_delete_removes_items(client, conn):
    for mid, name in [(10, "a"), (11, "b"), (12, "c")]:
        _add(conn, mid, name)
    await client.on_raw_bulk_message_delete(
        discord.RawBulkMessageDeleteEvent({"ids": ["10", "12", "99"], "channel_id": str(CHANNEL_ID)})
    )
    assert [r["name"] for r in items(conn)] == ["b"]


# ---- §4.5 🗑️ reaction --------------------------------------------------------


def _reaction(message_id, user_id=42, emoji="🗑️", channel_id=CHANNEL_ID, member_bot=False):
    class P:
        pass

    p = P()
    p.channel_id, p.message_id, p.user_id = channel_id, message_id, user_id
    p.emoji = discord.PartialEmoji(name=emoji)
    p.member = FakeUser(user_id, bot=member_bot)
    return p


async def test_trash_reaction_deletes_item_message(client, conn, channel):
    _add(conn, 10)
    await client.on_raw_reaction_add(_reaction(10))
    assert channel.deleted_partials == [10]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"emoji": "👍"},
        {"user_id": BOT_USER_ID},
        {"member_bot": True},
        {"channel_id": 222},
    ],
    ids=["other-emoji", "self", "bot", "other-channel"],
)
async def test_trash_reaction_ignored(client, conn, channel, kwargs):
    _add(conn, 10)
    await client.on_raw_reaction_add(_reaction(10, **kwargs))
    assert channel.deleted_partials == []


async def test_trash_reaction_on_non_item_ignored(client, conn, channel):
    await client.on_raw_reaction_add(_reaction(10))
    assert channel.deleted_partials == []


# ---- §4.7 startup check -----------------------------------------------------


async def test_reconcile_removes_missed_deletes_and_adds_missed_messages(client, conn, channel):
    kept = FakeMessage("kept", channel, reactions=[FakeReaction("✅")], created_at=ago(hours=2))
    gone_id = discord.utils.time_snowflake(ago(hours=1))  # deleted while offline
    _add(conn, kept.id, "kept")
    _add(conn, gone_id, "gone")
    new_single = FakeMessage("butter", channel, created_at=ago(minutes=5))
    new_multi = FakeMessage("jam\ntea", channel, created_at=ago(minutes=3))
    asked = FakeMessage("???", channel, reactions=[FakeReaction("❓")], created_at=ago(minutes=2))
    others_check = FakeMessage("x", channel, reactions=[FakeReaction("✅", me=False)], created_at=ago(minutes=1))
    channel.history_messages = [others_check, asked, new_multi, new_single, kept]  # newest first

    await client.reconcile(channel)

    names = sorted(r["name"] for r in items(conn))
    assert names == ["butter", "jam", "kept", "tea", "x"]
    assert new_single.reacted() == ["✅"]
    new_multi.delete.assert_awaited_once()
    assert asked.reacted() == []


async def test_reconcile_keeps_item_of_oldest_message(client, conn, channel):
    # Regression: the item's created_at is later than its message's time.
    msg = FakeMessage("milk", channel, reactions=[FakeReaction("✅")], created_at=ago(seconds=1))
    _add(conn, msg.id, "milk")
    channel.history_messages = [msg]
    await client.reconcile(channel)
    assert len(items(conn)) == 1


async def test_reconcile_skips_messages_with_existing_items(client, conn, channel):
    msg = FakeMessage("milk", channel)  # recorded, but ✅ never landed
    _add(conn, msg.id, "milk")
    channel.history_messages = [msg]
    await client.reconcile(channel)
    assert len(items(conn)) == 1
    assert msg.reacted() == ["✅"]


async def test_reconcile_skips_bot_and_warned_messages(client, conn, channel):
    own = FakeMessage("eggs\n-# added by Sam", channel, author=FakeUser(BOT_USER_ID, bot=True))
    warned = FakeMessage("a\nb", channel, reactions=[FakeReaction("⚠️")])
    channel.history_messages = [warned, own]
    await client.reconcile(channel)
    assert items(conn) == [] and channel.sent == []


async def test_reconcile_truncated_history_keeps_older_items(client, conn, channel):
    # Message limit reached before the oldest item's message: older items are kept.
    client.config = botmod.Config(token="x", channel_id=CHANNEL_ID, database_path="", reconcile_max_messages=2)
    _add(conn, discord.utils.time_snowflake(ago(days=10)), "old")
    m1 = FakeMessage("a", channel, reactions=[FakeReaction("✅")], created_at=ago(minutes=2))
    m2 = FakeMessage("b", channel, reactions=[FakeReaction("✅")], created_at=ago(minutes=1))
    channel.history_messages = [m2, m1, FakeMessage("c", channel, created_at=ago(days=1))]
    await client.reconcile(channel)
    assert [r["name"] for r in items(conn)] == ["old"]


async def test_reconcile_stops_at_oldest_item(client, conn, channel):
    item_msg_id = discord.utils.time_snowflake(ago(days=1))  # deleted while offline
    _add(conn, item_msg_id, "milk")
    very_old = FakeMessage("ancient", channel, created_at=ago(days=30))
    channel.history_messages = [very_old]
    await client.reconcile(channel)
    # Older than every item: not re-added; the missing item is removed.
    assert items(conn) == []
    assert very_old.reacted() == []


async def test_reconcile_skips_items_added_during_scan(client, conn, channel, monkeypatch):
    # An item recorded after the check started (e.g. by the API) isn't judged.
    real_list = db.list_items

    def list_after_api_insert(c):
        _add(c, discord.utils.time_snowflake(ago(seconds=0)), "from-app", backdate=False)
        return real_list(c)

    monkeypatch.setattr(botmod.db, "list_items", list_after_api_insert)
    await client.reconcile(channel)
    assert [r["name"] for r in real_list(conn)] == ["from-app"]


async def test_on_ready_reconciles_once(client, channel, monkeypatch):
    calls = []

    async def fake(ch):
        calls.append(ch)

    monkeypatch.setattr(client, "reconcile", fake)
    await client.on_ready()
    await client.on_ready()
    assert calls == [channel]
