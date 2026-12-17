"""backend/src/api/main.py CORS: only the app's own origins may read the API."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.src.api import main

# No `with`: the lifespan (logging, config, database) is not needed here.
# The base URL sets the Host header the app accepts (see test_local_only.py).
client = TestClient(main.app, base_url="http://127.0.0.1:8000")

OWN = ["http://localhost:5173", "http://127.0.0.1:5173",
       "http://localhost:8000", "http://127.0.0.1:8000"]
# "null" is what sandboxed iframes and data: pages on any website send.
FOREIGN = ["https://evil.example", "http://localhost:3000", "null",
           "file://", "http://localhost.evil.example:5173"]


@pytest.mark.parametrize("origin", OWN)
def test_own_origin_may_read(origin):
    r = client.get("/api/ring/status", headers={"Origin": origin})
    assert r.headers.get("access-control-allow-origin") == origin


@pytest.mark.parametrize("origin", FOREIGN)
def test_foreign_origin_is_refused_with_no_cors_header(origin):
    r = client.get("/api/ring/status", headers={"Origin": origin})
    assert r.status_code == 403
    assert "access-control-allow-origin" not in r.headers


@pytest.mark.parametrize("origin", OWN)
def test_own_origin_preflight_passes(origin):
    r = client.options("/api/tags", headers={
        "Origin": origin,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })
    assert r.status_code == 200
    assert r.headers.get("access-control-allow-origin") == origin


@pytest.mark.parametrize("origin", FOREIGN)
def test_foreign_origin_preflight_is_refused(origin):
    r = client.options("/api/advisor/chat", headers={
        "Origin": origin,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })
    assert r.status_code == 403
    assert "access-control-allow-origin" not in r.headers


def test_no_origin_is_unaffected():
    # The packaged Electron app (file://) and curl send no Origin header.
    r = client.get("/api/ring/status")
    assert r.status_code == 200
    assert "access-control-allow-origin" not in r.headers


def test_extra_origins_from_env(monkeypatch):
    monkeypatch.setenv("CRACKED_OURA_CORS_ORIGINS",
                       " http://localhost:4173 ,,http://x.test ")
    assert main.allowed_origins()[-2:] == ["http://localhost:4173",
                                           "http://x.test"]
