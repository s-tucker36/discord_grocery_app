"""Exercise the grocery API lifespan with a local Home-Hub stub."""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Queue

import pytest
from fastapi.testclient import TestClient

from grocery_sync.api import app


@pytest.fixture(autouse=True)
def hub_config(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "grocery.db"))
    monkeypatch.setenv("HUB_REGISTRATION_TOKEN", "test-hub-token")
    monkeypatch.setenv("HUB_APP_URL", "https://groceries.example.ts.net")


def test_lifespan_registers_and_removes_groceries(monkeypatch):
    requests = Queue()

    class HubHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.put((self.command, self.path, self.headers["Authorization"], json.loads(body)))
            reply = b'{"id":"groceries","ttl":90,"renew_every":30}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def do_DELETE(self):
            requests.put((self.command, self.path, self.headers["Authorization"]))
            self.send_response(204)
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), HubHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setenv("HUB_URL", f"http://127.0.0.1:{server.server_port}")
        try:
            with TestClient(app) as client:
                assert requests.get(timeout=3) == (
                    "POST", "/api/apps", "Bearer test-hub-token", {
                        "id": "groceries",
                        "name": "Groceries",
                        "description": "Shared grocery list, synced with Discord",
                        "url": "https://groceries.example.ts.net/",
                        "health_url": "https://groceries.example.ts.net/api/health",
                        "icon": "🧺",
                        "color": "#8955ec",
                    },
                )
                assert client.get("/api/health").status_code == 200
            assert requests.get(timeout=3) == ("DELETE", "/api/apps/groceries", "Bearer test-hub-token")
        finally:
            server.shutdown()
            thread.join()


def test_api_starts_when_hub_is_unreachable(monkeypatch):
    # Release an ephemeral port without ever starting a listener.
    with socket.socket() as unavailable:
        unavailable.bind(("127.0.0.1", 0))
        port = unavailable.getsockname()[1]
    monkeypatch.setenv("HUB_URL", f"http://127.0.0.1:{port}")
    with TestClient(app) as client:
        assert client.get("/api/health").json() == {"status": "ok", "db": "ok"}
