# grocery-sync

[![CI](https://github.com/s-tucker36/discord_grocery_app/actions/workflows/ci.yml/badge.svg)](https://github.com/s-tucker36/discord_grocery_app/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A shared grocery list that stays in sync between a Discord channel and a mobile web app.

Type `2 milk 1 gal` in Discord or in the app and it appears in both places. Delete it in either place and it disappears from both. It's built for a household that already chats in Discord but wants a proper list on their phones at the store.

## Features

- **Natural input.** `2 lb chicken thighs`, `3 7up 2L`, `eggs 12 ct`. Quantities, sizes and units are pulled out of free text, and number-like names such as `2% milk` and `7up` are left alone.
- **Paste a whole list.** A multi-line Discord message is split into one bot post per item, each of which can be removed on its own.
- **Two-way sync.** Deleting a Discord message removes its item. Ticking an item in the app deletes its Discord message. Anyone can react 🗑️ to remove an item they can't delete themselves.
- **Sorted by store.** Give items a store (Costco, Aldi…) in the app and the list groups by store, then by aisle. Tap a store to see only what to get there while you shop.
- **Remembers your choices.** Put Bananas under Costco or Gloves in Household once, and the next time anyone adds them, from Discord or the app, they go there automatically.
- **Auto-categorized.** Items are grouped into aisles (Produce, Dairy, Bakery…) from their names, and you can change an item's category in the app.
- **Catches up after downtime.** If the bot was offline, it reconciles adds and deletes from the channel history when it starts.
- **Installable web app.** A mobile-first PWA with light and dark mode, Undo, and a read-only offline view. No build step.
- **No login to manage.** Access and identity come from [Tailscale](https://tailscale.com/): only devices on your tailnet can reach the app, and items are attributed to the person's Tailscale name.

## How it works

```mermaid
flowchart LR
    D[Discord gateway] -- events --> B[bot<br/>discord.py]
    P[Phone / PWA] -- HTTPS via tailscale serve --> A[api<br/>FastAPI]
    B --> S[(SQLite<br/>WAL)]
    A --> S
    A -- REST, bot token --> DR[Discord API]
```

The bot and the API are separate processes that share one SQLite file and never talk to each other directly:

- **Adding from the app.** The API posts the item to Discord itself, using the bot's token. When the bot sees that post come back through the gateway, it ignores it, because it never processes its own messages. That keeps the two processes from echoing each other without any coordination between them.
- **Discord is the source of identity.** Every item is tied to exactly one Discord message, through a `UNIQUE` message id. Deleting either the message or the item removes the other.
- **Message ids stay strings end to end.** Discord's ids are larger than JavaScript can represent exactly as numbers, so they're never converted.
- **Messages are parsed in both directions.** The bot reposts items in a normalized form (`format_line`), and that text must parse back to the same item (`parse_line`). A property-based test (Hypothesis) checks that round trip.

The full design, including the parsing rules, the API contract and the acceptance criteria, is in [SPEC.md](SPEC.md).

## Tech stack

| | |
|---|---|
| Bot | Python 3.12, discord.py |
| API | FastAPI, uvicorn, httpx (rate-limit-aware Discord REST client) |
| Storage | SQLite in WAL mode, shared by both processes |
| Web | Plain HTML, CSS and JS PWA with a service worker; no framework, no build |
| Deploy | Docker Compose (one image, two services) + Tailscale Serve |
| CI | GitHub Actions: unit, end-to-end and Docker tests on every PR |

## Running it

You need Docker, a Discord server you manage, and Tailscale on the host.

1. **Create the bot** in the [Discord Developer Portal](https://discord.com/developers/applications):
   - Enable the **Message Content** intent.
   - Invite the bot to your server.
   - In the grocery channel, give it View Channel, Send Messages, Read Message History, Manage Messages and Add Reactions.
2. **Configure it:**
   ```sh
   cp .env.example .env   # then set DISCORD_TOKEN and DISCORD_CHANNEL_ID
   ```
3. **Start it:**
   ```sh
   docker compose up -d
   ```
4. **Publish it to your tailnet.** This is a one-time step on the host:
   ```sh
   tailscale serve --bg --https=443 http://127.0.0.1:8000
   ```

The app is then at `https://<host>.<tailnet>.ts.net`. Open it on your phone and use "Add to Home Screen". The API only listens on the host's localhost, so it can't be reached from the LAN or the internet, only through Tailscale.

**Want a nicer address?** Instead of step 4, the app can join your tailnet as its own machine, for example `https://groceries.<tailnet>.ts.net`. This uses a Tailscale container next to the app ([`compose.tailscale.yaml`](compose.tailscale.yaml)), so Tailscale doesn't need to be installed on the host:

1. In the Tailscale admin console, go to **Settings → Keys** and generate an auth key.
2. In `.env`, uncomment `COMPOSE_FILE`, `TS_AUTHKEY` and `TS_HOSTNAME`, and fill in the key.
3. Run `docker compose up -d`.
4. In the admin console, open the new machine and choose **Disable key expiry**, so it doesn't drop off your tailnet after about six months.

**Backups.** The list lives in the `grocery-data` volume. To copy it safely while the app is running:

```sh
docker compose exec api python -c "import sqlite3; sqlite3.connect('/data/grocery.db').backup(sqlite3.connect('/data/backup.db'))"
```

## Show Groceries on Home-Hub

1. In the grocery app's `.env`, set `HUB_REGISTRATION_TOKEN` to Home-Hub's `REGISTRATION_TOKEN`. Set `HUB_APP_URL` to the app's HTTPS address as seen by a phone on the tailnet, such as `https://groceries.<tailnet>.ts.net/`.
2. For a hub on the same Docker host, start Home-Hub first and uncomment `COMPOSE_FILE=compose.yaml:compose.hub.yaml`. If you already use the Tailscale sidecar, use `COMPOSE_FILE=compose.yaml:compose.tailscale.yaml:compose.hub.yaml`. For a hub on another host, set `HUB_URL` to its tailnet HTTPS address and leave out `compose.hub.yaml`.
3. Run `docker compose up -d`. Keep the API at one Uvicorn worker.

Confirm that `curl -s https://home.saanen-fort.ts.net/api/apps` lists `groceries` and that `docker compose logs api` contains `Registered groceries with the home hub`. The tile appears while the API renews its registration and the viewer's device can reach the app.

## Development

```sh
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e '.[test]'
.venv/bin/python -m pytest      # Docker tests skip if Docker isn't running
(cd web && npm test)            # Node ≥ 20, no dependencies
```

**What the tests cover:**
- **Unit tests** for the parser, categorizer, database layer, Discord REST client, bot handlers and API.
- **`tests/test_end_to_end.py`** runs the real bot and the real API against one SQLite file, with a simulated Discord in between. It covers posting, multi-line reposts, deletes in both directions, 🗑️ reactions, outages, Undo, and catching up after a restart.
- **`tests/test_docker.py`** builds the image, checks the compose file, and checks that the API is healthy on a fresh volume.

To preview the web app with no Discord or database, run `node web/tools/mock-api.mjs` and open http://127.0.0.1:8000.

```text
grocery_sync/
  parser.py        parse_line / format_line
  categorize.py    keyword → category
  db.py            the only module that runs SQL
  discord_rest.py  Discord REST client used by the API
  bot.py           python -m grocery_sync.bot
  api.py           FastAPI app; also serves web/
web/               the PWA
tests/             unit, end-to-end and Docker tests
```

## License

[MIT](LICENSE)
