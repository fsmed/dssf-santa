"""SQLite persistence layer for the PoE group bot."""
from __future__ import annotations

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
  discord_id    TEXT PRIMARY KEY,
  display_name  TEXT,
  registered_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS wishes (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  player_id    TEXT NOT NULL REFERENCES players(discord_id),
  text         TEXT NOT NULL,
  kind         TEXT NOT NULL DEFAULT 'freeform',
  target_name  TEXT NOT NULL,
  status       TEXT NOT NULL DEFAULT 'open',
  created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wishes_player ON wishes(player_id);
CREATE INDEX IF NOT EXISTS idx_wishes_status ON wishes(status);

CREATE TABLE IF NOT EXISTS showcases (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  player_id    TEXT NOT NULL REFERENCES players(discord_id),
  url          TEXT NOT NULL UNIQUE,
  account_slug TEXT NOT NULL,
  showcase_id  TEXT NOT NULL,
  league_hint  TEXT,
  enabled      INTEGER NOT NULL DEFAULT 1,
  last_scan_at TEXT
);

CREATE TABLE IF NOT EXISTS items (
  id          TEXT PRIMARY KEY,
  showcase_id INTEGER REFERENCES showcases(id),
  tab_index   INTEGER,
  name        TEXT,
  base_type   TEXT,
  rarity      TEXT,
  ilvl        INTEGER,
  frame_type  INTEGER,
  is_currency INTEGER NOT NULL DEFAULT 0,
  search_key  TEXT,
  first_seen  TEXT NOT NULL,
  last_seen   TEXT NOT NULL,
  miss_count  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_items_search ON items(search_key);

CREATE TABLE IF NOT EXISTS matches (
  wish_id     INTEGER NOT NULL REFERENCES wishes(id),
  item_id     TEXT NOT NULL REFERENCES items(id),
  holder_id   TEXT,
  state       TEXT NOT NULL DEFAULT 'notified',
  notified_at TEXT NOT NULL,
  PRIMARY KEY (wish_id, item_id)
);
"""


class Store:
    """Thin async wrapper over the bot's SQLite database."""

    def __init__(self, path: str):
        self.path = path
        self.db: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self.db = await aiosqlite.connect(self.path)
        self.db.row_factory = aiosqlite.Row
        await self.db.executescript(SCHEMA)
        await self.db.commit()

    async def close(self) -> None:
        if self.db:
            await self.db.close()

    # ---- players -------------------------------------------------
    async def upsert_player(self, discord_id: str, display_name: str) -> None:
        assert self.db
        await self.db.execute(
            """INSERT INTO players (discord_id, display_name, registered_at)
               VALUES (?, ?, datetime('now'))
               ON CONFLICT(discord_id) DO UPDATE SET display_name = excluded.display_name""",
            (discord_id, display_name),
        )
        await self.db.commit()

    async def get_player(self, discord_id: str) -> aiosqlite.Row | None:
        assert self.db
        cur = await self.db.execute(
            "SELECT * FROM players WHERE discord_id = ?", (discord_id,)
        )
        return await cur.fetchone()

    # ---- wishes --------------------------------------------------
    async def add_wish(
        self, player_id: str, text: str, kind: str, target_name: str
    ) -> int:
        assert self.db
        cur = await self.db.execute(
            """INSERT INTO wishes (player_id, text, kind, target_name, created_at)
               VALUES (?, ?, ?, ?, datetime('now'))""",
            (player_id, text, kind, target_name),
        )
        await self.db.commit()
        return int(cur.lastrowid)

    async def list_wishes(
        self, player_id: str, status: str = "open"
    ) -> list[aiosqlite.Row]:
        assert self.db
        cur = await self.db.execute(
            "SELECT * FROM wishes WHERE player_id = ? AND status = ? ORDER BY id",
            (player_id, status),
        )
        return await cur.fetchall()

    async def all_open_wishes(self) -> list[aiosqlite.Row]:
        assert self.db
        cur = await self.db.execute(
            "SELECT * FROM wishes WHERE status = 'open' ORDER BY id"
        )
        return await cur.fetchall()

    async def get_wish(self, wish_id: int) -> aiosqlite.Row | None:
        assert self.db
        cur = await self.db.execute("SELECT * FROM wishes WHERE id = ?", (wish_id,))
        return await cur.fetchone()

    async def set_wish_status(self, wish_id: int, status: str) -> bool:
        assert self.db
        cur = await self.db.execute(
            "UPDATE wishes SET status = ? WHERE id = ?", (status, wish_id)
        )
        await self.db.commit()
        return cur.rowcount > 0

    async def remove_wish(self, wish_id: int, player_id: str) -> bool:
        assert self.db
        cur = await self.db.execute(
            "DELETE FROM wishes WHERE id = ? AND player_id = ?",
            (wish_id, player_id),
        )
        await self.db.commit()
        return cur.rowcount > 0

    # ---- search across wishes (for /find against wish lists) -----
    async def search_wishes(self, query: str) -> list[aiosqlite.Row]:
        assert self.db
        q = f"%{query.lower()}%"
        cur = await self.db.execute(
            """SELECT w.*, p.display_name FROM wishes w
               JOIN players p ON p.discord_id = w.player_id
               WHERE w.status = 'open'
                 AND (lower(w.text) LIKE ? OR lower(w.target_name) LIKE ?)
               ORDER BY w.id""",
            (q, q),
        )
        return await cur.fetchall()

    # ---- showcases -----------------------------------------------
    async def add_showcase(
        self,
        player_id: str,
        url: str,
        account_slug: str,
        showcase_id: str,
        league_hint: str | None,
    ) -> int:
        assert self.db
        cur = await self.db.execute(
            """INSERT INTO showcases (player_id, url, account_slug, showcase_id, league_hint)
               VALUES (?, ?, ?, ?, ?)""",
            (player_id, url, account_slug, showcase_id, league_hint),
        )
        await self.db.commit()
        return int(cur.lastrowid)

    async def list_showcases(self, player_id: str) -> list[aiosqlite.Row]:
        assert self.db
        cur = await self.db.execute(
            "SELECT * FROM showcases WHERE player_id = ?", (player_id,)
        )
        return await cur.fetchall()

    # ---- items ---------------------------------------------------
    async def search_items(self, query: str) -> list[aiosqlite.Row]:
        assert self.db
        q = f"%{query.lower()}%"
        cur = await self.db.execute(
            """SELECT i.*, s.url AS showcase_url, s.account_slug, s.showcase_id,
                      p.display_name AS holder
               FROM items i
               JOIN showcases s ON s.id = i.showcase_id
               JOIN players p ON p.discord_id = s.player_id
               WHERE lower(coalesce(i.search_key, '')) LIKE ?
               ORDER BY i.last_seen DESC
               LIMIT 25""",
            (q,),
        )
        return await cur.fetchall()
