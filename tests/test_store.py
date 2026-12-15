import csv
import datetime
import json
import pathlib
import sys

import pytest

PROJECT_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import import_history
import snapshot
import store


def _unix_to_keepa(unix_seconds: int) -> int:
    return unix_seconds // 60 - 21564000


def _write_wishlist_csv(path: pathlib.Path, rows: list[dict[str, str]]) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=["asin", "title", "wishlist_price"])
        writer.writeheader()
        writer.writerows(rows)


def test_import_history_time_conversion_and_oos(tmp_path: pathlib.Path) -> None:
    keepa_dir = tmp_path / "keepa_raw"
    keepa_dir.mkdir()
    db_path = tmp_path / "data" / "tracker.db"

    # Keepa time 0 == 2011-01-01T00:00:00Z -> unix 1293840000
    assert import_history.keepa_to_unix(0) == 21564000 * 60
    assert import_history.keepa_to_unix(0) == 1293840000

    t1 = int(datetime.datetime(2026, 12, 1, 10, 0, tzinfo=datetime.timezone.utc).timestamp())
    t2 = int(datetime.datetime(2026, 12, 5, 10, 0, tzinfo=datetime.timezone.utc).timestamp())
    t3 = int(datetime.datetime(2026, 12, 10, 10, 0, tzinfo=datetime.timezone.utc).timestamp())

    products = [
        {
            "asin": "B00SYNTH01",
            "title": "Keepa Fallback Title",
            "csv": [
                [_unix_to_keepa(t1), 150000, _unix_to_keepa(t2), -1, _unix_to_keepa(t3), 125050],
                [_unix_to_keepa(t1), 160000, _unix_to_keepa(t2), -1],
            ],
        },
        {
            "asin": "B00SYNTH02",
            "title": "Not On Wishlist",
            "csv": [
                [],
                [_unix_to_keepa(t1), 99900],
            ],
        },
    ]
    (keepa_dir / "2026-12-10.json").write_text(json.dumps(products), encoding="utf-8")

    wl_csv = tmp_path / "wishlist_2026-12-10.csv"
    _write_wishlist_csv(
        wl_csv,
        [{"asin": "B00SYNTH01", "title": "Wishlist Canonical Title", "wishlist_price": "1250.5"}],
    )

    summary = import_history.import_history(
        keepa_dir=keepa_dir,
        wishlist_csv=wl_csv,
        db_path=db_path,
        root_dir=tmp_path,
    )
    assert summary["files_processed"] == 1
    assert summary["db_items"] == 2
    assert summary["db_prices"] == 4  # 2 amazon + 1 new for SYNTH01, 1 new for SYNTH02 (-1 skipped)
    assert summary["skipped_oos"] == 2

    # Re-importing the same files uses INSERT OR IGNORE and creates no duplicates.
    summary2 = import_history.import_history(
        keepa_dir=keepa_dir,
        wishlist_csv=wl_csv,
        db_path=db_path,
        root_dir=tmp_path,
    )
    assert summary2["db_prices"] == 4

    with store.init_db(db_path) as conn:
        item1 = conn.execute("SELECT * FROM items WHERE asin = 'B00SYNTH01'").fetchone()
        item2 = conn.execute("SELECT * FROM items WHERE asin = 'B00SYNTH02'").fetchone()
        assert item1["title"] == "Wishlist Canonical Title"
        assert item1["on_wishlist"] == 1
        assert item2["on_wishlist"] == 0

        prices1 = conn.execute(
            "SELECT ts_utc, source, price_inr FROM prices WHERE asin = 'B00SYNTH01' ORDER BY source, ts_utc"
        ).fetchall()
        assert [(r["ts_utc"], r["source"], r["price_inr"]) for r in prices1] == [
            (t1, "amazon", 1500.0),
            (t3, "amazon", 1250.5),
            (t1, "new", 1600.0),
        ]


def test_stats_verdicts_and_series_fallback(tmp_path: pathlib.Path) -> None:
    db_path = tmp_path / "tracker.db"
    now_ts = int(datetime.datetime(2026, 12, 13, 12, 0, tzinfo=datetime.timezone.utc).timestamp())
    day = 86400

    with store.init_db(db_path) as conn:
        rows = [
            # STEADY: high <= low * 1.03 (even though current is within 3% of low)
            ("B0STEADY01", now_ts - 60 * day, "amazon", 1000.0),
            ("B0STEADY01", now_ts - 30 * day, "amazon", 1030.0),
            ("B0STEADY01", now_ts - 1 * day, "amazon", 1010.0),
            # BUY: <= 3% above low, spread > 3%
            ("B0BUY00001", now_ts - 90 * day, "amazon", 1500.0),
            ("B0BUY00001", now_ts - 30 * day, "amazon", 1000.0),
            ("B0BUY00001", now_ts - 1 * day, "amazon", 1030.0),
            # GOOD: <= 10% above low and strictly below avg
            ("B0GOOD0001", now_ts - 90 * day, "amazon", 1500.0),
            ("B0GOOD0001", now_ts - 30 * day, "amazon", 1000.0),
            ("B0GOOD0001", now_ts - 1 * day, "amazon", 1090.0),
            # WAIT: <= 10% above low, but NOT below avg
            ("B0WAITAVG1", now_ts - 90 * day, "amazon", 1000.0),
            ("B0WAITAVG1", now_ts - 30 * day, "amazon", 1020.0),
            ("B0WAITAVG1", now_ts - 1 * day, "amazon", 1090.0),
            # WAIT: below avg, but > 10% above low
            ("B0WAITPCT1", now_ts - 90 * day, "amazon", 1500.0),
            ("B0WAITPCT1", now_ts - 30 * day, "amazon", 1000.0),
            ("B0WAITPCT1", now_ts - 1 * day, "amazon", 1150.0),
            # Series fallback: amazon is older than 365d -> falls back to new
            ("B0FALLNEW1", now_ts - 400 * day, "amazon", 800.0),
            ("B0FALLNEW1", now_ts - 20 * day, "new", 1200.0),
            ("B0FALLNEW1", now_ts - 10 * day, "new", 1000.0),
            ("B0FALLNEW1", now_ts - 1 * day, "new", 1020.0),
            # NO HISTORY: single wishlist snapshot only
            ("B0NOHIST01", now_ts - 1 * day, "wishlist", 499.0),
            # UNAVAILABLE: only older than 365d
            ("B0UNAVAIL1", now_ts - 400 * day, "amazon", 999.0),
        ]
        conn.executemany(
            "INSERT INTO prices (asin, ts_utc, source, price_inr) VALUES (?, ?, ?, ?)",
            rows,
        )
        conn.commit()

    assert store.stats("B0STEADY01", db_path=db_path, now_ts=now_ts)["verdict"] == "STEADY"
    buy_st = store.stats("B0BUY00001", db_path=db_path, now_ts=now_ts)
    assert buy_st["verdict"] == "BUY"
    assert buy_st["pct_above_low"] == 3.0
    assert buy_st["source"] == "amazon"

    good_st = store.stats("B0GOOD0001", db_path=db_path, now_ts=now_ts)
    assert good_st["verdict"] == "GOOD"
    assert good_st["current"] < good_st["avg"]

    assert store.stats("B0WAITAVG1", db_path=db_path, now_ts=now_ts)["verdict"] == "WAIT"
    assert store.stats("B0WAITPCT1", db_path=db_path, now_ts=now_ts)["verdict"] == "WAIT"

    fall_st = store.stats("B0FALLNEW1", db_path=db_path, now_ts=now_ts)
    assert fall_st["source"] == "new"
    assert fall_st["verdict"] == "BUY"

    no_hist_st = store.stats("B0NOHIST01", db_path=db_path, now_ts=now_ts)
    assert no_hist_st["verdict"] == "NO HISTORY"
    assert no_hist_st["current"] == 499.0

    unavail_st = store.stats("B0UNAVAIL1", db_path=db_path, now_ts=now_ts)
    assert unavail_st["verdict"] == "UNAVAILABLE"
    assert unavail_st["current"] is None


def test_snapshot_events(tmp_path: pathlib.Path) -> None:
    db_path = tmp_path / "tracker.db"
    day12_ts = int(datetime.datetime(2026, 12, 12, 12, 0, tzinfo=datetime.timezone.utc).timestamp())
    day10_ts = int(datetime.datetime(2026, 12, 10, 12, 0, tzinfo=datetime.timezone.utc).timestamp())

    with store.init_db(db_path) as conn:
        # B0NEWLOW1: had 1000 yesterday and 1000 earlier; today drops to 900 -> new_low
        # B0BACKSTK: existed earlier (first_seen < today), no price yesterday; today 500 -> back_in_stock
        # B0TARGET01: target 800, had 900 yesterday; today 790 -> target_hit + new_low
        conn.executemany(
            "INSERT INTO items (asin, title, url, first_seen, last_seen, on_wishlist) VALUES (?, ?, ?, ?, ?, 1)",
            [
                ("B0NEWLOW01", "Drop Item", store.amazon_url("B0NEWLOW01"), day10_ts, day12_ts),
                ("B0BACKSTK1", "Restocked Item", store.amazon_url("B0BACKSTK1"), day10_ts, day10_ts),
                ("B0TARGET01", "Target Item", store.amazon_url("B0TARGET01"), day10_ts, day12_ts),
            ],
        )
        conn.executemany(
            "INSERT INTO prices (asin, ts_utc, source, price_inr) VALUES (?, ?, ?, ?)",
            [
                ("B0NEWLOW01", day10_ts, "amazon", 1100.0),
                ("B0NEWLOW01", day12_ts, "wishlist", 1000.0),
                ("B0BACKSTK1", day10_ts, "amazon", 500.0),
                ("B0TARGET01", day12_ts, "wishlist", 900.0),
            ],
        )
        conn.execute(
            "INSERT INTO targets (asin, target_inr, created) VALUES (?, ?, ?)",
            ("B0TARGET01", 800.0, day10_ts),
        )
        conn.commit()

    csv_today = tmp_path / "wishlist_2026-12-13.csv"
    _write_wishlist_csv(
        csv_today,
        [
            {"asin": "B0NEWLOW01", "title": "Drop Item", "wishlist_price": "900"},
            {"asin": "B0BACKSTK1", "title": "Restocked Item", "wishlist_price": "500"},
            {"asin": "B0TARGET01", "title": "Target Item", "wishlist_price": "790"},
            {"asin": "B0BRANDNEW", "title": "Brand New Item", "wishlist_price": "300"},
        ],
    )

    res = snapshot.record_wishlist_snapshot(csv_today, db_path=db_path)
    assert res["prices_inserted"] == 4

    got_events = {(e["asin"], e["kind"]) for e in res["events"]}
    assert ("B0NEWLOW01", "new_low") in got_events
    assert ("B0NEWLOW01", "back_in_stock") not in got_events
    assert ("B0BACKSTK1", "back_in_stock") in got_events
    assert ("B0BACKSTK1", "new_low") not in got_events  # 500 is not < 500
    assert ("B0TARGET01", "target_hit") in got_events
    assert ("B0TARGET01", "new_low") in got_events
    assert ("B0BRANDNEW", "back_in_stock") not in got_events

    # Re-running the same snapshot must be idempotent
    res2 = snapshot.record_wishlist_snapshot(csv_today, db_path=db_path)
    assert res2["prices_inserted"] == 0
    assert res2["events_count"] == 0
