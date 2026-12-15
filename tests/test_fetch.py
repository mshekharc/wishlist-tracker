import csv
import io
import json
import subprocess
from datetime import date
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit

import pytest


def asin(index):
    return f"B{index:09d}"


def write_wishlist(path, asins):
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(["asin", "title"])
        writer.writerows((item, f"Title, {item}") for item in asins)


def read_rows(path):
    with path.open(newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def response(asins):
    products = [
        {"asin": item, "stats": {"current": [10500], "minInInterval": [[1, 10000]],
                                 "maxInInterval": [[2, 15000]], "avg365": [12500]}}
        for item in asins
    ]
    stream = io.BytesIO(json.dumps({"products": products, "tokensLeft": 500}).encode())
    stream.status = 200
    stream.headers = {}
    return stream


def test_batch_resume_preserves_part1_and_completed_chunks(tracker_env, monkeypatch):
    tracker, root = tracker_env
    keepa = tracker.fetch_keepa
    stats = root / f"keepa_stats_{date.today()}.csv"
    stats.write_text(
        "asin,title,source,current,low_365,high_365,avg_365,pct_above_low,save_vs_avg,position_0_100,url\n"
        f"{asin(0)},Already saved,amazon,10,10,10,10,0,0,,https://www.amazon.in/dp/{asin(0)}\n",
        encoding="utf-8-sig",
    )
    prefix = stats.read_bytes()
    items = [asin(i) for i in range(204)]
    wishlist = root / "wishlist.csv"
    write_wishlist(wishlist, items + [items[22]])
    calls = []

    def urlopen(req, timeout):
        batch = parse_qs(urlsplit(req.full_url).query)["asin"][0].split(",")
        calls.append(batch)
        if len(calls) == 2:
            raise URLError("simulated interruption")
        return response(batch)

    monkeypatch.setattr(keepa.urllib.request, "urlopen", urlopen)
    with pytest.raises(URLError, match="simulated interruption"):
        keepa.main(wishlist)
    assert [r["asin"] for r in read_rows(stats)] == items[:101]
    raw = root / "keepa_raw"
    first, = raw.glob("*.json")
    saved = first.read_bytes()
    assert [p["asin"] for p in json.loads(saved)] == items[1:101]

    keepa.main(wishlist)
    keepa.main(wishlist)
    assert calls == [items[1:101], items[101:201], items[101:201], items[201:]]
    rows = read_rows(stats)
    assert [r["asin"] for r in rows] == items
    assert stats.read_bytes().startswith(prefix)
    assert rows[-1]["title"] == f"Title, {items[-1]}"
    assert rows[-1]["pct_above_low"] == "5.0"
    assert first.read_bytes() == saved
    archives = [json.loads(p.read_bytes()) for p in raw.glob("*.json")]
    assert sorted(map(len, archives)) == [3, 100, 100]
    assert sorted(p["asin"] for batch in archives for p in batch) == items[1:]


def test_raw_recovers_interrupted_first_csv_commit(tracker_env, monkeypatch):
    tracker, root = tracker_env
    keepa = tracker.fetch_keepa
    wishlist = root / "wishlist.csv"
    write_wishlist(wishlist, [asin(1)])
    calls = []

    def urlopen(req, timeout):
        calls.append(1)
        with pytest.raises(SystemExit, match="Another Keepa fetch"):
            keepa.main(wishlist)
        return response([asin(1)])

    monkeypatch.setattr(keepa.urllib.request, "urlopen", urlopen)
    with monkeypatch.context() as patch:
        def fail_commit(*args):
            raise OSError("simulated disk error")

        patch.setattr(keepa, "append_stats", fail_commit)
        with pytest.raises(OSError, match="simulated disk error"):
            keepa.main(wishlist)
    keepa.main(wishlist)
    assert calls == [1]
    stats, = root.glob("keepa_stats_*.csv")
    assert [row["asin"] for row in read_rows(stats)] == [asin(1)]


@pytest.mark.parametrize("loops,limit", [(True, 20), (False, 1000)])
def test_pager_stops_and_reports_progress(tracker_env, monkeypatch, capsys, loops, limit):
    tracker, _ = tracker_env
    requested = []

    def run(command, **kwargs):
        page = len(requested) + 1
        assert page <= limit
        if page > 1:
            assert command[-1].endswith(f"/page/{page}")
        requested.append(page)
        indices = (page - 1, page) if not (loops and page == limit) else (1, 2)
        items = "".join(
            f'<li data-itemId="{i}" data-price="100"><a href="/dp/{asin(i)}" '
            f'id="itemName_{i}" title="Title {i}"></a></li>' for i in indices
        )
        html = items + f'<input id="showMoreUrl" value="/page/{page + 1}">'
        return subprocess.CompletedProcess(command, 0, stdout=html.encode())

    monkeypatch.setattr(subprocess, "run", run)
    rows = read_rows(tracker.fetch_wishlist())
    assert len(requested) == limit
    count = limit if loops else limit + 1
    assert [row["asin"] for row in rows] == [asin(i) for i in range(count)]
    lines = capsys.readouterr().out.splitlines()
    assert lines[:-1] == [
        f"wishlist: {p} pages, {min(p + 1, count)} unique items" for p in range(10, limit + 1, 10)
    ]
    assert lines[-1] == f"wishlist: {count} items from {limit} pages"
