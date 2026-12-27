"""Exercise Home-Hub registration through the API lifespan with a fake hub."""

import asyncio
import json
import logging
from functools import partial
from types import SimpleNamespace

import httpx
import pytest

from grocery_sync import home_hub
from grocery_sync.api import app

TOKEN = "private-hub-token"
ENDPOINT = "http://home-hub:8000/api/apps"
HUB_LOG = "grocery_sync.home_hub"


@pytest.fixture(autouse=True)
def configure(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "grocery.db"))
    monkeypatch.setenv("HOME_HUB_URL", "http://home-hub:8000/")
    monkeypatch.setenv("HOME_HUB_TOKEN", TOKEN)
    monkeypatch.setenv("HOME_HUB_APP_URL", "https://groceries.example.ts.net")


def fake_hub(monkeypatch, handler):
    factory = partial(httpx.AsyncClient, transport=httpx.MockTransport(handler))
    # Leave the client used to call the grocery API alone.
    monkeypatch.setattr(home_hub, "httpx", SimpleNamespace(AsyncClient=factory))


def success():
    return httpx.Response(200, json={"id": "groceries", "ttl": 90, "renew_every": 17})


@pytest.mark.parametrize("missing", [home_hub.CONFIG_KEYS, ("HOME_HUB_TOKEN", "HOME_HUB_APP_URL")])
async def test_disabled_without_all_settings(monkeypatch, caplog, missing):
    for key in missing:
        monkeypatch.delenv(key)
    requests = []
    fake_hub(monkeypatch, requests.append)

    async with app.router.lifespan_context(app):
        await asyncio.sleep(0)

    assert requests == []
    warnings = [r.message for r in caplog.records if r.name == HUB_LOG]
    if len(missing) == len(home_hub.CONFIG_KEYS):
        assert warnings == []
    else:
        assert warnings == ["Home-Hub registration disabled; missing " + ", ".join(missing)]


async def test_retries_and_renews_full_registration(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=HUB_LOG)
    requests = []
    delays = []
    finished = asyncio.Event()
    replies = iter([
        httpx.ConnectError(f"cannot connect with {TOKEN}"),
        httpx.ReadTimeout("hub timed out"),
        httpx.Response(503, json={"error": {"code": "registration_disabled", "message": "Disabled"}}),
        httpx.Response(422, json={"error": {"code": "invalid_app", "message": "Invalid health_url"}}),
        httpx.ConnectError("hub unreachable again"),
        success(),
        httpx.Response(200, text="invalid reply"),
        success(),
    ])

    def handle(request):
        requests.append(request)
        if request.method == "DELETE":
            return httpx.Response(204)
        response = next(replies)
        if isinstance(response, Exception):
            raise response
        return response

    async def record_sleep(delay):
        delays.append(delay)
        if len(delays) == 8:
            finished.set()
            await asyncio.Event().wait()
        await asyncio.sleep(0)

    fake_hub(monkeypatch, handle)
    monkeypatch.setattr(home_hub, "sleep", record_sleep)

    async with app.router.lifespan_context(app):
        await asyncio.wait_for(finished.wait(), timeout=1)

    assert delays == [30, 30, 30, 30, 30, 17, 17, 17]
    assert len(requests) == 9
    for request in requests[:-1]:
        assert (request.method, str(request.url)) == ("POST", ENDPOINT)
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        assert request.extensions["timeout"]["read"] == 5
        assert json.loads(request.content) == {
            "id": "groceries",
            "name": "Groceries",
            "description": "Shared grocery list, synced with Discord",
            "url": "https://groceries.example.ts.net/",
            "health_url": "https://groceries.example.ts.net/api/health",
            "icon": "🛒",
            "color": "#2f7d4f",
        }

    delete = requests[-1]
    assert (delete.method, str(delete.url)) == ("DELETE", f"{ENDPOINT}/groceries")
    assert delete.headers["authorization"] == f"Bearer {TOKEN}"
    assert delete.extensions["timeout"]["read"] == 2
    assert [r.levelno for r in caplog.records if r.name == HUB_LOG] == [
        logging.WARNING, logging.ERROR, logging.WARNING, logging.INFO, logging.WARNING, logging.INFO,
    ]
    assert TOKEN not in caplog.text


async def test_logs_distinct_configuration_errors_once(monkeypatch, caplog):
    finished = asyncio.Event()
    failures = [
        (401, f"Bad token {TOKEN}"),
        (422, "Invalid health_url"),
        (422, "Invalid color"),
        (422, "Invalid health_url"),
        (401, f"Bad token {TOKEN}"),
    ]
    replies = iter(enumerate(failures, start=1))

    def handle(request):
        if request.method == "DELETE":
            return httpx.Response(204)
        attempt, (status, message) = next(replies)
        if attempt == len(failures):
            finished.set()
        return httpx.Response(status, json={"error": {"message": message}})

    async def retry(_delay):
        if finished.is_set():
            await asyncio.Event().wait()
        await asyncio.sleep(0)

    fake_hub(monkeypatch, handle)
    monkeypatch.setattr(home_hub, "sleep", retry)
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(finished.wait(), timeout=1)

    errors = [r.message for r in caplog.records if r.name == HUB_LOG and r.levelno == logging.ERROR]
    assert errors == [
        "Home-Hub registration rejected (HTTP 401): Bad token [redacted]",
        "Home-Hub registration rejected (HTTP 422): Invalid health_url",
        "Home-Hub registration rejected (HTTP 422): Invalid color",
    ]
    assert TOKEN not in caplog.text


async def test_lifespan_serves_during_registration_and_ignores_delete_failure(monkeypatch):
    order = []
    posting = asyncio.Event()

    async def handle(request):
        if request.method == "POST":
            posting.set()
            try:
                await asyncio.Event().wait()
            finally:
                order.append("POST cancelled")
        order.append("DELETE attempted")
        raise RuntimeError("shutdown request failed")

    fake_hub(monkeypatch, handle)
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(posting.wait(), timeout=1)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://grocery") as client:
            response = await client.get("/api/health")
        assert response.json() == {"status": "ok", "db": "ok"}

    assert order == ["POST cancelled", "DELETE attempted"]
