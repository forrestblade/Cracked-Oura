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


def test_a_failed_zip_import_answers_without_file_bytes(monkeypatch):
    """The 500 detail was str(e) of whatever the import raised; an error
    whose text holds file bytes sent them back. Now it is brief(e)."""
    class Parser:
        def __init__(self, *a, **k):
            self.skipped = {}

        def parse_zip(self, path):
            raise ValueError("bad row " + "2026-01-01T00:00:00;60;rest\n" * 200)

    monkeypatch.setattr(routes, "OuraParser", Parser)
    r = client.post("/api/ingest/zip",
                    files={"file": ("x.zip", b"PK", "application/zip")})
    assert r.status_code == 500
    detail = r.json()["detail"]
    assert detail.startswith("ValueError: bad row") and len(detail) <= 200


def test_request_refusal_names_the_reason():
    assert main.request_refusal(None, "127.0.0.1:8000") is None
    assert main.request_refusal("https://x.test", "127.0.0.1:8000") == \
        "origin not allowed"
    assert main.request_refusal(None, "x.test:8000") == "host not allowed"
    assert main.request_refusal(None, None) == "host not allowed"


def _routes() -> list[tuple[str, str]]:
    """(method, path) for every route the app serves, path parameters
    filled with 1. Read from the OpenAPI schema so routers included later
    are listed too."""
    out = []
    for path, ops in main.app.openapi()["paths"].items():
        filled = path
        while "{" in filled:
            start = filled.index("{")
            filled = filled[:start] + "1" + filled[filled.index("}") + 1:]
        out.extend((m.upper(), filled) for m in ops)
    return out


WRITE_ROUTES = [r for r in _routes() if r[0] != "GET"]


def test_write_routes_are_listed():
    assert ("POST", "/api/ring/sync") in WRITE_ROUTES
    assert ("POST", "/api/ingest/zip") in WRITE_ROUTES
    assert ("DELETE", "/api/tags/1") in WRITE_ROUTES


@pytest.mark.parametrize("method, path", WRITE_ROUTES,
                         ids=[f"{m} {p}" for m, p in WRITE_ROUTES])
def test_every_write_route_refuses_a_foreign_origin(method, path):
    # The middleware answers before the route runs, so no route needs a
    # stub: "origin not allowed" is its text, not any route's. Should the
    # check ever be lost, the routes that do run write to the session's temp
    # data folder (tests/conftest.py), not to the real one: the database
    # binds its path at import, so a setenv here would not move it.
    r = client.request(method, path,
                       headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert r.text == "origin not allowed"


# GET routes are let through from any page that only sends a GET (a link,
# an <img>), so none of them may change data. This list pins them: a new
# GET route has to be added here by someone who checked it changes nothing.
READ_ONLY_GETS = {
    "/api/claude/auth/status", "/api/dashboard", "/api/days/1",
    "/api/query", "/api/ring/status", "/api/schema", "/api/tags",
    "/api/workouts",
}


def test_get_routes_are_the_known_read_only_ones():
    assert {p for m, p in _routes() if m == "GET"} == READ_ONLY_GETS


@pytest.mark.parametrize("origin, code", [
    ("https://evil.example", 1008),     # refused by the middleware
    ("http://localhost:5173", 1000),    # let through; no such route
])
def test_websocket_from_a_foreign_origin_is_refused(origin, code):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect("ws://127.0.0.1:8000/api/ws",
                                      headers={"Origin": origin}):
            pass
    assert e.value.code == code
