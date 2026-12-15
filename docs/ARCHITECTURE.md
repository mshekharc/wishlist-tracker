# Wishlist Tracker architecture

Two questions drive the design. “Has the price changed?” requires collecting observations over time. “Is this a good buy?” can be answered from observations already on disk. Only collection needs Amazon or Keepa. Claude receives selected tool results and can write a price target back to SQLite.

## System context

```mermaid
flowchart LR
    U["Wishlist owner"] <-->|question and answer| C["Claude Duet"]
    C <-->|HTTPS on 443| E["Cloudflare edge"]
    E <--> T["cloudflared tunnel agent"]
    subgraph Local["Self-hosted tracker"]
        T <-->|loopback HTTP| M["FastMCP server"]
        M <-->|read prices and update targets| D[(SQLite)]
        J["Collection and reporting jobs"] -->|import and snapshot| D
    end
    A["Amazon.in public wishlist"] -->|pages| J
    K["Keepa API"] -->|paid backfill| J
    J -->|eligible BUY items| N["ntfy.sh"]
    N -->|push notification| U
```

The owner can ask for a shortlist or receive a push when the CSV ranking job finds a qualifying BUY. The arrows between Claude and the application show requests and responses. The tunnel agent establishes the connection from inside the host. A local MCP client can also launch the same tools over stdio.

## Data pipeline

```mermaid
flowchart TD
    F["Fetch wishlist pages"] --> W["Dated wishlist CSV"]
    W --> B["Backfill up to 100 ASINs per batch"]
    B --> R["Raw Keepa JSON batches"]
    B --> S["365-day summary CSV"]
    R --> I["Import source-specific price points"]
    W --> I
    W --> P["Record daily snapshot"]
    I --> D[(SQLite)]
    P -->|wishlist prices and events| D
    D --> Q["MCP ranking and history"]
    W --> V["tracker.arrange"]
    S --> V
    V --> O["Ranked CSV and HTML"]
    V --> H["Filter eligible BUY items"]
    H <--> L["Last notified prices"]
    H --> N["ntfy push"]
```

**Collect.** `fetch_wishlist()` follows each page's “show more” URL, de-duplicates by ASIN and stops on a repeated page, the final page or a 1,000-page cap. A result below ten items exits before replacing the dated CSV. An unavailable wishlist price stays blank.

**Backfill.** `fetch_keepa.py` reads that CSV and asks for 365-day statistics and history. It uses Amazon's own offer when available and falls back to the lowest new offer. Within the paid month, a restart on the same day skips completed ASINs and replays any raw batch saved before its stats update finished. Temporary files are renamed into place. A SQLite exclusive lock prevents two fetchers from spending tokens on the same batch concurrently.

**Import and observe.** `import_history.py` reads both series from archived JSON, converts Keepa minutes since 2011 into Unix seconds, divides minor currency units by 100 and skips out-of-stock markers. The newest wishlist CSV supplies item membership and titles. `record_wishlist_snapshot()` adds observed wishlist prices to the same store, using noon UTC for the date in the filename by default. It compares each price with the prior 365-day minimum, yesterday's observations and any saved target to emit `new_low`, `back_in_stock` or `target_hit`. A repeat of the same snapshot suppresses duplicate prices and events.

**Rank and notify.** For MCP, `store.py` chooses the first series with points inside the window in the order Amazon, new offer, wishlist. The average weights each observed price by the time until the next change, extending the last price to query time. The CSV path uses Keepa's precomputed statistics. Both assign verdicts from the gap to the low, yearly range and average. `tracker.remind()` excludes third-party-only rows and records the lowest price notified for each ASIN in `notified.json` after a successful send. A further drop can trigger another alert.

`tracker.py daily` runs the wishlist fetch, paid backfill, CSV ranking and alert stages. Import and snapshot are separate entry points. After the one-month backfill, running just fetch and snapshot continues building the local record without consuming Keepa tokens.

## One Duet question

```mermaid
sequenceDiagram
    actor U as Wishlist owner
    participant C as Claude Duet
    participant E as Cloudflare edge
    participant T as cloudflared
    participant A as ASGI auth middleware
    participant M as FastMCP
    participant D as SQLite
    U->>C: Which two best buys fit within INR 20000?
    C->>E: HTTPS POST /mcp with connector credential
    E->>T: Forward over established tunnel
    T->>A: Loopback HTTP with local Host
    A->>A: Compare bearer token or URL key
    alt Credential accepted
        A->>M: Forward MCP tools/call
        M->>D: Load wishlist items and price series
        D-->>M: Timestamped observations by source
        M->>M: Rank BUY and GOOD by saving, take items that fit
        M-->>A: Items, total INR and remaining budget
        A-->>T: MCP tool result
        T-->>E: Tunnel response
        E-->>C: HTTPS response
        C-->>U: Shortlist with prices and balance
    else Missing or invalid credential
        A-->>T: HTTP 401
        T-->>E: Forward rejection
        E-->>C: Unauthorized
    end
```

The diagram starts after MCP initialization and tool discovery. Claude turns the budget question into `best_buys(budget_inr=20000, limit=2)`. The middleware checks each HTTP request before dispatch. On success, the server ranks eligible items by saving against the average and skips any that would exceed the remaining budget. The tool computes totals in Python, and Claude explains its result. The question triggers no purchase or upstream fetch.

## Security and trust boundaries

```mermaid
flowchart TB
    subgraph Remote["Remote client and public edge"]
        C["Claude connector with credential"] -->|HTTPS 443| E["Cloudflare edge"]
    end
    subgraph Host["Local host"]
        T["cloudflared"] -->|outbound tunnel establishment| E
        T -->|HTTP on loopback with local Host| A["ASGI credential check"]
        A -->|authorized request| M["FastMCP host validation and tools"]
        A -->|rejection| X["HTTP 401"]
        ENV["Server process environment"] -->|shared token| A
        M <--> D[(SQLite file)]
        L["Local MCP client"] <-->|stdio via local process| M
    end
    E -.->|request through established tunnel| T
```

The remote client and Cloudflare edge handle the HTTPS request. `cloudflared` initiates the tunnel, leaving the origin without an open inbound network port. Uvicorn binds to loopback. The agent sets the local HTTP `Host` to `127.0.0.1:8765` so the SDK can keep validating its expected host behind the proxy. [Tunnel connections](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/) · [Origin Host settings](https://developers.cloudflare.com/tunnel/reference/origin-parameters/)

The HTTP service requires `WT_MCP_TOKEN` at startup. Its pure ASGI middleware accepts a bearer header or `key` query parameter, uses constant-time comparison and logs a generic rejection. Uvicorn access logging is disabled. Anyone with a credential-bearing URL can invoke the tools, including `set_target`. Keep the full URL private wherever the client or a proxy stores it. Stdio relies on local process and file permissions. Ingestion credentials stay in the local `.env`, separate from the MCP tool inputs.

## SQLite schema

```mermaid
erDiagram
    ITEMS ||..o{ PRICES : has
    ITEMS ||..o| TARGETS : tracks
    ITEMS ||..o{ EVENTS : records
    ITEMS {
        TEXT asin PK
        TEXT title
        TEXT url
        INTEGER first_seen
        INTEGER last_seen
        INTEGER on_wishlist
    }
    PRICES {
        TEXT asin PK
        INTEGER ts_utc PK
        TEXT source PK
        REAL price_inr
    }
    TARGETS {
        TEXT asin PK
        REAL target_inr
        INTEGER created
    }
    EVENTS {
        INTEGER id PK
        INTEGER ts_utc
        TEXT asin
        TEXT kind
        TEXT detail
    }
```

`asin` is the application-level join key. The dotted relationships describe logical associations. The DDL declares no foreign keys. `on_wishlist` distinguishes tracked items from other archived products. `prices` has a composite primary key `(asin, ts_utc, source)` so two sources can legitimately quote different prices at the same instant. Re-import uses `INSERT OR IGNORE`. The allowed price sources are `amazon`, `new` and `wishlist`.

Each item can have one target, and updating it replaces the threshold and its `created` timestamp. An event has an auto-incrementing ID and one of the three snapshot kinds. The writer checks `(ts_utc, asin, kind)` before inserting a repeated event. The schema indexes prices by `(asin, source, ts_utc)` and separately by timestamp, and indexes events by timestamp for `whats_new`. Connections use SQLite WAL mode. The full DDL lives in [store.py](../store.py).
