"""Tests for grocery_sync.discord_rest using httpx.MockTransport (no network)."""

from __future__ import annotations

import json

import httpx
import pytest

from grocery_sync.discord_rest import DiscordClient, DiscordError


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.slept: list[float] = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def make(handler, token="tok", channel="555"):
    clock = Clock()
    client = DiscordClient(token, channel, transport=httpx.MockTransport(handler),
                           sleep=clock.sleep, clock=clock.time)
    return client, clock


def test_post_message_sends_expected_request():
    seen = {}

    def handler(req: httpx.Request):
        seen["method"] = req.method
        seen["url"] = str(req.url)
        seen["auth"] = req.headers["Authorization"]
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"id": "1312345678901234567"})

    client, _ = make(handler)
    assert client.post_message("2 milk\n-# added by Sam via app") == "1312345678901234567"
    assert seen["method"] == "POST"
    assert seen["url"] == "https://discord.com/api/v10/channels/555/messages"
    assert seen["auth"] == "Bot tok"
    assert seen["body"] == {"content": "2 milk\n-# added by Sam via app", "allowed_mentions": {"parse": []}}


def test_post_message_id_returned_as_string_even_if_numeric():
    client, _ = make(lambda req: httpx.Response(200, json={"id": 12}))
    assert client.post_message("x") == "12"


def test_post_message_error_status():
    client, _ = make(lambda req: httpx.Response(403, json={"message": "Missing Permissions"}))
    with pytest.raises(DiscordError) as exc:
        client.post_message("x")
    assert exc.value.status == 403
    assert "Missing Permissions" in str(exc.value)


def test_network_error_becomes_discord_error():
    def handler(req):
        raise httpx.ConnectError("boom", request=req)

    client, _ = make(handler)
    with pytest.raises(DiscordError) as exc:
        client.post_message("x")
    assert exc.value.status is None


def test_missing_config():
    client, _ = make(lambda req: httpx.Response(200, json={"id": "1"}), token=None)
    with pytest.raises(DiscordError):
        client.post_message("x")


def test_delete_message():
    seen = {}

    def handler(req):
        seen["method"], seen["url"] = req.method, str(req.url)
        return httpx.Response(204)

    client, _ = make(handler)
    assert client.delete_message("99") is True
    assert seen == {"method": "DELETE", "url": "https://discord.com/api/v10/channels/555/messages/99"}


def test_delete_message_404_is_not_an_error():
    client, _ = make(lambda req: httpx.Response(404, json={"message": "Unknown Message", "code": 10008}))
    assert client.delete_message("99") is False


def test_delete_message_500_raises():
    client, _ = make(lambda req: httpx.Response(500))
    with pytest.raises(DiscordError) as exc:
        client.delete_message("99")
    assert exc.value.status == 500


def test_429_retries_after_retry_after():
    calls = []

    def handler(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, json={"retry_after": 0.25, "global": False})
        return httpx.Response(200, json={"id": "7"})

    client, clock = make(handler)
    assert client.post_message("x") == "7"
    assert len(calls) == 2
    assert clock.slept == [0.25]


def test_429_gives_up_after_max_attempts():
    client, clock = make(lambda req: httpx.Response(429, json={"retry_after": 0.1}))
    with pytest.raises(DiscordError) as exc:
        client.post_message("x")
    assert exc.value.status == 429
    assert len(clock.slept) == 2


def test_429_with_huge_retry_after_fails_fast():
    client, clock = make(lambda req: httpx.Response(429, json={"retry_after": 600}))
    with pytest.raises(DiscordError):
        client.post_message("x")
    assert clock.slept == []


def test_exhausted_bucket_waits_before_next_request():
    def handler(req):
        return httpx.Response(200, json={"id": "1"},
                              headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-After": "1.5"})

    client, clock = make(handler)
    client.post_message("a")
    assert clock.slept == []
    client.post_message("b")
    assert clock.slept == [1.5]
