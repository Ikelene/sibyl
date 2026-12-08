"""Fluxer. One gateway connection; commands work with the prefix (Fluxer bots have no slash commands)."""
import asyncio
import time

from .. import emojis
from .gateway import Connection, GatewayBot

EMOJI_RECHECK = 24 * 3600


# Discord's gateway intents, in case Fluxer holds to them: servers, server and direct messages, reactions, message content
FLUXER_INTENTS = 1 | (1 << 9) | (1 << 10) | (1 << 12) | (1 << 15)


class FluxerBot(GatewayBot):
    platform = "fluxer"

    def __init__(self, row, store, router):
        super().__init__(row, store, router)
        self._emoji_checking = set()

    async def start(self):
        url = (self.config.get("fluxer") or {}).get("discovery_url") or "https://fluxer.app/.well-known/fluxer"
        conn = Connection(self, url, "fluxer.app")
        conn.intents = FLUXER_INTENTS
        self.conns["primary"] = conn
        await conn.run()
        await asyncio.sleep(0)

    # ---- status-line emojis. With an emoji server set on the bot's page, the bot adds its icons to that one server only
    # and uses that server's emojis everywhere (other servers and DMs too). Without one, each guild is its own place: the
    # bot uses any sibyl_* emojis a guild has and adds the missing ones only in its owner's own guilds. Checked in the
    # background on first need, then once a day.
    def on_ready(self, conn):
        super().on_ready(conn)
        gid = self.emoji_guild()
        place = f"fluxer:{gid}"
        if gid and place not in self._emoji_checking:  # on connect, so the emoji server fills without waiting for a chat
            last = self.store.pref(self.row["id"], "emojis:" + place, "checked") or 0
            if time.time() - float(last) > EMOJI_RECHECK:
                self._emoji_checking.add(place)
                self.spawn(self.check_emojis(conn, gid))

    def emoji_guild(self):
        return str((self.config.get("fluxer") or {}).get("emoji_guild") or "").strip()

    def emoji_place(self, turn):
        gid = self.emoji_guild() or getattr(turn, "guild_id", "")
        return f"fluxer:{gid}" if gid else ""

    def emoji_for(self, kind, turn=None, moving=False):
        place = self.emoji_place(turn) if kind else ""
        if place and place not in self._emoji_checking:
            last = self.store.pref(self.row["id"], "emojis:" + place, "checked") or 0
            conn = (turn.extra.get("conn") if turn is not None else None) or self.conns.get("primary")
            if time.time() - float(last) > EMOJI_RECHECK and conn:
                self._emoji_checking.add(place)
                self.spawn(self.check_emojis(conn, place.split(":", 1)[1]))
        return super().emoji_for(kind, turn, moving)

    async def check_emojis(self, conn, guild_id):
        place = f"fluxer:{guild_id}"
        self.store.set_pref(self.row["id"], "emojis:" + place, "checked", time.time())  # first, so a failure waits a day too

        async def request(method, path, body):
            return await conn.req(method, path, **({} if body is None else {"json": body}))
        try:
            if guild_id == self.emoji_guild():
                create = True
            else:
                g = await conn.guild(guild_id)
                create = g["owner_id"] == str(self.row.get("owner_id") or "")
            ids = await emojis.sync(request, f"/guilds/{guild_id}/emojis", create=create)
        except Exception as e:  # noqa: BLE001 - no icons in this guild then
            self.log.info("couldn't check the emojis of guild %s: %s", guild_id, e)
            return
        finally:
            self._emoji_checking.discard(place)
        changed = ids != self.emoji_ids(place)
        if changed:
            self.save_emojis(place, ids)
        if changed or guild_id == self.emoji_guild():
            self.log.info("guild %s has %d of %d status-line emojis", guild_id, len(ids), len(emojis.names()))

    def emoji_help(self):
        if self.emoji_guild():
            return ("my icons live in one emoji server, set on my page in the panel. i need Manage Emojis there to add them, "
                    "and Fluxer may not let a bot use them in other servers without premium.")
        return ("i add them myself in my owner's own guilds when i have Manage Emojis. elsewhere a server manager can add the PNGs "
                "from Sibyl's assets/emoji folder (keep their names) and i'll find them within a day.")
