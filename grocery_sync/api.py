"""HTTP API (SPEC §5, §11.5). Serves /api/* and the static PWA from web/.

Run with: uvicorn grocery_sync.api:app --host 0.0.0.0 --port 8000

All database access goes through grocery_sync.db; this module writes no SQL.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from collections.abc import Iterator
from contextlib import asynccontextmanager
from email.header import decode_header, make_header
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from grocery_sync import categorize as categorize_mod
from grocery_sync import db, discord_rest, parser
from grocery_sync.hub_register import HubRegistration

log = logging.getLogger("grocery_sync.api")

DEFAULT_DATABASE_PATH = "/data/grocery.db"
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
MAX_NAME_LEN = 64
DEFAULT_NAME = "app"
JSON_BODY_METHODS = {"POST", "PATCH"}


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


def error_response(status: int, code: str, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}, **extra}, status_code=status)


# --------------------------------------------------------------------------
# Config / dependencies
# --------------------------------------------------------------------------


def database_path() -> str:
    return os.environ.get("DATABASE_PATH") or DEFAULT_DATABASE_PATH


def get_conn() -> Iterator[Any]:
    # FastAPI can run this dependency's cleanup on a different worker thread
    # from its setup, so the connection must be closable from another thread.
    conn = db.connect(database_path(), check_same_thread=False)
    try:
        yield conn
    finally:
        conn.close()


def _decode_header_value(raw: str) -> str:
    """Header values arrive latin-1 decoded. Undo that for UTF-8 bytes, and
    decode RFC 2047 encoded-words (which Tailscale uses for non-ASCII names)."""
    value = raw
    try:
        value = raw.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    if "=?" in value:
        try:
            value = str(make_header(decode_header(value)))
        except Exception:  # malformed encoded-word: keep it as-is
            pass
    return " ".join(value.split())


def requester(request: Request) -> tuple[str, str]:
    """Resolve (name, source) per SPEC §5.2."""
    ts_name = _decode_header_value(request.headers.get("Tailscale-User-Name", ""))
    if ts_name:
        return ts_name[:MAX_NAME_LEN], "tailscale"
    display = _decode_header_value(request.headers.get("X-Display-Name", ""))
    if 1 <= len(display) <= MAX_NAME_LEN:
        return display, "header"
    return DEFAULT_NAME, "default"


# --------------------------------------------------------------------------
# Item helpers
# --------------------------------------------------------------------------


def to_item(row: Any) -> dict[str, Any]:
    r = dict(row)
    mid = r.get("discord_message_id")
    return {
        "id": r["id"],
        "name": r["name"],
        "quantity": r["quantity"],
        "size": r["size"],
        "category": r["category"],
        "discord_message_id": None if mid is None else str(mid),
        "added_by": r["added_by"],
        "created_at": r["created_at"],
        "store": r.get("store"),
    }


def sort_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    order = {name: i for i, name in enumerate(categorize_mod.CATEGORIES)}
    unknown = len(order)
    return sorted(items, key=lambda it: (order.get(it["category"], unknown), it["created_at"], it["id"]))


def split_lines(text: str) -> list[str]:
    return [line.strip() for line in text.split("\n") if line.strip()]


def etag_for(body: bytes) -> str:
    return '"' + hashlib.sha256(body).hexdigest() + '"'


def etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    for candidate in if_none_match.split(","):
        candidate = candidate.strip()
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:]
        if candidate == etag:
            return True
    return False


def json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


# --------------------------------------------------------------------------
# Request bodies
# --------------------------------------------------------------------------


class CreateItems(BaseModel):
    model_config = ConfigDict(strict=True)
    text: str = Field(min_length=1, max_length=2000)


class PatchItem(BaseModel):
    """Either or both fields. ``store_id: null`` means Any store (§11.5)."""

    model_config = ConfigDict(strict=True)  # other fields are ignored, as in v1
    category: str | None = None
    store_id: int | None = None


class StoreBody(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str


# --------------------------------------------------------------------------
# App
# --------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(app: FastAPI):
    level = os.environ.get("LOG_LEVEL", "INFO").upper()
    # uvicorn only configures its own loggers; without a root handler the
    # app's INFO logs would be dropped. Same format as the bot.
    if not logging.getLogger().handlers:
        logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("grocery_sync").setLevel(level)
    if not os.environ.get("DISCORD_TOKEN") or not os.environ.get("DISCORD_CHANNEL_ID"):
        log.warning("DISCORD_TOKEN or DISCORD_CHANNEL_ID is not set; adds and deletes will fail.")
    conn = db.connect(database_path())
    try:
        db.init_schema(conn)
    finally:
        conn.close()

    if not (os.environ.get("HUB_URL") or os.environ.get("HUB_REGISTRATION_TOKEN")):
        yield
        return

    app_url = os.environ.get("HUB_APP_URL", "").strip()
    if not app_url:
        log.info("HUB_APP_URL is unset. Skipping Home-Hub registration.")
        yield
        return

    try:
        public_url = urlsplit(app_url)
        valid_url = public_url.scheme == "https" and public_url.hostname and not (
            public_url.username or public_url.query or public_url.fragment
        )
    except ValueError:
        valid_url = False
    if not valid_url:
        log.warning("HUB_APP_URL must be a public HTTPS base URL. Skipping Home-Hub registration.")
        yield
        return

    app_url = app_url.rstrip("/") + "/"
    logging.getLogger("hub_register").setLevel(level)
    async with HubRegistration({
        "id": "groceries",
        "name": "Groceries",
        "description": "Shared grocery list, synced with Discord",
        "url": app_url,
        "health_url": f"{app_url}api/health",
        "icon": "🛒",
        "color": "#2f7d4f",
    }):
        yield


app = FastAPI(title="grocery-sync", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def require_json_content_type(request: Request, call_next):
    if request.method in JSON_BODY_METHODS and request.url.path.startswith("/api/"):
        media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if media_type != "application/json":
            return error_response(415, "unsupported_media_type", "Content-Type must be application/json.")
    return await call_next(request)


@app.middleware("http")
async def revalidate_web_app(request: Request, call_next):
    """Make browsers check for a new web app on every load.

    StaticFiles sends ETag and Last-Modified but no Cache-Control, so
    browsers guess how long their copy stays fresh (often ~10% of the
    file's age). After a deploy, an installed app could keep running old
    JavaScript for days. ``no-cache`` keeps the copy but revalidates it each
    time; an unchanged file costs only a 304.
    """
    response = await call_next(request)
    if not request.url.path.startswith("/api/") and "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.exception_handler(ApiError)
async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
    return error_response(exc.status, exc.code, exc.message, **exc.extra)


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    parts = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get("loc", ()) if p != "body")
        parts.append(f"{loc}: {err.get('msg')}" if loc else str(err.get("msg")))
    return error_response(422, "validation_error", "; ".join(parts) or "Invalid request.")


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException) -> Response:
    if exc.status_code == 404:
        return error_response(404, "not_found", "Not found.")
    if exc.status_code >= 500:
        return error_response(exc.status_code, "internal", str(exc.detail))
    return error_response(exc.status_code, "validation_error", str(exc.detail))


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    log.exception("Unhandled error on %s %s", request.method, request.url.path)
    return error_response(500, "internal", "Internal server error.")


# -- endpoints ---------------------------------------------------------------


@app.get("/api/health")
def health() -> JSONResponse:
    try:
        conn = db.connect(database_path())
        try:
            db.ping(conn)
        finally:
            conn.close()
    except Exception:
        log.exception("Health check failed")
        return JSONResponse({"status": "degraded", "db": "error"}, status_code=503)
    return JSONResponse({"status": "ok", "db": "ok"})


@app.get("/api/me")
def me(request: Request) -> dict[str, str]:
    name, source = requester(request)
    return {"name": name, "source": source}


@app.get("/api/home-hub")
def home_hub_link() -> dict[str, str | None]:
    """Return the browser's Home-Hub destination from server configuration."""
    try:
        url = HttpUrl(os.environ.get("HUB_URL", "").strip())
    except ValidationError:
        return {"url": None}
    if url.scheme != "https" or any(part is not None for part in (
        url.username, url.password, url.query, url.fragment,
    )):
        return {"url": None}
    return {"url": str(url)}


@app.get("/api/categories")
def categories() -> dict[str, list[str]]:
    return {"categories": list(categorize_mod.CATEGORIES)}


@app.get("/api/items")
def list_items(request: Request, conn: Any = Depends(get_conn)) -> Response:
    items = sort_items([to_item(r) for r in db.list_items(conn)])
    body = json_bytes({"items": items})
    etag = etag_for(body)
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if etag_matches(request.headers.get("If-None-Match"), etag):
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


def _get_or_404(conn: Any, item_id: int) -> dict[str, Any]:
    row = db.get_item(conn, item_id)
    if row is None:
        raise ApiError(404, "not_found", f"Item {item_id} does not exist.")
    return to_item(row)


@app.get("/api/items/{item_id}")
def get_item(item_id: int, conn: Any = Depends(get_conn)) -> dict[str, Any]:
    return _get_or_404(conn, item_id)


@app.post("/api/items", status_code=201)
def create_items(body: CreateItems, request: Request, conn: Any = Depends(get_conn)) -> Response:
    name, _source = requester(request)
    parsed: list[parser.ParsedItem] = []
    skipped: list[str] = []
    for line in split_lines(body.text):
        item = parser.parse_line(line)
        if item is None:
            skipped.append(line)
        else:
            parsed.append(item)
    if not parsed:
        raise ApiError(422, "nothing_parsed", "No items could be parsed from the text.", skipped=skipped)

    created: list[dict[str, Any]] = []
    for item in parsed:
        content = f"{parser.format_line(item)}\n-# added by {name} via app"
        try:
            message_id = discord_rest.post_message(content)
        except discord_rest.DiscordError as exc:
            log.error("Posting item to Discord failed: %s", exc)
            raise ApiError(502, "discord_unavailable", str(exc), items=created) from exc
        try:
            # Remembered store and category first, then categorize() (§11.4).
            row = db.create_item(conn, item, discord_message_id=message_id, added_by=name)
        except Exception as exc:
            log.exception("Inserting item failed after posting Discord message %s", message_id)
            try:
                discord_rest.delete_message(message_id)
            except Exception:
                log.exception("Best-effort delete of Discord message %s failed", message_id)
            raise ApiError(500, "internal", "Could not save the item.") from exc
        created.append(to_item(row))

    return JSONResponse({"items": created, "skipped": skipped}, status_code=201)


@app.patch("/api/items/{item_id}")
def patch_item(
    item_id: int, body: PatchItem, request: Request, conn: Any = Depends(get_conn)
) -> dict[str, Any]:
    item = _get_or_404(conn, item_id)
    given = body.model_fields_set
    if not given:
        raise ApiError(422, "validation_error", "Give a category and/or a store_id.")
    changes: dict[str, Any] = {}
    if "category" in given:
        if body.category not in categorize_mod.CATEGORIES:
            raise ApiError(422, "validation_error", f"Unknown category {body.category!r}.")
        changes["category"] = body.category
    if "store_id" in given:
        if body.store_id is not None and db.get_store(conn, body.store_id) is None:
            raise ApiError(422, "validation_error", f"Store {body.store_id} does not exist.")
        changes["store_id"] = body.store_id
    row = db.update_item(conn, item_id, **changes)
    if row is None:
        raise ApiError(404, "not_found", f"Item {item_id} does not exist.")
    # A choice made by hand is remembered for this item name (§11.4).
    name, _source = requester(request)
    db.remember(conn, item["name"], updated_by=name, **changes)
    return to_item(row)


@app.delete("/api/items/{item_id}", status_code=204)
def delete_item(item_id: int, conn: Any = Depends(get_conn)) -> Response:
    item = _get_or_404(conn, item_id)
    message_id = item["discord_message_id"]
    if message_id is not None:
        try:
            discord_rest.delete_message(message_id)  # already-gone (404) counts as success
        except discord_rest.DiscordError as exc:
            log.error("Deleting Discord message %s failed: %s", message_id, exc)
            raise ApiError(502, "discord_unavailable", str(exc)) from exc
    db.delete_item(conn, item_id)
    return Response(status_code=204)


# -- stores (§11.5) ----------------------------------------------------------


def _store_or_404(conn: Any, store_id: int) -> dict[str, Any]:
    store = db.get_store(conn, store_id)
    if store is None:
        raise ApiError(404, "not_found", f"Store {store_id} does not exist.")
    return dict(store)


def _clean_store_name(raw: str) -> str:
    try:
        return db.normalize_store_name(raw)
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc


@app.get("/api/stores")
def list_stores(conn: Any = Depends(get_conn)) -> dict[str, Any]:
    return {"stores": [dict(s) for s in db.list_stores(conn)]}


@app.post("/api/stores", status_code=201)
def create_store(body: StoreBody, conn: Any = Depends(get_conn)) -> dict[str, Any]:
    name = _clean_store_name(body.name)
    try:
        return dict(db.create_store(conn, name))
    except sqlite3.IntegrityError as exc:
        raise ApiError(409, "conflict", f"A store named {name!r} already exists.") from exc


@app.patch("/api/stores/{store_id}")
def rename_store(store_id: int, body: StoreBody, conn: Any = Depends(get_conn)) -> dict[str, Any]:
    _store_or_404(conn, store_id)
    name = _clean_store_name(body.name)
    try:
        store = db.rename_store(conn, store_id, name)
    except sqlite3.IntegrityError as exc:
        raise ApiError(409, "conflict", f"A store named {name!r} already exists.") from exc
    if store is None:
        raise ApiError(404, "not_found", f"Store {store_id} does not exist.")
    return dict(store)


@app.delete("/api/stores/{store_id}", status_code=204)
def delete_store(store_id: int, conn: Any = Depends(get_conn)) -> Response:
    if not db.delete_store(conn, store_id):
        raise ApiError(404, "not_found", f"Store {store_id} does not exist.")
    return Response(status_code=204)


# Static PWA, mounted last so /api/* routes take precedence.
if WEB_DIR.is_dir():
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
