import pathlib
import sys
import time

import pytest

PROJECT_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import mcp_server
import store


@pytest.fixture
def temp_mcp_db(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    db_path = tmp_path / "mcp_test.db"
    monkeypatch.setattr(mcp_server, "DB_PATH", db_path)
    monkeypatch.setattr(mcp_server, "_NOW_TS", None)

    now = int(time.time())
    day = 86400

    with store.init_db(db_path) as conn:
        items = [
            ("B0BUYBIG01", "Demo Studio Headphones", store.amazon_url("B0BUYBIG01"), now - 100 * day, now, 1),
            ("B0BUYSML01", "Demo Travel Mouse", store.amazon_url("B0BUYSML01"), now - 100 * day, now, 1),
            ("B0GOOD0001", "Demo USB-C Hub", store.amazon_url("B0GOOD0001"), now - 100 * day, now, 1),
            ("B0WAIT0001", "Demo Reading Tablet", store.amazon_url("B0WAIT0001"), now - 100 * day, now, 1),
            ("B0OFFLIST1", "Archived Item", store.amazon_url("B0OFFLIST1"), now - 100 * day, now, 0),
        ]
        conn.executemany(
            "INSERT INTO items (asin, title, url, first_seen, last_seen, on_wishlist) VALUES (?, ?, ?, ?, ?, ?)",
            items,
        )

        # Headphones: BUY, current 20000, avg ~24500 (big save_vs_avg ~4500), 100 points for downsample test
        headphone_pts = [
            ("B0BUYBIG01", now - (100 - i) * day, "amazon", 25000.0 if i < 90 else 20000.0)
            for i in range(99)
        ]
        headphone_pts.append(("B0BUYBIG01", now - 3600, "amazon", 20000.0))

        # Mouse: BUY, current 1000, avg ~1350 (save_vs_avg ~350)
        mouse_pts = [
            ("B0BUYSML01", now - 90 * day, "amazon", 1500.0),
            ("B0BUYSML01", now - 30 * day, "amazon", 1000.0),
            ("B0BUYSML01", now - 3600, "amazon", 1010.0),
        ]

        # Hub: GOOD, current 2160, low 2000 (8% above low), avg ~2800 (save ~640)
        hub_pts = [
            ("B0GOOD0001", now - 90 * day, "new", 3000.0),
            ("B0GOOD0001", now - 30 * day, "new", 2000.0),
            ("B0GOOD0001", now - 3600, "new", 2160.0),
        ]

        # Tablet: WAIT, current 14000, low 10000
        tablet_pts = [
            ("B0WAIT0001", now - 60 * day, "amazon", 10000.0),
            ("B0WAIT0001", now - 3600, "amazon", 14000.0),
        ]

        # Off-wishlist item should not show up in arrange_wishlist / best_buys
        off_pts = [
            ("B0OFFLIST1", now - 60 * day, "amazon", 5000.0),
            ("B0OFFLIST1", now - 3600, "amazon", 1000.0),
        ]

        conn.executemany(
            "INSERT INTO prices (asin, ts_utc, source, price_inr) VALUES (?, ?, ?, ?)",
            headphone_pts + mouse_pts + hub_pts + tablet_pts + off_pts,
        )

        # Two events: one 2 hours ago, one 72 hours ago
        conn.executemany(
            "INSERT INTO events (ts_utc, asin, kind, detail) VALUES (?, ?, ?, ?)",
            [
                (now - 2 * 3600, "B0BUYSML01", "new_low", "Dropped to 1010"),
                (now - 72 * 3600, "B0WAIT0001", "back_in_stock", "Older event"),
            ],
        )
        conn.commit()
    return db_path


def test_arrange_wishlist_filters_and_order(temp_mcp_db: pathlib.Path) -> None:
    res = mcp_server.arrange_wishlist()
    assert res["total_wishlist"] == 4
    assert res["counts"]["BUY"] == 2
    assert res["counts"]["GOOD"] == 1
    assert res["counts"]["WAIT"] == 1
    assert [i["verdict"] for i in res["items"]] == ["BUY", "BUY", "GOOD", "WAIT"]
    assert all(i["url"].startswith("https://www.amazon.in/dp/") for i in res["items"])

    only_buy = mcp_server.arrange_wishlist(verdict="buy", max_price=2000, limit=5)
    assert only_buy["total_matching"] == 1
    assert only_buy["items"][0]["asin"] == "B0BUYSML01"


def test_best_buys_ranking_and_budget(temp_mcp_db: pathlib.Path) -> None:
    top = mcp_server.best_buys(limit=10)
    # Ranked by save_vs_avg desc: Headphones (~4500) > Hub (~640) > Mouse (~350)
    assert [i["asin"] for i in top["items"]] == ["B0BUYBIG01", "B0GOOD0001", "B0BUYSML01"]

    # Budget 3500 skips Headphones (20000), picks Hub (2160) + Mouse (1010) = 3170
    packed = mcp_server.best_buys(budget_inr=3500, limit=10)
    assert [i["asin"] for i in packed["items"]] == ["B0GOOD0001", "B0BUYSML01"]
    assert packed["total_inr"] == 3170.0
    assert packed["remaining_inr"] == 330.0


def test_price_history_matching_and_downsampling(temp_mcp_db: pathlib.Path) -> None:
    by_asin = mcp_server.price_history("B0BUYBIG01")
    assert by_asin["asin"] == "B0BUYBIG01"
    assert by_asin["total_points"] == 100
    assert by_asin["returned_points"] == 60
    assert len(by_asin["points"]) == 60
    assert by_asin["stats"]["verdict"] == "BUY"

    by_title = mcp_server.price_history("Demo USB-C")
    assert by_title["asin"] == "B0GOOD0001"
    assert by_title["source"] == "new"
    assert by_title["returned_points"] == 3

    missing = mcp_server.price_history("nonexistent-xyz")
    assert "error" in missing


def test_targets_and_whats_new(temp_mcp_db: pathlib.Path) -> None:
    set1 = mcp_server.set_target("Travel Mouse", 1100.0)
    assert set1["asin"] == "B0BUYSML01"
    assert set1["hit"] is True

    set2 = mcp_server.set_target("B0WAIT0001", 12000.0)
    assert set2["hit"] is False

    listed = mcp_server.list_targets()
    assert listed["count"] == 2
    by_asin = {t["asin"]: t for t in listed["targets"]}
    assert by_asin["B0BUYSML01"]["hit"] is True
    assert by_asin["B0WAIT0001"]["hit"] is False

    recent = mcp_server.whats_new(since_hours=24)
    assert recent["count"] == 1
    assert recent["events"][0]["asin"] == "B0BUYSML01"
    assert recent["events"][0]["kind"] == "new_low"

    week = mcp_server.whats_new(since_hours=96)
    assert week["count"] == 2


def _run_asgi_sync(app, scope, body: bytes = b""):
    """Drive a pure ASGI coroutine synchronously without creating event-loop sockets."""
    sent = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        sent.append(message)

    coro = app(scope, receive, send)
    try:
        while True:
            coro.send(None)
    except StopIteration:
        pass
    return sent


def test_http_requires_token_and_bearer_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WT_MCP_TOKEN", raising=False)
    assert mcp_server.main(["--http", "--port", "8765"]) == 2

    # Verify build_http_app constructs the localhost Starlette app with BearerAuthMiddleware
    app = mcp_server.build_http_app("test-secret-token")
    assert any(m.cls is mcp_server.BearerAuthMiddleware for m in app.user_middleware)

    reached = []

    async def dummy_downstream(scope, receive, send):
        reached.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    guarded = mcp_server.BearerAuthMiddleware(dummy_downstream, token="test-secret-token")

    def _scope(auth_header: str | None):
        headers = []
        if auth_header is not None:
            headers.append((b"authorization", auth_header.encode("latin-1")))
        return {"type": "http", "method": "POST", "path": "/mcp", "headers": headers}

    # Missing header -> 401
    res_missing = _run_asgi_sync(guarded, _scope(None))
    assert res_missing[0]["status"] == 401
    assert reached == []

    # Wrong token -> 401
    res_wrong = _run_asgi_sync(guarded, _scope("Bearer wrong"))
    assert res_wrong[0]["status"] == 401
    assert reached == []

    # Valid token -> forwarded to downstream ASGI app
    res_ok = _run_asgi_sync(guarded, _scope("Bearer test-secret-token"))
    assert res_ok[0]["status"] == 200
    assert reached == ["/mcp"]


@pytest.mark.parametrize(
    ("query", "status"),
    [(b"key=fixture%2Dkey", 204), (b"key=wrong", 401), (b"key=%C3%A9", 401)],
)
def test_http_query_key(query, status):
    reached = []

    async def downstream(scope, receive, send):
        reached.append(scope["path"])
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    guarded = mcp_server.BearerAuthMiddleware(downstream, token="fixture-key")
    scope = {"type": "http", "method": "POST", "path": "/mcp", "query_string": query}
    assert _run_asgi_sync(guarded, scope)[0]["status"] == status
    assert reached == (["/mcp"] if status == 204 else [])


def test_http_host_defaults_to_loopback():
    assert mcp_server.parse_args(["--http"]).host == "127.0.0.1"
    assert mcp_server.parse_args(["--http", "--host", "10.0.0.5"]).host == "10.0.0.5"
