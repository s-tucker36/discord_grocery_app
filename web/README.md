# web/ — grocery-sync PWA

Static, no build step (SPEC §6). The API serves this folder at `/`.

| File | Purpose |
|---|---|
| `index.html`, `styles.css`, `app.js` | The single page and its DOM wiring |
| `lib/api.js` | Client for the SPEC §5 endpoints only |
| `lib/format.js` | JS port of `format_line` (used by Undo) |
| `lib/group.js`, `lib/poller.js`, `lib/store.js`, `lib/displayName.js` | Grouping, 5 s visibility-aware polling, safe `localStorage`, name validation |
| `manifest.webmanifest`, `icons/` | Install metadata and icons (192, 512, maskable 512) |
| `sw.js` | Caches the app shell (network-first, cache fallback); never caches `/api/` |

The last list loaded is kept in `localStorage`, so the app can show it read-only when offline.

## Develop

```sh
cd web
npm test                      # node --test, no dependencies (Node ≥ 20)
node tools/mock-api.mjs       # preview at http://127.0.0.1:8000 against an in-memory fake API
MOCK_ME_SOURCE=default node tools/mock-api.mjs   # exercise the "what's your name?" prompt
npm run icons                 # regenerate icons/*.png
```

The web app reads no environment variables and holds no secrets.
