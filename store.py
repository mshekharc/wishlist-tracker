"""SQLite data store and 1-year-low statistics for wishlist-tracker."""
from __future__ import annotations

from contextlib import closing
import datetime
import pathlib
import sqlite3
import time
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
DEFAULT_DB_PATH = HERE / "data" / "tracker.db"

BUY_PCT = 3.0
GOOD_PCT = 10.0
SOURCE_PREFERENCE = ("amazon", "new", "wishlist")
VERDICT_ORDER = {
    "BUY": 0,
    "GOOD": 1,
    "WAIT": 2,
    "STEADY": 3,
    "NO HISTORY": 4,
    "UNAVAILABLE": 5,
}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS items (
    asin TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    first_seen INTEGER,
    last_seen INTEGER,
    on_wishlist INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS prices (
    asin TEXT NOT NULL,
    ts_utc INTEGER NOT NULL,
    source TEXT NOT NULL CHECK(source IN ('amazon', 'new', 'wishlist')),
    price_inr REAL NOT NULL,
    PRIMARY KEY (asin, ts_utc, source)
);

CREATE TABLE IF NOT EXISTS targets (
    asin TEXT PRIMARY KEY,
    target_inr REAL NOT NULL,
    created INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc INTEGER NOT NULL,
    asin TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('new_low', 'back_in_stock', 'target_hit')),
    detail TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_prices_asin_source_ts
    ON prices(asin, source, ts_utc);
CREATE INDEX IF NOT EXISTS idx_prices_ts
    ON prices(ts_utc);
CREATE INDEX IF NOT EXISTS idx_events_ts
    ON events(ts_utc);
"""


def resolve_db_path(db_path: pathlib.Path | str | None = None) -> pathlib.Path:
    return pathlib.Path(db_path) if db_path is not None else DEFAULT_DB_PATH


def get_connection(db_path: pathlib.Path | str | None = None) -> sqlite3.Connection:
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db(db_path: pathlib.Path | str | None = None) -> sqlite3.Connection:
    conn = get_connection(db_path)
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    return conn


def iso_utc(ts_utc: int | None) -> str | None:
    if ts_utc is None:
        return None
    return datetime.datetime.fromtimestamp(ts_utc, tz=datetime.timezone.utc).isoformat()


def amazon_url(asin: str) -> str:
    return f"https://www.amazon.in/dp/{asin}"


def _time_weighted_avg(points: list[tuple[int, float]], end_ts: int) -> float:
    if len(points) == 1:
        return points[0][1]
    weighted_sum = 0.0
    total_dt = 0
    for idx, (ts, price) in enumerate(points):
        next_ts = points[idx + 1][0] if idx + 1 < len(points) else max(end_ts, ts)
        dt = max(0, next_ts - ts)
        weighted_sum += price * dt
        total_dt += dt
    if total_dt > 0:
        return weighted_sum / total_dt
    return sum(p for _, p in points) / len(points)


def compute_verdict(
    current: float | None,
    low: float | None,
    high: float | None,
    avg: float | None,
    pct_above_low: float | None,
) -> str:
    """Apply the exact verdict rules from tracker.arrange."""
    if current is None:
        return "UNAVAILABLE"
    if low is None:
        return "NO HISTORY"
    if (high if high is not None else low) <= low * 1.03:
        return "STEADY"
    if pct_above_low is not None and pct_above_low <= BUY_PCT:
        return "BUY"
    if pct_above_low is not None and pct_above_low <= GOOD_PCT and avg and current < avg:
        return "GOOD"
    return "WAIT"


def _compute_stats_from_series(
    asin: str,
    series_map: dict[str, list[tuple[int, float]]],
    now_ts: int,
) -> dict[str, Any]:
    chosen_source: str | None = None
    points: list[tuple[int, float]] = []
    for src in SOURCE_PREFERENCE:
        pts = series_map.get(src)
        if pts:
            chosen_source = src
            points = pts
            break

    if not points:
        return {
            "asin": asin,
            "source": None,
            "current": None,
            "low": None,
            "high": None,
            "avg": None,
            "pct_above_low": None,
            "save_vs_avg": None,
            "verdict": "UNAVAILABLE",
            "points_count": 0,
            "last_ts": None,
        }

    current = round(points[-1][1], 2)
    last_ts = points[-1][0]

    # A single wishlist-only snapshot has a current price but no price history.
    if chosen_source == "wishlist" and len(points) < 2:
        return {
            "asin": asin,
            "source": chosen_source,
            "current": current,
            "low": None,
            "high": None,
            "avg": None,
            "pct_above_low": None,
            "save_vs_avg": None,
            "verdict": "NO HISTORY",
            "points_count": len(points),
            "last_ts": last_ts,
        }

    low = round(min(p for _, p in points), 2)
    high = round(max(p for _, p in points), 2)
    avg = round(_time_weighted_avg(points, now_ts), 2)
    pct_above_low = round((current / low - 1.0) * 100.0, 1) if low > 0 else None
    save_vs_avg = round(avg - current) if avg is not None else None
    verdict = compute_verdict(current, low, high, avg, pct_above_low)

    return {
        "asin": asin,
        "source": chosen_source,
        "current": current,
        "low": low,
        "high": high,
        "avg": avg,
        "pct_above_low": pct_above_low,
        "save_vs_avg": save_vs_avg,
        "verdict": verdict,
        "points_count": len(points),
        "last_ts": last_ts,
    }


def get_series_points(
    asin: str,
    days: int = 365,
    *,
    db_path: pathlib.Path | str | None = None,
    now_ts: int | None = None,
) -> tuple[str | None, list[tuple[int, float]]]:
    """Return (chosen_source, [(ts_utc, price_inr), ...]) for an ASIN within `days`."""
    ref_ts = int(time.time()) if now_ts is None else int(now_ts)
    since_ts = ref_ts - days * 86400
    with closing(init_db(db_path)) as conn, conn:
        for src in SOURCE_PREFERENCE:
            if now_ts is None:
                rows = conn.execute(
                    "SELECT ts_utc, price_inr FROM prices "
                    "WHERE asin = ? AND source = ? AND ts_utc >= ? "
                    "ORDER BY ts_utc ASC",
                    (asin, src, since_ts),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT ts_utc, price_inr FROM prices "
                    "WHERE asin = ? AND source = ? AND ts_utc >= ? AND ts_utc <= ? "
                    "ORDER BY ts_utc ASC",
                    (asin, src, since_ts, ref_ts),
                ).fetchall()
            if rows:
                return src, [(int(r["ts_utc"]), float(r["price_inr"])) for r in rows]
    return None, []


def stats(
    asin: str,
    days: int = 365,
    *,
    db_path: pathlib.Path | str | None = None,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Compute 1-year-low statistics and verdict for a single ASIN."""
    ref_ts = int(time.time()) if now_ts is None else int(now_ts)
    src, pts = get_series_points(asin, days=days, db_path=db_path, now_ts=now_ts)
    series_map = {src: pts} if src is not None else {}
    return _compute_stats_from_series(asin, series_map, ref_ts)


def all_item_stats(
    days: int = 365,
    *,
    on_wishlist_only: bool = True,
    db_path: pathlib.Path | str | None = None,
    now_ts: int | None = None,
) -> list[dict[str, Any]]:
    """Compute stats and metadata for all items in one pass."""
    ref_ts = int(time.time()) if now_ts is None else int(now_ts)
    since_ts = ref_ts - days * 86400

    with closing(init_db(db_path)) as conn, conn:
        item_sql = "SELECT asin, title, url, first_seen, last_seen, on_wishlist FROM items"
        if on_wishlist_only:
            item_sql += " WHERE on_wishlist = 1"
        item_rows = conn.execute(item_sql).fetchall()

        if now_ts is None:
            price_rows = conn.execute(
                "SELECT asin, source, ts_utc, price_inr FROM prices "
                "WHERE ts_utc >= ? ORDER BY asin, source, ts_utc ASC",
                (since_ts,),
            ).fetchall()
        else:
            price_rows = conn.execute(
                "SELECT asin, source, ts_utc, price_inr FROM prices "
                "WHERE ts_utc >= ? AND ts_utc <= ? ORDER BY asin, source, ts_utc ASC",
                (since_ts, ref_ts),
            ).fetchall()

    by_asin: dict[str, dict[str, list[tuple[int, float]]]] = {}
    for row in price_rows:
        asin = row["asin"]
        src = row["source"]
        by_asin.setdefault(asin, {}).setdefault(src, []).append(
            (int(row["ts_utc"]), float(row["price_inr"]))
        )

    results: list[dict[str, Any]] = []
    for item in item_rows:
        asin = item["asin"]
        st = _compute_stats_from_series(asin, by_asin.get(asin, {}), ref_ts)
        results.append(
            {
                "asin": asin,
                "title": item["title"],
                "url": item["url"],
                "on_wishlist": bool(item["on_wishlist"]),
                **st,
            }
        )
    return results


def find_item(
    query: str,
    *,
    db_path: pathlib.Path | str | None = None,
) -> dict[str, Any] | None:
    """Resolve an ASIN or case-insensitive title substring to a single item row."""
    q = (query or "").strip()
    if not q:
        return None
    with closing(init_db(db_path)) as conn, conn:
        row = conn.execute(
            "SELECT asin, title, url, first_seen, last_seen, on_wishlist "
            "FROM items WHERE UPPER(asin) = UPPER(?)",
            (q,),
        ).fetchone()
        if row is not None:
            return dict(row)

        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = conn.execute(
            "SELECT asin, title, url, first_seen, last_seen, on_wishlist "
            "FROM items WHERE title LIKE ? ESCAPE '\\' "
            "ORDER BY on_wishlist DESC, LENGTH(title) ASC, asin ASC LIMIT 1",
            (f"%{escaped}%",),
        ).fetchall()
        return dict(rows[0]) if rows else None
