"""Test setup: a fresh SQLite DB seeded from the real dataset, one app instance for the session
(the MCP session manager can only be started once per process)."""
from __future__ import annotations

import json
import os
import tempfile
from datetime import timedelta

import pytest

os.environ["TWIGGY_SKIP_DOTENV"] = "1"
_tmpdir = tempfile.mkdtemp(prefix="twiggy_test_")
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(_tmpdir, 'test.db')}"
os.environ.setdefault("LLM_API_KEY", "")
os.environ["SIM_SECONDS_PER_MINUTE"] = "60"

from fastapi.testclient import TestClient  # noqa: E402

from app import clock  # noqa: E402
from app.main import app  # noqa: E402

MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def make_user(client):
    def _make(diet="nonveg", allergens=None, city="Bengaluru", budget=None) -> str:
        r = client.post("/api/eval/token", json={"diet": diet, "allergens": allergens or [], "city": city, "budget": budget})
        assert r.status_code == 200, r.text
        return r.json()["token"]
    return _make


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def api(client):
    """Tiny REST helper: api(token).post('/api/cart/items', json=...)"""
    class _Api:
        def __init__(self, token):
            self.h = auth(token)

        def get(self, path, **kw):
            return client.get(path, headers=self.h, **kw)

        def post(self, path, **kw):
            return client.post(path, headers=self.h, **kw)

        def patch(self, path, **kw):
            return client.patch(path, headers=self.h, **kw)

        def delete(self, path, **kw):
            return client.delete(path, headers=self.h, **kw)
    return _Api


def _parse_mcp(resp) -> dict:
    ctype = resp.headers.get("content-type", "")
    if "text/event-stream" in ctype:
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
        raise AssertionError(f"No data in SSE response: {resp.text[:300]}")
    return resp.json()


@pytest.fixture
def mcp(client):
    """Raw JSON-RPC over Streamable HTTP (stateless server: no initialize handshake needed)."""
    counter = {"id": 0}

    def rpc(token: str | None, method: str, params: dict | None = None):
        counter["id"] += 1
        headers = dict(MCP_HEADERS)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        resp = client.post("/mcp", headers=headers,
                           json={"jsonrpc": "2.0", "id": counter["id"], "method": method, "params": params or {}})
        return resp

    def call(token: str, tool: str, args: dict | None = None) -> dict:
        resp = rpc(token, "tools/call", {"name": tool, "arguments": args or {}})
        assert resp.status_code == 200, resp.text
        body = _parse_mcp(resp)
        assert "result" in body, body
        return body["result"]

    rpc.call = call
    rpc.parse = _parse_mcp
    return rpc


@pytest.fixture
def advance_time(monkeypatch):
    """advance_time(seconds): move app.clock.now forward (confirmation TTL, order lifecycle)."""
    offset = {"s": 0.0}
    real_now = clock.now

    def fake_now():
        return real_now() + timedelta(seconds=offset["s"])

    monkeypatch.setattr(clock, "now", fake_now)

    def _advance(seconds: float):
        offset["s"] += seconds
    return _advance
