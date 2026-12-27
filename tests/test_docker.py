"""Smoke test of the image (SPEC.md §7). Skipped when Docker isn't available.

Builds the one image, checks both service commands can import their modules,
and that the API container answers GET /api/health with a fresh volume,
running as the non-root user.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
import urllib.request
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(
        shutil.which("docker") is None
        or subprocess.run(["docker", "info"], capture_output=True).returncode != 0,
        reason="Docker is not available",
    ),
]


def docker(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check)


@pytest.fixture(scope="module")
def image():
    tag = f"grocery-sync-test:{uuid.uuid4().hex[:8]}"
    docker("build", "-t", tag, str(ROOT))
    yield tag
    docker("rmi", "-f", tag, check=False)


def test_compose_file_is_valid():
    if not (ROOT / ".env").exists():
        pytest.skip("no .env yet: compose's env_file can't be resolved")
    out = json.loads(docker("compose", "-f", str(ROOT / "compose.yaml"), "config", "--format", "json").stdout)
    assert out["services"]["api"]["ports"][0]["host_ip"] == "127.0.0.1"
    assert out["services"]["bot"]["command"] == ["python", "-m", "grocery_sync.bot"]


def test_both_entry_points_import(image):
    r = docker("run", "--rm", image, "python", "-c",
               "import grocery_sync.bot, grocery_sync.api, os; print(os.getuid())")
    assert r.stdout.strip() != "0", "runs as a non-root user"


def test_api_health_on_fresh_volume(image):
    name = f"grocery-sync-test-{uuid.uuid4().hex[:8]}"
    volume = f"{name}-data"
    docker("run", "-d", "--name", name, "-v", f"{volume}:/data",
           "-p", "127.0.0.1::8000", image)
    try:
        port = docker("port", name, "8000/tcp").stdout.strip().rsplit(":", 1)[1]
        deadline = time.time() + 30
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                    assert json.load(r) == {"status": "ok", "db": "ok"}
                    break
            except OSError:
                if time.time() > deadline:
                    raise AssertionError(docker("logs", name, check=False).stderr)
                time.sleep(0.5)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as r:
            assert r.status == 200
    finally:
        docker("rm", "-f", name, check=False)
        docker("volume", "rm", "-f", volume, check=False)


def test_tailscale_sidecar_overlay_is_valid():
    if not (ROOT / ".env").exists():
        pytest.skip("no .env yet: compose's env_file can't be resolved")
    out = json.loads(docker(
        "compose", "-f", str(ROOT / "compose.yaml"), "-f", str(ROOT / "compose.tailscale.yaml"),
        "config", "--format", "json",
    ).stdout)
    ts = out["services"]["tailscale"]
    assert ts["environment"]["TS_SERVE_CONFIG"] == "/config/serve.json"
    serve = json.loads((ROOT / "tailscale" / "serve.json").read_text())
    [handler] = serve["Web"].values()
    assert handler["Handlers"]["/"]["Proxy"] == "http://api:8000"
    # The overlay must not change how the API is exposed on the host.
    assert out["services"]["api"]["ports"][0]["host_ip"] == "127.0.0.1"


@pytest.mark.parametrize("overlays", [[], ["compose.tailscale.yaml"]])
def test_home_hub_overlay_joins_only_api_to_external_network(overlays):
    if not (ROOT / ".env").exists():
        pytest.skip("no .env yet: compose's env_file can't be resolved")
    files = ["compose.yaml", *overlays, "compose.home-hub.yaml"]
    args = [arg for name in files for arg in ("-f", str(ROOT / name))]
    out = json.loads(docker("compose", *args, "config", "--format", "json").stdout)
    assert set(out["services"]["api"]["networks"]) == {"default", "home-hub"}
    assert set(out["services"]["bot"]["networks"]) == {"default"}
    assert out["networks"]["home-hub"]["external"] is True
    assert out["networks"]["home-hub"]["name"] == "home-hub"
