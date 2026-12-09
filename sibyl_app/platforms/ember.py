"""Ember (Nookara's chat). One bot token works on every Ember instance the bot is installed on: the primary one from the
discovery URL, every other install Nookara lists (polled), and Nookara's own gateway for DMs. Ember has slash commands and
dynamic UI (buttons, polls, forms) under messages."""
import asyncio
import contextlib
import json
import random
import time

import aiohttp

from .. import autonomy, emojis, voice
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
        self.calls = {}  # connection label -> voice.Call (one call per connection, Ember's rule)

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
            call = self.call_for(conn)
            call.gateway_up({"id": f"b:{conn.user.get('id')}", "username": conn.user.get("username") or self.row["name"]})
            if not call.active:  # (after a restart Ember can still show it in the channel it was in)
                self.spawn(self._not_in_voice(conn))
        elif not self._emojis_synced:  # Nookara's own API: its icons as the bot's personal emojis, once per start
            self._emojis_synced = True
            self.spawn(self.sync_emojis(conn))

    # ---- voice channels ----
    def call_for(self, conn):
        call = self.calls.get(conn.label)
        if call is None:
            async def send_op(op, d, conn=conn):
                if conn.ws is None:
                    raise RuntimeError("not connected")
                await conn.ws.send_json({"op": op, "d": d})
            call = self.calls[conn.label] = voice.Call(conn.label, send_op, self.store.settings,
                                                       lambda: self.ai.get("name") or self.row["name"], self.on_spoken,
                                                       voice=lambda: self.ai.get("voice") or {})
            call.on_overheard = self.on_overheard
        return call

    async def force_leave(self, turn):
        conn = (turn.extra or {}).get("conn")
        calls = [c for c in self.calls.values() if c.active and (not turn.guild_id or c.guild == str(turn.guild_id))]
        if not calls and conn is not None and conn.ws is not None and not conn.dm_only:
            with contextlib.suppress(Exception):  # (a seat Ember still shows after a restart)
                await conn.ws.send_json({"op": 4, "d": {"channel_id": None}})
            return "i wasn't in a call, but i made sure i'm out"
        for c in calls:
            await c.leave()
        self.log.info("left voice: /leave from %s", turn.author_name)
        return "left the voice channel"

    async def _leave_soon(self, call):
        """leave once it has finished talking (its goodbye is usually queued right after the tag), 20 s at most"""
        await asyncio.sleep(2)
        for _ in range(40):
            if not call.busy_speaking():
                break
            await asyncio.sleep(0.5)
        if call.active:
            await call.leave()

    async def _not_in_voice(self, conn):
        await asyncio.sleep(2)
        if conn.ws is not None and not self.call_for(conn).active:
            with contextlib.suppress(Exception):
                await conn.ws.send_json({"op": 4, "d": {"channel_id": None}})

    async def voice_tick(self):
        """every half minute: a call where nobody has said anything for a while makes it think about leaving; much longer
        than that and it just goes"""
        cfg = autonomy.settings(self.ai)
        idle = float(cfg.get("vc_idle_minutes", 10)) * 60
        now = time.monotonic()
        for call in list(self.calls.values()):
            if not call.active or call.chiming:
                continue
            quiet = now - call.last_talk
            if quiet > idle * 3:
                self.log.info("[%s] nothing said in voice for %d min, leaving", call.label, quiet // 60)
                await call.leave()
            elif quiet > idle and now - call.idle_asked > idle and not call.busy_speaking():
                call.idle_asked = now
                t = self.wake_turn(call.text_scope, "", "(voice chat)", guild_id=call.guild, channel_id=call.text_channel)
                if t is None:
                    continue
                people = next((p for c, _, p, _ in call.states.busy(call.guild) if c == call.channel), [])
                hears = "you can hear them" if call.listening else "you can't hear people (no speech-to-text), only your own words count"
                t.text = (f"[voice idle] you're in the voice channel {call.states.channel_name(call.guild, call.channel)} with "
                          f"{', '.join(people) or 'nobody'}, and nothing has been said there for {int(quiet // 60)} min ({hears}). "
                          "stay, or leave by writing [voice: leave] (you can say a short goodbye on the line before it). "
                          "if you'd rather stay, write only [skip].")
                t.extra["voice"] = True
                t.extra["wake"] = "voice_idle"
                t.extra["history_text"] = "(the voice call had gone quiet)"
                await self.answer_turn(t, wake=True)

    def on_dispatch(self, conn, name, d):
        if not conn.dm_only:
            self.call_for(conn).on_dispatch(name, d)

    def on_gateway_down(self, conn):
        call = self.calls.get(conn.label)
        if call:
            call.gateway_down()

    def _call_of(self, turn):
        conn = (turn.extra or {}).get("conn")
        return self.calls.get(conn.label) if conn is not None and not conn.dm_only else None

    def voice_hangouts(self, turn):
        call = self._call_of(turn)
        if not call or not turn.guild_id:
            return []
        least = float(autonomy.settings(self.ai).get("vc_minutes", 5))
        return [(name, people, mins) for cid, name, people, mins in call.states.busy(turn.guild_id)
                if mins >= least and not call.here(turn.guild_id, cid)]

    def voice_prompt(self, turn):
        call = self._call_of(turn)
        if not call or not turn.guild_id:
            return ""
        busy = call.states.busy(turn.guild_id)
        chans = call.states.channels.get(str(turn.guild_id), {})
        if not chans:
            return ""
        if not voice.available(self.store.settings()):
            return "\n[VOICE]: this server has voice channels, but voice isn't installed for you here (so you can't join them).\n"
        rows = "\n".join(f"- {name}: {', '.join(people[:8])}{' +' + str(len(people) - 8) if len(people) > 8 else ''}"
                         f" (there {mins} min){' <- you are here' if call.here(turn.guild_id, cid) else ''}"
                         for cid, name, people, mins in busy) or "nobody is in voice right now"
        where = ""
        if call.active:
            here = call.here(turn.guild_id, call.channel)
            where = (f"you're in the voice channel {call.states.channel_name(call.guild, call.channel)}" +
                     (" in this server; what you write in this chat is read out there too" if here and str(call.text_channel) == str(turn.channel_id)
                      else " in this server" if here else " in another server") +
                     ((". you hear the call; people who say your name get an answer" +
                       (", and now and then you join in by yourself" if self.ai["features"].get("voice_chime", True) else ""))
                      if call.listening else "") + ". ")
        return ("\n[VOICE]: this server's voice channels: " + ", ".join(chans.values()) + ". who's in voice now:\n" + rows + "\n" + where +
                "[voice: join channel name] joins one (you talk there with your voice, and this chat is where you're linked to), "
                "[voice: say text] says something out loud there, [voice: leave] leaves (only the tag does it: saying you're leaving "
                "without it leaves you sitting there). leave when asked, or when the call has gone quiet and you'd rather go. join when people ask you to, or when a few people "
                "have been hanging out in voice a while and you'd like to be there; don't join empty channels.\n")

    async def voice_action(self, turn, value):
        call = self._call_of(turn)
        if not call or not turn.guild_id:
            return "voice channels only work in Ember servers"
        verb, _, rest = str(value or "").strip().partition(" ")
        verb, rest = verb.lower(), rest.strip()
        if verb in ("leave", "exit", "disconnect"):
            if not call.active:
                return "you weren't in a voice channel"
            self.spawn(self._leave_soon(call))  # (after whatever it says on its way out)
            return "leaving the voice channel"
        if verb in ("say", "speak"):
            if not call.active:
                return "you're not in a voice channel"
            return "said it out loud" if call.say(rest) else "nothing to say (or too much queued)"
        if verb in ("join", "go", "hop"):
            if not voice.available(self.store.settings()):
                return "voice isn't installed here (voice/node_modules is missing)"
            cid = call.states.find(turn.guild_id, rest or "")
            if not cid and not rest:  # just "join": the busiest channel
                busy = call.states.busy(turn.guild_id)
                cid = busy[0][0] if busy else None
            if not cid:
                return f"there's no voice channel called {rest or '(none given)'}"
            if call.here(turn.guild_id, cid):
                return "already there"
            try:
                await call.join(turn.guild_id, cid, turn.channel_id, turn.scope)
            except RuntimeError as e:
                raise RuntimeError(voice.error_text(e)) from None
            return f"joined {call.states.channel_name(turn.guild_id, cid)}"
        return "write it as [voice: join name], [voice: say text] or [voice: leave]"

    async def on_spoken(self, call, user, name, text):
        """someone in its voice channel talked to it: answered out loud, in the linked chat's conversation"""
        what = voice.spoken_intent(text, self.ai.get("name") or self.row["name"])
        if what == "stop":
            call.hush()
            return
        if what == "deaf":
            call.listen(False)
            call.say("okay, not listening")
            return
        if what == "leave":
            await call.leave()
            return
        if what == "name":
            call.say(random.choice(["yes?", "mm?", "what's up?"]))
            return
        t = self.wake_turn(call.text_scope, user, name, guild_id=call.guild, channel_id=call.text_channel)
        if t is None:
            return
        before = "\n".join(call.transcript().splitlines()[:-1][-8:])  # (the line itself is the message)
        t.text = f"(said out loud in voice, answer in one or two short spoken sentences) {text}" + \
            (f"\n(what was said in the call just before:\n{before})" if before else "")
        t.extra["voice"] = True
        self.log.info("[%s] %s in voice: %s", call.label, name, text[:100])
        await self.answer_turn(t)

    async def on_overheard(self, call):
        """people in its voice channel talking among themselves: now and then it may join in by itself. Cheap checks first
        (the switch, a cooldown, enough new talk, a chance from how chatty it is), then the model decides, [skip] mostly."""
        f, cfg = self.ai["features"], autonomy.settings(self.ai)
        if not f.get("voice_chime", True) or call.busy_speaking() or not call.text_scope:
            return
        now = time.monotonic()
        if now - call.last_chime < float(cfg.get("vc_chime_seconds", 45)) or call.since_chime < 3:
            return
        if random.random() >= min(1.0, 0.15 + cfg["chatty"] / 100 * 0.6):  # chatty 40 -> about 4 in 10 lulls
            return
        await asyncio.sleep(1.2)  # let whoever's talking finish their sentence
        if call.busy_speaking() or not call.active:
            return
        call.last_chime, call.since_chime = time.monotonic(), 0
        t = self.wake_turn(call.text_scope, "", "(voice chat)", guild_id=call.guild, channel_id=call.text_channel)
        if t is None:
            return
        name = self.ai.get("name") or self.row["name"]
        t.text = (f"[voice chat] you're in the voice channel {call.states.channel_name(call.guild, call.channel)}. nobody is talking to "
                  f"you right now; this is what people just said out loud (speech-to-text, so words can be wrong):\n{call.transcript()}\n"
                  f"you may join in, like a friend in the call would: a reaction, an answer to something nobody knew, a joke, a short "
                  f"comment. one or two short spoken sentences, no lists or links, don't say \"{name} here\" or that you were listening. "
                  "only if you actually have something worth saying; most of the time write only [skip].")
        t.extra["voice"] = True
        t.extra["wake"] = "voice_chime"
        t.extra["history_text"] = "(people were talking in voice)"
        await self.answer_turn(t, wake=True)
        if t.extra.get("woke_said"):
            self.log.info("[%s] joined in on the voice chat", call.label)

    async def deliver(self, turn, reply, ctx=None):
        call = self._call_of(turn)
        if turn.extra.get("voice") and call and call.active:  # spoken to: answered out loud only
            for m in reply.messages:
                call.say(m)
            return
        await super().deliver(turn, reply, ctx)
        for m in reply.messages:
            self.read_out(turn, m)
        if call and call.active and str(turn.guild_id) == str(call.guild) and not reply.skipped \
                and voice.spoken_intent(turn.text, self.ai.get("name") or self.row["name"]) == "leave":
            self.log.info("[%s] %s asked it to leave voice", call.label, turn.author_name)
            await asyncio.sleep(2)  # (let the goodbye be heard)
            await call.leave()

    def read_out(self, turn, text):
        call = self._call_of(turn)
        if call and call.active and not turn.extra.get("voice") and str(turn.channel_id) == str(call.text_channel)                 and str(turn.guild_id) == str(call.guild):
            call.say(text)  # its linked chat is read out in the call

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
