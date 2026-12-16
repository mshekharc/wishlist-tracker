# Wishlist Tracker

[![tests](https://github.com/mshekharc/wishlist-tracker/actions/workflows/tests.yml/badge.svg)](https://github.com/mshekharc/wishlist-tracker/actions/workflows/tests.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![MCP](https://img.shields.io/badge/MCP-Streamable%20HTTP%20%7C%20stdio-6f42c1)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

Ask Claude which items on an Amazon.in wishlist are close to their one-year lows, then fit a shortlist to a rupee budget.

![Wishlist price collection, local SQLite storage, Claude Duet's connection through Cloudflare, and ntfy alerts](docs/architecture.svg)

A wishlist shows today's asking price. It takes history to tell whether ₹5,000 is an unusual dip or the price an item carries most of the year. This tracker compares each item with its own history, labels the result and exposes the evidence through six Model Context Protocol (MCP) tools. One run covered about **1,890 items across 191 pages** and stored **399,000 price observations**. The public demo generates its entire dataset locally.

## See it without installing

- [Sample ranked wishlist](docs/sample/ranked.md): every verdict type, from synthetic data.
- [Sample MCP tool responses](docs/sample/mcp_responses.md): the exact JSON Claude receives from all six tools.
- [Architecture guide](docs/ARCHITECTURE.md): context, pipeline, request sequence, trust boundaries and schema.

Regenerate both samples with `python demo/make_samples.py`. CI runs the same script with `--check` on every push.

## Demo: Claude Duet using the connector

Real Claude Duet sessions against the synthetic demo database. Every product and price is fictional.

| Budget picks | One-year price history |
| --- | --- |
| ![Duet picks the best buys that fit a ₹20,000 budget](docs/media/duet-budget.png) | ![Duet charts a one-year price history from the connector's data](docs/media/duet-history.png) |

**Phone alerts from the free daily check** (`python tracker.py check` → ntfy; demo items):

<img src="docs/media/phone-alerts.png" alt="ntfy push notifications on Android: a target hit and two new 1-year lows" width="360">


## Try the offline demo

From the project root, use Python 3.12 and an activated virtual environment. Install the tested MCP SDK, create 30 fictional products with 365 daily prices each, and inspect the first one.

```console
python -m pip install -r requirements.txt
python demo/make_demo_db.py
python -c "import store; print(store.stats('B0DEMO0001', db_path='demo/demo.db'))"
```

The demo monitor should return `BUY` at about ₹15,047, with `points_count` equal to 365. The generator preserves an existing database. Use `--output PATH` to create another one.

Configure a local MCP client to launch `python mcp_server.py --stdio` from the project root with `WT_DB_PATH=demo/demo.db` in its environment. For clients that launch elsewhere, use absolute paths for the interpreter, script and database. To start the same server in a POSIX shell, run

```bash
export WT_DB_PATH=demo/demo.db
python mcp_server.py --stdio
```

In PowerShell, set `$env:WT_DB_PATH = 'demo/demo.db'` before launching the server. Stdio waits for a protocol client. The demo needs no external service credentials.

## What it does

- Fetches the public wishlist page by page and stops when a page adds no new ASINs (Amazon item identifiers).
- Backfills price changes in resumable Keepa batches of up to 100 ASINs.
- Records daily wishlist observations, new lows, returns to stock and target hits in SQLite.
- Produces ranked CSV and HTML reports. BUY alerts go through ntfy, with further alerts only when the item's price drops below the last notified price.
- Runs a free daily check (`python tracker.py check`, no Keepa) that snapshots the wishlist and pushes **target hits** and **new 1-year lows** to your phone, closing the loop on targets set through Claude.
- Lets Claude filter deals, inspect price history, pick items within a budget and maintain price targets.

## Architecture

```mermaid
flowchart LR
    A["Amazon.in wishlist"] --> F["Wishlist CSV"]
    K["Keepa backfill"] --> R["Raw history"]
    K --> S["365-day stats CSV"]
    R --> I["Import"]
    F --> I
    F --> D["Daily snapshot"]
    I --> DB[(SQLite)]
    D --> DB
    DB <--> M["MCP tools"]
    M <--> C["Claude Duet via tunnel"]
    F --> V["Rank reports"]
    S --> V
    V --> N["BUY alerts via ntfy"]
    D --> N2["Target-hit / new-low alerts via ntfy"]
```

A Duet question reads the local store. Ingestion fetches history once, and subsequent questions reuse it. The CSV report and alert job reads Keepa's summary and the dated wishlist directly. The [architecture guide](docs/ARCHITECTURE.md) traces both paths, the connector request, trust boundaries and SQLite schema.

## How a verdict is assigned

The first matching rule wins. The gap is `(current / low − 1) × 100`, rounded to one decimal place. Prices and savings are in INR.

| Verdict | Condition over the 365-day window |
| --- | --- |
| UNAVAILABLE | Current price is missing. |
| NO HISTORY | There is a current price but no historical low, for example a single wishlist-only observation. |
| STEADY | The high is at most 1.03 × the low. A missing high defaults to the low. |
| BUY | The current price is at most 3% above the low. |
| GOOD | The current price is at most 10% above the low and below a known, nonzero average. |
| WAIT | All remaining items. |

`tracker.arrange()` and `arrange_wishlist` sort by BUY, GOOD, WAIT, STEADY, NO HISTORY, UNAVAILABLE, then by increasing gap and decreasing saving against the average. The standalone `python tracker.py arrange` command opts into closest-first sorting. A CSV row is third-party-only if Keepa used a new offer and the wishlist shows no Amazon price. Alerts skip those rows.

## MCP tools

| Tool | Inputs | Result |
| --- | --- | --- |
| `arrange_wishlist` | Optional `verdict`, `max_price`, `limit` | Counts for the full wishlist and a filtered, ordered list. |
| `best_buys` | Optional `budget_inr`, `limit` | BUY and GOOD items ordered by saving. With a budget, it takes each item that fits and reports the total and balance. |
| `price_history` | `query` as an ASIN or title substring | Selected source, summary and up to 60 observations spaced by index, including both ends. |
| `set_target` | `query`, positive `target_inr` | Creates or updates the target and reports whether the current price meets it. |
| `list_targets` | None | Saved targets with current prices and hit status. |
| `whats_new` | Optional `since_hours` (default 24) | Recent snapshot events, newest first. |

**Illustrative Duet conversation using the synthetic demo**

> **You** — Show me two best buys under ₹20,000 in total.
>
> **Claude** calls `best_buys(budget_inr=20000, limit=2)`.
>
> **Claude** — The Demo 27-inch Monitor is ₹15,047 and the Demo Headset is ₹3,959. Together they cost ₹19,006, leaving ₹994. Both are at their lowest recorded demo price.

## Connect Claude Duet over HTTPS

1. Set `WT_DB_PATH` as above. Set `WT_MCP_TOKEN` in the server's process environment to a private, randomly generated URL-safe token. `python -c "import secrets; print(secrets.token_urlsafe(32))"` generates one locally.
2. Run `python mcp_server.py --http`. Uvicorn listens on `127.0.0.1:8765`. Start the following tunnel command in another terminal with `cloudflared` installed. For a stable URL, run a named tunnel on another host and add `--host <private-ip>`: the server then listens on that private interface only, and the tunnel's ingress should set `httpHostHeader: 127.0.0.1:8765` so the DNS-rebinding check still passes.
3. In claude.ai, open **Connectors → Add custom connector**. Enter the tunnel's printed HTTPS origin with `/mcp` appended. Choose **API key**, enter the raw token, and select **Authorization: Bearer** under **Send as**. Alternatively, use `/mcp?key=<URL-encoded-token>` and select **No sign-in**. Both methods require the server token.
4. Connect and enable the tool in a conversation. Ask “What is the one-year low for the Demo 27-inch Monitor?” After a quick tunnel restarts, use its newly assigned URL. [Claude connector setup](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp) · [Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)

```console
cloudflared tunnel --url http://127.0.0.1:8765 --http-host-header 127.0.0.1:8765
```

### Security

The tunnel agent opens an outbound connection. Claude reaches Cloudflare on HTTPS port 443, and the agent forwards to loopback. The explicit origin `Host` lets FastMCP keep its DNS-rebinding check enabled. Pure ASGI middleware compares credentials using `hmac.compare_digest` and returns HTTP 401 on rejection. Uvicorn access logging is disabled so its access log cannot capture query keys. Header authentication keeps the credential out of the URL, which may otherwise be retained by clients or intermediaries. One token grants all six tools, including target updates. [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/) · [Origin Host settings](https://developers.cloudflare.com/tunnel/reference/origin-parameters/)

## Use your own wishlist

Copy `.env.example` to `.env` beside the scripts and edit the values locally. The ingestion scripts read plain `KEY=value` lines from that file. MCP reads its settings from the launch environment. The ignore rules exclude credentials, local databases and generated reports.

| Setting | Used by |
| --- | --- |
| `WISHLIST_ID` | Wishlist fetcher, with `curl` on PATH and a public Amazon.in list. |
| `KEEPA_API_KEY`, `KEEPA_DOMAIN` | Optional paid history backfill. Domain `10` selects India. |
| `NTFY_TOPIC` | `tracker.remind()` when sending a BUY alert. |
| `WT_DB_PATH`, `WT_MCP_TOKEN` | MCP database selection and HTTP authentication. Export these or supply them in the client launch configuration. The default store is `data/tracker.db`. |

To collect a daily observation without a Keepa call and push alerts, run

```console
python tracker.py check
```

It fetches the wishlist, records a snapshot, and sends one ntfy message per actionable kind: **Target hit** (a target set through `set_target` was reached) and **New 1-year low**. Back-in-stock events are kept for `whats_new` but not pushed, because a skipped collection day makes every item look restocked. Alerts are skipped when `NTFY_TOPIC` is empty. Schedule the command once a day with cron or Task Scheduler if you want continuous alerts.

> **ntfy topics are public by name.** Anyone who knows the topic can read it, so use a long random topic (or a self-hosted ntfy with access tokens) and keep it in `.env`.

For an optional paid backfill, run `python fetch_keepa.py wishlist_YYYY-MM-DD.csv` with the actual dated filename, then `python import_history.py` to ingest the archives. `python tracker.py arrange` writes local CSV and HTML reports once both input CSVs exist. `python tracker.py daily` also contacts Keepa and can send ntfy alerts. Use the separate snapshot command after the paid month.

## Design decisions and limitations

| Decision | Trade-off |
| --- | --- |
| Scrape the public wishlist | Pagination supplies list membership and displayed prices without a PA-API integration. It depends on Amazon's HTML, and the fewer-than-ten-items guard can reject a genuinely short list. |
| Pay for one month of Keepa history | Backfill supplies the initial historical baseline. Later wishlist snapshots accumulate only on days the collector runs. |
| Store history in SQLite | A single local database and indexed series suit one host. MCP computes ranking aggregates in memory, so query cost grows with the selected history. |
| Bind to localhost and expose a tunnel | Remote Claude can reach one service without opening inbound ports. The connector depends on the host and tunnel staying online. |
| Use a greedy budget picker | Knapsack-style selection respects the cap but can miss a combination with greater total savings. |

“Current” in MCP means the latest observation in the preferred source within the window. An older Amazon observation can take precedence over a newer wishlist observation. A missed collection day can also look like a return to stock. Check the source and timestamps in `price_history` when freshness matters.

## Tests and project structure

```console
python -m pytest -q tests
```

The offline suite exercises pagination, interrupted batches, verdict boundaries, import replay, snapshot events, budget selection, downsampling and HTTP authentication.

```text
.
├── tracker.py             Fetch the wishlist, rank CSVs and send alerts
├── fetch_keepa.py         Archive paid batches and write statistics
├── import_history.py      Load historical price changes into SQLite
├── snapshot.py            Record one dated wishlist and derive events
├── store.py               Define the schema and compute statistics
├── mcp_server.py          Serve six tools over stdio or HTTP
├── parse.py               Legacy parser for saved HTML pages
├── demo/                  Synthetic dataset and sample-output generators
├── requirements.txt       Runtime and test dependencies
├── .github/workflows/     CI: tests and demo smoke test on every push
├── docs/                  Architecture guide and static overview
├── tests/                 Offline pytest suite
├── .env.example           Configuration template
└── LICENSE                MIT terms
```

## Skills demonstrated

Resumable batch ingestion, time-series normalization, relational schema design, budget heuristics, MCP tool design, authenticated self-hosting and failure-oriented testing. Claude Code planned the project, wrote module briefs and audited the results. Codex and Gemini implemented modules in that workflow.

## Roadmap

- An Alexa skill for spoken deal queries.
- A daily scheduler for wishlist snapshots after the paid backfill.

## License

[MIT License](LICENSE) · © 2026 mshekharc
