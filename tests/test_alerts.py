"""Tests for the free daily check and its ntfy alert formatting (no network)."""
import csv


def _ev(asin, kind, detail="d"):
    return {"ts_utc": 0, "asin": asin, "kind": kind, "detail": detail}


def test_format_groups_actionable_kinds_only(tracker_env):
    tracker, _ = tracker_env
    events = [_ev("A1", "target_hit"), _ev("A2", "new_low"), _ev("A3", "new_low"), _ev("A4", "back_in_stock")]
    msgs = tracker.format_event_alerts(events, {"A1": "Item One", "A2": "Item Two"})
    assert [m[0] for m in msgs] == ["Target hit: 1 wishlist item(s)", "New 1-year low: 2 wishlist item(s)"]
    target_body, target_click = msgs[0][1], msgs[0][3]
    assert "Item One" in target_body and target_click == "https://www.amazon.in/dp/A1"
    assert msgs[1][3] is None            # several items: no single click-through link
    assert "A3" in msgs[1][1]            # unknown title falls back to the ASIN
    assert all("A4" not in m[1] for m in msgs)


def test_format_truncates_long_lists(tracker_env):
    tracker, _ = tracker_env
    msgs = tracker.format_event_alerts([_ev(f"B{i}", "new_low") for i in range(20)], {})
    assert msgs[0][1].count("•") == 15 and "…and 5 more" in msgs[0][1]


def test_format_nothing_to_send(tracker_env):
    tracker, _ = tracker_env
    assert tracker.format_event_alerts([_ev("C1", "back_in_stock")], {}) == []


def test_check_snapshots_and_notifies_target_hit(tracker_env, monkeypatch):
    tracker, tmp = tracker_env
    import store
    db = tmp / "t.db"
    monkeypatch.setattr(store, "DEFAULT_DB_PATH", db)
    with store.init_db(db) as conn:
        conn.execute("INSERT INTO items (asin, title, url) VALUES ('D1', 'Desk', 'u')")
        conn.execute("INSERT INTO targets (asin, target_inr, created) VALUES ('D1', 1000, 0)")
    conn.close()
    wl = tmp / "wishlist_2026-12-15.csv"
    with open(wl, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["asin", "title", "wishlist_price"])
        w.writeheader()
        w.writerow({"asin": "D1", "title": "Demo Desk", "wishlist_price": "950"})
    monkeypatch.setattr(tracker, "fetch_wishlist", lambda: str(wl))
    sent = []
    monkeypatch.setattr(tracker, "notify", lambda title, body, tags=None, click=None: sent.append((title, body)))
    msgs = tracker.check()
    assert len(msgs) == 1 and sent and sent[0][0] == "Target hit: 1 wishlist item(s)"
    assert "Demo Desk" in sent[0][1]
