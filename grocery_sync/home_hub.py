"""Maintain the Groceries tile in Home-Hub while the API is running."""

from __future__ import annotations

import asyncio
import logging
import os
from asyncio import sleep
from contextlib import asynccontextmanager, suppress

import httpx

log = logging.getLogger(__name__)

APP_ID = "groceries"
CONFIG_KEYS = ("HOME_HUB_URL", "HOME_HUB_TOKEN", "HOME_HUB_APP_URL")


def _rejection_message(response: httpx.Response, token: str) -> str:
    try:
        message = response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return "No error message from Home-Hub"
    if not isinstance(message, str):
        return "No error message from Home-Hub"
    return " ".join(message.replace(token, "[redacted]").split())


async def _heartbeat(endpoint: str, token: str, app_url: str) -> None:
    payload = {
        "id": APP_ID,
        "name": "Groceries",
        "description": "Shared grocery list, synced with Discord",
        "url": app_url,
        "health_url": f"{app_url}api/health",
        "icon": "🛒",
        "color": "#2f7d4f",
    }
    headers = {"Authorization": f"Bearer {token}"}
    renew_every = 30.0
    registered = False
    outage_logged = False
    rejections_logged: set[tuple[int, str]] = set()

    while True:
        try:
            async with asyncio.timeout(5), httpx.AsyncClient(timeout=5) as client:
                response = await client.post(endpoint, headers=headers, json=payload)
            if response.status_code in (401, 422):
                message = _rejection_message(response, token)
                rejection = (response.status_code, message)
                if rejection not in rejections_logged:
                    log.error("Home-Hub registration rejected (HTTP %d): %s", *rejection)
                    rejections_logged.add(rejection)
                registered = False
                outage_logged = False
            else:
                response.raise_for_status()
                seconds = response.json()["renew_every"]
                if type(seconds) is not int or seconds <= 0:
                    raise ValueError("Invalid Home-Hub renewal interval")
                renew_every = float(seconds)
                if not registered:
                    log.info("Registered Groceries with Home-Hub")
                registered = True
                outage_logged = False
        except Exception:
            # Exception details can contain request data. Keep credentials out of logs.
            if not outage_logged:
                log.warning("Home-Hub registration unavailable; will retry")
                outage_logged = True
            registered = False
        await sleep(renew_every)


@asynccontextmanager
async def registration():
    values = {key: os.environ.get(key, "").strip() for key in CONFIG_KEYS}
    missing = [key for key, value in values.items() if not value]
    if missing:
        if len(missing) != len(CONFIG_KEYS):
            log.warning("Home-Hub registration disabled; missing %s", ", ".join(missing))
        yield
        return

    hub_url, token, app_url = values.values()
    endpoint = f"{hub_url.rstrip('/')}/api/apps"
    task = asyncio.create_task(_heartbeat(endpoint, token, app_url.rstrip("/") + "/"))
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await task
        with suppress(Exception):
            async with asyncio.timeout(2), httpx.AsyncClient(timeout=2) as client:
                await client.delete(f"{endpoint}/{APP_ID}", headers={"Authorization": f"Bearer {token}"})
