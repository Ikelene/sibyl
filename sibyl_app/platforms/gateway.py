"""Ember and Fluxer both speak a Discord-style bot API: a discovery document names the REST API and the gateway, the gateway
is a websocket with HELLO / IDENTIFY / heartbeats / DISPATCH, and REST takes `Authorization: Bot <token>`.

Connection is one link to one server. EmberBot keeps one per Ember instance the bot is installed on (plus Nookara's DM
gateway); FluxerBot has a single one."""
import asyncio
import base64
import contextlib
import json
import os
import re
from urllib.parse import quote, urlsplit

import aiohttp

from .. import emojis, files, plugins
from ..brain import strip_mention
from .base import BotBase, Ctx, NullTyping, turn_for

# The owner's home-homeserver domain. Her federated handle (owner_username@OWNER_DOMAIN, e.g. ikelene@nookara.cc) carries this
# domain only when the account genuinely comes from her homeserver, so it identifies her on ANY homeserver she visits federated.
OWNER_DOMAIN = os.environ.get("SIBYL_OWNER_DOMAIN", "nookara.cc").strip().lower()

MAX_IMAGE = 8_000_000
PERM_ADMINISTRATOR = 1 << 3
PERM_MANAGE_GUILD = 1 << 5


def origin_of(url):
    p = urlsplit(str(url or "").strip())
    return f"{p.scheme}://{p.netloc.lower()}" if p.scheme in ("http", "https") and p.netloc else ""


class HTTPError(RuntimeError):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status = status


class Connection:
    def __init__(self, bot, discovery_url, label, dm_only=False):
        self.bot = bot
        self.discovery_url = discovery_url
        self.label = label           # host name, used in scopes and logs
        self.dm_only = dm_only
        self.session = None
        self.api = ""
        self.gateway = ""
        self.ws = None
        self.user = {}
        self.ready = asyncio.Event()
        self.stopping = False
        self.guilds = {}
        self.log = bot.log
        self.intents = 0             # Ember has none; Fluxer follows Discord's, so it sets them (fluxer.py)

    async def discover(self):
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(headers={"Authorization": f"Bot {self.bot.row['token']}", "User-Agent": "Sibyl/2.0"},
                                                 timeout=aiohttp.ClientTimeout(total=30))
        async with self.session.get(self.discovery_url) as r:
            r.raise_for_status()
            d = await r.json(content_type=None)
        ep = d.get("endpoints") or d
        self.api = (ep.get("api_public") or ep.get("api") or ep.get("api_client") or "").rstrip("/")
        self.gateway = ep.get("gateway") or ""
        if not (self.api and self.gateway):
            raise RuntimeError(f"discovery at {self.discovery_url} names no api/gateway")

    async def req(self, method, path, **kw):
        url = path if path.startswith("http") else self.api + path
        for attempt in range(3):
            async with self.session.request(method, url, **kw) as r:
                body = await r.text()
                if r.status == 429 and attempt < 2:  # rate limited: wait what it asks (a few seconds at most) and go again
                    try:
                        wait = float(json.loads(body).get("retry_after") or 1)
                    except (ValueError, AttributeError):
                        wait = 1.0
                    await asyncio.sleep(min(max(wait, 0.2), 5))
                    continue
                if r.status >= 400:
                    raise HTTPError(r.status, body)
                return json.loads(body) if body else {}

    async def send(self, channel_id, content, ui=None):
        payload = {"content": content[:4000], "allowed_mentions": {"parse": []}}
        if ui:
            payload["ui"] = ui
        return await self.req("POST", f"/channels/{channel_id}/messages", json=payload)

    async def send_file(self, channel_id, name, data, mime):
        """multipart upload, the Discord way: the message as payload_json and the file as files[0]"""
        form = aiohttp.FormData()
        form.add_field("payload_json", json.dumps({"content": "", "allowed_mentions": {"parse": []}}), content_type="application/json")
        form.add_field("files[0]", data, filename=name, content_type=mime)
        return await self.req("POST", f"/channels/{channel_id}/messages", data=form)

    async def typing(self, channel_id):
        with contextlib.suppress(Exception):
            await self.req("POST", f"/channels/{channel_id}/typing")

    async def guild(self, guild_id):
        hit = self.guilds.get(guild_id)
        loop = asyncio.get_running_loop()
        if hit and loop.time() - hit["at"] < 60:
            return hit
        g = await self.req("GET", f"/guilds/{guild_id}")
        roles = g.get("roles") or await self.req("GET", f"/guilds/{guild_id}/roles")
        hit = {"at": loop.time(), "owner_id": str(g.get("owner_id") or ""), "roles": {str(r["id"]): int(r.get("permissions") or 0) for r in roles}}
        self.guilds[guild_id] = hit
        return hit

    async def can_manage(self, guild_id, author_id, member):
        if not guild_id:
            return True
        try:
            g = await self.guild(guild_id)
            if g["owner_id"] == str(author_id):
                return True
            role_ids = (member or {}).get("roles")
            if role_ids is None:
                role_ids = (await self.req("GET", f"/guilds/{guild_id}/members/{author_id}")).get("roles") or []
            perms = g["roles"].get(str(guild_id), 0)
            for rid in role_ids:
                perms |= g["roles"].get(str(rid), 0)
            return bool(perms & (PERM_ADMINISTRATOR | PERM_MANAGE_GUILD))
        except Exception:  # noqa: BLE001
            return False

    async def loop(self):
        url = self.gateway.rstrip("/") + ("&" if "?" in self.gateway else "?") + "v=1&encoding=json"
        async with self.session.ws_connect(url, max_msg_size=8 * 1024 * 1024, heartbeat=None) as ws:
            hello = await ws.receive_json()
            if hello.get("op") != 10:
                raise RuntimeError(f"unexpected hello: {hello}")
            interval = hello["d"]["heartbeat_interval"] / 1000
            await ws.send_json({"op": 2, "d": {"token": self.bot.row["token"], "intents": self.intents,
                                               "properties": {"os": "linux", "browser": "Sibyl", "device": "Sibyl"}}})

            async def beat():
                while True:
                    await asyncio.sleep(interval)
                    await ws.send_json({"op": 1, "d": None})
            hb = asyncio.create_task(beat())
            try:
                while True:
                    # a socket can die without closing (the server or the network between dropped it): then nothing comes
                    # in, not even heartbeat acks, and it would wait forever. Silence past two beats = dead, so reconnect.
                    try:
                        msg = await asyncio.wait_for(ws.receive(), interval * 2 + 15)
                    except asyncio.TimeoutError:
                        self.log.warning("[%s] gateway went silent; reconnecting", self.label)
                        break
                    if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING):
                        break
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        if msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            break
                        continue
                    ev = json.loads(msg.data)
                    op = ev.get("op")
                    if op == 0:
                        await self.dispatch(ev.get("t"), ev.get("d") or {}, ws)
                    elif op == 7:
                        self.log.info("[%s] gateway asked for a reconnect", self.label)
                        break
                    elif op == 9:
                        raise RuntimeError("invalid session (is the token right?)")
            finally:
                self.ws = None
                self.bot.on_gateway_down(self)
                hb.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await hb

    async def dispatch(self, name, d, ws):
        if name == "READY":
            self.user = d.get("user") or d.get("self_user") or {}
            self.ws = ws
            self.ready.set()
            self.bot.on_ready(self)
        elif name == "MESSAGE_CREATE" and self.user:
            self.bot.spawn(self.bot.on_gateway_message(self, d))
        elif name == "INTERACTION_CREATE" and self.user:
            self.bot.spawn(self.bot.on_interaction(self, d))
        if name not in ("READY", "MESSAGE_CREATE", "INTERACTION_CREATE"):
            self.bot.on_dispatch(self, name, d)  # (voice states, servers, channels: Ember voice)

    async def run(self):
        delay = 5
        try:
            while not self.stopping:
                try:
                    await self.discover()
                    self.ready.clear()
                    await self.loop()
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    self.log.warning("[%s] gateway dropped: %s; retrying in %ss", self.label, e, delay)
                    self.bot.error = f"{self.label}: {str(e)[:200]}"
                    if not any(c.ready.is_set() for c in self.bot.conns.values()):
                        self.bot.status = "error"
                if self.ready.is_set():
                    delay = 5
                await asyncio.sleep(delay)
                delay = min(delay * 2, 120)
        finally:
            if self.session:
                await self.session.close()


class _Typing:
    def __init__(self, conn, channel_id):
        self.conn, self.channel_id, self.task = conn, channel_id, None

    async def _keep(self):
        while True:
            await self.conn.typing(self.channel_id)
            await asyncio.sleep(8)

    async def __aenter__(self):
        self.task = asyncio.create_task(self._keep())
        return self

    async def __aexit__(self, *exc):
        self.task.cancel()
        return False


class GatewayBot(BotBase):
    """the message handling Ember and Fluxer share"""

    def __init__(self, row, store, router):
        super().__init__(row, store, router)
        self.conns = {}
        self.tasks = set()

    def spawn(self, coro):
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    def on_dispatch(self, conn, name, d):
        """every gateway event besides READY, messages and interactions"""

    def on_gateway_down(self, conn):
        """a connection's websocket closed (it reconnects by itself)"""

    def on_ready(self, conn):
        self.autonomy.ensure_idle()  # (the half-minute loop: scheduled tasks and free will run from it, even before anyone writes)
        self.user_id = str(conn.user.get("id") or "")
        self.user_name = conn.user.get("username") or self.row["name"]
        self.status, self.error = "online", ""
        self.log.info("[%s] ready as %s (%s)", conn.label, self.user_name, self.user_id)

    def is_owner_author(self, conn, author):
        """the owner ID, or (on Ember, where every instance has its own user ids) the owner's username, or her federated handle
        (owner_username@home-domain, e.g. ikelene@nookara.cc), which the @domain makes trustworthy on any homeserver she visits"""
        if str(author.get("id")) == str(self.row.get("owner_id") or ""):
            return True
        name = str(self.config.get("owner_username") or "").lower().strip()
        if not name:
            return False
        un = str(author.get("username") or "").lower()
        return un == name or (bool(OWNER_DOMAIN) and un == f"{name}@{OWNER_DOMAIN}")

    def wake_turn(self, scope, author_id, author_name, **kw):
        """scope = '<platform>:<host>:<guild or dm>:<channel>': the connection to that host, if it's up"""
        parts = str(scope).split(":")
        if len(parts) < 4:
            return None
        label = parts[1]
        conn = next((c for c in self.conns.values() if c.label == label and c.ready.is_set()), None)
        if conn is None:
            return None
        t = turn_for(self, scope, "", author_id, author_name, **kw)
        t.extra = {"conn": conn, "data": {}}
        return t

    def _turn(self, conn, d, text):
        author = d.get("author") or {}
        guild = str(d.get("guild_id") or "")
        is_dm = not guild
        scope = f"{self.platform}:{conn.label}:{guild or 'dm'}:{d.get('channel_id')}"
        name = author.get("global_name") or author.get("display_name") or author.get("username") or "someone"
        t = turn_for(self, scope, text, author.get("id"), name, guild_id=guild, channel_id=str(d.get("channel_id")), is_dm=is_dm,
                     extra={"conn": conn, "data": d})
        if self.is_owner_author(conn, author):
            t.author_id = str(self.row.get("owner_id"))  # (the owner is the owner on every instance)
        return t

    async def _owner_space(self, conn, t, author):
        if t.is_dm:
            return self.is_owner_author(conn, author)
        try:
            g = await conn.guild(t.guild_id)
            return g["owner_id"] == str(self.row.get("owner_id") or "") or (g["owner_id"] == str(author.get("id")) and self.is_owner_author(conn, author))
        except Exception:  # noqa: BLE001
            return False

    async def on_gateway_message(self, conn, d):
        author = d.get("author") or {}
        from_bot = bool(author.get("bot"))
        if str(author.get("id")) == str(conn.user.get("id")) or author.get("webhook"):
            return
        if from_bot and (not self.hears_bots() or str(author.get("username") or "").lower() == str(conn.user.get("username") or "").lower()):
            return
        if conn.dm_only and d.get("guild_id"):
            return
        if d.get("guild_id") and not self.allowed_channel(d.get("channel_id")):
            return
        text = d.get("content") or ""
        if not from_bot and self.is_owner_author(conn, author) and emojis.TOKEN.search(text):
            self.learn_emojis(self._turn(conn, d, text), text)
        parsed = None if from_bot else self.parse_prefix(text)
        if parsed:
            name, args = parsed
            t = self._turn(conn, d, args)
            t.owner_space = await self._owner_space(conn, t, author)
            can = self.is_owner_author(conn, author) or await conn.can_manage(t.guild_id, author.get("id"), d.get("member"))

            async def answer(out, ephemeral=False):
                await conn.send(d["channel_id"], out)
            if await self.command(Ctx(t, can, answer), name, args):
                return
        me = str(conn.user.get("id"))
        mentioned = any(str(m.get("id")) == me for m in d.get("mentions") or []) or f"<@{me}>" in text
        ref = d.get("referenced_message") or {}
        replied = str((ref.get("author") or {}).get("id")) == me
        t = self._turn(conn, d, strip_mention(text, me) or "(no words)")
        if from_bot:
            self.mark_bot(t)
        decision = await self.gate(t, mentioned, replied, self.named(text))
        if not decision:
            return
        t.owner_space = await self._owner_space(conn, t, author)
        await files.read(t, self.attachments_of(conn, d), images=self.ai["features"].get("images"))
        await self.answer_turn(t, decision=decision)

    @staticmethod
    def attachments_of(conn, d):
        """a message's files, and those of the message it replies to"""
        def wrap(a, replied=False):
            async def fetch(limit, url=a.get("url")):
                async with conn.session.get(url) as r:
                    if r.status != 200:
                        raise RuntimeError(f"HTTP {r.status}")
                    return await r.content.read(limit)
            return files.Attachment(a.get("filename") or a.get("name") or "file", a.get("content_type") or "", int(a.get("size") or 0),
                                    fetch, replied)
        out = [wrap(a) for a in d.get("attachments") or [] if a.get("url")]
        out += [wrap(a, True) for a in (d.get("referenced_message") or {}).get("attachments") or [] if a.get("url")]
        return out

    async def on_interaction(self, conn, i):
        pass

    # ---- status-line emojis ----
    def learn_emojis(self, turn, text):
        """the owner wrote some of Sibyl's emojis (<:sibyl_search:id>...): remember their ids for this place"""
        place = self.emoji_place(turn)
        found = emojis.learn(text)
        if place and found:
            ids = dict(self.emoji_ids(place), **found)
            if ids != self.emoji_ids(place):
                self.save_emojis(place, ids)
                self.log.info("learned %d status-line emojis for %s (%d of %d now)", len(found), place, len(ids), len(emojis.names()))
            self.no_emoji.discard(self._refused_key(place, turn))
        return found

    async def command(self, ctx, name, args):
        if name == "emojis" and name not in plugins.commands(self.plugins):
            await ctx.answer(self.emoji_report(ctx.turn), ephemeral=True)
            return True
        return await super().command(ctx, name, args)

    def emoji_report(self, turn):
        place = self.emoji_place(turn)
        if not place:
            return "no status-line emojis here"
        ids = self.emoji_ids(place)
        have = " ".join(emojis.fmt(n, ids[n]) for n in emojis.names() if n in ids)
        missing = [n for n in emojis.names() if n not in ids]
        out = f"status-line emojis here: {len(ids)} of {len(emojis.names())} {have}".rstrip()
        if missing:
            out += "\nmissing: " + ", ".join(f"`{n}`" for n in missing) + "\n" + self.emoji_help()
        return out

    def emoji_help(self):
        return ""

    def typing(self, turn):
        conn = turn.extra.get("conn")
        return _Typing(conn, turn.channel_id) if conn else NullTyping()

    async def send_text(self, turn, text):
        return await turn.extra["conn"].send(turn.channel_id, text)

    async def send_file(self, turn, name, data, mime):
        await turn.extra["conn"].send_file(turn.channel_id, name, data, mime)

    async def add_reaction(self, turn, emoji):
        """PUT /channels/:c/messages/:m/reactions/:emoji/@me (Ember and Fluxer): the emoji URL-encoded, a custom one as :name: or name:id"""
        d, conn = turn.extra.get("data") or {}, turn.extra.get("conn")
        if not conn or not d.get("id"):
            return False
        custom = re.fullmatch(r"<a?:(\w+):(\d+)>", emoji)
        emoji = f"{custom.group(1)}:{custom.group(2)}" if custom else emoji
        await conn.req("PUT", f"/channels/{turn.channel_id}/messages/{d['id']}/reactions/{quote(emoji, safe='')}/@me")
        return True

    async def edit_text(self, turn, handle, text):
        mid = (handle or {}).get("id")
        if not mid:
            return await self.send_text(turn, text)
        await turn.extra["conn"].req("PATCH", f"/channels/{turn.channel_id}/messages/{mid}", json={"content": text[:4000]})

    async def owner_dm_conn(self):
        return next(iter(self.conns.values()), None)

    async def dm_owner(self, text):
        conn = await self.owner_dm_conn()
        if not conn or not conn.ready.is_set():
            raise RuntimeError("not connected")
        ch = await conn.req("POST", "/users/@me/channels", json={"recipient_id": str(self.row["owner_id"])})
        await conn.send(ch["id"], text)

    async def stop(self):
        await super().stop()
        for c in self.conns.values():
            c.stopping = True
        for t in list(self.tasks):
            t.cancel()
