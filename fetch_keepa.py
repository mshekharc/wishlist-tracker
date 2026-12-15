"""Pull 1-year price history from Keepa for every ASIN in a wishlist CSV.

Usage: python fetch_keepa.py wishlist.csv
Writes: one keepa_raw/<date>_<run>_bNN.json per batch and keepa_stats_<date>.csv
Reads KEEPA_API_KEY / KEEPA_DOMAIN from .env next to this script.
"""
import csv, json, math, sys, time, urllib.error, urllib.request, gzip, datetime, pathlib
import shutil
import sqlite3
import uuid
from contextlib import closing

HERE = pathlib.Path(__file__).resolve().parent
env = dict(l.strip().split("=", 1) for l in open(HERE / ".env") if "=" in l)
KEY, DOMAIN = env["KEEPA_API_KEY"], env.get("KEEPA_DOMAIN", "10")
AMAZON, NEW = 0, 1  # Keepa price-type indexes


def call(asins):
    url = (f"https://api.keepa.com/product?key={KEY}&domain={DOMAIN}"
           f"&asin={','.join(asins)}&stats=365&history=1")
    req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip"})
    try:
        response = urllib.request.urlopen(req, timeout=120)
    except urllib.error.HTTPError as exc:
        if exc.code != 429:
            raise SystemExit(f"Keepa HTTP {exc.code}. Fetch stopped.") from None
        response = exc
    with response as r:
        body = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
    data = json.loads(body)
    if r.status == 429 or data.get("error") or not isinstance(data.get("products"), list):
        error = str(data.get("error") or "").lower()
        if any(term in error for term in ("plan", "billing", "payment", "subscription")):
            raise SystemExit("Keepa plan or billing error. Fetch stopped.")
        if r.status != 429 or "tokensLeft" not in data:
            raise SystemExit("Unexpected Keepa response. Fetch stopped.")
        data.pop("products", None)
    return data


def wait_for_tokens(data, batch_size):
    shortfall = batch_size - data["tokensLeft"]
    if shortfall > 0:
        refills = math.ceil(shortfall / (data.get("refillRate") or 20))
        seconds = max(0, data.get("refillIn", 60000) / 1000) + 60 * (refills - 1) + 1
        print(f"Waiting {seconds:.0f} s for tokens", flush=True)
        time.sleep(seconds)


def rupees(v):
    return None if v is None or v < 0 else v / 100


def pick(stats, key, idx):
    arr = stats.get(key) or []
    if idx >= len(arr) or arr[idx] is None:
        return None
    v = arr[idx]
    return rupees(v[1] if isinstance(v, list) else v)


def append_stats(dst, products, pending):
    out = []
    for p in products:
        if p["asin"] not in pending:
            continue
        s = p.get("stats") or {}
        # Prefer Amazon's own price; fall back to lowest new-offer price.
        idx = AMAZON if pick(s, "current", AMAZON) else NEW
        cur, lo, hi, avg = (pick(s, "current", idx), pick(s, "minInInterval", idx),
                            pick(s, "maxInInterval", idx), pick(s, "avg365", idx))
        pos = None
        if cur and lo is not None and hi and hi > lo:
            pos = round((cur - lo) / (hi - lo) * 100)  # 0 = at 1-yr low, 100 = at high
        out.append({
            "asin": p["asin"], "title": pending.pop(p["asin"]),
            "source": "amazon" if idx == AMAZON else "new_offer",
            "current": cur, "low_365": lo, "high_365": hi, "avg_365": avg,
            "pct_above_low": round((cur / lo - 1) * 100, 1) if cur and lo else None,
            "save_vs_avg": round(avg - cur) if cur and avg else None,
            "position_0_100": pos,
            "url": f"https://www.amazon.in/dp/{p['asin']}",
        })
    if not out:
        return
    # Append off to the side so an interruption cannot leave a partial CSV row.
    staged = dst.with_suffix(".csv.tmp")
    if dst.exists():
        shutil.copyfile(dst, staged)
    else:
        staged.write_bytes(b"")
    with staged.open("a", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(out[0]))
        if not fh.tell():
            w.writeheader()
        w.writerows(out)
    staged.replace(dst)


def fetch_batches(path, raw_dir):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        pending = {r["asin"]: r["title"] for r in csv.DictReader(fh) if r["asin"]}
    started = datetime.datetime.now()
    today = started.date().isoformat()
    dst = HERE / f"keepa_stats_{today}.csv"
    if dst.exists():
        with dst.open(newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                pending.pop(row["asin"], None)

    # A run may have saved the response just before its stats write was interrupted.
    for archive in sorted(raw_dir.glob(f"{today}_*_b*.json")):
        if not pending:
            break
        with archive.open(encoding="utf-8") as fh:
            append_stats(dst, json.load(fh), pending)

    asins = list(pending)
    run = f"{today}_{started:%H%M%S}_{uuid.uuid4().hex}"
    d = None
    for i in range(0, len(asins), 100):
        batch = asins[i:i + 100]
        while True:
            if d is not None:
                wait_for_tokens(d, len(batch))
            d = call(batch)
            if "products" in d:
                break
            if d["tokensLeft"] >= len(batch):
                raise SystemExit("Keepa rate limit with sufficient tokens. Fetch stopped.")
        archive = raw_dir / f"{run}_b{i // 100 + 1:02d}.json"
        staged = archive.with_suffix(".json.tmp")
        with staged.open("x", encoding="utf-8") as fh:
            json.dump(d["products"], fh)
        staged.replace(archive)
        append_stats(dst, d["products"], pending)
        print(f"{i + len(batch)}/{len(asins)} tokensLeft={d.get('tokensLeft')}", flush=True)
    if pending:
        print(f"Keepa returned no product for {len(pending)} ASIN(s). They remain pending.")


def main(path):
    raw_dir = HERE / "keepa_raw"
    raw_dir.mkdir(exist_ok=True)
    # SQLite releases this cross-process lock even if the fetcher is killed.
    with closing(sqlite3.connect(raw_dir / ".fetch.lock", timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                raise SystemExit("Another Keepa fetch is running.") from None
            raise
        fetch_batches(path, raw_dir)


if __name__ == "__main__":
    main(sys.argv[1])
