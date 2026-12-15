"""Import Keepa raw JSON history and newest wishlist CSV into SQLite."""
from __future__ import annotations

import csv
import datetime
import glob
import json
import pathlib
from typing import Any

import store

HERE = pathlib.Path(__file__).resolve().parent
KEEPA_EPOCH_OFFSET = 21564000


def keepa_to_unix(keepa_time: int) -> int:
    """Convert Keepa minutes-since-2011-01-01-UTC to Unix epoch seconds."""
    return (int(keepa_time) + KEEPA_EPOCH_OFFSET) * 60


def find_newest_wishlist(root: pathlib.Path | None = None) -> pathlib.Path | None:
    base = root if root is not None else HERE
    candidates = sorted(base.glob("wishlist_[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].csv"))
    return candidates[-1] if candidates else None


def _csv_date_ts(csv_path: pathlib.Path) -> int:
    stem = csv_path.stem
    try:
        date_part = stem.split("_", 1)[1]
        d = datetime.date.fromisoformat(date_part)
        return int(datetime.datetime(d.year, d.month, d.day, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
    except (IndexError, ValueError):
        return int(datetime.datetime.now(datetime.timezone.utc).timestamp())


def _extract_products(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [p for p in payload if isinstance(p, dict)]
    if isinstance(payload, dict) and isinstance(payload.get("products"), list):
        return [p for p in payload["products"] if isinstance(p, dict)]
    return []


def import_history(
    *,
    keepa_dir: pathlib.Path | str | None = None,
    wishlist_csv: pathlib.Path | str | None = None,
    db_path: pathlib.Path | str | None = None,
    root_dir: pathlib.Path | str | None = None,
) -> dict[str, Any]:
    """Import keepa_raw/*.json prices and newest wishlist CSV items into SQLite."""
    base = pathlib.Path(root_dir) if root_dir is not None else HERE
    kdir = pathlib.Path(keepa_dir) if keepa_dir is not None else base / "keepa_raw"
    wl_path = pathlib.Path(wishlist_csv) if wishlist_csv is not None else find_newest_wishlist(base)

    wishlist_items: dict[str, dict[str, Any]] = {}
    wl_ts: int | None = None
    if wl_path is not None and wl_path.exists():
        wl_ts = _csv_date_ts(wl_path)
        with open(wl_path, encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                asin = (row.get("asin") or "").strip()
                if not asin:
                    continue
                wishlist_items[asin] = {
                    "asin": asin,
                    "title": (row.get("title") or "").strip(),
                    "url": store.amazon_url(asin),
                }

    json_files = sorted(glob.glob(str(kdir / "*.json"))) if kdir.exists() else []
    item_meta: dict[str, dict[str, Any]] = {}
    for asin, info in wishlist_items.items():
        item_meta[asin] = {
            "asin": asin,
            "title": info["title"],
            "url": info["url"],
            "first_seen": wl_ts,
            "last_seen": wl_ts,
            "on_wishlist": 1,
        }

    conn = store.init_db(db_path)
    total_products = 0
    total_candidate_points = 0
    skipped_oos = 0
    min_ts: int | None = None
    max_ts: int | None = None

    before_changes = conn.total_changes
    try:
        for file_path in json_files:
            with open(file_path, encoding="utf-8") as fh:
                payload = json.load(fh)
            products = _extract_products(payload)
            price_batch: list[tuple[str, int, str, float]] = []

            for product in products:
                asin = (product.get("asin") or "").strip()
                if not asin:
                    continue
                total_products += 1
                if asin not in item_meta:
                    item_meta[asin] = {
                        "asin": asin,
                        "title": (product.get("title") or "").strip(),
                        "url": store.amazon_url(asin),
                        "first_seen": wl_ts,
                        "last_seen": wl_ts,
                        "on_wishlist": 0,
                    }
                elif not item_meta[asin]["title"] and product.get("title"):
                    item_meta[asin]["title"] = str(product["title"]).strip()

                csv_arr = product.get("csv") or []
                for idx, source in ((0, "amazon"), (1, "new")):
                    if idx >= len(csv_arr) or not isinstance(csv_arr[idx], list):
                        continue
                    series = csv_arr[idx]
                    for pos in range(0, len(series) - 1, 2):
                        keepa_time = series[pos]
                        raw_price = series[pos + 1]
                        if keepa_time is None or raw_price is None or raw_price < 0:
                            skipped_oos += 1
                            continue
                        ts_utc = keepa_to_unix(keepa_time)
                        price_inr = raw_price / 100.0
                        price_batch.append((asin, ts_utc, source, price_inr))
                        total_candidate_points += 1

                        if min_ts is None or ts_utc < min_ts:
                            min_ts = ts_utc
                        if max_ts is None or ts_utc > max_ts:
                            max_ts = ts_utc
                        meta = item_meta[asin]
                        if meta["first_seen"] is None or ts_utc < meta["first_seen"]:
                            meta["first_seen"] = ts_utc
                        if meta["last_seen"] is None or ts_utc > meta["last_seen"]:
                            meta["last_seen"] = ts_utc

            if price_batch:
                conn.executemany(
                    "INSERT OR IGNORE INTO prices (asin, ts_utc, source, price_inr) "
                    "VALUES (?, ?, ?, ?)",
                    price_batch,
                )

        if item_meta:
            conn.executemany(
                """
                INSERT INTO items (asin, title, url, first_seen, last_seen, on_wishlist)
                VALUES (:asin, :title, :url, :first_seen, :last_seen, :on_wishlist)
                ON CONFLICT(asin) DO UPDATE SET
                    title = CASE
                        WHEN excluded.title != '' THEN excluded.title
                        ELSE items.title
                    END,
                    url = excluded.url,
                    first_seen = CASE
                        WHEN items.first_seen IS NULL THEN excluded.first_seen
                        WHEN excluded.first_seen IS NULL THEN items.first_seen
                        WHEN excluded.first_seen < items.first_seen THEN excluded.first_seen
                        ELSE items.first_seen
                    END,
                    last_seen = CASE
                        WHEN items.last_seen IS NULL THEN excluded.last_seen
                        WHEN excluded.last_seen IS NULL THEN items.last_seen
                        WHEN excluded.last_seen > items.last_seen THEN excluded.last_seen
                        ELSE items.last_seen
                    END,
                    on_wishlist = MAX(items.on_wishlist, excluded.on_wishlist)
                """,
                list(item_meta.values()),
            )
        conn.commit()
        inserted_changes = conn.total_changes - before_changes
        item_count = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        price_count = conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0]
        date_row = conn.execute("SELECT MIN(ts_utc), MAX(ts_utc) FROM prices").fetchone()
    finally:
        conn.close()

    summary = {
        "files_processed": len(json_files),
        "products_seen": total_products,
        "wishlist_items": len(wishlist_items),
        "candidate_points": total_candidate_points,
        "skipped_oos": skipped_oos,
        "db_items": int(item_count),
        "db_prices": int(price_count),
        "db_changes": int(inserted_changes),
        "min_ts_utc": date_row[0],
        "max_ts_utc": date_row[1],
        "min_date": store.iso_utc(date_row[0]),
        "max_date": store.iso_utc(date_row[1]),
    }
    return summary


if __name__ == "__main__":
    result = import_history()
    print(
        f"Imported {result['files_processed']} Keepa file(s), "
        f"{result['products_seen']} product record(s), "
        f"{result['wishlist_items']} wishlist item(s)."
    )
    print(
        f"DB totals: items={result['db_items']}, prices={result['db_prices']}, "
        f"skipped_oos={result['skipped_oos']}, "
        f"range={result['min_date']} .. {result['max_date']}"
    )
