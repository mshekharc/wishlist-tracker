import re, csv, glob, html, sys
src, out = sys.argv[1], sys.argv[2]
files = sorted(glob.glob(src + "/p*.html"), key=lambda f: int(re.search(r'p(\d+)\.html', f).group(1)))
rows = []
for f in files:
    t = open(f, encoding="utf-8", errors="ignore").read()
    for m in re.finditer(r'<li[^>]*data-id="[^"]*"[^>]*data-itemId="([^"]*)"[^>]*data-price="([^"]*)"', t):
        start = m.start(); end = t.find('</li>', start) if False else start + 20000
        blk = t[start:end]
        name = re.search(r'id="itemName_[^"]*"[^>]*title="([^"]*)"', blk)
        asin = re.search(r'/dp/([A-Z0-9]{10})', blk)
        added = re.search(r'id="itemAddedDate_[^"]*"[^>]*>\s*([^<]+)', blk)
        price = m.group(2)
        rows.append({
            "asin": asin.group(1) if asin else "",
            "title": html.unescape(name.group(1)) if name else "",
            "price_inr": "" if "Infinity" in price else price,
            "available": "no" if "Infinity" in price else "yes",
            "added": added.group(1).strip().replace("Item added ", "") if added else "",
            "url": f"https://www.amazon.in/dp/{asin.group(1)}" if asin else "",
            "snapshot_date": "2026-12-12",
        })
with open(out, "w", newline="", encoding="utf-8-sig") as fh:
    w = csv.DictWriter(fh, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
print(len(rows), sum(1 for r in rows if r["asin"]), sum(1 for r in rows if r["price_inr"]), sum(1 for r in rows if r["added"]))
