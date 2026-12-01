"""Minimal Discord REST client used by the API (SPEC §5).

Posts and deletes messages in the watched channel with the bot token,
honoring Discord's rate-limit headers. The API never talks to the bot
process; it only uses these calls.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable

import httpx

log = logging.getLogger(__name__)

DISCORD_API_BASE = "https://discord.com/api/v10"
DEFAULT_TIMEOUT = 10.0
MAX_ATTEMPTS = 3
# Never block a request for longer than this waiting on a rate limit.
MAX_RATE_LIMIT_WAIT = 10.0


class DiscordError(Exception):
    """A Discord call failed. `status` is the HTTP status, or None for network/config errors."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class DiscordClient:
    def __init__(
        self,
        token: str | None,
        channel_id: str | None,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.token = token
        self.channel_id = channel_id
        self._sleep = sleep
        self._clock = clock
        self._http = httpx.Client(
            base_url=DISCORD_API_BASE, timeout=DEFAULT_TIMEOUT, transport=transport
        )
        # route key -> monotonic time when the bucket resets
        self._blocked_until: dict[str, float] = {}
        self._lock = threading.Lock()

    def close(self) -> None:
        self._http.close()

    # -- public calls -------------------------------------------------------

    def post_message(self, content: str) -> str:
        """Post `content` to the channel; return the new message id (snowflake string)."""
        channel = self._require_channel()
        resp = self._request(
            "POST",
            f"/channels/{channel}/messages",
            route=f"POST /channels/{channel}/messages",
            json={"content": content, "allowed_mentions": {"parse": []}},
        )
        if resp.status_code not in (200, 201):
            raise DiscordError(_describe(resp), resp.status_code)
        try:
            return str(resp.json()["id"])
        except (ValueError, KeyError, TypeError) as exc:
            raise DiscordError("Discord returned an unexpected response.", resp.status_code) from exc

    def delete_message(self, message_id: str) -> bool:
        """Delete a message. Returns True if deleted, False if it was already gone (404)."""
        channel = self._require_channel()
        resp = self._request(
            "DELETE",
            f"/channels/{channel}/messages/{message_id}",
            route=f"DELETE /channels/{channel}/messages",
        )
        if resp.status_code in (200, 204):
            return True
        if resp.status_code == 404:
            return False
        raise DiscordError(_describe(resp), resp.status_code)

    # -- internals ----------------------------------------------------------

    def _require_channel(self) -> str:
        if not self.token or not self.channel_id:
            raise DiscordError("DISCORD_TOKEN and DISCORD_CHANNEL_ID must be set.")
        return self.channel_id

    def _wait_for_bucket(self, route: str) -> None:
        with self._lock:
            until = self._blocked_until.get(route, 0.0)
        delay = until - self._clock()
        if delay > 0:
            self._sleep(min(delay, MAX_RATE_LIMIT_WAIT))

    def _record_bucket(self, route: str, resp: httpx.Response) -> None:
        remaining = resp.headers.get("X-RateLimit-Remaining")
        reset_after = _float(resp.headers.get("X-RateLimit-Reset-After"))
        with self._lock:
            if remaining == "0" and reset_after is not None:
                self._blocked_until[route] = self._clock() + reset_after
            else:
                self._blocked_until.pop(route, None)

    def _request(self, method: str, path: str, *, route: str, **kwargs) -> httpx.Response:
        headers = {"Authorization": f"Bot {self.token}"}
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self._wait_for_bucket(route)
            try:
                resp = self._http.request(method, path, headers=headers, **kwargs)
            except httpx.HTTPError as exc:
                raise DiscordError(f"Could not reach Discord: {exc.__class__.__name__}.") from exc
            self._record_bucket(route, resp)
            if resp.status_code != 429:
                return resp
            retry_after = _retry_after(resp)
            log.warning("Discord rate limited %s (attempt %d); retry after %.2fs", route, attempt, retry_after)
            if attempt == MAX_ATTEMPTS or retry_after > MAX_RATE_LIMIT_WAIT:
                break
            self._sleep(retry_after)
        raise DiscordError("Discord rate limit exceeded.", 429)


def _float(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _retry_after(resp: httpx.Response) -> float:
    try:
        body = resp.json()
        if isinstance(body, dict) and "retry_after" in body:
            return float(body["retry_after"])
    except ValueError:
        pass
    return _float(resp.headers.get("Retry-After")) or 1.0


def _describe(resp: httpx.Response) -> str:
    detail = ""
    try:
        body = resp.json()
        if isinstance(body, dict) and body.get("message"):
            detail = f": {body['message']}"
    except ValueError:
        pass
    return f"Discord returned HTTP {resp.status_code}{detail}."


# -- module-level convenience API (SPEC §8: post_message, delete_message) ----

_default: DiscordClient | None = None
_default_lock = threading.Lock()


def get_client() -> DiscordClient:
    global _default
    with _default_lock:
        if _default is None:
            _default = DiscordClient(
                os.environ.get("DISCORD_TOKEN"), os.environ.get("DISCORD_CHANNEL_ID")
            )
        return _default


def post_message(content: str) -> str:
    return get_client().post_message(content)


def delete_message(message_id: str) -> bool:
    return get_client().delete_message(message_id)
