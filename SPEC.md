# grocery-sync — Specification

Status: v1 and v2 (§11, stores and remembered preferences) shipped

A shared grocery list that stays in sync between one Discord channel and a mobile web app. People add items by typing in Discord or in the app. Removing an item in either place removes it in both.

---

## 1. Components

| # | Component | Tech | Responsibility |
|---|-----------|------|----------------|
| 1 | Discord bot | Python 3.12, discord.py 2.x | Watches one channel, turns messages into items, removes items when their messages are deleted |
| 2 | Database | SQLite (WAL mode) | Single source of truth for the list |
| 3 | HTTP API | FastAPI + uvicorn | REST API for the app; posts/deletes Discord messages via Discord's REST API |
| 4 | Web app | Static PWA (HTML/CSS/JS, no build step) | Mobile-first list view; served by the API |
| 5 | Deployment | Docker Compose | Runs bot + API from one image, shared data volume |

### 1.1 Architecture

```
 Discord gateway ──events──▶  bot  ──┐
                                     ├──▶  SQLite (/data/grocery.db)
 Browser (PWA) ──HTTP──▶  api  ──────┘
                           │
                           └──REST (bot token)──▶ Discord (post / delete messages)
```

- The bot and API are **separate processes** sharing one SQLite file on a Docker volume.
- The API never talks to the bot. When the app adds or deletes an item, the API calls Discord's REST API directly with the bot token. The bot then gets the gateway event for that change and treats it as a no-op (see §4.5), so the two processes never need to coordinate.
- Both processes import one shared Python package (`grocery_sync`) for the parser, categorizer, DB access and Discord message formatting.

---

## 2. Database

One file: `${DATABASE_PATH}` (default `/data/grocery.db`).

Connection settings (every connection, both processes):
`PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000; PRAGMA foreign_keys=ON;`

### 2.1 Schema

```sql
CREATE TABLE IF NOT EXISTS items (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    name                TEXT    NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    quantity            INTEGER NOT NULL DEFAULT 1 CHECK (quantity BETWEEN 1 AND 999),
    size                TEXT    NULL     CHECK (size IS NULL OR length(size) BETWEEN 1 AND 32),
    category            TEXT    NOT NULL DEFAULT 'Other',
    discord_message_id  TEXT    NULL     UNIQUE,
    added_by            TEXT    NOT NULL CHECK (length(added_by) BETWEEN 1 AND 64),
    created_at          TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_items_category_created ON items (category, created_at);
```

Column notes:

- **id**: `AUTOINCREMENT`, so ids are never reused. An app showing an old list can't delete the wrong item by mistake.
- **size**: normalized string from the parser, e.g. `"1 gal"`, `"500 g"`, `"16 fl oz"`. `NULL` when there's no size.
- **category**: one of the fixed values in §3.3. Set by `categorize(name)` when the item is created, and can be changed later from the app.
- **discord_message_id**: Discord snowflake **stored as TEXT**. Snowflakes are bigger than JavaScript can hold exactly as numbers, so they're strings end to end. `UNIQUE`, because one message maps to at most one item. `NULL` only for a moment while an app add is in progress (see §5.4), never at rest.
- **added_by**: the person's display name when they added the item. For Discord items it's the member's server display name. For app items it's the person's Tailscale name, or the name typed into the app as a fallback (§5.2). It's a snapshot and isn't updated if the name changes later.
- **created_at**: UTC ISO-8601 with milliseconds and a `Z` suffix.

Schema creation is idempotent (`CREATE ... IF NOT EXISTS`) and runs when either process starts. There are no other tables in v1.

---

## 3. Parsing

### 3.1 Interface

```python
class ParsedItem(TypedDict):
    name: str            # 1–100 chars, original case, single-spaced
    quantity: int        # 1–999, default 1
    size: str | None     # normalized "<number> <unit>", or None

def parse_line(text: str) -> ParsedItem | None: ...
def format_line(item: ParsedItem) -> str: ...
```

- `parse_line` is a pure function: no I/O, no DB, no Discord access. It handles **one line**. Splitting messages into lines is the caller's job.
- It returns `None` when the line has no usable item (blank, or no name left after extraction).
- `format_line` builds the text the bot posts: `"[quantity ][size ]name"`. Example: `{"name":"milk","quantity":2,"size":"1 gal"}` → `"2 1 gal milk"`.
  - The size goes **before** the name. Otherwise a size-like phrase inside the name (`beef 2 kg`) would be matched first when the line is parsed again.
  - The quantity is left out only when it's 1 **and** the name contains no digits-only token. Otherwise `1 eggs 3` would format as `eggs 3`, which parses back with quantity 3.
- Round-trip guarantee: `parse_line(format_line(x)) == x` for every `x` that `parse_line` returns. This is checked with a property test, and any counterexample counts as a bug in `format_line`.

### 3.2 Algorithm

1. **Trim and clean.** Trim whitespace and collapse runs of whitespace to one space. Strip one leading list marker if present: `-`, `*`, `•`, `[ ]`, `[x]`, or a numbered marker `\d+[.)]` followed by whitespace (so `1. bread` → `bread`, but `1.5 L coke` is unchanged).
2. **Tokenize** on spaces.
3. **Find the size** (number + unit). Scan left to right for the first match of either:
   - one token `<number><unit>` such as `500g`, `2L`, `1.5kg`, or
   - two tokens `<number>` `<unit>` such as `2 lb`, or three for a two-word unit: `16 fl oz`.

   `<number>` is an integer, decimal (`1.5`) or simple fraction (`1/2`). `<unit>` must be in the unit table (§3.4), case-insensitive. Remove the matched tokens and normalize the size to `"<number> <canonical unit>"`.
4. **Find the quantity** (bare count). Scan the remaining tokens left to right for the first token that is **only digits** with a value of 1–999. Remove it; that's the quantity. If there isn't one, the quantity is 1.
5. **Everything else is the name.** The remaining tokens, in their original order, joined with single spaces.
6. **Guard against an empty name.** If the name would be empty, undo step 3 (the unit text becomes the name) and run step 4 again. If the name is still empty, return `None`. Example: `2` → `None`. `1 gal` → quantity 1, name `gal`.
7. If the name is longer than 100 characters, cut it to 100.

**Tokens that look like numbers but aren't counts or sizes stay in the name, unchanged.** In practice:

- `2%`: `%` isn't a unit and the token isn't digits-only, so it's not a size or a count → stays in the name.
- `7up`: `up` isn't a unit → stays in the name. The same applies to `V8`, `A1`, `3M`, `5-hour`.
- Only the **first** bare number and the **first** size are extracted. Any later ones stay in the name.
- A digits-only token of `0` or above 999 is not a count. It stays in the name (e.g. `2024 calendar`).

### 3.3 Categories

`categorize(name: str) -> str` is a pure keyword lookup. It checks a static, case-insensitive table of name keywords for each category, and the first match wins. The fixed category list (also returned by `GET /api/categories`):

`Produce`, `Dairy`, `Meat & Seafood`, `Bakery`, `Pantry`, `Frozen`, `Beverages`, `Snacks`, `Household`, `Personal Care`, `Other` (default).

### 3.4 Unit table

| Canonical | Accepted forms (case-insensitive) |
|-----------|-----------------------------------|
| `g` | g, gram, grams |
| `kg` | kg, kilo, kilos |
| `mg` | mg |
| `oz` | oz |
| `fl oz` | fl oz, floz, fl.oz |
| `lb` | lb, lbs, pound, pounds |
| `ml` | ml, mL |
| `L` | l, L, liter, liters, litre, litres |
| `gal` | gal, gallon, gallons |
| `qt` | qt, quart, quarts |
| `pt` | pt, pint, pints |
| `ct` | ct, count |
| `pk` | pk, pack, packs |
| `dozen` | dozen, doz |

### 3.5 Examples

These double as the parser's test table.

| Input | name | quantity | size |
|-------|------|----------|------|
| `milk` | `milk` | 1 | null |
| `2 milk` | `milk` | 2 | null |
| `milk 2` | `milk` | 2 | null |
| `2% milk` | `2% milk` | 1 | null |
| `2 2% milk 1 gal` | `2% milk` | 2 | `1 gal` |
| `7up` | `7up` | 1 | null |
| `3 7up 2L` | `7up` | 3 | `2 L` |
| `500g ground beef` | `ground beef` | 1 | `500 g` |
| `2 lb chicken thighs` | `chicken thighs` | 1 | `2 lb` |
| `16 fl oz sour cream` | `sour cream` | 1 | `16 fl oz` |
| `1.5 L coke` | `coke` | 1 | `1.5 L` |
| `eggs 12 ct` | `eggs` | 1 | `12 ct` |
| `- Eggs` | `Eggs` | 1 | null |
| `1. bread` | `bread` | 1 | null |
| `2024 calendar` | `2024 calendar` | 1 | null |
| `1 gal` | `gal` | 1 | null |
| `2` | → `None` | | |
| `   ` | → `None` | | |

---

## 4. Discord bot

### 4.1 Configuration

- Watches exactly one text channel: `DISCORD_CHANNEL_ID`. Events from any other channel, or from threads, are ignored.
- Gateway intents: `guilds`, `guild_messages`, `message_content` (privileged; must be enabled in the Developer Portal), `guild_message_reactions`.
- Channel permissions it needs: View Channel, Send Messages, Read Message History, **Manage Messages** (to delete people's messages), Add Reactions.
- All bot posts use `allowed_mentions=none`, so nobody gets pinged.

### 4.2 Which messages are ignored

- **The bot's own messages** (`author.id == bot.user.id`). This rule is required, and it's what prevents echo loops.
- Messages from other bots and webhooks (configurable: `IGNORE_OTHER_BOTS=true`).
- System messages (pins, joins), and messages with no text (attachments or stickers only).

### 4.3 New message from a person (`on_message`)

Split the content on `\n`, then trim each line and drop blank lines. Call the number of lines left **N**.

**N = 1, a single-line message:**
1. `parse_line(line)`. If it returns `None`, react ❓ and stop.
2. Insert the item with `discord_message_id = message.id` and `added_by` set to the author's display name.
3. React ✅. **The message stays where it is.** Deleting it later removes the item.

**N ≥ 2, a multi-line message:**
1. Parse every line and drop the ones that return `None`. If none parse, react ❓ and stop. The original message is left alone.
2. For each parsed line, in order:
   1. Post a bot message: `format_line(item)` + `\n-# added by {display name}`. (`-#` is Discord's small subtext.)
   2. Insert the item with `discord_message_id` set to the **bot message's id** and `added_by` set to the original author's display name.
3. Once every line has been posted, **delete the original message**.
4. **Partial failure:** if a post fails partway through, the items already created stay. Don't delete the original; react ⚠️ to it and log the error. If deleting the original fails, react ⚠️ to it and log the error.

### 4.4 Deletion in Discord (`on_raw_message_delete`, `on_raw_bulk_message_delete`)

- Use the **raw** events, so deletes work even for messages that aren't in the bot's cache.
- For each deleted message id, run `DELETE FROM items WHERE discord_message_id = ?`. If no row matches, it's a no-op (this also covers deleting a multi-line original, or a message the API just deleted).

### 4.5 Removing an item by reaction (🗑️)

Ordinary members **cannot delete the bot's messages**. Without Manage Messages, nobody could remove a reposted item from Discord. So:

- When someone who isn't a bot reacts 🗑️ to an item message (any message with a matching `discord_message_id`), the bot deletes that message. The normal delete path in §4.4 then removes the item.
- People can still delete their own single-line messages directly.

### 4.6 Edits

Edits to messages are **ignored** in v1. The item keeps what was parsed from the original text (revisiting this is deferred to a future version, §10).

### 4.7 Startup check

Messages posted or deleted while the bot was offline are caught up when it starts:

1. Read the channel history from now back to the oldest item's `created_at`, up to `RECONCILE_MAX_MESSAGES` (default 1000).
2. **Missed deletes:** remove any item whose `discord_message_id` isn't in that history.
3. **Missed adds:** handle any message from a person that has neither a ✅ nor a ❓ reaction from the bot, using §4.3. (The bot's reaction is the "already handled" marker; multi-line originals have already been deleted.)

---

## 5. HTTP API

- Base path: `/api`. The PWA is served from `/`, on the same origin, so CORS isn't needed.
- JSON only, UTF-8. Snowflakes are strings, timestamps are ISO-8601 UTC.
- Discord calls use `https://discord.com/api/v10` with `Authorization: Bot ${DISCORD_TOKEN}`, honoring Discord's rate-limit headers.

### 5.1 Common shapes

**Item**

```json
{
  "id": 42,
  "name": "2% milk",
  "quantity": 2,
  "size": "1 gal",
  "category": "Dairy",
  "discord_message_id": "1312345678901234567",
  "added_by": "Sam",
  "created_at": "2026-11-30T17:05:12.345Z"
}
```

**Error** (every 4xx/5xx except 304)

```json
{ "error": { "code": "not_found", "message": "Item 42 does not exist." } }
```

Error codes: `not_found`, `validation_error`, `unsupported_media_type`, `nothing_parsed`, `discord_unavailable`, `internal`.

### 5.2 Access and identity (Tailscale)

The app has **no login of its own**. Tailscale controls who can reach it.

- The API listens on `127.0.0.1:8000` only. It is published to the tailnet with `tailscale serve --bg --https=443 http://127.0.0.1:8000`, which gives it `https://<host>.<tailnet>.ts.net` with a valid TLS certificate. Funnel (public internet access) is **not** used.
- **Who made the request.** `tailscale serve` adds a `Tailscale-User-Name` header (and `Tailscale-User-Login`) to requests from logged-in tailnet users. The API sets `added_by` from these, in this order:
  1. `Tailscale-User-Name`,
  2. else the `X-Display-Name` header sent by the app (§6), 1–64 chars,
  3. else `"app"`.

  These headers can only be trusted because the API can't be reached except through `tailscale serve`. That's why it's bound to localhost.

  *Decided:* requests from tagged or shared tailnet devices, such as a kitchen tablet, don't carry `Tailscale-User-Name`. For those, the name typed in on the device (option 2) is accepted as `added_by`.
- **Blocking cross-site requests.** With no cookies there is no session to hijack. Even so, a malicious web page opened by someone on the tailnet could try to send requests to the API. To block that, `POST` and `PATCH` require `Content-Type: application/json`, and anything else gets **415** `unsupported_media_type`. A JSON request from another site, like `DELETE`, needs browser permission first (a CORS preflight), and the API never grants it.

| Method & path | Request | Response |
|---|---|---|
| `GET /api/me` | — | **200** `{"name": "Sam", "source": "tailscale"}` (`source`: `tailscale` \| `header` \| `default`) |

### 5.3 Endpoints

| Method & path | Request | Success | Errors |
|---|---|---|---|
| `GET /api/health` | — | **200** `{"status":"ok","db":"ok"}` | **503** `{"status":"degraded","db":"error"}` |
| `GET /api/categories` | — | **200** `{"categories":["Produce", …, "Other"]}` | — |
| `GET /api/items` | optional `If-None-Match` | **200** `{"items":[Item, …]}` with an `ETag` header · **304** if unchanged | — |
| `GET /api/items/{id}` | — | **200** Item | 404 |
| `POST /api/items` | `{"text": "2 milk 1 gal\neggs"}` (1–2000 chars) | **201** `{"items":[Item, …], "skipped":["…"]}` | 415, 422 `nothing_parsed`, 502 `discord_unavailable` |
| `PATCH /api/items/{id}` | `{"category": "Dairy"}` | **200** Item | 404, 415, 422 (unknown category) |
| `DELETE /api/items/{id}` | — | **204** | 404, 502 `discord_unavailable` |

Details:

- **GET /api/items** sorts by category (in the order of the category list), then by `created_at` ascending. The `ETag` is a hash of the response body.
- **POST /api/items** handles text exactly like the bot does: split on `\n`, drop blank lines, run `parse_line` on each. `skipped` lists the lines that returned `None`. Each parsed line goes through §5.4 in order. If a Discord post fails partway through, stop and return **502** with a body that holds the error plus `"items"` already created:
  ```json
  { "error": { "code": "discord_unavailable", "message": "…" }, "items": [Item] }
  ```
- **PATCH** changes **only `category`**. Category isn't shown in Discord, so there's no Discord message to update. Name, quantity and size can't be edited in v1.
- **DELETE** deletes the Discord message **first**, then the row. A Discord **404** (message already gone) counts as success. Any other Discord failure returns **502** and the item is **kept**, so the two sides never drift apart.

### 5.4 Creating one item from the app

1. Parse the line and run `categorize(name)`.
2. Post to the channel: `format_line(item)` + `\n-# added by {name} via app`, where `{name}` is the requester's name from §5.2.
3. Insert the row with the returned message id, `added_by` = that same name.
4. The bot later sees its own message and ignores it (§4.2).

If step 3 fails after step 2 succeeded, delete the Discord message just posted, as a best effort, and return 500 `internal`.

---

## 6. Web app (PWA)

- **One page**, mobile-first, usable down to 320 px wide, with large tap targets (≥ 44 px). Light and dark mode follow the system setting.
- **No login screen.** On first load the app calls `GET /api/me`. If `source` is `default` (no Tailscale name came through), it asks once for a display name, saves it in `localStorage`, and sends it as `X-Display-Name` on every request after that.
- **List screen:**
  - A text box pinned to the top. Pressing Enter sends `POST /api/items`. Pasting several lines adds several items.
  - Items are grouped under category headings, each showing `quantity × name`, the size, and `added_by` in small text.
  - Tapping an item's checkbox deletes it (`DELETE`). A 5-second **Undo** toast re-adds it by sending `format_line(item)` to `POST /api/items`. That makes a new item with a new id, which is expected.
  - A long-press (or ⋯ menu) on an item opens a category picker (`PATCH`).
- **Sync:** poll `GET /api/items` with `If-None-Match` every 5 s while the page is visible, and right away when it regains focus. Pause polling when it's hidden.
- **Installable:** `manifest.webmanifest` (name, icons 192/512, `display: standalone`, theme color). A service worker caches the app shell. When offline, the app shows the last list it loaded as **read-only**, with an "Offline" banner. Changes are not queued offline in v1.
- Errors show as toasts.
- **HTTPS is required** for the service worker. `tailscale serve` provides it (§5.2).

---

## 7. Deployment (Docker Compose)

- **One image** (`python:3.12-slim` base) holds the `grocery_sync` package and the static `web/` folder. It runs as a non-root user.
- `compose.yaml` services:

| Service | Command | Ports | Notes |
|---|---|---|---|
| `bot` | `python -m grocery_sync.bot` | — | `restart: unless-stopped` |
| `api` | `uvicorn grocery_sync.api:app --host 0.0.0.0 --port 8000` | `127.0.0.1:8000:8000` | healthcheck on `GET /api/health`. Bound to host localhost only, so it's reachable solely through `tailscale serve` |

- Named volume `grocery-data` is mounted at `/data` in both services.
- Configuration comes from `.env`, which is git-ignored. A committed `.env.example` lists every variable:

| Variable | Used by | Purpose |
|---|---|---|
| `DISCORD_TOKEN` | bot, api | Bot token |
| `DISCORD_CHANNEL_ID` | bot, api | The watched channel |
| `DATABASE_PATH` | bot, api | Default `/data/grocery.db` |
| `IGNORE_OTHER_BOTS` | bot | Default `true` |
| `RECONCILE_MAX_MESSAGES` | bot | Default `1000` |
| `LOG_LEVEL` | bot, api | Default `INFO` |
| `HOME_HUB_URL` | api | Home-Hub base URL, for example `http://home-hub:8000` |
| `HOME_HUB_TOKEN` | api | Home-Hub's `REGISTRATION_TOKEN` |
| `HOME_HUB_APP_URL` | api | Groceries HTTPS URL reachable from the viewer's tailnet device |

- **Network access:** Tailscale runs on the host, not in Compose. A one-time setup step is `tailscale serve --bg --https=443 http://127.0.0.1:8000` (§5.2). The README will document this together with `docker compose up -d`.
- **Optional sidecar:** `compose.tailscale.yaml` adds a `tailscale` service that joins the tailnet as its own machine (`TS_HOSTNAME`, default `groceries`) and runs Tailscale Serve inside the container, proxying to `api:8000`. This gives the app its own address, `https://groceries.<tailnet>.ts.net`, without installing Tailscale on the host. The identity headers in §5.2 work the same way. It's enabled with `COMPOSE_FILE=compose.yaml:compose.tailscale.yaml` in `.env`. The API's `127.0.0.1:8000` host port is unchanged.
- **Optional Home-Hub tile:** The overlay joins the API to Home-Hub's external `home-hub` network alongside the default network. Set `COMPOSE_FILE=compose.yaml:compose.home-hub.yaml` in `.env` if it is unset, or append `:compose.home-hub.yaml` to the existing value. Start Home-Hub first so the network exists. With all three `HOME_HUB_*` variables set, the API registers and renews the tile using its tailnet `/api/health` URL, then deregisters on clean shutdown.
- **Backup:** copy `/data/grocery.db` using `sqlite3 .backup`, which is safe while the app is running.

---

## 8. Project layout (planned)

```
grocery_sync/
  parser.py        parse_line, format_line, unit table
  categorize.py    categorize, category list
  db.py            connection setup, schema, item queries
  discord_rest.py  post_message, delete_message (used by api)
  bot.py           discord.py client, §4
  api.py           FastAPI app, §5, serves web/
web/
  index.html  app.js  styles.css  manifest.webmanifest  sw.js  icons/
tests/
  test_parser.py   §3.5 table + round-trip property
  test_api.py      Discord REST mocked
  test_bot.py      handlers with fake events
Dockerfile  compose.yaml  .env.example  pyproject.toml
```

---

## 9. Acceptance criteria

1. Every row in §3.5 parses as listed, and `parse_line(format_line(x)) == x` holds for all of them.
2. A single-line Discord message creates one item, stays in the channel, and gets ✅.
3. A 3-line Discord message is replaced by 3 bot messages, and creates 3 items whose `discord_message_id` values are the bot messages' ids.
4. Deleting an item's Discord message (by hand, by 🗑️, or in a bulk purge) removes the item. The app stops showing it within 5 s.
5. Deleting an item in the app removes its Discord message. If Discord is unreachable, the item stays and the app shows an error.
6. Adding in the app posts a bot message, and the bot does **not** create a duplicate item from it.
7. Lines like `2% milk` and `7up` keep those tokens in the name.
8. After the bot has been offline, starting it again picks up messages added and deleted in the meantime.
9. `docker compose up` on a clean host with a filled-in `.env` produces a working bot and app, and the data survives container restarts.
10. The app is reachable at the host's `ts.net` HTTPS address from a tailnet device, and **not** reachable on port 8000 from the LAN. Items added from a tailnet device show the person's Tailscale name in `added_by`.

---

## 10. Future versions (out of scope for v1)

(Store support and remembered categories are now proposed as v2 in §11.)

v1 ships exactly as specified above. These were considered and deliberately deferred to later versions:

1. **Edits:** editing a single-line message could update its item.
2. **`2x milk` / `milk x2`:** these could count as a quantity. In v1 they stay in the name.
3. **Editing name, quantity and size in the app:** this would require editing the Discord message, which is only possible for messages the bot posted.
4. **Bought vs. deleted:** v1 deletes items permanently. A later version could keep purchase history or a "recently removed" list.
5. **Multiple lists or channels:** v1 supports exactly one. A later version could support several.

---

## 11. v2: Stores and remembered preferences

Status: shipped. This builds on v1, and everything in §1–9 still applies except where this section says otherwise.

Goal: at the shop, show only what to buy *there*. Without anyone having to think about it, an item someone usually buys at Costco should land under Costco the next time it's added.

### 11.1 Decisions

| Question | Decision |
|---|---|
| Where is a store set? | **In the app only.** Discord syntax is unchanged, and bot posts don't mention stores. |
| Stores per item | **At most one.** No store means "Any store". |
| Store list | **Shared and managed in the app** (add, rename, delete). Sorted alphabetically, with "Any store" last. |
| What's remembered | Per item name: the **store** and the **category** someone last chose for it, by hand. |

### 11.2 Data

Changes from §2, applied by a migration (§11.6):

```sql
CREATE TABLE IF NOT EXISTS stores (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL UNIQUE COLLATE NOCASE CHECK (length(name) BETWEEN 1 AND 40),
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

ALTER TABLE items ADD COLUMN store_id INTEGER NULL REFERENCES stores(id) ON DELETE SET NULL;

-- What someone last chose for an item name. Either column may be NULL ("not remembered").
CREATE TABLE IF NOT EXISTS item_preferences (
    name_key    TEXT    PRIMARY KEY,            -- see §11.3
    store_id    INTEGER NULL REFERENCES stores(id) ON DELETE SET NULL,
    category    TEXT    NULL,
    updated_by  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
```

- **Deleting a store** sets `store_id` to NULL on its items and its preferences, through the foreign keys. `PRAGMA foreign_keys=ON` is already set on every connection (§2).
- **Store names are case-insensitively unique**, so "costco" and "Costco" are the same store. The name is stored as first typed and can be renamed.

### 11.3 Name key

Remembered choices are looked up by a key made from the item's **name** (§3.1). Quantity and size aren't part of it, so `2 milk 1 gal` and `milk` share a key.

```text
name_key(name)
  lowercase, trim, collapse whitespace
  drop one trailing "s" from the last word, unless it ends in "ss"
```

| Name | Key |
|---|---|
| `Bananas`, `banana` | `banana` |
| `Paper Towels` | `paper towel` |
| `Glass` | `glass` |
| `2% Milk` | `2% milk` |

This is deliberately simple. Some plurals still don't match (`tomatoes` → `tomatoe`, but `tomato` → `tomato`), and that's accepted for v2.

### 11.4 Behavior

**Creating an item** (bot §4.3, startup check §4.7, API §5.4), in place of the v1 `categorize(name)` step:

```text
pref = item_preferences[name_key(name)]
category = pref.category  ?? categorize(name)
store_id = pref.store_id  ?? NULL
```

**Remembering:** a `PATCH` from the app that sets `store_id` and/or `category` also upserts that item's `item_preferences` row, setting only the fields in the request, plus `updated_by` (the requester's name, §5.2). Choices applied automatically from memory are not saved back to memory.

**Undo** (§6) re-adds the item through `POST /api/items`, then `PATCH`es the old store and category back if they differ. Remembered choices usually make that PATCH unnecessary.

### 11.5 API

Changes from §5.3:

**Item** gains `store`:

```json
{ "id": 42, "name": "2% milk", "…": "…", "store": { "id": 3, "name": "Costco" } }
```

`store` is `null` for "Any store".

| Method & path | Request | Success | Errors |
|---|---|---|---|
| `GET /api/stores` | — | **200** `{"stores":[{"id":3,"name":"Costco","item_count":4}, …]}` (alphabetical) | — |
| `POST /api/stores` | `{"name": "Aldi"}` | **201** Store | 415, 422 (empty or too long), **409** `conflict` (name exists) |
| `PATCH /api/stores/{id}` | `{"name": "ALDI"}` | **200** Store | 404, 409, 415, 422 |
| `DELETE /api/stores/{id}` | — | **204** (items and preferences fall back to Any store) | 404 |
| `PATCH /api/items/{id}` | `{"category": "Dairy"}` and/or `{"store_id": 3}` / `{"store_id": null}` | **200** Item | 404, 415, 422 (unknown category or store, or empty body) |

- The new error code `conflict` is added to §5.1.
- `GET /api/items`'s ETag covers the `store` field, so the app notices store changes and renames when it polls.

### 11.6 Migration

Both processes run the schema step at startup (§2), possibly at the same moment:

```text
BEGIN IMMEDIATE                 -- one process migrates, the other waits (busy_timeout)
if PRAGMA user_version < 2
  create stores, item_preferences
  ALTER TABLE items ADD COLUMN store_id (only if the column is missing)
  PRAGMA user_version = 2
COMMIT
```

Existing items get store "Any store". Nothing is pre-filled in memory.

### 11.7 Web app

Changes from §6:

- **View toggle** at the top: **By store** (the default once at least one store exists) or **By aisle** (v1's category view).
  - By store: a section per store, then "Any store", each grouped by category inside.
  - The chosen view is remembered per device (`localStorage`).
- **Store filter.** In the By store view, tapping a store's heading shows only that store and "Any store". This is the view you use at the shop.
- **Item menu** (long-press or ⋯) gets a **Store** picker next to Category, listing existing stores, "Any store", and "+ New store…".
- **Manage stores** from a settings sheet: add, rename, delete (with a confirmation that names the number of items affected).
- **Item rows** show a small store label in the By aisle view.

### 11.8 Acceptance criteria

1. Setting an item's store in the app moves it under that store for everyone within 5 s.
2. Deleting `bananas` and adding `Banana` again, in the app or in Discord, puts it back under the same store and category without any action.
3. Moving `Gloves` to Household means the next `gloves` is created in Household. A different item still gets `categorize()`'s answer.
4. Deleting a store moves its items to Any store, and their names no longer remember that store.
5. The migration upgrades a v1 database in place, keeping all items. Starting the bot and the API together on a v1 database migrates exactly once.
6. Discord messages, bot posts and every v1 acceptance criterion behave exactly as before.
