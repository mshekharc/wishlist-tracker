"""MCP server for Amazon.in wishlist rankings, deal discovery, targets, and events."""
from __future__ import annotations

from contextlib import closing
import argparse
import hmac
import os
import pathlib
import sys
import time
from typing import Any
from urllib.parse import parse_qs

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ModuleNotFoundError:  # pragma: no cover - mcp<2 compatibility
    from mcp.server.fastmcp import FastMCP  # type: ignore[no-redef]

import store

DB_PATH: pathlib.Path | None = None
_NOW_TS: int | None = None

mcp = FastMCP(
    "wishlist-tracker",
    instructions=(
        "Query Amazon.in wishlist items ranked by distance from their 1-year low, "
        "find best buys within a budget, inspect price history, manage price targets, "
        "and review recent price/stock events."
    ),
)


def _db_path() -> pathlib.Path | None:
    if DB_PATH is not None:
        return DB_PATH
    env_db = os.environ.get("WT_DB_PATH")
    return pathlib.Path(env_db) if env_db else None


def _compact_item(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "asin": item["asin"],
        "title": item["title"],
        "url": item["url"],
        "verdict": item["verdict"],
        "source": item["source"],
        "current": item["current"],
        "low": item["low"],
        "high": item["high"],
        "avg": item["avg"],
        "pct_above_low": item["pct_above_low"],
        "save_vs_avg": item["save_vs_avg"],
    }


def _downsample_points(points: list[tuple[int, float]], max_points: int = 60) -> list[dict[str, Any]]:
    if not points:
        return []
    if len(points) <= max_points:
        selected = points
    else:
        indices = sorted({round(i * (len(points) - 1) / (max_points - 1)) for i in range(max_points)})
        selected = [points[idx] for idx in indices]
    return [
        {"ts_utc": store.iso_utc(ts), "price_inr": round(price, 2)}
        for ts, price in selected
    ]


@mcp.tool()
def arrange_wishlist(
    verdict: str | None = None,
    limit: int = 50,
    max_price: float | None = None,
) -> dict[str, Any]:
    """Arrange wishlist items by verdict priority and distance from 1-year low."""
    items = store.all_item_stats(db_path=_db_path(), now_ts=_NOW_TS)
    counts = {k: 0 for k in store.VERDICT_ORDER}
    for item in items:
        counts[item["verdict"]] = counts.get(item["verdict"], 0) + 1

    items.sort(
        key=lambda x: (
            store.VERDICT_ORDER.get(x["verdict"], 99),
            x["pct_above_low"] if x["pct_above_low"] is not None else 9e9,
            -(x["save_vs_avg"] or 0),
            x["asin"],
        )
    )

    verdict_filter = verdict.strip().upper() if verdict else None
    filtered = [
        item
        for item in items
        if (verdict_filter is None or item["verdict"] == verdict_filter)
        and (max_price is None or (item["current"] is not None and item["current"] <= max_price))
    ]
    sliced = [_compact_item(item) for item in filtered[: max(0, limit)]]
    return {
        "total_wishlist": len(items),
        "total_matching": len(filtered),
        "returned": len(sliced),
        "counts": counts,
        "items": sliced,
    }


@mcp.tool()
def best_buys(
    budget_inr: float | None = None,
    limit: int = 15,
) -> dict[str, Any]:
    """Return BUY/GOOD items ranked by save_vs_avg, optionally fitting within budget_inr."""
    items = store.all_item_stats(db_path=_db_path(), now_ts=_NOW_TS)
    candidates = [
        item
        for item in items
        if item["verdict"] in ("BUY", "GOOD") and item["current"] is not None
    ]
    candidates.sort(
        key=lambda x: (
            -(x["save_vs_avg"] or 0),
            x["pct_above_low"] if x["pct_above_low"] is not None else 9e9,
            x["current"],
            x["asin"],
        )
    )

    cap = max(0, limit)
    picked: list[dict[str, Any]] = []
    total = 0.0
    if budget_inr is not None:
        for item in candidates:
            if len(picked) >= cap:
                break
            price = float(item["current"])
            if total + price <= budget_inr:
                picked.append(_compact_item(item))
                total += price
        return {
            "budget_inr": round(float(budget_inr), 2),
            "total_inr": round(total, 2),
            "remaining_inr": round(float(budget_inr) - total, 2),
            "count": len(picked),
            "items": picked,
        }

    picked = [_compact_item(item) for item in candidates[:cap]]
    total = round(sum(float(item["current"]) for item in picked), 2)
    return {
        "budget_inr": None,
        "total_inr": total,
        "count": len(picked),
        "items": picked,
    }


@mcp.tool()
def price_history(query: str) -> dict[str, Any]:
    """Match an item by ASIN or title substring and return 365-day stats + up to 60 points."""
    db = _db_path()
    item = store.find_item(query, db_path=db)
    if item is None:
        return {"error": f"No item found matching {query!r}"}

    asin = item["asin"]
    src, pts = store.get_series_points(asin, db_path=db, now_ts=_NOW_TS)
    item_stats = store.stats(asin, db_path=db, now_ts=_NOW_TS)
    item_stats["last_ts_utc"] = store.iso_utc(item_stats.pop("last_ts", None))
    sampled = _downsample_points(pts, max_points=60)
    return {
        "asin": asin,
        "title": item["title"],
        "url": item["url"],
        "source": src,
        "stats": item_stats,
        "total_points": len(pts),
        "returned_points": len(sampled),
        "points": sampled,
    }


@mcp.tool()
def set_target(query: str, target_inr: float) -> dict[str, Any]:
    """Set or update a target price (INR) for an item matched by ASIN or title substring."""
    if target_inr <= 0:
        return {"error": "target_inr must be greater than 0"}
    db = _db_path()
    item = store.find_item(query, db_path=db)
    if item is None:
        return {"error": f"No item found matching {query!r}"}

    asin = item["asin"]
    now_ts = int(time.time()) if _NOW_TS is None else int(_NOW_TS)
    with closing(store.init_db(db)) as conn, conn:
        conn.execute(
            """
            INSERT INTO targets (asin, target_inr, created)
            VALUES (?, ?, ?)
            ON CONFLICT(asin) DO UPDATE SET
                target_inr = excluded.target_inr,
                created = excluded.created
            """,
            (asin, float(target_inr), now_ts),
        )
        conn.commit()

    st = store.stats(asin, db_path=db, now_ts=_NOW_TS)
    current = st["current"]
    return {
        "asin": asin,
        "title": item["title"],
        "url": item["url"],
        "target_inr": round(float(target_inr), 2),
        "current": current,
        "verdict": st["verdict"],
        "hit": current is not None and current <= float(target_inr),
        "created": store.iso_utc(now_ts),
    }


@mcp.tool()
def list_targets() -> dict[str, Any]:
    """List all configured price targets with current prices and hit status."""
    db = _db_path()
    with closing(store.init_db(db)) as conn, conn:
        rows = conn.execute(
            """
            SELECT t.asin, t.target_inr, t.created, i.title, i.url
            FROM targets t
            LEFT JOIN items i ON i.asin = t.asin
            ORDER BY t.created DESC, t.asin ASC
            """
        ).fetchall()

    targets: list[dict[str, Any]] = []
    for row in rows:
        asin = row["asin"]
        st = store.stats(asin, db_path=db, now_ts=_NOW_TS)
        current = st["current"]
        target_inr = round(float(row["target_inr"]), 2)
        targets.append(
            {
                "asin": asin,
                "title": row["title"] or "",
                "url": row["url"] or store.amazon_url(asin),
                "target_inr": target_inr,
                "current": current,
                "verdict": st["verdict"],
                "hit": current is not None and current <= target_inr,
                "created": store.iso_utc(int(row["created"])),
            }
        )
    return {"count": len(targets), "targets": targets}


@mcp.tool()
def whats_new(since_hours: int = 24) -> dict[str, Any]:
    """Return price/stock events recorded in the last `since_hours` hours."""
    db = _db_path()
    ref_ts = int(time.time()) if _NOW_TS is None else int(_NOW_TS)
    cutoff = ref_ts - max(0, int(since_hours)) * 3600
    with closing(store.init_db(db)) as conn, conn:
        rows = conn.execute(
            """
            SELECT e.id, e.ts_utc, e.asin, e.kind, e.detail, i.title, i.url
            FROM events e
            LEFT JOIN items i ON i.asin = e.asin
            WHERE e.ts_utc >= ?
            ORDER BY e.ts_utc DESC, e.id DESC
            """,
            (cutoff,),
        ).fetchall()

    events = [
        {
            "id": int(row["id"]),
            "ts_utc": store.iso_utc(int(row["ts_utc"])),
            "asin": row["asin"],
            "title": row["title"] or "",
            "url": row["url"] or store.amazon_url(row["asin"]),
            "kind": row["kind"],
            "detail": row["detail"],
        }
        for row in rows
    ]
    return {"since_hours": since_hours, "count": len(events), "events": events}


class BearerAuthMiddleware:
    """Authenticate HTTP requests using a bearer token or the connector's query key."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self._token = token.encode("utf-8")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        scheme, _, presented = headers.get(b"authorization", b"").partition(b" ")
        # Alternative: key in the URL query (?key=...), for clients whose API-key field
        # gets mangled by browser password autofill.
        qs = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        url_key = (qs.get("key") or [""])[0].encode("utf-8")
        if url_key and hmac.compare_digest(url_key, self._token):
            await self.app(scope, receive, send)
            return
        if scheme.lower() != b"bearer" or not hmac.compare_digest(presented, self._token):
            print("auth rejected", file=sys.stderr, flush=True)
            resp = JSONResponse({"error": "Unauthorized"}, status_code=401)
            await resp(scope, receive, send)
            return
        await self.app(scope, receive, send)


def build_http_app(token: str):
    """Create the localhost-only Streamable HTTP Starlette app with Bearer auth."""
    app = mcp.streamable_http_app(host="127.0.0.1")
    app.add_middleware(BearerAuthMiddleware, token=token)
    return app


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Wishlist Tracker MCP server")
    transport = parser.add_mutually_exclusive_group()
    transport.add_argument("--stdio", action="store_true", help="Run over stdio (default)")
    transport.add_argument("--http", action="store_true", help="Run Streamable HTTP (see --host)")
    parser.add_argument("--port", type=int, default=8765, help="HTTP port (default: 8765)")
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="HTTP bind address (default: 127.0.0.1). Bind a private interface only, behind a "
        "reverse proxy or tunnel that sends Host: 127.0.0.1:<port>; the token check still applies.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.http:
        token = os.environ.get("WT_MCP_TOKEN", "")
        if not token:
            print("Error: WT_MCP_TOKEN environment variable is required in --http mode.", file=sys.stderr)
            return 2
        import uvicorn

        app = build_http_app(token)
        uvicorn.run(app, host=args.host, port=args.port, log_level="info", access_log=False)  # no access log: URLs may carry the key
        return 0

    mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
