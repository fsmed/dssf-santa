# Architecture — PoE Private League Group Bot

Companion to `PLAN.md`. This document specifies the system's structure, modules, data model, and the exact PoE data shapes it consumes.

**Scope note:** showcase pages are the sole external data source. Trade-API integration was verified feasible but is deferred (see PLAN.md §5).

---

## 1. System overview

```
┌──────────────────────────────────────────────────────────────────┐
│                        poe-group-bot                             │
│                                                                  │
│  ┌────────────┐   ┌────────────┐   ┌─────────────┐               │
│  │ discord_   │   │ scheduler  │   │  matcher    │               │
│  │ bot        │   │ (apsched)  │   │             │               │
│  │ slash cmds │──▶│            │──▶│ wish↔stash  │──▶ alerts     │
│  └─────┬──────┘   └─────┬──────┘   └──────┬──────┘               │
│        │                │                 ▲                      │
│        │         ┌──────▼───────┐         │                      │
│        │         │ stash_       │─────────┘                      │
│        │         │ indexer      │                                │
│        │         │  scraper +   │                                │
│        │         │  normalizer  │                                │
│        │         └──────┬───────┘                                │
│        │                │                                        │
│        │         ┌──────▼───────┐                                │
│        │         │ http client  │                                │
│        │         │ rate-limited │                                │
│        │         └──────┬───────┘                                │
│        │                │                                        │
│  ┌─────▼────────────────▼─────────────────────────────┐          │
│  │                   store (SQLite)                   │          │
│  │  players · showcases · tabs · items · wishes ·     │          │
│  │  matches · sync_state                              │          │
│  └────────────────────────────────────────────────────┘          │
└──────────────────────────────────────────────────────────────────┘
         │                        │
         ▼                        ▼
  Discord Gateway          pathofexile.com
  (websocket, token)       (public stash showcase HTML)
```

Single process, asyncio. No message queue needed at this scale — a few players, a few hundred requests per hour. If the group grows past ~20 showcases, split the indexer into its own process reading the same DB.

## 2. Module breakdown

| Module | Responsibility |
|--------|----------------|
| `config.py` | YAML config load: Discord token, league label, poll intervals, rate budgets, channel ids |
| `discord_bot.py` | discord.py client, slash-command registration, permission checks (wish owners), embed builders |
| `scheduler.py` | APScheduler jobs: `index_showcase` per player (staggered), `daily_digest` |
| `stash_indexer.py` | Orchestrates one full showcase scan: fetch showcase page → discover tab ids → fetch each tab → parse items → diff → write |
| `stash_scraper.py` | Pure HTTP+parse layer. Knows the page shapes (see §5). No DB access. Fixture-tested. |
| `poe_items.py` | Normalizer: raw item JSON → internal `Item` model; hashing; search-key generation (lowercase name, base, type); currency detection |
| `matcher.py` | Match logic (§7) + event emission (new match, resolved match) |
| `store.py` | SQLite via aiosqlite; schema migrations; all queries |
| `main.py` | Wiring, logging, graceful shutdown |

## 3. Data model (SQLite)

```sql
-- one row per Discord member who opted in
CREATE TABLE players (
  discord_id   TEXT PRIMARY KEY,      -- snowflake
  poe_account  TEXT,                  -- e.g. 'hikikomori#0779' (URL-decoded)
  display_name TEXT,
  registered_at TEXT
);

-- one row per registered showcase (a player may have several)
CREATE TABLE showcases (
  id           INTEGER PRIMARY KEY,
  player_id    TEXT NOT NULL REFERENCES players,
  url          TEXT NOT NULL UNIQUE,  -- canonical /account/view-stash/...
  account_slug TEXT NOT NULL,         -- hikikomori%230779 as-in-url
  showcase_id  TEXT NOT NULL,         -- e.g. deaba229
  league_hint  TEXT,                  -- parsed from page, e.g. 'DadSelfFound (PL85092)'
  enabled      INTEGER DEFAULT 1,
  last_scan_at TEXT
);

-- tabs discovered in a showcase (ids can be non-contiguous)
CREATE TABLE tabs (
  showcase_id  INTEGER NOT NULL REFERENCES showcases,
  tab_index    INTEGER NOT NULL,      -- the /1, /2 … suffix
  last_hash    TEXT,                  -- hash of tab page item-set, for cheap change detection
  PRIMARY KEY (showcase_id, tab_index)
);

-- current items seen in any showcase (source of truth for matching)
CREATE TABLE items (
  id           TEXT PRIMARY KEY,      -- PoE item sha256 id from JSON — stable per item
  showcase_id  INTEGER REFERENCES showcases,
  tab_index    INTEGER,
  name         TEXT,                  -- unique name or '' 
  base_type    TEXT,                  -- typeLine
  rarity       TEXT,                  -- Normal/Magic/Rare/Unique/Gem/Currency
  ilvl         INTEGER,
  frame_type   INTEGER,
  is_currency  INTEGER DEFAULT 0,
  mods_json    TEXT,                  -- compact explicit+implicit for future stat matching
  search_key   TEXT,                  -- lowercase 'name base' for LIKE matching
  first_seen   TEXT,
  last_seen    TEXT,
  miss_count   INTEGER DEFAULT 0      -- grace: only delete after 2 consecutive misses
);
CREATE INDEX idx_items_search ON items(search_key);

CREATE TABLE wishes (
  id           INTEGER PRIMARY KEY,
  player_id    TEXT NOT NULL REFERENCES players,
  text         TEXT NOT NULL,         -- original user text
  kind         TEXT,                  -- 'unique' | 'base' | 'currency' | 'freeform'
  target_name  TEXT,                  -- normalized match target (unique name / base type)
  min_ilvl     INTEGER,
  status       TEXT DEFAULT 'open',   -- open | claimed | done
  created_at   TEXT
);

-- alert dedupe + history
CREATE TABLE matches (
  wish_id      INTEGER REFERENCES wishes,
  item_id      TEXT REFERENCES items,
  player_id    TEXT,                  -- who owns the showcase with the item
  state        TEXT,                  -- notified | resolved
  notified_at  TEXT,
  PRIMARY KEY (wish_id, item_id)
);

-- incremental-scan bookkeeping
CREATE TABLE sync_state (
  key          TEXT PRIMARY KEY,      -- 'last_full_scan', 'last_tab:<showcase>:<n>'
  value        TEXT
);
```

## 4. Discord interface

All interactions are slash commands (no privileged intents in MVP):

| Command | Behaviour |
|---------|-----------|
| `/stash register url:<showcase-url>` | Validate URL shape, fetch page once to confirm public, store |
| `/stash list` | Your registered showcases + last scan time |
| `/wish add item:<text> [min_ilvl]` | Classify kind (see §7), store, run immediate match against indexed stashes |
| `/wish list [user]` | Show wishes; defaults to self |
| `/wish remove id:<n>` / `/wish done id:<n>` | Manage lifecycle |
| `/find query:<text>` | Search all indexed items across the group; replies with owner + tab + showcase link |
| `/board` | Compact digest: open wishes and who currently holds matching items |

**Alerts** post to the configured channel as embeds:

> 🎯 **Match!** `@Wisher` — **Headhunter** found in `@Owner`'s showcase, tab 7.
> [View tab](https://www.pathofexile.com/account/view-stash/…/7) · `/claim wish:12`

Message-content parsing (natural-language wishes) is deferred — it needs the privileged Message Content intent and adds ambiguity; slash commands cover MVP.

## 5. PoE data contracts (verified 2026-08-25)

### 5.1 Showcase index page
`GET https://www.pathofexile.com/account/view-stash/<account>/<showcase-id>`

- Public, 200 without session.
- Tab links: `href="/account/view-stash/<account>/<showcase-id>/<n>"` — **parse all, ids can have gaps** (observed: 22 present out of 1..23).
- League shown as plain text near title, e.g. `DadSelfFound (PL85092)`.

### 5.2 Tab page
`GET …/view-stash/<account>/<showcase-id>/<n>`

Embeds items in an ES module import:

```html
<script>
  import('https://web.poecdn.com/dist/js/item-render-layer.<hash>.js')
    .then(({ default: factory }) => { factory([ <ARRAY OF {"item":{...},"destination":...} > ]).mount(); });
</script>
```

Parse strategy: regex `factory\(\s*(\[.*?\])\s*\)\.mount\(\)` (dotall) → `json.loads`. Robust to hash changes. On parse failure → alert operators, keep last good data.

### 5.3 Item JSON (official shape)
```json
{
  "id": "9cc7bd…",            // sha256, stable per item — primary key
  "name": "The Sorrow of the Divine",
  "typeLine": "Sulphur Flask",
  "baseType": "Sulphur Flask",
  "rarity": "Unique",
  "ilvl": 85,
  "identified": true,
  "frameType": 3,
  "properties": [...], "requirements": [...],
  "implicitMods": [{"description": "..."}],
  "explicitMods": [{"description": "..."}]
}
```
Currency/div cards have `frameType` 5/6 and `stackSize`; unique = 3; rare = 2. `league` field is `null` on showcases — league is a showcase-level fact, not item-level.

## 6. Scraping etiquette (hard-coded in http client)

- Single shared `aiohttp` session, UA string of a normal browser, polite `Referer`.
- Global token bucket: **≤ 1 req/sec** to pathofexile.com, with 429/5xx → exponential backoff + jitter.
- Showcase poll: default every **10 min**, staggered per player (offset = player_index × 60s), full re-scan only when tab-set hash changes (cheap page-text hash compare).
- Hard kill switch: `config.scraping.enabled: false` stops all outbound PoE traffic instantly.

## 7. Matching logic

Order of attempts for a wish ↔ item pair:

1. **Currency/div** — exact normalized name match (`divine orb`, `mirror of kalandra`, div cards by name).
2. **Unique** — exact case-insensitive match on `name` field.
3. **Base type** — wish `kind=base` matches `baseType`/`typeLine` (e.g. "rare crystal belt"). Optional `min_ilvl` filter.
4. **Freeform** — token containment in `search_key` (name + base); flagged as *possible match*, posted with a 🤔 marker and never auto-resolved.

Matching runs bidirectionally:
- after every stash scan: new items vs all open wishes;
- after every `/wish add`: new wish vs all indexed items.

Dedupe via `matches` table; resolved when item disappears (miss_count grace = 2 scans) or wish closed.

## 8. Failure modes & recovery

| Failure | Behaviour |
|---------|-----------|
| Showcase returns 403/404 (unpublished) | Mark showcase `enabled=0`, DM owner once |
| Tab page parse failure | Keep previous items, log, alert ops channel after 3 consecutive failures |
| Discord offline | Commands queue naturally via gateway reconnect; alert loop is idempotent (matches table) |
| PoE 429/5xx | Exponential backoff 60s→5min per showcase; scan resumes next cycle |
| Bot restart mid-scan | Scans are per-tab transactions; `sync_state` resumes from last completed tab |

## 9. Tech stack

| Choice | Reason |
|--------|--------|
| Python 3.12 | discord.py + aiohttp ecosystem; matches existing skills |
| `discord.py` v2.x | Slash commands, mature, no privileged intents needed |
| `aiohttp` | async HTTP, single session, connection pooling |
| `apscheduler` (asyncio) | staggered polling jobs, cron digest |
| SQLite via `aiosqlite` | zero-ops, single file, fits /config volume; trivial backup |
| `pydantic` | config + item model validation |
| Docker + Dockge | matches the existing NUC workflow |

## 10. Repository layout

```
poe-group-bot/
├── PLAN.md / ARCHITECTURE.md
├── pyproject.toml
├── config.example.yaml
├── Dockerfile
├── stack.yaml                 # Dockge compose
├── src/poe_group_bot/
│   ├── main.py
│   ├── config.py
│   ├── discord_bot.py
│   ├── scheduler.py
│   ├── stash_indexer.py
│   ├── stash_scraper.py
│   ├── poe_items.py
│   ├── matcher.py
│   └── store.py
└── tests/
    ├── fixtures/              # saved HTML/JSON from real pages (tab1.html etc.)
    ├── test_scraper.py
    └── test_matcher.py
```

## 11. Config sketch

```yaml
discord:
  token: ${DISCORD_BOT_TOKEN}
  alert_channel_id: 123…
  ops_channel_id: 124…

league:
  name: "DadSelfFound"          # private league label (informational; league is not in item data)

scraping:
  enabled: true
  showcase_poll_minutes: 10
  http_requests_per_second: 1.0

matching:
  miss_grace_scans: 2
```
