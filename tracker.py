"""Wishlist 1-year-low tracker: arrange, propose, remind.

  python tracker.py daily     # refresh wishlist + Keepa, rank, write report, notify new buys
  python tracker.py check     # free: refresh wishlist, snapshot, push target hits / new lows (no Keepa)
  python tracker.py arrange   # rank from the latest Keepa stats only (no API calls)
  python tracker.py test      # send a test ntfy notification

Config (.env): KEEPA_API_KEY, KEEPA_DOMAIN, WISHLIST_ID, NTFY_TOPIC
"""
import csv, datetime, glob, html, json, pathlib, re, sys, urllib.request

import fetch_keepa

HERE = pathlib.Path(__file__).resolve().parent
ENV = dict(l.strip().split("=", 1) for l in open(HERE / ".env") if "=" in l)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
TODAY = datetime.date.today().isoformat()

BUY_PCT = 3      # within 3% of the 1-year low -> BUY
GOOD_PCT = 10    # within 10% of the low and below the yearly average -> GOOD


# ---------- 1. wishlist ----------
def get(url):
    # Amazon answers Python's urllib with 503 but serves curl normally.
    import subprocess
    r = subprocess.run(["curl", "-sL", "--compressed", "--fail", "-A", UA, "-H", "Accept-Language: en-IN", url],
                       capture_output=True, timeout=90)
    if r.returncode:
        raise RuntimeError(f"curl failed ({r.returncode}) for {url}")
    return r.stdout.decode("utf-8", "ignore")


def fetch_wishlist():
    url = f"https://www.amazon.in/hz/wishlist/ls/{ENV['WISHLIST_ID']}"
    rows, seen, pages = [], set(), 0
    while url and pages < 1000:
        t = get(url); pages += 1
        previous_count = len(seen)
        for m in re.finditer(r'<li[^>]*data-itemId="[^"]*"[^>]*data-price="([^"]*)"', t):
            blk = t[m.start():m.start() + 20000]
            a = re.search(r'/dp/([A-Z0-9]{10})', blk)
            n = re.search(r'id="itemName_[^"]*"[^>]*title="([^"]*)"', blk)
            if not a or a.group(1) in seen:
                continue
            seen.add(a.group(1))
            p = m.group(1)
            rows.append({"asin": a.group(1), "title": html.unescape(n.group(1)) if n else "",
                         "wishlist_price": "" if "Infinity" in p else p})
        if pages % 10 == 0:
            print(f"wishlist: {pages} pages, {len(seen)} unique items", flush=True)
        if len(seen) == previous_count:
            break
        nxt = re.search(r'showMoreUrl" value="([^"]*)', t)
        url = "https://www.amazon.in" + html.unescape(nxt.group(1)) if nxt else None
    if len(rows) < 10:
        raise SystemExit(f"wishlist fetch looks blocked ({len(rows)} items); keeping old data")
    dst = HERE / f"wishlist_{TODAY}.csv"
    with open(dst, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    print(f"wishlist: {len(rows)} items from {pages} pages")
    return dst


# ---------- 2. arrange + propose ----------
def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def arrange(*, closest_first=False):
    stats = sorted(glob.glob(str(HERE / "keepa_stats_*.csv")))[-1]
    wl = max(HERE.glob("wishlist_[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].csv"))
    on_amazon = {r["asin"]: num(r.get("wishlist_price") or r.get("price_inr"))
                 for r in csv.DictReader(open(wl, encoding="utf-8-sig"))}
    items = []
    for r in csv.DictReader(open(stats, encoding="utf-8-sig")):
        cur, lo, avg = num(r["current"]), num(r["low_365"]), num(r["avg_365"])
        pct = num(r["pct_above_low"])
        third_party = r["source"] != "amazon" and not on_amazon.get(r["asin"])
        if cur is None:
            verdict = "UNAVAILABLE"
        elif lo is None:
            verdict = "NO HISTORY"
        elif (num(r["high_365"]) or lo) <= lo * 1.03:
            verdict = "STEADY"  # price barely moved all year; no "low" to wait for
        elif pct <= BUY_PCT:
            verdict = "BUY"
        elif pct <= GOOD_PCT and avg and cur < avg:
            verdict = "GOOD"
        else:
            verdict = "WAIT"
        items.append({**r, "verdict": verdict, "third_party_only": third_party,
                      "_pct": pct if pct is not None else 9e9,
                      "_save": num(r["save_vs_avg"]) or 0})
    order = {"BUY": 0, "GOOD": 1, "WAIT": 2, "STEADY": 3, "NO HISTORY": 4, "UNAVAILABLE": 5}
    items.sort(key=lambda x: (order[x["verdict"]], x["_pct"], -x["_save"]))
    if closest_first:
        # A stable sort retains verdict and rupee-saving order for equal gaps.
        items.sort(key=lambda x: x["_pct"])
    out = HERE / "wishlist_ranked.csv"
    cols = ["verdict", "title", "current", "low_365", "avg_365", "high_365",
            "pct_above_low", "save_vs_avg", "third_party_only", "url", "asin"]
    with open(out, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore"); w.writeheader(); w.writerows(items)
    write_html(items, pathlib.Path(stats).stem.split("_")[-1])
    counts = {k: sum(1 for i in items if i["verdict"] == k) for k in order}
    print("arranged:", counts)
    return items


def rs(v):
    v = num(v)
    return "—" if v is None else f"₹{v:,.0f}"


def write_html(items, asof):
    colour = {"BUY": "#1a7f37", "GOOD": "#9a6700", "WAIT": "#cf222e", "STEADY": "#0969da", "NO HISTORY": "#6e7781", "UNAVAILABLE": "#6e7781"}
    trs = []
    for i in items:
        tp = " <small title='only a third-party seller has it; price may be inflated'>(3rd-party)</small>" if i["third_party_only"] else ""
        trs.append(
            f"<tr><td><b style='color:{colour[i['verdict']]}'>{i['verdict']}</b></td>"
            f"<td><a href='{i['url']}'>{html.escape(i['title'][:90])}</a>{tp}</td>"
            f"<td>{rs(i['current'])}</td><td>{rs(i['low_365'])}</td><td>{rs(i['avg_365'])}</td>"
            f"<td>{'' if i['pct_above_low'] in ('', None) else '+' + i['pct_above_low'] + '%'}</td>"
            f"<td>{rs(i['save_vs_avg'])}</td></tr>")
    page = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Wishlist — 1-year lows</title>
<style>body{{font:14px system-ui;margin:24px;max-width:1200px}}table{{border-collapse:collapse;width:100%}}
td,th{{padding:6px 8px;border-bottom:1px solid #ddd;text-align:left}}th{{position:sticky;top:0;background:#fff}}
td:nth-child(n+3){{text-align:right;white-space:nowrap}}a{{color:inherit}}</style></head><body>
<h1>Wishlist arranged by 1-year low</h1>
<p>Prices as of {asof}. <b>BUY</b> = within {BUY_PCT}% of the 1-year low. <b>GOOD</b> = within {GOOD_PCT}% and below the yearly average.
<b>WAIT</b> = well above its low.</p>
<table><tr><th>Verdict</th><th>Item</th><th>Now</th><th>1-yr low</th><th>1-yr avg</th><th>Above low</th><th>Saving vs avg</th></tr>
{''.join(trs)}</table></body></html>"""
    (HERE / "wishlist_ranked.html").write_text(page, encoding="utf-8")


# ---------- 3. remind ----------
def notify(title, body, tags="shopping_cart", click=None):
    headers = {"Title": title.encode("utf-8"), "Tags": tags, "Priority": "default"}
    if click:
        headers["Click"] = click
    req = urllib.request.Request(f"https://ntfy.sh/{ENV['NTFY_TOPIC']}", data=body.encode("utf-8"), headers=headers)
    urllib.request.urlopen(req, timeout=30)


def remind(items):
    state_file = HERE / "notified.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    fresh = []
    for i in items:
        if i["verdict"] != "BUY" or i["third_party_only"]:
            continue
        cur = num(i["current"])
        # Remind once per item per price level; re-remind only if it drops further.
        if i["asin"] in state and cur >= state[i["asin"]]:
            continue
        state[i["asin"]] = cur
        fresh.append(i)
    if fresh:
        fresh.sort(key=lambda x: -x["_save"])
        lines = [f"• {i['title'][:45]} — {rs(i['current'])} (1-yr low {rs(i['low_365'])}, save {rs(i['save_vs_avg'])} vs avg)"
                 for i in fresh[:15]]
        more = f"\n…and {len(fresh) - 15} more" if len(fresh) > 15 else ""
        notify(f"{len(fresh)} wishlist item(s) at their 1-year low", "\n".join(lines) + more,
               click=fresh[0]["url"] if len(fresh) == 1 else None)
    state_file.write_text(json.dumps(state, indent=1))
    print("reminded:", len(fresh))


ALERT_KINDS = {"target_hit": ("Target hit", "dart"), "new_low": ("New 1-year low", "chart_with_downwards_trend")}


def format_event_alerts(events, titles):
    """Group snapshot events into ntfy messages: [(title, body, tags, click_url)], one per kind.

    Only actionable kinds (target_hit, new_low) are sent; back_in_stock is left to Claude's whats_new.
    """
    messages = []
    for kind, (label, tags) in ALERT_KINDS.items():
        hits = [e for e in events if e.get("kind") == kind]
        if not hits:
            continue
        lines = [f"• {titles.get(e['asin'], e['asin'])[:45]}: {e['detail']}" for e in hits[:15]]
        more = f"\n…and {len(hits) - 15} more" if len(hits) > 15 else ""
        click = f"https://www.amazon.in/dp/{hits[0]['asin']}" if len(hits) == 1 else None
        messages.append((f"{label}: {len(hits)} wishlist item(s)", "\n".join(lines) + more, tags, click))
    return messages


def check():
    """Free daily check: fetch the wishlist (no Keepa), record a snapshot, push target hits and new lows."""
    import snapshot
    wl = fetch_wishlist()
    res = snapshot.record_wishlist_snapshot(wl)
    with open(wl, encoding="utf-8-sig", newline="") as fh:
        titles = {r["asin"]: r.get("title") or r["asin"] for r in csv.DictReader(fh)}
    messages = format_event_alerts(res["events"], titles)
    if ENV.get("NTFY_TOPIC"):
        for title, body, tags, click in messages:
            notify(title, body, tags=tags, click=click)
    print(f"check: {res['items_seen']} items, {res['events_count']} events, {len(messages)} alert(s) "
          f"{'sent' if ENV.get('NTFY_TOPIC') else 'skipped (no NTFY_TOPIC)'}")
    return messages


def daily():
    try:
        wl = fetch_wishlist()
    except Exception as e:  # keep going with the last good wishlist
        print("wishlist refresh failed:", e)
        wl = str(max(HERE.glob("wishlist_[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].csv")))
    fetch_keepa.main(wl)
    remind(arrange())


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "daily"
    if cmd == "arrange":
        arrange(closest_first=True)
    elif cmd == "check":
        check()
    elif cmd == "test":
        notify("Wishlist tracker connected", "You'll get a message here when a wishlist item hits its 1-year low.", tags="white_check_mark")
    else:
        daily()
