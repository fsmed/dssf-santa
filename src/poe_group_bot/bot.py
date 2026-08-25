"""Discord bot for the PoE private-league group: wish lists + showcase tracking."""
from __future__ import annotations

import logging
import os
import re
import sqlite3

import discord
from discord import app_commands
from discord.ext import commands

from .store import Store

log = logging.getLogger("poe-group-bot")

SHOWCASE_URL_RE = re.compile(
    r"https?://(?:www\.)?pathofexile\.com/account/view-stash/([^/]+)/([a-f0-9]+)"
)

# small built-in list to classify common currency/div wishes; refined later
CURRENCY_HINTS = {
    "divine", "div", "exalted", "ex", "mirror", "chaos", "orb", "scroll",
    "essence", "fossil", "catalyst", "scarab", "vaal orb", "regal",
    "alch", "alchemy", "chromatic", "jeweller", "fusing", "gcp",
}

RARITY_WORDS = {"rare", "magic", "unique", "normal", "white", "yellow"}


def classify_wish(text: str) -> tuple[str, str]:
    """Return (kind, target_name) for a wish text.

    kind: 'currency' | 'base' | 'freeform'
    target_name: lowercased normalized match target.
    """
    t = text.strip().lower()
    tokens = [w for w in t.split() if w not in RARITY_WORDS]
    target = " ".join(tokens) or t
    if any(h in t for h in CURRENCY_HINTS):
        return "currency", target
    if any(w in t.split() for w in RARITY_WORDS):
        return "base", target
    return "freeform", target


class PoEGroupBot(commands.Bot):
    def __init__(self, db_path: str):
        intents = discord.Intents.default()  # no privileged intents needed
        super().__init__(command_prefix="!", intents=intents)
        self.store = Store(db_path)
        self.tree.error(self._on_command_error)

    async def setup_hook(self) -> None:
        await self.store.connect()
        await self._register_commands()
        # Global sync so commands work in DMs. First sync can take a few
        # minutes to propagate; subsequent changes are faster.
        synced = await self.tree.sync()
        log.info("Synced %d global slash commands.", len(synced))

    async def close(self) -> None:
        await self.store.close()
        await super().close()

    # ------------------------------------------------------------------
    async def _on_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        log.exception("Command error: %s", error)
        msg = "Something went wrong — check the bot logs."
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)

    def _ensure_player_sync(self, user: discord.User | discord.Member):
        """Synchronously upsert the player row (DB ops are fast/local)."""
        try:
            self.store.db.execute(
                """INSERT INTO players (discord_id, display_name, registered_at)
                   VALUES (?, ?, datetime('now'))
                   ON CONFLICT(discord_id) DO UPDATE SET display_name = excluded.display_name""",
                (str(user.id), user.display_name),
            )
            self.store.db.commit()
        except sqlite3.Error:
            log.exception("player upsert failed")

    # ------------------------------------------------------------------
    async def _register_commands(self) -> None:
        tree = self.tree

        # ======================= /wish =======================
        wish_group = app_commands.Group(name="wish", description="Manage your item wish list")

        @wish_group.command(name="add", description="Add an item to your wish list")
        @app_commands.describe(item="Item name or description, e.g. 'Headhunter' or 'rare crystal belt'")
        async def wish_add(interaction: discord.Interaction, item: str):
            self._ensure_player_sync(interaction.user)
            kind, target = classify_wish(item)
            wish_id = await self.store.add_wish(
                str(interaction.user.id), item.strip(), kind, target
            )
            # immediate match check against indexed items
            hits = await self.store.search_items(target.split()[0] if target else "")
            hit_line = ""
            if hits:
                hit_line = f"\n🎯 Possible matches already in group stashes: {len(hits)} — try `/find {target}`"
            await interaction.response.send_message(
                f"✅ Wish **#{wish_id}** added: *{item.strip()}* (classified as `{kind}`){hit_line}",
                ephemeral=True,
            )

        @wish_group.command(name="list", description="Show wishes")
        @app_commands.describe(user="Whose wishes to show (defaults to you)")
        async def wish_list(
            interaction: discord.Interaction, user: discord.User | None = None
        ):
            target_user = user or interaction.user
            rows = await self.store.list_wishes(str(target_user.id))
            if not rows:
                await interaction.response.send_message(
                    f"No open wishes for {target_user.display_name}. Add one with `/wish add`.",
                    ephemeral=True,
                )
                return
            lines = [
                f"**#{r['id']}** — {r['text']}  `{r['kind']}`" for r in rows
            ]
            await interaction.response.send_message(
                f"Wish list for **{target_user.display_name}**:\n" + "\n".join(lines),
                ephemeral=True,
            )

        @wish_group.command(name="done", description="Mark a wish as fulfilled")
        @app_commands.describe(id="Wish number from /wish list")
        async def wish_done(interaction: discord.Interaction, id: int):
            row = await self.store.get_wish(id)
            if not row or row["player_id"] != str(interaction.user.id):
                await interaction.response.send_message(
                    "That wish doesn't exist or isn't yours.", ephemeral=True
                )
                return
            await self.store.set_wish_status(id, "done")
            await interaction.response.send_message(
                f"🎉 Wish **#{id}** marked done: *{row['text']}*", ephemeral=True
            )

        @wish_group.command(name="remove", description="Delete a wish")
        @app_commands.describe(id="Wish number from /wish list")
        async def wish_remove(interaction: discord.Interaction, id: int):
            ok = await self.store.remove_wish(id, str(interaction.user.id))
            if not ok:
                await interaction.response.send_message(
                    "That wish doesn't exist or isn't yours.", ephemeral=True
                )
                return
            await interaction.response.send_message(
                f"🗑️ Wish **#{id}** removed.", ephemeral=True
            )

        tree.add_command(wish_group)

        # ======================= /stash =======================
        stash_group = app_commands.Group(name="stash", description="Register your public stash showcase")

        @stash_group.command(name="register", description="Register your stash showcase URL")
        @app_commands.describe(url="Full pathofexile.com/account/view-stash/... URL")
        async def stash_register(interaction: discord.Interaction, url: str):
            m = SHOWCASE_URL_RE.search(url.strip())
            if not m:
                await interaction.response.send_message(
                    "That doesn't look like a valid showcase URL. Expected:\n"
                    "`https://www.pathofexile.com/account/view-stash/<account>/<id>`",
                    ephemeral=True,
                )
                return
            self._ensure_player_sync(interaction.user)
            account_slug, showcase_id = m.group(1), m.group(2)
            canonical = f"https://www.pathofexile.com/account/view-stash/{account_slug}/{showcase_id}"
            try:
                await self.store.add_showcase(
                    str(interaction.user.id), canonical, account_slug, showcase_id, None
                )
            except sqlite3.IntegrityError:
                await interaction.response.send_message(
                    "That showcase is already registered.", ephemeral=True
                )
                return
            await interaction.response.send_message(
                f"✅ Showcase registered (account `{account_slug}`, id `{showcase_id}`).\n"
                "Indexing starts with the next scan cycle.",
                ephemeral=True,
            )

        @stash_group.command(name="list", description="Show your registered showcases")
        async def stash_list(interaction: discord.Interaction):
            rows = await self.store.list_showcases(str(interaction.user.id))
            if not rows:
                await interaction.response.send_message(
                    "No showcases registered yet. Use `/stash register <url>`.",
                    ephemeral=True,
                )
                return
            lines = [
                f"• {r['url']}  (last scan: {r['last_scan_at'] or 'never'})"
                for r in rows
            ]
            await interaction.response.send_message(
                "Your showcases:\n" + "\n".join(lines), ephemeral=True
            )

        tree.add_command(stash_group)

        # ======================= /find =======================
        @tree.command(name="find", description="Search group stashes for an item")
        @app_commands.describe(query="Item name or keyword")
        async def find(interaction: discord.Interaction, query: str):
            items = await self.store.search_items(query.strip())
            wishes = await self.store.search_wishes(query.strip())
            parts: list[str] = []
            if items:
                lines = [
                    f"• **{i['name'] or i['base_type']}** — in {i['holder']}'s stash (tab {i['tab_index']}) [{i['showcase_url']}/{i['tab_index']}]({i['showcase_url']}/{i['tab_index']})"
                    for i in items
                ]
                parts.append("**Stash hits:**\n" + "\n".join(lines))
            else:
                parts.append("No matching items in indexed group stashes yet.")
            if wishes:
                lines = [
                    f"• **#{w['id']}** {w['text']} — wished by {w['display_name']}"
                    for w in wishes
                ]
                parts.append("**Open wishes matching:**\n" + "\n".join(lines))
            await interaction.response.send_message("\n\n".join(parts), ephemeral=True)

        # ======================= /board =======================
        @tree.command(name="board", description="Show all open wishes across the group")
        async def board(interaction: discord.Interaction):
            rows = await self.store.all_open_wishes()
            if not rows:
                await interaction.response.send_message(
                    "No open wishes. Add yours with `/wish add`.", ephemeral=True
                )
                return
            lines = []
            for r in rows:
                player = await self.store.get_player(r["player_id"])
                who = player["display_name"] if player else r["player_id"]
                lines.append(f"• **#{r['id']}** {r['text']} — {who} `{r['kind']}`")
            await interaction.response.send_message(
                "**Group wish board**\n" + "\n".join(lines), ephemeral=True
            )


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    token = os.environ.get("DISCORD_BOT_TOKEN", "")
    if not token:
        # fall back to a local .env file (simple key=value parse)
        env_path = os.path.join(os.path.dirname(__file__), "..", "..", ".env")
        try:
            with open(env_path, encoding="utf-8") as f:
                for line in f:
                    if line.startswith("DISCORD_BOT_TOKEN="):
                        token = line.split("=", 1)[1].strip()
        except OSError:
            pass
    if not token:
        raise SystemExit("DISCORD_BOT_TOKEN not set (env var or .env file)")

    db_path = os.environ.get("POE_BOT_DB", "poe_group.db")
    bot = PoEGroupBot(db_path)
    bot.run(token, log_handlers=None)


if __name__ == "__main__":
    main()
