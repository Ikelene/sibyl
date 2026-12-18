"""A Nookara account that is a normal person, not a bot (ported from veloai, the old persona runner).

It signs in with the account's own token: Nookara's home socket makes it show online and brings its DMs, and every Ember server
the account has joined gets a user gateway (an instance ticket from Nookara, then the instance's /gateway). To everyone else it
is just someone in the chat: no BOT tag, no slash commands, it types, edits its own messages, reacts and posts GIF links.

Messages are signed with the account's Ember key when the token has Sign Messages and the `cryptography` package is installed;
without either they go out unsigned, which Ember takes too.
"""
import asyncio
import base64
import contextlib
import json
import os
import re
import time
import uuid
from urllib.parse import quote, urlencode, urlsplit

import aiohttp

from .. import files
from .base import BotBase, Ctx, NullTyping, turn_for

UA = "Mozilla/5.0 Ember"
MAX_IMAGE = 8_000_000


def origin_of(url):
    p = urlsplit(url.strip() if "://" in url else "https://" + url.strip())
    return f"{p.scheme.lower()}://{p.netloc.lower()}"


class APIError(Exception):
    def __init__(self, status, payload):
        self.status = status
        self.payload = payload if isinstance(payload, dict) else {"error": str(payload)[:200]}
        self.error = self.payload.get("error") or self.payload.get("message") or "api_error"
        super().__init__(f"{status} {self.error}")


async def _request(http, method, url, token, *, json_body=None, query=None, data=None):
    headers = {"Accept": "application/json", "User-Agent": UA}
    if token:
        headers["Authorization"] = "Bearer " + token
    if query:
        url += "?" + urlencode({k: v for k, v in query.items() if v is not None})
    async with http.request(method, url, json=json_body, data=data, headers=headers, allow_redirects=False,
                            timeout=aiohttp.ClientTimeout(total=30)) as r:
        text = await r.text()
        try:
            body = json.loads(text) if text else {}
        except ValueError:
            body = {"error": "bad_json", "text": text[:200]}
        if r.status >= 400:
            raise APIError(r.status, body)
        return body


class Home:
    """Nookara itself (REST with the account token). New Terms are accepted for the account, like a person clicking OK."""

    def __init__(self, http, base, token):
        self.http, self.base, self.token = http, base.rstrip("/"), token

    async def req(self, method, path, **kw):
        try:
            return await _request(self.http, method, self.base + path, self.token, **kw)
        except APIError as e:
            version = e.payload.get("latestTos") or e.payload.get("latest_tos")
            if not (e.status == 403 and e.error == "tos_required" and version):
                raise
            await _request(self.http, "POST", self.base + "/auth/accept-tos", self.token, json_body={"version": version})
            return await _request(self.http, method, self.base + path, self.token, **kw)


class Socket:
    """One websocket that reconnects until closed: Nookara's home socket or an Ember instance's user gateway."""

    def __init__(self, bot, url, hello, on_event, label, acks=("chat_ack", "chat_error")):
        self.bot, self.url, self.hello, self.on_event, self.label, self.acks = bot, url, hello, on_event, label, acks
        self.ws = None
        self.ready = asyncio.Event()
        self.pending = {}
        self.closing = False
        self.fatal = ""
        self.close_code = None

    async def run(self, on_close=None):
        backoff = 1
        while not self.closing:
            self.close_code = None
            try:
                async with self.bot.http.ws_connect(self.url, heartbeat=None, max_msg_size=8 << 20, headers={"User-Agent": UA}) as ws:
                    self.ws = ws
                    await ws.send_json(self.hello())
                    pinger = asyncio.create_task(self._ping(ws))
                    try:
                        async for msg in ws:
                            if msg.type != aiohttp.WSMsgType.TEXT:
                                continue
                            try:
                                frame = json.loads(msg.data)
                            except ValueError:
                                continue
                            kind = frame.get("type")
                            if kind == "auth_success":
                                await ws.send_json({"type": "chat_hello"})
                                if self.acks[0] == "im_ack":  # the home socket is ready once signed in
                                    backoff = 1
                                    self.ready.set()
                                continue
                            if kind == "chat_ready":
                                backoff = 1
                                self.ready.set()
                            if kind in ("auth_error", "auth_failed"):
                                self.fatal = frame.get("error") or "auth_error"
                                self.closing = True
                            fut = self.pending.get(frame.get("nonce"))
                            if fut and not fut.done() and kind in self.acks:
                                fut.set_result(frame)
                                continue
                            try:
                                await self.on_event(frame)
                            except Exception:  # noqa: BLE001 - one bad event never drops the socket
                                self.bot.log.exception("[%s] handling %s failed", self.label, kind)
                    finally:
                        pinger.cancel()
                    self.close_code = ws.close_code
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.bot.log.warning("[%s] socket dropped: %s", self.label, e)
            self.ws = None
            self.ready.clear()
            if self.closing:
                break
            if on_close and not await on_close(self.close_code):
                break
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)

    @staticmethod
    async def _ping(ws):
        while True:
            await asyncio.sleep(25)
            await ws.send_json({"type": "ping"})

    async def send(self, frame):
        if self.ws is None or not self.ready.is_set():
            raise ConnectionError(f"{self.label} not ready")
        await self.ws.send_json(frame)

    async def ask(self, frame):
        """send a frame with a nonce and wait for its ack"""
        nonce = uuid.uuid4().hex
        fut = asyncio.get_running_loop().create_future()
        self.pending[nonce] = fut
        try:
            await self.send(dict(frame, nonce=nonce))
            res = await asyncio.wait_for(fut, 20)
        finally:
            self.pending.pop(nonce, None)
        if res.get("type") == self.acks[1]:
            raise APIError(400, res)
        return res.get("message") or {}

    async def close(self):
        self.closing = True
        if self.ws is not None:
            with contextlib.suppress(Exception):
                await self.ws.close()


class Signer:
    """Ember message signing (protocol §8) with the account's Ed25519 key from Nookara. The key only lives in memory."""

    def __init__(self, key, iss):
        from cryptography.hazmat.primitives.serialization import load_der_private_key
        raw = key["private_key"]
        self.kid, self.iss = key["kid"], iss
        self._key = load_der_private_key(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), password=None)

    @staticmethod
    def _canon(v):
        if v is None:
            return "null"
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (int, float)):
            return str(int(v))
        if isinstance(v, str):
            return json.dumps(v, ensure_ascii=False)
        if isinstance(v, (list, tuple)):
            return "[" + ",".join(Signer._canon(x) for x in v) + "]"
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + Signer._canon(v[k]) for k in sorted(v)) + "}"

    def sign(self, *, instance, community, channel, author, body, reply_to=None, edit_of=None, attachments=()):
        ts = int(time.time() * 1000)
        nonce = base64.urlsafe_b64encode(os.urandom(16)).rstrip(b"=").decode()
        payload = {"v": 1, "iss": self.iss, "instance": instance, "community": community, "channel": channel, "author": str(author),
                   "ts": ts, "nonce": nonce, "body": str(body).replace("\r\n", "\n"), "attachments": [str(a) for a in attachments],
                   "reply_to": None if reply_to is None else str(reply_to), "edit_of": None if edit_of is None else str(edit_of)}
        sig = self._key.sign(("bonfire-msg-v1\n" + self._canon(payload)).encode())
        return {"kid": self.kid, "sig": base64.urlsafe_b64encode(sig).rstrip(b"=").decode(), "ts": ts, "nonce": nonce}


class Instance:
    """one Ember instance the account has joined: its session, servers and user gateway"""

    def __init__(self, bot, origin):
        self.bot, self.origin = bot, origin
        self.name = urlsplit(origin).netloc
        self.session = ""
        self.user = {}
        self.servers = {}   # sid -> server with its channels
        self.gw = None
        self.task = None

    async def req(self, method, path, **kw):
        return await _request(self.bot.http, method, self.origin + path, self.session, **kw)

    async def login(self):
        ticket = (await self.bot.home.req("POST", "/bonfire/instance-token", json_body={"instance": self.origin}))["token"]
        self.session = ""
        res = await self.req("POST", "/api/v1/auth/velora", json_body={"token": ticket})
        self.session, self.user = res["session"], res.get("user") or {}

    async def refresh(self):
        out = {}
        for s in (await self.req("GET", "/api/v1/servers")).get("servers") or []:
            try:
                full = await self.req("GET", f"/api/v1/servers/{quote(s['sid'], safe='')}")
                out[s["sid"]] = {**s, **(full.get("server") or {}), "channels": full.get("channels") or []}
            except APIError:
                out[s["sid"]] = s
        self.servers = out

    def server_of(self, cid):
        for sid, s in self.servers.items():
            if any(c.get("cid") == cid for c in s.get("channels") or []):
                return sid, s
        return "", {}

    async def start(self):
        await self.login()
        await self.refresh()
        url = ("wss" if self.origin.startswith("https") else "ws") + self.origin[self.origin.index(":"):] + "/gateway"
        self.gw = Socket(self.bot, url, lambda: {"type": "auth", "session": self.session}, self.on_event, self.name)
        self.task = asyncio.create_task(self.gw.run(self.on_close))

    async def on_close(self, code):
        if code == 4001:  # session ran out: a fresh ticket, then go again
            try:
                await self.login()
            except Exception as e:  # noqa: BLE001
                self.bot.log.warning("[%s] couldn't sign in again: %s", self.name, e)
                return False
        return code != 4003  # 4003 = banned from this instance

    async def on_event(self, frame):
        kind = frame.get("type")
        if kind == "chat_message":
            await self.bot.on_channel_message(self, frame.get("message") or {})
        elif kind in ("chat_server_added", "chat_channels_update", "chat_server_update", "chat_server_removed"):
            with contextlib.suppress(Exception):
                await self.refresh()

    async def stop(self):
        if self.gw:
            await self.gw.close()
        if self.task:
            self.task.cancel()


class _Typing:
    def __init__(self, bot, turn):
        self.bot, self.turn, self.task = bot, turn, None

    async def _keep(self):
        while True:
            await self.bot.set_typing(self.turn, True)
            await asyncio.sleep(4)

    async def __aenter__(self):
        self.task = asyncio.create_task(self._keep())
        return self

    async def __aexit__(self, *exc):
        self.task.cancel()
        with contextlib.suppress(Exception):
            await self.bot.set_typing(self.turn, False)
        return False


class NookaraBot(BotBase):
    platform = "nookara"

    def __init__(self, row, store, router):
        super().__init__(row, store, router)
        n = self.config.get("nookara") or {}
        self.base = (n.get("url") or "https://nookara.cc").rstrip("/")
        self.mobile = bool(n.get("mobile"))
        self.extra = [o.strip() for o in str(n.get("instances") or "").split(",") if o.strip()]
        self.http = None
        self.home = None
        self.sock = None
        self.signer = None
        self.instances = {}
        self.tasks = set()

    def spawn(self, coro):
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    # ---- signing in ----
    async def start(self):
        self.http = aiohttp.ClientSession()
        self.home = Home(self.http, self.base, self.row["token"])
        me = await self.home.req("GET", "/account/me")
        acct = me.get("account") or {}
        self.user_id, self.user_name = str(acct.get("id") or ""), acct.get("username") or self.row["name"]
        url = self.base.replace("https://", "wss://").replace("http://", "ws://") + "/"
        client = {"platform": "Android", "device": "Phone"} if self.mobile else {"platform": "Windows", "version": "ember"}
        self.sock = Socket(self, url, lambda: {"type": "auth_token", "token": self.row["token"], "mobile": self.mobile, "client": client},
                           self.on_home, "nookara", acks=("im_ack", "im_error"))
        self.spawn(self.sock.run())
        try:
            await asyncio.wait_for(self.sock.ready.wait(), 25)
        except asyncio.TimeoutError:
            raise RuntimeError(f"Nookara's socket didn't sign in ({self.sock.fatal or 'no answer'})") from None
        try:
            self.signer = Signer(await self.home.req("GET", "/bonfire/signing-key"), origin_of(self.base))
        except ImportError:
            self.log.info("messages go out unsigned: install the cryptography package to sign them")
        except APIError as e:
            self.log.info("messages go out unsigned: the token can't sign (%s)", e.error)
        origins = []
        with contextlib.suppress(APIError):
            listed = (await self.home.req("GET", "/bonfire/instances")).get("instances") or []
            origins = [i["url"] if isinstance(i, dict) else i for i in listed]
        for o in dict.fromkeys(origin_of(o) for o in origins + self.extra if o):
            inst = Instance(self, o)
            try:
                await inst.start()
                self.instances[o] = inst
            except Exception as e:  # noqa: BLE001 - a dead instance in the saved list is normal
                self.log.info("couldn't open %s: %s", o, e)
        self.status, self.error = "online", ""
        self.log.info("signed in as %s (%d Ember instances%s)", self.user_name, len(self.instances), ", signing" if self.signer else "")
        await asyncio.Event().wait()

    async def stop(self):
        await super().stop()
        for inst in self.instances.values():
            await inst.stop()
        if self.sock:
            await self.sock.close()
        for t in list(self.tasks):
            t.cancel()
        if self.http:
            await self.http.close()

    # ---- who's who ----
    def wake_turn(self, scope, author_id, author_name, **kw):
        """a scheduled task's chat: a DM by its peer, a server channel through the instance it's on"""
        t = super().wake_turn(scope, author_id, author_name, **kw)
        if t.extra:
            return t
        if kw.get("is_dm"):
            t.extra = {"dm": kw.get("channel_id") or author_id}
            return t
        name = str(scope).split(":")[1] if str(scope).count(":") >= 3 else ""
        inst = next((i for i in self.instances.values() if i.name == name), None)
        if inst is None:
            return None
        t.extra = {"inst": inst, "sid": kw.get("guild_id") or "", "data": {}}
        return t

    def is_owner_name(self, username):
        name = str(self.config.get("owner_username") or "").lower().strip()
        un = str(username or "").lower()
        return bool(name) and (un == name or un == f"{name}@nookara.cc")

    def _turn(self, scope, text, username, display, **kw):
        t = turn_for(self, scope, text, username, display or username, **kw)
        if self.is_owner_name(username):
            t.author_id = str(self.row.get("owner_id"))
        return t

    # ---- incoming ----
    async def on_home(self, frame):
        if frame.get("type") != "im_received":
            return
        m = frame.get("message") or {}
        peer = m.get("from") or ""
        if not peer or peer == "System" or peer.lower() == self.user_name.lower():
            return
        if m.get("encrypted") or str(m.get("body") or "").startswith("[Encrypted message"):
            return  # a sealed DM: it has no keys to open it
        text = str(m.get("body") or "").strip()
        t = self._turn(f"nookara:dm:{peer.lower()}", text or "(no words)", peer, m.get("from_display") or peer, is_dm=True,
                       channel_id=peer, extra={"dm": peer, "data": m})
        t.owner_space = self.is_owner_name(peer)
        if not text:
            return
        self.spawn(self._handle(t, mentioned=False, replied=False, text=text))

    async def on_channel_message(self, inst, r):
        author = r.get("author") or {}
        me = str((inst.user or {}).get("id") or "")
        from_bot = bool(author.get("bot"))
        if author.get("webhook") or str(author.get("id")) == me:
            return
        if from_bot and (not self.hears_bots() or str(author.get("username") or "").lower() == self.user_name.lower()):
            return
        cid = str(r.get("channel") or "")
        sid, server = inst.server_of(cid)
        if not sid:
            with contextlib.suppress(Exception):
                await inst.refresh()
            sid, server = inst.server_of(cid)
        if not self.allowed_channel(cid):
            return
        text = str(r.get("body") or "").strip()
        username = author.get("username") or "someone"
        low = text.lower()
        mentioned = bool(me) and f"<@{me}>" in text or re.search(rf"(?<![\w]){re.escape('@' + self.user_name.lower())}(?![\w])", low) is not None
        replied = str(((r.get("reply") or {}).get("author") or {}).get("username") or "").lower() == self.user_name.lower()
        clean = re.sub(rf"<@{re.escape(me)}>", "", text).strip() if me else text
        t = self._turn(f"nookara:{inst.name}:{sid}:{cid}", clean or "(no words)", username, author.get("display_name") or username,
                       guild_id=sid, channel_id=cid, extra={"inst": inst, "sid": sid, "data": r})
        t.owner_space = self.is_owner_name(username)
        if from_bot:
            self.mark_bot(t)
        items = []
        for a in r.get("attachments") or []:
            if not a.get("url"):
                continue
            url = a["url"] if a["url"].startswith("http") else inst.origin + a["url"]

            async def fetch(limit, url=url):
                async with self.http.get(url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                    if resp.status != 200:
                        raise RuntimeError(f"HTTP {resp.status}")
                    return await resp.content.read(limit)
            mime = a.get("mime") or a.get("content_type") or ("image/png" if a.get("type") == "image" else "")
            name = a.get("name") or a.get("filename") or url.rsplit("/", 1)[-1].split("?")[0] or "file"
            items.append(files.Attachment(name, mime, int(a.get("size") or 0), fetch))
        await files.read(t, items, images=self.ai["features"].get("images"))
        if not text and not t.images and not t.extra.get("files"):
            return
        self.spawn(self._handle(t, mentioned, replied, text))

    async def _handle(self, t, mentioned, replied, text):
        parsed = self.parse_prefix(text) if t.is_owner else None
        if parsed:  # the owner's own commands (s!reset...); nobody else gets any, so it never acts like a bot
            async def answer(out, ephemeral=False):
                await self.send_text(t, out)
            if await self.command(Ctx(t, True, answer), parsed[0], parsed[1]):
                return
        decision = await self.gate(t, mentioned or t.is_dm, replied, self.named(text))
        if decision:
            await self.answer_turn(t, decision=decision)

    # ---- outgoing ----
    def typing(self, turn):
        return _Typing(self, turn) if turn.extra else NullTyping()

    async def set_typing(self, turn, on):
        with contextlib.suppress(Exception):
            if turn.is_dm:
                await self.sock.send({"type": "dm_typing", "to": turn.extra["dm"], "typing": on})
            else:
                await turn.extra["inst"].gw.send({"type": "chat_typing", "channel": turn.channel_id, "typing": on})

    def _sign(self, turn, text, edit_of=None, attachments=()):
        inst = turn.extra["inst"]
        vid = (inst.user or {}).get("velora_id")
        if not self.signer or not vid:
            return None
        return self.signer.sign(instance=inst.origin, community=turn.extra["sid"], channel=turn.channel_id, author=vid, body=text,
                                edit_of=edit_of, attachments=attachments)

    async def send_text(self, turn, text, attachments=None):
        text = text[:4000]
        if turn.is_dm:
            peer = turn.extra["dm"]
            try:
                m = await self.sock.ask({"type": "im_send", "to": peer, "message": text, "unencrypted": True})
            except (ConnectionError, asyncio.TimeoutError):
                m = (await self.home.req("POST", "/im/send", json_body={"to": peer, "message": text, "unencrypted": True})).get("message") or {}
            return {"dm": True, "id": str(m.get("id") or "")}
        inst = turn.extra["inst"]
        refs = [a.get("sha256") for a in attachments or [] if a.get("sha256")]
        sig = self._sign(turn, text, attachments=refs)
        frame = {"type": "chat_send", "channel": turn.channel_id, "message": text}
        if attachments:
            frame["attachments"] = attachments
        if sig:
            frame["signature"] = sig
        try:
            m = await inst.gw.ask(frame)
        except (ConnectionError, asyncio.TimeoutError):  # the gateway is reconnecting: REST
            body = {"message": text, "attachments": attachments or []}
            if sig:
                body["signature"] = sig
            res = await inst.req("POST", f"/api/v1/channels/{quote(turn.channel_id, safe='')}/messages", json_body=body)
            m = (res or {}).get("message", res) or {}
        return {"dm": False, "id": str(m.get("id") or "")}

    async def edit_text(self, turn, handle, text):
        mid = (handle or {}).get("id")
        if not mid:
            return await self.send_text(turn, text)
        text = text[:4000]
        if handle.get("dm"):
            await self.home.req("PATCH", f"/im/{quote(re.sub(r'^im', '', mid), safe='')}/edit", json_body={"message": text, "unencrypted": True})
            return
        body = {"message": text}
        sig = self._sign(turn, text, edit_of=mid)
        if sig:
            body["signature"] = sig
        await turn.extra["inst"].req("PATCH", f"/api/v1/messages/{quote(mid, safe='')}", json_body=body)

    async def add_reaction(self, turn, emoji):
        mid = str((turn.extra.get("data") or {}).get("id") or "")
        if not mid:
            return False
        if turn.is_dm:
            await self.home.req("PUT", f"/chat/dm/{quote(mid, safe='')}/reactions/{quote(emoji, safe='')}")
        else:
            await turn.extra["inst"].req("PUT", f"/api/v1/messages/{quote(mid, safe='')}/reactions/{quote(emoji, safe='')}")
        return True

    async def send_file(self, turn, name, data, mime):
        if turn.is_dm:
            raise RuntimeError("files in DMs aren't set up for a normal account")
        inst = turn.extra["inst"]
        form = aiohttp.FormData()
        form.add_field("file", data, filename=name, content_type=mime)
        up = await inst.req("POST", "/api/v1/media/upload", query={"sid": turn.extra["sid"], "cid": turn.channel_id}, data=form)
        await self.send_text(turn, "", attachments=[up])

    async def dm_owner(self, text):
        name = str(self.config.get("owner_username") or "")
        if not name:
            raise RuntimeError("no owner username set")
        await self.home.req("POST", "/im/send", json_body={"to": name, "message": text[:4000], "unencrypted": True})


