"""Record daily wishlist CSV snapshots and emit price/stock events."""
from __future__ import annotations

import csv
import datetime
import pathlib
import re
from typing import Any

import store

DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _parse_float(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    return num if num > 0 else None


def _snapshot_date(csv_path: pathlib.Path) -> datetime.date:
    m = DATE_RE.search(csv_path.name)
    if m:
        return datetime.date.fromisoformat(m.group(1))
    return datetime.datetime.now(datetime.timezone.utc).date()


def record_wishlist_snapshot(
    csv_path: pathlib.Path | str,
    *,
    db_path: pathlib.Path | str | None = None,
    snapshot_ts: int | None = None,
) -> dict[str, Any]:
    """Insert today's wishlist prices (source='wishlist') and record events."""
    path = pathlib.Path(csv_path)
    snap_date = _snapshot_date(path)
    day_start_ts = int(
        datetime.datetime(
            snap_date.year, snap_date.month, snap_date.day, 0, 0, 0, tzinfo=datetime.timezone.utc
        ).timestamp()
    )
    ts_utc = snapshot_ts if snapshot_ts is not None else day_start_ts + 12 * 3600
    yesterday_start_ts = day_start_ts - 86400
    year_start_ts = day_start_ts - 365 * 86400

    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))

    conn = store.init_db(db_path)
    prices_inserted = 0
    events_written: list[dict[str, Any]] = []

    def _emit_event(asin: str, kind: str, detail: str) -> None:
        exists = conn.execute(
            "SELECT 1 FROM events WHERE ts_utc = ? AND asin = ? AND kind = ? LIMIT 1",
            (ts_utc, asin, kind),
        ).fetchone()
        if exists:
            return
        conn.execute(
            "INSERT INTO events (ts_utc, asin, kind, detail) VALUES (?, ?, ?, ?)",
            (ts_utc, asin, kind, detail),
        )
        events_written.append({"ts_utc": ts_utc, "asin": asin, "kind": kind, "detail": detail})

    try:
        for row in rows:
            asin = (row.get("asin") or "").strip()
            if not asin:
                continue
            title = (row.get("title") or "").strip()
            url = store.amazon_url(asin)

            prior_item = conn.execute(
                "SELECT first_seen FROM items WHERE asin = ?", (asin,)
            ).fetchone()
            existed_before = prior_item is not None and (
                prior_item["first_seen"] is None or int(prior_item["first_seen"]) < day_start_ts
            )

            conn.execute(
                """
                INSERT INTO items (asin, title, url, first_seen, last_seen, on_wishlist)
                VALUES (?, ?, ?, ?, ?, 1)
                ON CONFLICT(asin) DO UPDATE SET
                    title = CASE WHEN excluded.title != '' THEN excluded.title ELSE items.title END,
                    url = excluded.url,
                    first_seen = COALESCE(items.first_seen, excluded.first_seen),
                    last_seen = MAX(COALESCE(items.last_seen, 0), excluded.last_seen),
                    on_wishlist = 1
                """,
                (asin, title, url, ts_utc, ts_utc),
            )

            price = _parse_float(row.get("wishlist_price") or row.get("price_inr"))
            if price is None:
                continue

            prev_min_row = conn.execute(
                "SELECT MIN(price_inr) AS min_p FROM prices "
                "WHERE asin = ? AND ts_utc >= ? AND ts_utc < ?",
                (asin, year_start_ts, day_start_ts),
            ).fetchone()
            prev_min = float(prev_min_row["min_p"]) if prev_min_row["min_p"] is not None else None

            had_yesterday = conn.execute(
                "SELECT 1 FROM prices WHERE asin = ? AND ts_utc >= ? AND ts_utc < ? LIMIT 1",
                (asin, yesterday_start_ts, day_start_ts),
            ).fetchone()

            target_row = conn.execute(
                "SELECT target_inr FROM targets WHERE asin = ?", (asin,)
            ).fetchone()
            target_inr = float(target_row["target_inr"]) if target_row else None

            cur = conn.execute(
                "INSERT OR IGNORE INTO prices (asin, ts_utc, source, price_inr) "
                "VALUES (?, ?, 'wishlist', ?)",
                (asin, ts_utc, price),
            )
            if cur.rowcount:
                prices_inserted += 1

            if prev_min is not None and price < prev_min:
                _emit_event(
                    asin,
                    "new_low",
                    f"₹{price:,.2f} below 365d min ₹{prev_min:,.2f}",
                )
            if existed_before and had_yesterday is None:
                _emit_event(
                    asin,
                    "back_in_stock",
                    f"Back in stock at ₹{price:,.2f}",
                )
            if target_inr is not None and price <= target_inr:
                _emit_event(
                    asin,
                    "target_hit",
                    f"₹{price:,.2f} <= target ₹{target_inr:,.2f}",
                )

        conn.commit()
    finally:
        conn.close()

    return {
        "date": snap_date.isoformat(),
        "ts_utc": ts_utc,
        "items_seen": len(rows),
        "prices_inserted": prices_inserted,
        "events_count": len(events_written),
        "events": events_written,
    }
