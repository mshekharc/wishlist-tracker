"""Build a local wishlist with a year of fictional daily INR observations."""
import argparse
from contextlib import closing
from pathlib import Path
import random
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import store


# (fictional product, typical INR list price) - realistic Indian price levels, all invented.
CATALOG = (
    ("27-inch Monitor", 18999), ("Desk Lamp", 1499), ("USB Hub", 1299), ("Keyboard", 3499),
    ("Webcam", 2999), ("Desk Mat", 699), ("Tablet Stand", 999), ("Travel Mouse", 899),
    ("Headset", 4999), ("Cable Sleeve", 399), ("Card Reader", 599), ("Tripod", 1799),
    ("Speaker", 3999), ("Laptop Stand", 1999), ("Footrest", 1299), ("Light Bar", 2499),
    ("Document Camera", 7999), ("Drawing Pad", 5499), ("Microphone", 6999), ("Dock", 8999),
    ("Wall Clock", 899), ("Notebook", 299), ("Charging Pad", 1499), ("Shelf", 2999),
    ("Pen Holder", 349), ("Projector", 24999), ("Timer", 499), ("Bookend Set", 799),
    ("Display Arm", 4499), ("Cable Tray", 1199),
)
PRODUCTS = tuple(name for name, _ in CATALOG)


def build(path: Path) -> None:
    # Reserve a new file so a rerun cannot overwrite a reader's targets or history.
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(exist_ok=False)
    try:
        rng = random.Random(2026)
        today = int(time.time()) // 86400 * 86400
        start = today - 364 * 86400
        with closing(store.init_db(path)) as db, db:
            for index, product in enumerate(PRODUCTS):
                asin = f"B0DEMO{index + 1:04d}"
                base = CATALOG[index][1] * 0.8  # 1-year low sits ~20% under list price
                profile = index % 4
                source = ("wishlist", "amazon", "new")[index % 3]
                db.execute(
                    "INSERT INTO items (asin, title, url, first_seen, last_seen) VALUES (?, ?, ?, ?, ?)",
                    (asin, f"Demo {product}", f"https://example.invalid/items/{asin}", start, today),
                )
                # The four final price levels exercise BUY, GOOD, WAIT and STEADY.
                final_percent = (99, 107, 125, 101)[profile]
                ceiling = 102 if profile == 3 else 145
                levels = [100] + [rng.randint(100, ceiling) for _ in range(363)] + [final_percent]
                db.executemany(
                    "INSERT INTO prices (asin, ts_utc, source, price_inr) VALUES (?, ?, ?, ?)",
                    ((asin, start + day * 86400, source, base * level / 100)
                     for day, level in enumerate(levels)),
                )
                if source == "wishlist" and final_percent < 100:
                    db.execute(
                        "INSERT INTO events (ts_utc, asin, kind, detail) VALUES (?, ?, 'new_low', ?)",
                        (today, asin, f"Demo snapshot below the previous low of INR {base}"),
                    )
    except BaseException:
        path.unlink()
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "demo" / "demo.db")
    args = parser.parse_args()
    try:
        build(args.output)
    except FileExistsError:
        parser.exit(1, f"{args.output} already exists. Choose a new --output path.\n")
    print(f"Created {args.output} with {len(PRODUCTS)} demo products and 365 days of prices each.")
