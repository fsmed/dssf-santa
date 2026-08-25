# PoE Private League Group Bot — Project Plan

**Date:** 2026-08-25
**League:** private league `DadSelfFound` (PL85092)
**Status:** research verified, ready to build MVP

---

## 1. Purpose

A Discord bot for a Path of Exile private-league group that:

1. Tracks each player's **wish list** (items they want for their character).
2. Indexes every player's **public stash showcase** so the group knows what gear exists across the party.
3. **Matches** wish lists against the group's stashes and notifies: "someone already has what you want".

**Data source (decided 2026-08-25):** player stash showcase pages only. The trade API was verified working without OAuth, but its role (price reference / external sourcing) is deferred — not part of the MVP.

## 2. Verified research findings (2026-08-25, tested live)

These were confirmed by real HTTP requests, not assumed:

| # | Finding | Evidence |
|---|---------|----------|
| 1 | **Stash showcase pages are public** — no login, no OAuth needed | `GET /account/view-stash/<account>/<showcase-id>` → HTTP 200, ~40 KB HTML |
| 2 | **Each tab sub-page embeds full item JSON** in the official API item format | Tab pages contain `import(...item-render-layer...).then(({default: factory}) => factory([{ "item": {…} }]))` with fields: `id` (sha256, stable per item), `name`, `typeLine`, `baseType`, `rarity`, `ilvl`, `properties`, `explicitMods`, `implicitMods`, `frameType`, … |
| 3 | Tab index is discoverable from the showcase page | HTML links `/account/view-stash/<acct>/<id>/1` … `/23` (23 tabs on the test account; numbers can have gaps — parse, don't assume contiguous) |
| 4 | **Trade API v1 works without OAuth** | `POST /api/trade/search/<league>` → `{id, complexity, result:[<sha256 ids>]}` (HTTP 200). `GET /api/trade/fetch/<ids>` → full listings incl. `price`, `account`, `whisper` template (HTTP 200) |
| 5 | **Trade static data endpoints are public** | `/api/trade/data/leagues` (24 leagues), `/items` (22 categories), `/stats`, `/static` all HTTP 200, cacheable |
| 6 | The official OAuth API is closed (per user) | Design for scraper now, keep a clean seam to swap in the official API if it opens |
| 7 | Trade relevance deferred (user decision) | `DadSelfFound` was not in the `/data/leagues` snapshot fetched, but this was never confirmed with a direct search and is moot: trade is not part of the MVP; showcase pages are the sole data source |

### Rate-limit posture (community-observed limits, be conservative)

- Stash pages: plain HTML, no published limit → poll every **5–10 min with jitter**, one player at a time, ~24 requests per full scan.
- Everything cached; diff by item `id` (sha256) and tab-page hash.

## 3. Scope

### MVP (what we build first)

- Discord slash-command bot (no privileged intents required).
- Wish list CRUD per player (`/wish add|list|remove|done`).
- Showcase registration (`/stash register <url>`) and periodic indexing of all tabs.
- Matching: new stash items ↔ all wish lists; new wishes ↔ all indexed stashes. Alerts to a Discord channel.
- `/find <item>` on-demand cross-group lookup.
- Group board: digest of who-has-what for matched items.
- SQLite storage, Docker deployment (fits existing Dockge stack on the NUC).

### Later phases

- Claim/reserve flow (`/claim`) with group confirmation.
- Currency/bulk matching for wishes expressed in budget ("≤ 30 div").
- Optional message-content parsing (needs privileged Message Content intent) for natural-language wishes.
- Trade watcher (verified feasible: v1 API works without OAuth) for price-threshold alerts.
- Web dashboard.
- OAuth swap-in if the official API reopens.

### Non-goals

- No interaction with the game client, no automation of trading/whispering in-game.
- No bulk market analytics / price-history service (out of scope; use poe.watch etc. if ever needed).
- No handling of accounts that aren't in the group.

## 4. User stories

| As a… | I want… | So that… |
|-------|---------|----------|
| Player | `/wish add "Headhunter"` | the group knows what to drop for me |
| Player | `/wish add "rare shield, 30% spell suppress"` with optional min-stats | precise wishes can be matched against mods |
| Player | `/wish list @me` / `/wish list @player` | to review my own or a teammate's list |
| Player | `/stash register <showcase-url>` | my shared stash gets indexed automatically |
| Player | a channel ping when a new stash item matches my wish | I can grab it before it's forgotten |
| Player | `/find vulconus` | to see instantly who in the group has it |
| Player | `/wish done <id>` | to stop notifications for fulfilled wishes |
| Group | a daily digest of open matches | nothing falls through the cracks |

## 5. Phased roadmap

### Phase 0 — Scaffold
Repo layout, config file, logging, Docker/stack file for Dockge, CI-free.
**Done when:** container starts and logs "ready" on the NUC.

### Phase 1 — Discord bot + wish lists
`discord.py` v2 slash commands; SQLite schema; wish CRUD with owner checks.
**Done when:** players can add/list/remove/complete wishes from Discord; data survives restart.

### Phase 2 — Stash indexer
Scraper (showcase → tabs → item JSON), normalizer, diff engine, storage.
**Done when:** all tabs of a registered showcase indexed on schedule; new/removed items detected across runs.

### Phase 3 — Matcher + notifications
Wish ↔ stash matching (exact unique name, base type, substring; currency/div cards by name), alerts on both directions, `/find`, digest.
**Done when:** dropping a wished item into a showcase produces a Discord alert within one poll cycle.

### Phase 4 — Polish
`/claim`, message-content parsing (if the intent is granted), web board, OAuth seam.
Trade watcher (deferred, verified feasible) only if the group wants external price reference.

## 6. Risks & mitigations

| Risk | Impact | Mitigation |
|------|--------|------------|
| GGG ToS technically discourages scraping; public pages + trade API are what the site itself calls, community tools do this routinely | Low–Med | Polite rate limits, jitter, caching, single IP, no login-wall bypass; kill-switch config |
| Showcase page structure changes (item-render-layer import, JSON location) | Med | Parser isolated in one module with fixture tests; alert on parse failure |
| Discord Message Content intent stays denied | Low | MVP is 100% slash-command based; NL parsing is optional Phase 4 |
| Items move between tabs / get unlisted from showcase | Low | Diff treats "not seen" as removed only after 2 consecutive misses (grace) |
| Private-league wipe resets everything | None by design | Storage is per-league; league id in config, archive old league DB on reset |

## 7. Deployment & operations

- **Host:** NUC (Linux), Docker container managed with **Dockge** (fits existing stack convention).
- **Image:** `python:3.12-slim` (no hotio image exists for this kind of app; it's a custom app, not an *arr).
- **Volumes:** `/config` (SQLite DB + config.yaml).
- **Secrets:** `DISCORD_BOT_TOKEN` via env (Dockge stack env), never in git.
- **Restart policy:** unless-stopped; scrape loop resumes from DB state.

## 8. Open questions

1. How many players/showcases are in the group? (affects poll cadence budget — 5 players ≈ 120 req / 10 min, fine; 20 players → need longer intervals or incremental-only scanning)
2. Discord server: one channel for bot noise, or split (alerts / commands)?
3. Do wishes need stat-level queries in MVP, or is name/base-type matching enough to start? (Recommendation: name-level MVP, stats in Phase 3.5.)
