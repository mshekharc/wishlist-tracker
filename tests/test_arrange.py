import csv


STATS_FIELDS = [
    "asin",
    "title",
    "source",
    "current",
    "low_365",
    "high_365",
    "avg_365",
    "pct_above_low",
    "save_vs_avg",
    "position_0_100",
    "url",
]


def _write_csv(path, fieldnames, rows):
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _stats_row(asin, title, current, low_365, high_365, avg_365, pct_above_low, save_vs_avg, source="amazon"):
    return {
        "asin": asin,
        "title": title,
        "source": source,
        "current": current,
        "low_365": low_365,
        "high_365": high_365,
        "avg_365": avg_365,
        "pct_above_low": pct_above_low,
        "save_vs_avg": save_vs_avg,
        "position_0_100": "",
        "url": f"https://www.amazon.in/dp/{asin}",
    }


def test_arrange_verdict_rules(tracker_env):
    tracker, tmp_path = tracker_env

    _write_csv(
        tmp_path / "wishlist_2026-12-13.csv",
        ["asin", "title", "wishlist_price"],
        [
            {"asin": "B00STEADY1", "title": "Steady Item", "wishlist_price": "1010"},
            {"asin": "B00BUY0001", "title": "Buy Item", "wishlist_price": "1030"},
            {"asin": "B00GOOD001", "title": "Good Item", "wishlist_price": "1090"},
            {"asin": "B00WAITAVG", "title": "Wait Above Avg", "wishlist_price": "1090"},
            {"asin": "B00WAITPCT", "title": "Wait High Pct", "wishlist_price": "1150"},
            {"asin": "B00UNAVAIL", "title": "Unavailable Item", "wishlist_price": ""},
            {"asin": "B00NOHIST1", "title": "No History Item", "wishlist_price": "500"},
        ],
    )

    _write_csv(
        tmp_path / "keepa_stats_2026-12-13.csv",
        STATS_FIELDS,
        [
            # STEADY takes precedence over BUY when high <= low * 1.03
            _stats_row("B00STEADY1", "Steady Item", 1010, 1000, 1030, 1015, 1.0, 5),
            # BUY: within 3% of 1-year low (and high > low * 1.03)
            _stats_row("B00BUY0001", "Buy Item", 1030, 1000, 1500, 1200, 3.0, 170),
            # GOOD: within 10% of 1-year low and strictly below yearly average
            _stats_row("B00GOOD001", "Good Item", 1090, 1000, 1500, 1200, 9.0, 110),
            # WAIT: within 10% of low, but not below yearly average
            _stats_row("B00WAITAVG", "Wait Above Avg", 1090, 1000, 1500, 1050, 9.0, -40),
            # WAIT: below average, but > 10% above 1-year low
            _stats_row("B00WAITPCT", "Wait High Pct", 1150, 1000, 1500, 1300, 15.0, 150),
            # UNAVAILABLE: missing current price
            _stats_row("B00UNAVAIL", "Unavailable Item", "", 1000, 1500, 1200, "", ""),
            # NO HISTORY: current price present, low_365 missing
            _stats_row("B00NOHIST1", "No History Item", 500, "", "", "", "", ""),
        ],
    )

    items = tracker.arrange()
    by_asin = {item["asin"]: item["verdict"] for item in items}

    assert by_asin["B00STEADY1"] == "STEADY"
    assert by_asin["B00BUY0001"] == "BUY"
    assert by_asin["B00GOOD001"] == "GOOD"
    assert by_asin["B00WAITAVG"] == "WAIT"
    assert by_asin["B00WAITPCT"] == "WAIT"
    assert by_asin["B00UNAVAIL"] == "UNAVAILABLE"
    assert by_asin["B00NOHIST1"] == "NO HISTORY"


def test_arrange_sort_order_and_outputs(tracker_env):
    tracker, tmp_path = tracker_env

    _write_csv(
        tmp_path / "wishlist_2026-12-13.csv",
        ["asin", "title", "wishlist_price"],
        [
            {"asin": "B00UNAVAIL", "title": "Unavailable", "wishlist_price": ""},
            {"asin": "B00STEADY1", "title": "Steady", "wishlist_price": "1005"},
            {"asin": "B00WAIT001", "title": "Wait", "wishlist_price": "1200"},
            {"asin": "B00GOOD001", "title": "Good", "wishlist_price": "1080"},
            {"asin": "B00BUY0002", "title": "Buy 2%", "wishlist_price": "1020"},
            {"asin": "B00BUY0001", "title": "Buy 1%", "wishlist_price": "1010"},
        ],
    )

    # Deliberately insert in reverse priority order
    _write_csv(
        tmp_path / "keepa_stats_2026-12-13.csv",
        STATS_FIELDS,
        [
            _stats_row("B00UNAVAIL", "Unavailable", "", 1000, 1400, 1200, "", ""),
            _stats_row("B00STEADY1", "Steady", 1005, 1000, 1020, 1010, 0.5, 5),
            _stats_row("B00WAIT001", "Wait", 1200, 1000, 1500, 1100, 20.0, -100),
            _stats_row("B00GOOD001", "Good", 1080, 1000, 1500, 1250, 8.0, 170),
            _stats_row("B00BUY0002", "Buy 2%", 1020, 1000, 1500, 1200, 2.0, 180),
            _stats_row("B00BUY0001", "Buy 1%", 1010, 1000, 1500, 1200, 1.0, 190),
        ],
    )

    items = tracker.arrange()
    assert [i["verdict"] for i in items] == [
        "BUY",
        "BUY",
        "GOOD",
        "WAIT",
        "STEADY",
        "UNAVAILABLE",
    ]
    assert [i["asin"] for i in items[:2]] == ["B00BUY0001", "B00BUY0002"]

    ranked_csv = tmp_path / "wishlist_ranked.csv"
    ranked_html = tmp_path / "wishlist_ranked.html"
    assert ranked_csv.exists()
    assert ranked_html.exists()

    with open(ranked_csv, encoding="utf-8-sig") as fh:
        csv_verdicts = [row["verdict"] for row in csv.DictReader(fh)]
    assert csv_verdicts == ["BUY", "BUY", "GOOD", "WAIT", "STEADY", "UNAVAILABLE"]
