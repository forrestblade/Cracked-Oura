"""backend/src/api/main.py LocalOnlyMiddleware: CORS alone lets other web
pages send requests (they just cannot read the answer), and a DNS-rebinding
page is same-origin under its own host name. The middleware refuses both."""
from __future__ import annotations

import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from backend.src.api import claude, main, routes

BASE = "http://127.0.0.1:8000"
client = TestClient(main.app, base_url=BASE)


@pytest.fixture
def logouts(monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(claude.claude_auth, "logout", lambda: calls.append(1))
    return calls


def logout(**headers):
    return client.post("/api/claude/auth/logout", headers=headers)


@pytest.mark.parametrize("origin", ["https://evil.example", "null",
                                    "http://localhost:3000",
                                    "http://127.0.0.1:8000.evil.example"])
def test_foreign_origin_post_is_refused_before_the_route(logouts, origin):
    r = logout(Origin=origin)
    assert r.status_code == 403
    assert logouts == []


@pytest.mark.parametrize("origin", ["http://localhost:5173",
                                    "http://127.0.0.1:8000",
                                    "HTTP://LOCALHOST:8000"])
def test_localhost_origin_post_is_allowed(logouts, origin):
    r = logout(Origin=origin)
    assert r.status_code == 200
    assert logouts == [1]


def test_no_origin_post_is_allowed(logouts):
    # The packaged Electron app (file://) sends no Origin; nor do curl and
    # the ringlink scripts.
    r = logout()
    assert r.status_code == 200
    assert logouts == [1]


@pytest.mark.parametrize("host", ["localhost:8000", "127.0.0.1:8000",
                                  "[::1]:8000", "LocalHost:8000"])
def test_local_hosts_are_allowed(host):
    r = client.get("/api/ring/status", headers={"Host": host})
    assert r.status_code == 200


@pytest.mark.parametrize("host", ["evil.example:8000", "evil.example",
                                  "127.0.0.1", "localhost:80",
                                  "127.0.0.1:8001", "testserver", ""])
def test_rebinding_host_is_refused(host):
    # A rebound name resolves to 127.0.0.1 but the browser still sends its
    # own name as Host, and it sends no Origin on same-origin GETs.
    r = client.get("/api/ring/status", headers={"Host": host})
    assert r.status_code == 403


def test_foreign_zip_upload_never_reaches_ingest(monkeypatch):
    called: list[int] = []
    monkeypatch.setattr(routes, "OuraParser",
                        lambda *a, **k: called.append(1))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("x.json", "{}")
    r = client.post("/api/ingest/zip",
                    headers={"Origin": "https://evil.example"},
                    files={"file": ("x.zip", buf.getvalue(),
                                    "application/zip")})
    assert r.status_code == 403
    assert r.text == "origin not allowed"
    assert called == []


def test_request_refusal_names_the_reason():
    assert main.request_refusal(None, "127.0.0.1:8000") is None
    assert main.request_refusal("https://x.test", "127.0.0.1:8000") == \
        "origin not allowed"
    assert main.request_refusal(None, "x.test:8000") == "host not allowed"
    assert main.request_refusal(None, None) == "host not allowed"
