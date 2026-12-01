"""Discord bot for grocery-sync (SPEC.md §4).

Watches one channel, turns people's messages into items, and removes items
when their messages are deleted. All SQL goes through ``grocery_sync.db``.

Run with ``python -m grocery_sync.bot`` (SPEC.md §7).
"""

from __future__ import annotations

import logging
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone

import discord

from grocery_sync import db
from grocery_sync.categorize import categorize

from grocery_sync.parser import format_line, parse_line

log = logging.getLogger("grocery_sync.bot")

OK = "✅"
UNPARSED = "❓"
WARNING = "⚠️"
TRASH = ("🗑️", "🗑")  # with and without the emoji variation selector

# Bot reactions that mark a message as already handled (§4.7). ⚠️ is included
# so a multi-line original whose lines were already reposted isn't reposted
# again on every restart (see README).
HANDLED_MARKERS = {OK, UNPARSED, WARNING}

# Message types a person can type; everything else is a system message (§4.2).
_USER_MESSAGE_TYPES = {discord.MessageType.default, discord.MessageType.reply}

NO_MENTIONS = discord.AllowedMentions.none()


@dataclass(frozen=True)
class Config:
    token: str
    channel_id: int
    database_path: str
    ignore_other_bots: bool = True
    reconcile_max_messages: int = 1000
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        env = dict(os.environ if env is None else env)
        missing = [k for k in ("DISCORD_TOKEN", "DISCORD_CHANNEL_ID") if not env.get(k)]
        if missing:
            raise RuntimeError(f"missing required environment variables: {', '.join(missing)}")
        return cls(
            token=env["DISCORD_TOKEN"],
            channel_id=int(env["DISCORD_CHANNEL_ID"]),
            database_path=env.get("DATABASE_PATH") or db.DEFAULT_DATABASE_PATH,
            ignore_other_bots=env.get("IGNORE_OTHER_BOTS", "true").strip().lower()
            not in ("false", "0", "no", "off"),
            reconcile_max_messages=int(env.get("RECONCILE_MAX_MESSAGES") or 1000),
            log_level=(env.get("LOG_LEVEL") or "INFO").upper(),
        )


def split_lines(content: str) -> list[str]:
    """Split on newlines, trim each line, and drop blank ones (§4.3)."""
    return [line.strip() for line in content.split("\n") if line.strip()]


def display_name(author: discord.abc.User) -> str:
    """The member's server display name, clipped to the 64-char column limit."""
    name = (getattr(author, "display_name", None) or author.name or "unknown").strip()
    return name[:64] or "unknown"


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


class GroceryBot(discord.Client):
    def __init__(self, config: Config, conn: sqlite3.Connection, **kwargs) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        intents.message_content = True
        intents.guild_reactions = True
        super().__init__(intents=intents, allowed_mentions=NO_MENTIONS, **kwargs)
        self.config = config
        self.conn = conn
        self._reconciled = False
        # Ids of messages handled (or being handled) by this process, so a
        # live event and the startup check never process the same message twice.
        self._seen: set[int] = set()

    # ---- filters ---------------------------------------------------------

    def _in_channel(self, channel_id: int) -> bool:
        return channel_id == self.config.channel_id

    def should_handle(self, message: discord.Message) -> bool:
        """§4.1 / §4.2: is this a message from a person in the watched channel?"""
        if not self._in_channel(message.channel.id):
            return False
        if self.user is not None and message.author.id == self.user.id:
            return False
        if self.config.ignore_other_bots and (message.author.bot or message.webhook_id):
            return False
        if message.type not in _USER_MESSAGE_TYPES:
            return False
        return bool(message.content and message.content.strip())

    # ---- §4.3 new messages -----------------------------------------------

    async def on_message(self, message: discord.Message) -> None:
        if not self.should_handle(message) or message.id in self._seen:
            return
        self._seen.add(message.id)
        await self.handle_message(message)

    async def handle_message(self, message: discord.Message) -> None:
        lines = split_lines(message.content)
        if len(lines) == 1:
            await self._handle_single(message, lines[0])
        elif lines:
            await self._handle_multi(message, lines)

    async def _react(self, message: discord.Message, emoji: str) -> None:
        try:
            await message.add_reaction(emoji)
        except discord.HTTPException:
            log.exception("could not react %s to message %s", emoji, message.id)

    def _insert(self, item: dict, message_id: int, added_by: str) -> None:
        db.insert_item(
            self.conn,
            name=item["name"],
            quantity=item["quantity"],
            size=item["size"],
            category=categorize(item["name"]),
            discord_message_id=str(message_id),
            added_by=added_by,
        )

    async def _handle_single(self, message: discord.Message, line: str) -> None:
        item = parse_line(line)
        if item is None:
            await self._react(message, UNPARSED)
            return
        try:
            self._insert(item, message.id, display_name(message.author))
        except sqlite3.IntegrityError:
            # Already recorded (e.g. the ✅ reaction failed last time).
            log.info("message %s already has an item", message.id)
        await self._react(message, OK)

    async def _handle_multi(self, message: discord.Message, lines: list[str]) -> None:
        items = [p for p in map(parse_line, lines) if p is not None]
        if not items:
            await self._react(message, UNPARSED)
            return
        added_by = display_name(message.author)
        for item in items:
            try:
                posted = await message.channel.send(
                    f"{format_line(item)}\n-# added by {added_by}",
                    allowed_mentions=NO_MENTIONS,
                )
            except discord.HTTPException:
                log.exception("posting a line of message %s failed", message.id)
                await self._react(message, WARNING)
                return
            self._seen.add(posted.id)
            try:
                self._insert(item, posted.id, added_by)
            except sqlite3.Error:
                log.exception("recording a line of message %s failed", message.id)
                try:  # Don't leave a bot message with no item behind it.
                    await posted.delete()
                except discord.HTTPException:
                    log.exception("could not remove orphaned bot message %s", posted.id)
                await self._react(message, WARNING)
                return
        try:
            await message.delete()
        except discord.HTTPException:
            log.exception("deleting multi-line original %s failed", message.id)
            await self._react(message, WARNING)

    # ---- §4.4 deletes ----------------------------------------------------

    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        if self._in_channel(payload.channel_id):
            db.delete_by_message_ids(self.conn, [str(payload.message_id)])

    async def on_raw_bulk_message_delete(
        self, payload: discord.RawBulkMessageDeleteEvent
    ) -> None:
        if self._in_channel(payload.channel_id):
            db.delete_by_message_ids(self.conn, [str(i) for i in payload.message_ids])

    # ---- §4.5 🗑️ reaction ------------------------------------------------

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if not self._in_channel(payload.channel_id) or str(payload.emoji) not in TRASH:
            return
        if self.user is not None and payload.user_id == self.user.id:
            return
        if payload.member is not None and payload.member.bot:
            return
        if db.get_item_by_message_id(self.conn, str(payload.message_id)) is None:
            return
        channel = self.get_channel(payload.channel_id)
        if channel is None:
            channel = await self.fetch_channel(payload.channel_id)
        try:
            await channel.get_partial_message(payload.message_id).delete()
        except discord.NotFound:  # Already gone: just drop the item.
            db.delete_by_message_ids(self.conn, [str(payload.message_id)])
        except discord.HTTPException:
            log.exception("🗑️ delete of message %s failed", payload.message_id)

    # ---- §4.7 startup check ----------------------------------------------

    async def on_ready(self) -> None:
        log.info("logged in as %s", self.user)
        if self._reconciled:
            return
        self._reconciled = True
        channel = self.get_channel(self.config.channel_id)
        if channel is None:
            channel = await self.fetch_channel(self.config.channel_id)
        try:
            await self.reconcile(channel)
        except Exception:
            log.exception("startup check failed")

    def _bot_marked(self, message: discord.Message) -> bool:
        return any(r.me and str(r.emoji) in HANDLED_MARKERS for r in message.reactions)

    async def reconcile(self, channel: discord.abc.Messageable) -> None:
        now = datetime.now(timezone.utc)
        # created_at has millisecond precision; round down so a row written
        # in the same millisecond still counts as "added during the scan".
        started = now.replace(microsecond=now.microsecond // 1000 * 1000)
        # Read back to the oldest item's message. Discord ids grow with time,
        # so the smallest stored id marks where to stop. (An item's created_at
        # is always a little after its message, so stopping at created_at
        # would miss that item's own message and wrongly treat it as deleted.)
        stored = db.all_message_ids(self.conn)
        oldest_id = min((int(m) for m in stored), default=None)
        limit = self.config.reconcile_max_messages

        seen_ids: set[str] = set()
        history: list[discord.Message] = []
        reached_oldest = False
        async for msg in channel.history(limit=limit, oldest_first=False):
            if oldest_id is not None and msg.id < oldest_id:
                reached_oldest = True
                break
            seen_ids.add(str(msg.id))
            history.append(msg)
        complete = reached_oldest or len(history) < limit

        # Missed deletes. If the scan stopped at the message limit before
        # reaching the oldest item, only items inside the scanned window are
        # judged, so older items aren't wiped just because they weren't read.
        window_start = None if complete or not history else history[-1].id
        stale = []
        for item in db.list_items(self.conn):
            mid = item["discord_message_id"]
            if mid is None or mid in seen_ids:
                continue
            if _parse_iso(item["created_at"]) >= started:
                continue  # Added (e.g. by the API) while we were scanning.
            if window_start is not None and int(mid) < window_start:
                continue
            stale.append(mid)
        if stale:
            removed = db.delete_by_message_ids(self.conn, stale)
            log.info("startup check: removed %d items deleted while offline", removed)

        # Missed adds, oldest first.
        added = 0
        for msg in reversed(history):
            if not self.should_handle(msg) or msg.id in self._seen or self._bot_marked(msg):
                continue
            self._seen.add(msg.id)
            await self.handle_message(msg)
            added += 1
        log.info("startup check: handled %d messages posted while offline", added)


def main() -> None:
    config = Config.from_env()
    logging.basicConfig(
        level=config.log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    conn = db.connect(config.database_path)
    db.init_schema(conn)
    client = GroceryBot(config, conn)
    client.run(config.token, log_handler=None)


if __name__ == "__main__":
    main()
