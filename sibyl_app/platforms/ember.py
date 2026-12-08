"""Ember (Nookara's chat). One bot token works on every Ember instance the bot is installed on: the primary one from the
discovery URL, every other install Nookara lists (polled), and Nookara's own gateway for DMs. Ember has slash commands and
dynamic UI (buttons, polls, forms) under messages."""
import asyncio
import contextlib
import json

import aiohttp

from .. import emojis
from .base import COMMANDS, Ctx, slash_arg
from .gateway import Connection, GatewayBot, origin_of

INSTALLS_URL = "https://nookara.cc/bonfire/bots/self/installs"
INSTALLS_EVERY = 60
STRING = 3


def slash_spec(names):
    out = []
    for name, desc in names:
        arg = slash_arg(name)
        opts = [{"type": STRING, "name": "text", "description": arg[0], "required": arg[1]}] if arg else []
        out.append({"name": name, "type": 1, "description": desc[:100], "options": opts})
    return out


class EmberBot(GatewayBot):
    platform = "ember"

    def __init__(self, row, store, router):
        super().__init__(row, store, router)
        e = self.config.get("ember") or {}
        self.primary_url = e.get("discovery_url") or "https://chat.nookara.cc/bot/discovery"
        self.dms_url = e.get("dms_discovery_url") or ""
        self.multi = bool(e.get("multi_instance", True))
        self.runs = {}
        self._gateways = {}  # discovery url -> the gateway it really names (hosts that redirect share one)
        self._emojis_synced = False

    def _connect(self, key, discovery, dm_only=False):
        label = (origin_of(discovery) or discovery).split("://")[-1]
        conn = Connection(self, discovery, label, dm_only=dm_only)
        self.conns[key] = conn
        self.runs[key] = self.spawn(conn.run())
        self.log.info("connecting to %s%s", label, " (DMs)" if dm_only else "")

    async def owner_dm_conn(self):
        return self.conns.get("dms") or self.conns.get("primary")

    async def start(self):
        self._connect("primary", self.primary_url)
        if self.dms_url:
            self._connect("dms", self.dms_url, dm_only=True)
        if self.multi:
            await self._watch_installs()
        else:
            await asyncio.Event().wait()

    async def _gateway_of(self, s, discovery):
        """the gateway a discovery URL ends up at. Ember hosts like e-<server>.nookara.cc redirect to chat.nookara.cc, and
        one connection there already gets every server on it: a second would hear every message twice."""
        if discovery not in self._gateways:
            async with s.get(discovery) as r:
                r.raise_for_status()
                d = await r.json(content_type=None)
            ep = d.get("endpoints") or d
            self._gateways[discovery] = (ep.get("gateway") or str(r.url)).rstrip("/")
        return self._gateways[discovery]

    async def _watch_installs(self):
        primary = origin_of(self.primary_url)
        headers = {"Authorization": f"Bot {self.row['token']}", "User-Agent": "Sibyl/2.0"}
        async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as s:
            while True:
                try:
                    async with s.get(INSTALLS_URL) as r:
                        data = await r.json(content_type=None) if r.status == 200 else {}
                    wanted = []
                    seen = {await self._gateway_of(s, self.primary_url)}
                    for i in data.get("instances") or []:
                        o = origin_of((i or {}).get("origin") or (i or {}).get("url") or "")
                        if not o or o == primary or o in wanted:
                            continue
                        try:
                            gw = await self._gateway_of(s, o + "/bot/discovery")
                        except Exception as e:  # noqa: BLE001
                            if o in self.conns:
                                wanted.append(o)  # can't check right now: keep what's running
                            self.log.debug("discovery for %s failed: %s", o, e)
                            continue
                        if gw not in seen:
                            seen.add(gw)
                            wanted.append(o)
                    for o in wanted:
                        if o not in self.conns or self.runs[o].done():
                            self._connect(o, o + "/bot/discovery")
                    for o in [k for k in self.conns if k not in ("primary", "dms") and k not in wanted]:
                        self.conns[o].stopping = True
                        self.runs.pop(o).cancel()
                        del self.conns[o]
                        self.log.info("no longer installed on %s", o)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    self.log.warning("couldn't read the install list: %s", e)
                await asyncio.sleep(INSTALLS_EVERY)

    def on_ready(self, conn):
        super().on_ready(conn)
        if not conn.dm_only:
            self.spawn(self._register(conn))
        elif not self._emojis_synced:  # Nookara's own API: its icons as the bot's personal emojis, once per start
            self._emojis_synced = True
            self.spawn(self.sync_emojis(conn))

    async def _register(self, conn):
        names = list(COMMANDS.items()) + [(n, f"{n} ({self.row['name']})") for n in self.command_names() if n not in COMMANDS]
        want = slash_spec(names)
        try:
            have = await conn.req("GET", "/applications/@me/commands")
            norm = lambda cs: sorted((c.get("name"), c.get("description"), json.dumps([(o.get("name"), o.get("description"), bool(o.get("required"))) for o in c.get("options") or []])) for c in cs or [])  # noqa: E731
            if norm(have) != norm(want):
                await conn.req("PUT", "/applications/@me/commands", json=want)
                self.log.info("[%s] registered %d slash commands", conn.label, len(want))
        except Exception as e:  # noqa: BLE001
            self.log.warning("[%s] registering slash commands failed: %s", conn.label, e)

    async def on_interaction(self, conn, i):
        if self.brain.ui and await self.brain.ui.press(conn.req, i):
            return
        if i.get("type") != 2:
            return
        d = i.get("data") or {}
        name = str(d.get("name") or "").lower()
        text = next((str(o.get("value")) for o in d.get("options") or [] if o.get("name") == "text"), "")
        member = i.get("member") or {}
        author = member.get("user") or i.get("user") or {}
        fake = {"author": author, "guild_id": i.get("guild_id"), "channel_id": i.get("channel_id"), "member": member}
        t = self._turn(conn, fake, text)
        t.owner_space = await self._owner_space(conn, t, author)
        state = {"n": 0}
        app = i.get("application_id") or "@me"

        async def answer(out, ephemeral=False):
            body = {"content": out[:4000], "allowed_mentions": {"parse": []}}
            if ephemeral:
                body["flags"] = 64
            if state["n"] == 0:  # the first answer must reach Ember within 3 s
                await conn.req("POST", f"/interactions/{i['id']}/{i['token']}/callback", json={"type": 4, "data": body})
            else:  # after that (or after "thinking..."), followups
                await conn.req("POST", f"/webhooks/{app}/{i['token']}", json=body)
            state["n"] += 1
        if name == "ask" or name in self.command_names() and name not in COMMANDS:  # slow ones: "thinking..." first
            await conn.req("POST", f"/interactions/{i['id']}/{i['token']}/callback", json={"type": 5})
            state["n"] = 1
        can = self.is_owner_author(conn, author) or await conn.can_manage(t.guild_id, author.get("id"), member)
        try:
            if not await self.command(Ctx(t, can, answer), name, text):
                await answer("i don't know that command (anymore)", ephemeral=True)
        except Exception as e:  # noqa: BLE001
            self.log.exception("slash command %s failed", name)
            with contextlib.suppress(Exception):
                await answer(f"something broke: {e}", ephemeral=True)

    # ---- status-line emojis. With Nookara's DMs connection (dms_discovery_url) the bot uploads its icons as its own
    # personal emojis there (Nookara's /applications/@me/emojis), and Ember shows a personal emoji in every server, DM and
    # Ember host, so one set ("ember") is used everywhere; servers need "Use external emojis" for them. Without it, the owner
    # adds the pictures to a server and posts them once, and the ids are learned per Ember host.
    def emoji_place(self, turn):
        if self.dms_url:
            return "ember"
        conn = (getattr(turn, "extra", None) or {}).get("conn")
        return f"ember:{conn.label}" if conn and not conn.dm_only else ""

    async def sync_emojis(self, conn):
        async def request(method, path, body):
            return await conn.req(method, path, **({} if body is None else {"json": body}))
        try:
            ids = await emojis.sync(request, "/applications/@me/emojis")
        except Exception as e:  # noqa: BLE001 - no icons then, the status lines still go out
            self.log.warning("couldn't set up the status-line emojis on %s: %s", conn.label, e)
            return
        if ids != self.emoji_ids("ember"):
            self.save_emojis("ember", ids)
        self.log.info("status-line emojis ready: %d of %d (personal emojis on %s)", len(ids), len(emojis.names()), conn.label)

    def emoji_help(self):
        if self.dms_url:
            return ("my icons are my own personal emojis on Nookara, so they work everywhere on Ember. a server just has to "
                    "give me the \"Use external emojis\" permission for me to show them.")
        return ("Ember bots can't upload emojis: add the PNGs from Sibyl's assets/emoji folder to a server on this Ember (keep their "
                "names), then post them all in one message. i pick up the ids from that. other servers need the "
                "\"Use external emojis\" permission for me to show them.")

    async def send_ui(self, turn, text, entry, ctx=None):
        conn = turn.extra["conn"]
        try:
            sent = await conn.send(turn.channel_id, text, ui=entry["ui"])
            self.brain.ui.sent(sent.get("id"), entry)
        except Exception as e:  # noqa: BLE001 - Ember refused a part: the words still go out
            self.log.warning("message with ui refused: %s", e)
            await conn.send(turn.channel_id, text)
