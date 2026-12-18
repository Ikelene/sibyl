"""What every platform shares: when to answer, the commands (credits, model, memory, reset...), and sending a reply as several
messages with typing in between. A platform subclass only has to connect and implement the small I/O methods at the bottom."""
import asyncio
import logging
import random
import re
import time

from .. import activity, autonomy, emojis, plugins, style, wake
from ..brain import Brain, Steps, Turn, user_scope
from ..version import credits_text

log = logging.getLogger("sibyl.bot")

LOOP_LIMIT, LOOP_WINDOW = 4, 120

COMMANDS = {
    "help": "what this bot can do",
    "credits": "who made this bot, its source and version",
    "ask": "ask the bot something",
    "model": "see or switch the AI model chain for this channel",
    "reset": "forget this channel's conversation",
    "refresh": "forget this channel's conversation, so new tools and settings count at once",
    "clear-cache": "wipe everything i know about this chat (conversation, what i did, what i saw): a clean slate",
    "leave": "make me leave the voice channel i'm in, right now",
    "quiet": "i only answer here when you talk to me (ping, reply or my name): how long, or off",
    "remember": "make the bot remember something about you",
    "forget": "make the bot forget something about you",
    "memories": "what the bot remembers about you",
    "ping": "is the bot alive",
    "channels": "where i may talk in this server",
    "block-channel": "managers: i never talk in a channel (blacklist it)",
    "unblock-channel": "managers: let me talk in a blocked channel again",
    "only-channel": "managers: i only talk in the channels you add this way (whitelist)",
    "reset-channels": "managers: clear every block and whitelist, i can talk everywhere again",
    "mode": "is this channel chat-only or full (all my tools)",
    "chat-only": "managers: no tools here, just talking",
    "full-tools": "managers: all my tools here again",
}

# the split commands -> the word they mean for the channels / mode command underneath
CHANNEL_WORDS = {"block-channel": "block", "unblock-channel": "unblock", "only-channel": "allow", "reset-channels": "reset"}
MODE_WORDS = {"chat-only": "chat", "full-tools": "full"}

# What each command's slash option is: (description, required). Not listed = the command takes nothing.
# Plugin commands get an optional one, since Sibyl can't know what they read.
ARGS = {
    "ask": ("what to ask", True),
    "model": ("chain to switch to (empty: show them)", False),
    "remember": ("what to remember", True),
    "forget": ("what to forget", True),
    "block-channel": ("#channel (empty: this one)", False),
    "unblock-channel": ("#channel (empty: this one)", False),
    "only-channel": ("#channel (empty: this one)", False),
    "mode": ("reset: follow the server's mode again (empty: show)", False),
    "chat-only": ("server: the whole server (empty: this channel)", False),
    "full-tools": ("server: the whole server (empty: this channel)", False),
    "quiet": ("how long, like 2h, tonight or 1 day; off to end it (empty: 2 hours)", False),
}

CHANNEL_ID = re.compile(r"<#(\d+)>|\b(\d{5,25})\b")


def server_key(turn):
    """the server a turn is in, for its channel rules ('' in DMs): its scope without the channel. Scopes are
    discord:<guild>:<channel> and ember|fluxer:<host>:<guild>:<channel>, so servers on different Ember hosts never mix."""
    if turn.is_dm or not turn.guild_id:
        return ""
    return "server:" + str(turn.scope).rsplit(":", 1)[0]


def channel_ids(args, here):
    """'#a #b' or ids -> [ids]; nothing written means this channel"""
    found = [a or b for a, b in CHANNEL_ID.findall(str(args or ""))]
    return found or [str(here)]


def slash_arg(name):
    if name in ARGS:
        return ARGS[name]
    return None if name in COMMANDS else ("optional", False)


class Ctx:
    """one command call, from a prefix message or a slash command"""

    def __init__(self, turn, can_manage, answer):
        self.turn = turn
        self.can_manage = can_manage
        self.answer = answer  # async (text, ephemeral=False)


class BotBase:
    platform = "?"

    def __init__(self, row, store, router):
        self.row = row
        self.config = row["config"]
        self.store = store
        self.router = router
        self.log = logging.LoggerAdapter(logging.getLogger(f"sibyl.{self.platform}"), {"bot": row["id"]})
        self._plugins = (None, [])
        self.brain = Brain(self)
        self.autonomy = autonomy.Autonomy(self)
        self.waker = wake.Waker(self)
        self.status = "starting"
        self.error = ""
        self.user_id = ""
        self.user_name = ""
        self.locks = {}
        self.recent = {}  # (scope, author) -> times it answered them, for the loop guard
        self.last_sent = {}    # scope -> what send_text returned for its newest message there, for [edit: ...]
        self._emoji_ids = {}   # place -> {name: id}, read from the store once
        self.no_emoji = set()  # place|server that refused a message with our emojis (no "use external emojis"): plain there

    @property
    def ai_key(self):
        """which AI this account is ('' = the main one). One that was deleted falls back to the main one."""
        key = str(self.config.get("ai") or "")
        return key if key in self.store.ai_keys() else ""

    @property
    def ai(self):
        """the AI this bot is an integration of (read fresh so web UI changes count at once)"""
        return self.store.ai(self.ai_key)

    @property
    def plugins(self):
        names = self.ai.get("plugins") or ""
        if self._plugins[0] != names:
            self._plugins = (names, plugins.for_bot({"plugins": names}))
            plugins.call(self._plugins[1], "setup", self)
        return self._plugins[1]

    # ---- when to answer ----
    def allowed_channel(self, channel_id):
        ids = [c.strip() for c in str(self.config.get("channels") or "").split(",") if c.strip()]
        return not ids or str(channel_id) in ids

    # a server's own rules, set with the channels command by its managers (or the bot's owner): {"only": [...], "block": [...]}
    def channel_rules(self, turn):
        key = server_key(turn)
        return (self.store.pref(self.row["id"], key, "channels") or {}) if key else {}

    def server_allows(self, turn):
        """whether this server's managers let it talk in turn's channel. DMs are always fine."""
        rules = self.channel_rules(turn)
        ch = str(turn.channel_id)
        if ch in [str(c) for c in rules.get("block") or []]:
            return False
        only = [str(c) for c in rules.get("only") or []]
        return not only or ch in only

    def rules_text(self, rules):
        only, block = rules.get("only") or [], rules.get("block") or []
        if not only and not block:
            return "i can talk in every channel here."
        lines = []
        if only:
            lines.append("i only talk in " + ", ".join(f"<#{c}>" for c in only) + ".")
        if block:
            lines.append("i stay quiet in " + ", ".join(f"<#{c}>" for c in block) + ".")
        return " ".join(lines)

    async def channels_command(self, ctx, args):
        t = ctx.turn
        key = server_key(t)
        if not key:
            await ctx.answer("that only works in a server", ephemeral=True)
            return
        rules = self.channel_rules(t)
        word, _, rest = str(args or "").strip().partition(" ")
        word = word.lower()
        if not word or word in ("show", "list"):
            p = self.config.get("prefix") or ""
            await ctx.answer(self.rules_text(rules) + f"\nmanagers: `{p}block-channel #ch`, `{p}unblock-channel #ch`, "
                             f"`{p}only-channel #ch`, `{p}reset-channels`.", ephemeral=True)
            return
        if not ctx.can_manage:
            await ctx.answer("only people with Manage Server (and my owner) can change where i talk", ephemeral=True)
            return
        only = [str(c) for c in rules.get("only") or []]
        block = [str(c) for c in rules.get("block") or []]
        ids = channel_ids(rest, t.channel_id)
        if word in ("lock", "only"):
            only, block = ids, [c for c in block if c not in ids]
        elif word in ("allow", "whitelist", "add"):
            only = only + [c for c in ids if c not in only]
            block = [c for c in block if c not in ids]
        elif word in ("disallow", "remove"):
            only = [c for c in only if c not in ids]
        elif word in ("block", "blacklist", "mute"):
            block = block + [c for c in ids if c not in block]
            only = [c for c in only if c not in ids]
        elif word in ("unblock", "unmute"):
            block = [c for c in block if c not in ids]
        elif word in ("reset", "clear", "everywhere", "unlock"):
            only, block = [], []
        else:
            await ctx.answer("i know `lock`, `allow`, `disallow`, `block`, `unblock` and `reset`", ephemeral=True)
            return
        rules = {"only": only[:100], "block": block[:100]}
        self.store.set_pref(self.row["id"], key, "channels", rules if (only or block) else None)
        await ctx.answer("done. " + self.rules_text(rules))

    # chat-only mode: no tools, just talking. A channel's own setting wins over its server's.
    def chat_mode(self, turn):
        """-> ('chat' | 'full', where it was set: 'channel' | 'server' | '')"""
        if turn.is_dm:
            return "full", ""
        here = self.store.pref(self.row["id"], turn.scope, "mode")
        if here:
            return here, "channel"
        key = server_key(turn)
        there = self.store.pref(self.row["id"], key, "mode") if key else None
        return (there, "server") if there else ("full", "")

    def chat_only(self, turn):
        return self.chat_mode(turn)[0] == "chat"

    async def mode_command(self, ctx, args):
        t = ctx.turn
        key = server_key(t)
        if not key:
            await ctx.answer("that only works in a server", ephemeral=True)
            return
        words = str(args or "").lower().split()
        whole = any(w in ("server", "guild", "all", "everywhere") for w in words)
        word = next((w for w in words if w not in ("server", "guild", "all", "everywhere")), "")
        mode, where = self.chat_mode(t)

        def describe():
            m, w = self.chat_mode(t)
            what = "chat-only (no tools, just talking)" if m == "chat" else "full (all my tools)"
            return f"here i'm {what}" + (f", set for this {w}" if w else "") + "."
        if not word:
            p = self.config.get("prefix") or ""
            await ctx.answer(describe() + f"\nmanagers: `{p}chat-only` / `{p}full-tools` for this channel, add `server` for the whole "
                             f"server (`{p}chat-only server`), `{p}mode reset` to follow the server again.", ephemeral=True)
            return
        if not ctx.can_manage:
            await ctx.answer("only people with Manage Server (and my owner) can change my mode", ephemeral=True)
            return
        target = key if whole else t.scope
        if word in ("chat", "chatonly", "chat-only", "talk", "limited", "limit", "on"):
            self.store.set_pref(self.row["id"], target, "mode", "chat")
        elif word in ("full", "tools", "all", "normal", "off"):
            # the server default is full anyway, so 'full server' just clears it
            self.store.set_pref(self.row["id"], target, "mode", None if whole else "full")
        elif word in ("reset", "clear", "default", "inherit"):
            self.store.set_pref(self.row["id"], target, "mode", None)
        else:
            await ctx.answer("i know `chat`, `full` and `reset` (add `server` for the whole server)", ephemeral=True)
            return
        await ctx.answer("done. " + describe())

    def blocked(self, turn):
        """the owner blocked this person on the web UI's Reports page: no answers, ever (the owner can't be blocked)"""
        return not turn.is_owner and self.store.is_blocked(turn.platform, turn.author_id)

    def should_answer(self, is_dm, mentioned, replied_to_me, named):
        mode = self.config.get("reply_mode") or "mention"
        if mode == "off":
            return False
        if is_dm or mentioned or replied_to_me or named:
            return True
        if mode == "all":
            return True
        return mode == "chance" and random.random() < float(self.config.get("reply_chance") or 0)

    def hears_bots(self):
        return bool(self.ai["features"].get("other_bots")) and bool(self.ai["features"].get("autonomy"))

    def mark_bot(self, turn):
        turn.extra["from_bot"] = True
        turn.author_name = f"{turn.author_name} (bot)"

    def named(self, text):
        # words, not whitespace chunks: "Jarvis.", "jarvis:", "(jarvis)", "jarvis's" and "@jarvis" all count
        words = set(re.findall(r"[^\W_]+", str(text or "").lower()))
        names = {str(self.ai.get("name") or ""), self.row["name"]} | set(str(self.ai.get("nicknames") or "").split(","))
        return any(len(n) > 2 and n in words for n in (x.lower().strip() for x in names))

    # ---- commands ----
    def parse_prefix(self, text):
        prefix = self.config.get("prefix") or ""
        if not prefix or not text.lower().startswith(prefix.lower()):
            return None
        rest = text[len(prefix):].strip()
        if not rest:
            return None
        name, _, args = rest.partition(" ")
        return name.lower(), args.strip()

    def command_names(self):
        return list(COMMANDS) + list(plugins.commands(self.plugins))

    async def command(self, ctx, name, args):
        t = ctx.turn
        bid = self.row["id"]
        extra = plugins.commands(self.plugins)
        if name in extra:
            out = await extra[name](t, args)
            if out:
                await ctx.answer(out)
            return True
        if name == "help":
            p = self.config.get("prefix") or ""
            lines = [f"**{self.ai.get('name') or self.row['name']}**, an AI on Sibyl. talk to me by mentioning me, replying to me, or in DMs."]
            lines += [f"`{p}{n}` {d}" for n, d in COMMANDS.items()]
            lines += [f"`{p}{n}`" for n in extra]
            await ctx.answer("\n".join(lines), ephemeral=True)
        elif name == "credits":
            await ctx.answer(credits_text(self.ai.get("name") or self.row["name"]))
        elif name == "ping":
            await ctx.answer("pong")
        elif name == "channels":
            await self.channels_command(ctx, args)
        elif name in CHANNEL_WORDS:
            await self.channels_command(ctx, f"{CHANNEL_WORDS[name]} {args}".strip())
        elif name == "mode":
            await self.mode_command(ctx, args)
        elif name in MODE_WORDS:
            await self.mode_command(ctx, f"{MODE_WORDS[name]} {args}".strip())
        elif name == "ask":
            if not args:
                await ctx.answer("ask me what?", ephemeral=True)
            elif self.blocked(t):
                await ctx.answer("i'm not answering you", ephemeral=True)
            elif not self.server_allows(t) and not ctx.can_manage:
                await ctx.answer("this server's managers don't let me talk in this channel", ephemeral=True)
            else:
                t.text = args
                await self.answer_turn(t, ctx=ctx)
        elif name == "model":
            chains = [c["name"] for c in self.store.chains()]
            now = self.brain.chain_for(t.scope) or (chains[0] if chains else "none")
            if not args:
                await ctx.answer(f"this channel uses **{now}**. chains: " + (", ".join(f"`{c}`" for c in chains) or "none yet")
                                 + "\nswitch with `model <name>`, back to the default with `model default`.", ephemeral=True)
            elif not ctx.can_manage:
                await ctx.answer("only server managers and my owner can switch models", ephemeral=True)
            elif args.lower() == "default":
                self.store.set_pref(bid, t.scope, "chain", None)
                await ctx.answer("back to the default model chain")
            elif args not in chains:
                await ctx.answer(f"there's no chain called `{args}`. chains: " + ", ".join(f"`{c}`" for c in chains), ephemeral=True)
            else:
                self.store.set_pref(bid, t.scope, "chain", args)
                await ctx.answer(f"this channel now uses **{args}**")
        elif name in ("quiet", "shh", "hush"):
            from ..brain import quiet_seconds
            tz = autonomy.settings(self.ai)["timezone"]
            if t.is_dm:
                await ctx.answer("i only talk in DMs when you write to me anyway", ephemeral=True)
            elif args.strip().lower() in ("off", "stop", "end", "no"):
                autonomy.set_quiet(self, t.scope, 0)
                await ctx.answer("ok, back to normal here")
            else:
                end = autonomy.set_quiet(self, t.scope, quiet_seconds(args, tz))
                await ctx.answer(f"ok, quiet here until {wake.say_when(end, tz)} unless you talk to me")
        elif name in ("leave", "leavevc", "leave-vc", "disconnect"):
            await ctx.answer(await self.force_leave(t))
        elif name in ("reset", "refresh", "clear-cache", "clearcache", "clear"):
            if not ctx.can_manage and not t.is_dm:
                await ctx.answer("only server managers and my owner can reset the conversation", ephemeral=True)
            else:
                self.forget_chat(t.scope)
                await ctx.answer("all cleared: this chat's conversation, what i did here and what i'd seen. clean slate"
                                 if name.startswith("clear") else "conversation forgotten. fresh start")
        elif name == "remember":
            if not args:
                await ctx.answer("remember what?", ephemeral=True)
            else:
                self.store.add_memory(None, user_scope(t), args[:500], subject=t.author_name, source="command", ai=self.ai_key)
                await ctx.answer("got it, i'll remember that", ephemeral=True)
        elif name == "forget":
            gone = self.store.memories(bid, user_scope(t), search=args[:100], limit=5, ai=self.ai_key) if args else []
            for m in gone:
                self.store.delete_memory(m["id"])
            await ctx.answer(f"forgot {len(gone)} thing{'s' if len(gone) != 1 else ''}" if gone else "i don't remember anything like that", ephemeral=True)
        elif name == "memories":
            rows = self.store.memories(bid, user_scope(t), limit=20, ai=self.ai_key)
            await ctx.answer("what i remember about you:\n" + "\n".join(f"- {r['text']}" for r in rows) if rows else "i don't remember anything about you yet",
                             ephemeral=True)
        else:
            return False
        return True

    # ---- answering ----
    def looping(self, turn, limit=LOOP_LIMIT, window=LOOP_WINDOW):
        """Per-person answer limit — DISABLED 2026-12-08 at Nat's request: it was dropping people's mentions ("jarvis doesn't
        come back"). It used to return True after answering someone `limit` times in `window` seconds, to stop two AIs talking
        forever (some AIs are plain user accounts, not flagged as bots). Delete this early return to bring that guard back."""
        return False

    async def gate(self, turn, mentioned, replied, named):
        """whether to act on a message: a Decision, or None to stay quiet. With autonomy off this is the plain reply rules."""
        if not self.server_allows(turn):  # the server's managers locked or blocked this channel (owner pings too: their server)
            return None
        if self.blocked(turn):
            return None
        return await self.autonomy.gate(turn, mentioned, replied, named)

    async def answer_turn(self, turn, ctx=None, decision=None, wake=False):
        """`wake`: nobody wrote this (a scheduled task or free will), so the loop guard doesn't count it"""
        if decision is not None and decision.action == "react":  # just an emoji: no model call, no message
            await self.react(turn, decision.emoji)
            return
        if decision is not None and decision.reacts:
            turn.extra["react"] = decision.emoji
        if ctx is None and not wake and self.looping(turn):
            self.log.info("not answering %s in %s: answered them %d times in %ds already", turn.author_name, turn.scope, LOOP_LIMIT, LOOP_WINDOW)
            return
        lock = self.locks.setdefault(turn.scope, asyncio.Lock())
        held = await self.wait_turn(lock, turn)
        try:
            try:
                verbose = ctx is None and self.ai["features"].get("verbose") and not turn.extra.get("voice")  # (spoken to: answer out loud, no status lines)
                steps = Steps(self, turn) if verbose else None
                async with self.typing(turn):
                    reply = await self.brain.respond(turn, steps)
            except Exception as e:  # noqa: BLE001
                self.log.exception("answering %s failed", turn.author_name)
                msg = "my brain isn't answering right now, try again in a bit" if "chain" in str(e) else "something went wrong on my side"
                if ctx:
                    await ctx.answer(msg, ephemeral=True)
                elif not wake:  # (nobody asked for a wake turn: no one to apologise to, and it may be a channel it can't post in)
                    try:
                        await self.send_text(turn, msg)
                    except Exception as e2:  # noqa: BLE001
                        self.log.info("couldn't say that answering failed either: %s", e2)
                return
            meta = reply.meta or {}
            self.log.info("answered %s in %s with %s / %s%s", turn.author_name, turn.scope, meta.get("provider"), meta.get("model"),
                          f" ({', '.join(reply.notes)})" if reply.notes else "")
            await self.deliver(turn, reply, ctx)
            if not reply.skipped:
                self.autonomy.spoke(turn.scope, chr(10).join(reply.messages), partner=turn.author_id)
        finally:
            if held:
                lock.release()

    async def wait_turn(self, lock, turn):
        """one answer at a time per chat, so replies don't interleave; but nobody waits behind a long job (computer work,
        a slow model): past that it answers right away, told what it's busy with. -> True if it holds the lock"""
        while True:
            try:
                await asyncio.wait_for(lock.acquire(), 2)
                return True
            except asyncio.TimeoutError:
                job = activity.long_job(turn.scope)
                if job:
                    turn.extra["busy_with"] = activity.describe(job)
                    self.log.info("answering %s in %s alongside a long job", turn.author_name, turn.scope)
                    return False

    async def react(self, turn, emoji):
        """add a reaction to the message being answered; a refusal (no permission, an emoji the server doesn't know) is only logged"""
        emoji = autonomy.clean_emoji(emoji)
        if not emoji or not self.ai["features"].get("reactions", True):
            return False
        try:
            ok = await self.add_reaction(turn, emoji)
        except Exception as e:  # noqa: BLE001
            self.log.info("couldn't react with %s: %s", emoji, e)
            return False
        if ok:
            self.autonomy.spoke(turn.scope, partner=turn.author_id)
        return bool(ok)

    async def deliver(self, turn, reply, ctx=None):
        st = self.ai["style"]
        for emoji in list(dict.fromkeys(reply.reactions))[:2]:
            await self.react(turn, emoji)
        if reply.skipped and ctx:  # a slash command must get some answer
            await ctx.answer("(i'll pass on that one)", ephemeral=True)
            return
        if reply.edit:  # it changed its mind about what it sent last
            try:
                await self.edit_last(turn, reply.edit)
            except Exception as e:  # noqa: BLE001
                self.log.info("couldn't edit its last message: %s", e)
        msgs = list(reply.messages)
        first = True
        if reply.ui:
            # the ui goes under the first message (or the text the UI model wrote for it)
            text = reply.ui.get("text") or (msgs.pop(0) if msgs else "here")
            await self.send_ui(turn, text, reply.ui, ctx)
            first = False
        for i, m in enumerate(msgs):
            if not first and st.get("enabled"):
                async with self.typing(turn):
                    await asyncio.sleep(style.typing_delay(st, m))
            if ctx and first:
                await ctx.answer(m)
            else:
                await self.send_human(turn, m)
            first = False
        if reply.gif:
            if not first and st.get("enabled"):
                await asyncio.sleep(random.uniform(0.4, 1.2))
            if ctx and first:
                await ctx.answer(reply.gif)
            else:
                await self.send_gif(turn, reply.gif)
        for name, data, mime in reply.files:
            try:
                await self.send_file(turn, name, data, mime)
            except Exception as e:  # noqa: BLE001 - a platform that can't upload, or refused: say so instead of going quiet
                self.log.warning("couldn't send file %s: %s", name, e)
                await self.send_text(turn, f"(i made {name} but couldn't attach it here)")

    async def send_human(self, turn, text):
        """send one message the way a person would: the AI's habits (no full stop, dont, a typo it may notice and fix)"""
        st = self.ai["style"]
        if st.get("emojis") is False:
            text = style.no_emojis(text)
            if not text:
                return None
        sent, fix = style.human(text, st) if st.get("enabled") else (text, None)
        handle = await self.send_text(turn, sent)
        if handle is not None:
            self.last_sent[turn.scope] = (handle, text)
        if fix and handle is not None:
            await asyncio.sleep(random.uniform(1.5, 5))
            try:
                await self.edit_text(turn, handle, fix)
            except Exception as e:  # noqa: BLE001 - the typo stays, like it would
                self.log.info("couldn't fix a typo: %s", e)
        return handle

    async def send_gif(self, turn, url):
        """a gif link; platforms that embed gifs differently override this"""
        handle = await self.send_text(turn, url)
        if handle is not None:
            self.last_sent[turn.scope] = (handle, url)

    async def edit_last(self, turn, text):
        """[edit: ...]: change its newest message in this chat. Nothing to edit (restarted, never spoke): it goes out new."""
        last = self.last_sent.get(turn.scope)
        if not last:
            await self.send_human(turn, text)
            return
        await self.edit_text(turn, last[0], text)
        self.last_sent[turn.scope] = (last[0], text)

    # ---- status-line emojis ----
    def emoji_place(self, turn):
        """where this turn's emojis live ("app", "ember:<host>", "fluxer:<guild>"), '' for none. Platforms override it."""
        return ""

    def emoji_ids(self, place):
        if place not in self._emoji_ids:
            self._emoji_ids[place] = self.store.emojis(self.row["id"], place)
        return self._emoji_ids[place]

    def save_emojis(self, place, ids):
        self.store.set_emojis(self.row["id"], place, ids)
        self._emoji_ids[place] = dict(ids)

    def emoji_for(self, kind, turn=None, moving=False):
        """the emoji to put in front of a status line for `kind` ("search", "computer.run", ...), or '' when this platform
        or place has none. `moving`: the animated one if there is one (a task still running), else the still one."""
        name = emojis.name_for(kind)
        place = self.emoji_place(turn) if name else ""
        if not place or self._refused_key(place, turn) in self.no_emoji:
            return ""
        ids = self.emoji_ids(place)
        if moving and ids.get(name + emojis.MOVING):
            return emojis.fmt(name + emojis.MOVING, ids[name + emojis.MOVING])
        return emojis.fmt(name, ids.get(name))

    @staticmethod
    def _refused_key(place, turn):
        return f"{place}|{getattr(turn, 'guild_id', '') or 'dm'}"

    def emoji_refused(self, turn, error):
        place = self.emoji_place(turn)
        if place:
            self.no_emoji.add(self._refused_key(place, turn))
            self.log.info("%s (server %s) refused our emojis (%s): status lines there go out without them until a restart", place,
                          getattr(turn, "guild_id", "") or "dm", str(error)[:200])

    # ---- a platform fills these in ----
    async def start(self):
        raise NotImplementedError

    async def stop(self):
        self.autonomy.stop()

    def typing(self, turn):
        """async context manager that shows typing in turn's channel"""
        raise NotImplementedError

    async def send_text(self, turn, text):
        """send a message; return something edit_text can use to change it later (or None)"""
        raise NotImplementedError

    async def edit_text(self, turn, handle, text):
        """change a message send_text sent. Platforms that can't, or a lost handle: the new text goes out as a new message."""
        await self.send_text(turn, text)

    async def send_file(self, turn, name, data, mime):
        """upload a file (bytes) into turn's channel. Platforms that can't, raise."""
        raise NotImplementedError("this platform can't send files")

    async def add_reaction(self, turn, emoji):
        """put an emoji on the message `turn` answers. True when it went on. Platforms that can't: False."""
        return False

    def custom_emojis(self, turn):
        """names of the server's own emojis the AI may use (for the prompt)"""
        return []

    async def send_ui(self, turn, text, entry, ctx=None):
        await self.send_text(turn, text)  # platforms without dynamic UI just send the words

    async def dm_owner(self, text):
        raise NotImplementedError

    def forget_chat(self, scope):
        """a clean slate for one chat: its saved conversation and actions, and what this process holds about it (the recent
        messages autonomy and free will read, its last message for [edit], the loop guard's counts). Memories about people
        (/forget) and waiting scheduled tasks stay."""
        self.store.clear_history(self.row["id"], scope)
        self.autonomy.chats.pop(scope, None)
        self.last_sent.pop(scope, None)
        for k in [k for k in self.recent if k[0] == scope]:
            del self.recent[k]

    def wake_turn(self, scope, author_id, author_name, **kw):
        """a Turn for a chat it isn't answering a message in (a scheduled task waking it up), or None when that chat can't be
        reached right now. It borrows what the platform keeps about the chat (its connection) from the last message seen there."""
        t = turn_for(self, scope, "", author_id, author_name, **kw)
        last = (self.autonomy.chats.get(scope) or {}).get("turn")
        if last is not None:
            t.extra = {k: v for k, v in last.extra.items() if k != "react"}
        return t

    async def force_leave(self, turn):
        """/leave: out of its voice call now, whatever the model thinks -> what to tell the chat"""
        return "i'm not in a voice channel"

    def read_out(self, turn, text):
        """a message it just typed: also said out loud where that chat is linked to its voice call (Ember)"""

    def voice_hangouts(self, turn):
        """voice channels in turn's server where people have been for a while: [(channel name, [names], minutes)]"""
        return []

    def voice_prompt(self, turn):
        """[VOICE] for the system prompt ('' where the platform has no voice)"""
        return ""

    async def voice_action(self, turn, value):
        """[voice: join name / leave / say text] -> what happened, for the model"""
        return "voice channels aren't available here"


class NullTyping:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def turn_for(bot, scope, text, author_id, author_name, **kw):
    return Turn(bot=bot, scope=scope, text=text, author_id=str(author_id), author_name=author_name, **kw)
