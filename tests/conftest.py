"""Fake Discord objects and fixtures for the bot tests (tests/test_bot.py)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import count
from unittest.mock import AsyncMock

import discord
import pytest

from grocery_sync import bot as botmod
from grocery_sync import db

CHANNEL_ID = 111
BOT_USER_ID = 999
_seq = count()


@dataclass
class FakeUser:
    id: int
    display_name: str = "Sam"
    name: str = "sam"
    bot: bool = False


@dataclass
class FakeReaction:
    emoji: str
    me: bool = True


class FakeChannel:
    def __init__(self, channel_id: int = CHANNEL_ID) -> None:
        self.id = channel_id
        self.sent: list[FakeMessage] = []
        self.history_messages: list[FakeMessage] = []  # newest first
        self.fail_send_after: int | None = None
        self.deleted_partials: list[int] = []

    async def send(self, content: str, **kwargs) -> FakeMessage:
        if self.fail_send_after is not None and len(self.sent) >= self.fail_send_after:
            raise discord.HTTPException(_Resp(500), "boom")
        msg = FakeMessage(content=content, channel=self, author=FakeUser(BOT_USER_ID, bot=True))
        msg.send_kwargs = kwargs
        self.sent.append(msg)
        return msg

    async def history(self, limit: int, oldest_first: bool = False):
        for m in self.history_messages[:limit]:
            yield m

    def get_partial_message(self, message_id: int):
        channel = self

        class _Partial:
            async def delete(self_inner):
                channel.deleted_partials.append(message_id)

        return _Partial()


class _Resp:
    def __init__(self, status: int) -> None:
        self.status = status
        self.reason = "error"


@dataclass
class FakeMessage:
    content: str
    channel: FakeChannel
    author: FakeUser = field(default_factory=lambda: FakeUser(42))
    id: int | None = None  # defaults to a snowflake for created_at, like Discord
    type: discord.MessageType = discord.MessageType.default
    webhook_id: int | None = None
    reactions: list[FakeReaction] = field(default_factory=list)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    send_kwargs: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.id is None:
            self.id = discord.utils.time_snowflake(self.created_at) + next(_seq) % 4096
        self.add_reaction = AsyncMock()
        self.delete = AsyncMock()

    def reacted(self) -> list[str]:
        return [c.args[0] for c in self.add_reaction.await_args_list]


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    db.init_schema(c)
    yield c
    c.close()


@pytest.fixture
def channel():
    return FakeChannel()


@pytest.fixture
def config():
    return botmod.Config(token="x", channel_id=CHANNEL_ID, database_path=":memory:")


@pytest.fixture
def client(config, conn, channel):
    c = botmod.GroceryBot(config, conn)
    c._connection.user = FakeUser(BOT_USER_ID, bot=True)  # what self.user returns
    c.get_channel = lambda cid: channel if cid == CHANNEL_ID else None
    return c


def ago(**kw) -> datetime:
    return datetime.now(timezone.utc) - timedelta(**kw)
