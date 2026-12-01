# grocery-sync

A shared grocery list that stays in sync between one Discord channel and a mobile web app. See [SPEC.md](SPEC.md).

## Layout

| Path | What |
|---|---|
| `grocery_sync/` | The shared package: `parser`, `categorize`, `db`, `discord_rest`, `bot`, `api` |
| `web/` | Static PWA, served by the API at `/` |
| `tests/` | Python tests, including `test_end_to_end.py` (bot + API + one SQLite file, fake Discord) |
| `Dockerfile`, `compose.yaml`, `.env.example` | One image, two services (`bot`, `api`) |

## Run

1. In the Discord Developer Portal, enable the **Message Content** intent for the bot. In the channel, give it View Channel, Send Messages, Read Message History, Manage Messages and Add Reactions.
2. `cp .env.example .env` and fill in `DISCORD_TOKEN` and `DISCORD_CHANNEL_ID`.
3. `docker compose up -d`
4. One time, on the host: `tailscale serve --bg --https=443 http://127.0.0.1:8000`

The app is then at `https://<host>.<tailnet>.ts.net`. The API listens on host localhost only, so it can't be reached from the LAN.

Backup while running: `docker compose exec api python -c "import sqlite3; sqlite3.connect('/data/grocery.db').backup(sqlite3.connect('/data/backup.db'))"`, then copy `/data/backup.db` out of the volume.

## Test

```sh
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e '.[test]'
.venv/bin/python -m pytest          # Docker smoke tests skip when Docker isn't installed
(cd web && npm test)                # Node ≥ 20, no dependencies
```

## License

[MIT](LICENSE)
