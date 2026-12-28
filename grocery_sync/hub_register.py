# Copied from s-tucker36/Home-Hub, client/hub_register.py at 4b482967794878a22c5a52791c884bd559745d90.
"""Keeps this app's tile on a Home-Hub home screen.

Copy this file into your app. It needs nothing beyond the standard library.
The master copy lives in the Home-Hub repo at client/hub_register.py, where
it's tested against the real hub.

    from contextlib import asynccontextmanager
    from hub_register import HubRegistration

    # FastAPI
    @asynccontextmanager
    async def lifespan(app):
        async with HubRegistration({
            "id": "groceries",
            "name": "Groceries",
            "url": "https://groceries.<tailnet>.ts.net/",
            "icon": "🛒",
        }):
            yield

    # Not async
    with HubRegistration({...}):
        serve_forever()

Inside async code, use `async with`: the plain `with` blocks while it
removes the tile on exit (at most DEREGISTER_TIMEOUT seconds).

While the block runs, a background thread registers the app and renews the
registration as often as the hub asks. On exit it removes the tile.

Configuration comes from the environment:
  HUB_URL                 e.g. http://home-hub:8000 (on the home-hub Docker network)
  HUB_REGISTRATION_TOKEN  the hub's REGISTRATION_TOKEN
If either is unset, nothing happens: the app runs without a tile.

The hub is never a reason for the app to fail. Startup doesn't wait for it,
errors are logged (once each, not on every retry) and retried with backoff,
and shutdown waits at most DEREGISTER_TIMEOUT seconds for it. The only
exception is a programming mistake in the app description itself (not a
dict, no id), which raises when HubRegistration is created.

Requests go straight to HUB_URL: proxy settings (HTTP_PROXY etc.) are
ignored and redirects are refused, so the token only ever goes to HUB_URL.

Run the app as one process. With several workers (uvicorn --workers N), the
first one to exit removes the tile until another's next heartbeat.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

__version__ = "1.1.0"

log = logging.getLogger("hub_register")

REQUEST_TIMEOUT = 5.0  # seconds, for each registration request
DEREGISTER_TIMEOUT = 2.0  # seconds; the most stop() ever waits
RETRY_INITIAL = 2.0  # seconds before the first retry; doubles up to RETRY_MAX
RETRY_MAX = 60.0
DEFAULT_RENEW = 30  # used if the hub's reply has no usable renew_every
MAX_RENEW = 3600
MAX_REPLY_BYTES = 4096


class HubError(Exception):
    """A request to the hub failed. `status` is the HTTP status, if there was one."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    # urllib would follow a redirect as a GET, sending the token along, even
    # to another host. Returning None makes the 3xx an HTTPError instead.
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


# No ProxyHandler settings: a proxy from the environment would get the token
# in the clear, and wouldn't know the Docker-internal name anyway.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects)


class _Run:
    """The state of one start() .. stop(). Each run has its own stop event,
    so a thread left over from a previous run can never be revived."""

    def __init__(self) -> None:
        self.stop = threading.Event()
        self.deregister = True
        self.registered = False  # did the most recent attempt succeed?
        self.ever_registered = False
        self.last_problem: str | None = None
        self.thread: threading.Thread | None = None


class HubRegistration:
    def __init__(
        self,
        app: dict[str, Any],
        *,
        hub_url: str | None = None,
        token: str | None = None,
        timeout: float = REQUEST_TIMEOUT,
        retry_initial: float = RETRY_INITIAL,
        retry_max: float = RETRY_MAX,
    ) -> None:
        """`app` is the tile, as described in the Home-Hub README ("Registering
        an app"). `hub_url` and `token` default to HUB_URL and
        HUB_REGISTRATION_TOKEN; pass "" to turn registration off."""
        if not isinstance(app, dict):
            raise TypeError("app must be a dict")
        if not isinstance(app.get("id"), str) or not app["id"]:
            raise ValueError("app needs an 'id'")
        self._body = json.dumps(app).encode()  # fails now, not in the thread
        self.app_id: str = app["id"]

        hub_url = os.environ.get("HUB_URL", "") if hub_url is None else hub_url
        token = os.environ.get("HUB_REGISTRATION_TOKEN", "") if token is None else token
        self.hub_url = hub_url.strip().rstrip("/")
        self._shown_url = _without_credentials(self.hub_url)
        self._token = token.strip()
        self._endpoint = f"{self.hub_url}/api/apps"
        self._timeout = timeout
        self._retry_initial = retry_initial
        self._retry_max = retry_max
        self._run: _Run | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.hub_url and self._token)

    @property
    def running(self) -> bool:
        return self._run is not None

    @property
    def registered(self) -> bool:
        """Whether the most recent registration attempt succeeded."""
        run = self._run
        return run is not None and run.registered

    # --- lifecycle -------------------------------------------------------

    def start(self) -> None:
        """Start registering in the background. Returns immediately."""
        if self._run is not None or not self._config_ok():
            return
        run = _Run()
        run.thread = threading.Thread(target=self._heartbeat, args=(run,), name="hub-register", daemon=True)
        self._run = run
        run.thread.start()

    def stop(self, *, deregister: bool = True) -> None:
        """Stop renewing and, by default, remove the tile from the hub now
        rather than letting it expire. Waits at most DEREGISTER_TIMEOUT."""
        run, self._run = self._run, None
        if run is None:
            return
        run.deregister = deregister
        run.stop.set()
        # The thread removes the tile itself, after any request that's in
        # flight, so a registration that lands late can't bring it back.
        assert run.thread is not None
        run.thread.join(DEREGISTER_TIMEOUT)
        if run.thread.is_alive():
            log.warning(
                "The home hub is slow to answer; %s's tile will be removed in the background, "
                "or expire if the app exits first.",
                self.app_id,
            )

    def __enter__(self) -> HubRegistration:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    async def __aenter__(self) -> HubRegistration:
        self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await asyncio.to_thread(self.stop)

    def _config_ok(self) -> bool:
        if not self.enabled:
            log.info("HUB_URL or HUB_REGISTRATION_TOKEN isn't set; %s won't appear on a home hub.", self.app_id)
            return False
        if not self._shown_url:
            log.error("HUB_URL isn't an http:// or https:// URL; %s won't appear on a home hub.", self.app_id)
            return False
        if not all(32 < ord(c) < 127 for c in self._token):
            log.error(
                "HUB_REGISTRATION_TOKEN has characters that can't go in an HTTP header; "
                "%s won't appear on a home hub.",
                self.app_id,
            )
            return False
        return True

    # --- protocol ----------------------------------------------------------

    def register_once(self) -> int:
        """Register or renew once. Returns how many seconds until the next
        renewal. Raises HubError."""
        reply = self._request("POST", self._endpoint, body=self._body)
        if not isinstance(reply, dict) or reply.get("id") != self.app_id:
            raise HubError(f"{self._shown_url} gave an unexpected reply; is HUB_URL the hub?")
        renew = reply.get("renew_every")
        if isinstance(renew, bool) or not isinstance(renew, int) or renew < 1:
            return DEFAULT_RENEW
        return min(renew, MAX_RENEW)

    def deregister_once(self, timeout: float = DEREGISTER_TIMEOUT) -> None:
        """Remove the tile now. Raises HubError."""
        self._request("DELETE", f"{self._endpoint}/{urllib.parse.quote(self.app_id, safe='')}", timeout=timeout)

    def _heartbeat(self, run: _Run) -> None:
        retry = self._retry_initial
        while not run.stop.is_set():
            try:
                wait: float = self.register_once()
            except HubError as e:
                # A 3xx/4xx means the hub got the request and said no (wrong
                # token, a field it doesn't accept). Retrying won't fix that
                # until someone changes the config: an error, not a warning.
                config = e.status is not None and e.status < 500
                self._problem(run, str(e), logging.ERROR if config else logging.WARNING)
                wait, retry = retry, min(retry * 2, self._retry_max)
            except Exception as e:  # never let a surprise end the heartbeat
                self._problem(run, f"unexpected error: {e!r}", logging.ERROR)
                wait, retry = retry, min(retry * 2, self._retry_max)
            else:
                self._ok(run, wait)
                retry = self._retry_initial
            run.stop.wait(wait)

        run.registered = False
        if run.deregister and run.ever_registered:
            try:
                self.deregister_once()
                log.info("Removed %s from the home hub.", self.app_id)
            except Exception as e:
                log.warning("Couldn't remove %s from the home hub (%s); its tile goes when the registration expires.", self.app_id, e)

    def _ok(self, run: _Run, renew_every: int) -> None:
        if not run.registered:
            again = " again" if run.last_problem else ""
            log.info("Registered %s with the home hub at %s%s (renewing every %d s).", self.app_id, self._shown_url, again, renew_every)
        run.registered = True
        run.ever_registered = True
        run.last_problem = None

    def _problem(self, run: _Run, message: str, level: int) -> None:
        run.registered = False
        if message == run.last_problem:
            return  # already said so; keep retrying quietly
        run.last_problem = message
        log.log(level, "Couldn't register %s with the home hub: %s. Retrying in the background.", self.app_id, message)

    def _request(self, method: str, url: str, *, body: bytes | None = None, timeout: float | None = None) -> Any:
        headers = {"Authorization": f"Bearer {self._token}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with _opener.open(req, timeout=self._timeout if timeout is None else timeout) as res:
                raw = res.read(MAX_REPLY_BYTES + 1)
        except urllib.error.HTTPError as e:
            raise HubError(_describe_refusal(e), status=e.code) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            reason = getattr(e, "reason", None) or e
            raise HubError(f"can't reach {self._shown_url}: {reason}") from None
        if len(raw) > MAX_REPLY_BYTES:
            raise HubError(f"{self._shown_url} sent an oversized reply; is HUB_URL the hub?")
        try:
            return json.loads(raw) if raw else None
        except ValueError:
            raise HubError(f"{self._shown_url} didn't reply with JSON; is HUB_URL the hub?") from None


def _without_credentials(url: str) -> str:
    """The URL as it's safe to log, or "" if it isn't a usable http(s) URL."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not host:
        return ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port else host
    return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def _describe_refusal(e: urllib.error.HTTPError) -> str:
    """The hub's own message, e.g. 'HTTP 401: Missing or wrong registration token.'"""
    if 300 <= e.code < 400:
        where = _without_credentials(e.headers.get("Location", "")) or "somewhere else"
        return f"HTTP {e.code}: HUB_URL redirects to {where}; set HUB_URL to the hub's own address"
    try:
        detail = json.loads(e.read(MAX_REPLY_BYTES))["error"]["message"]
    except Exception:
        detail = e.reason
    return f"HTTP {e.code}: {detail}"
