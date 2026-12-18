"""Autonomy: the AI chooses for itself when to talk. With "Act on his own" on, a ping is no longer forced: it can answer a ping,
his name, a follow-up, or anything it finds worth a word, react with an emoji instead of (or on top of) a message, ignore a message,
or start talking after a quiet while.

The cheap part runs on every message with no model call (`prefilter`): it scores how directly the message is for the AI and rolls a
chance. Only a candidate that passes goes to the decision model, which gets the recent channel and answers in strict JSON.
Everything here is in memory (a short rolling window of each channel, never saved) and reads its settings fresh."""
import asyncio
import dataclasses
import datetime
import json
import logging
import random
import re
import time
from collections import deque

from . import style

log = logging.getLogger("sibyl.autonomy")

DIRECT, NAMED, FOLLOWUP, SAMPLE = "direct", "named", "followup", "sample"
ACTIONS = ("reply", "react", "both", "ignore")
BOT_RUN = 2           # answers to other bots in a row (no person writing in between) before it stops
BOT_RUN_RESET = 1800  # ...and that count forgets itself after this many seconds
WINDOW = 14           # messages of each channel kept for context
DM_RECENT = 2 * 3600  # he only starts a DM chat if the person DMed him in this long
ACTIVE_FOR = 6 * 3600  # a channel counts as alive this long after a person last spoke there


@dataclasses.dataclass
class Decision:
    action: str = "ignore"
    emoji: str = ""

    @property
    def replies(self):
        return self.action in ("reply", "both")

    @property
    def reacts(self):
        return self.action in ("react", "both") and bool(self.emoji)


def settings(ai):
    """the autonomy settings with sane limits"""
    c = dict((ai or {}).get("autonomy") or {})

    def num(key, default, lo, hi):
        try:
            return min(max(float(c.get(key, default)), lo), hi)
        except (TypeError, ValueError):
            return default
    return {
        "chatty": num("chatty", 40, 0, 100), "followup_minutes": num("followup_minutes", 5, 0, 120),
        "spont_min": num("spont_min", 30, 1, 1440), "spont_max": num("spont_max", 180, 1, 2880),
        "spont_per_day": int(num("spont_per_day", 3, 0, 50)), "cooldown": num("cooldown", 45, 0, 3600),
        "quiet_start": str(c.get("quiet_start") or ""), "quiet_end": str(c.get("quiet_end") or ""),
        "timezone": str(c.get("timezone") or "America/Edmonton"),
        "owner_always": bool(c.get("owner_always", True)),
        "allow": ids(c.get("allow")), "deny": ids(c.get("deny")),
        "free_min": num("free_min", 45, 5, 1440), "free_max": num("free_max", 120, 5, 2880),
        "vc_minutes": num("vc_minutes", 5, 0, 600), "vc_chime_seconds": num("vc_chime_seconds", 45, 10, 3600),
        "vc_idle_minutes": num("vc_idle_minutes", 10, 1, 600),
    }


def ids(text):
    return {x.strip() for x in str(text or "").replace("\n", ",").split(",") if x.strip()}


def local_now(tz_name, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return now.astimezone(ZoneInfo(tz_name))
    except Exception:  # noqa: BLE001 - no tz database (a bare Windows install): Edmonton's winter offset, close enough for quiet hours
        return now.astimezone(datetime.timezone(datetime.timedelta(hours=-7)))


def _minutes(hhmm):
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(hhmm or ""))
    return int(m.group(1)) * 60 + int(m.group(2)) if m and int(m.group(1)) < 24 and int(m.group(2)) < 60 else None


def in_quiet_hours(cfg, now=None):
    """True during quiet hours (they may cross midnight, like 23:00 to 08:00), in the configured time zone"""
    a, b = _minutes(cfg["quiet_start"]), _minutes(cfg["quiet_end"])
    if a is None or b is None or a == b:
        return False
    t = local_now(cfg["timezone"], now)
    cur = t.hour * 60 + t.minute
    return a <= cur < b if a < b else (cur >= a or cur < b)


# a ping of somebody (<@id>, <@!id>, a role <@&id>) left in the text: its own ping is already taken out
OTHER_PING = re.compile(r"<@[!&]?[\w:.-]+>|(?<![\w.@])@[A-Za-z0-9_][\w.-]{1,31}\b(?!\.[a-z]{2,})")  # (@name: Nookara; not emails)
QUIET_DEFAULT = 2 * 3600
QUIET_MAX = 30 * 86400


def pings_someone_else(text):
    return bool(OTHER_PING.search(str(text or "")))


def quiet_until(bot, scope):
    """quiet mode: until when it only answers when it's talked to in this chat (0 = not quiet)"""
    try:
        return float(bot.store.pref(bot.row["id"], scope, "quiet_until") or 0)
    except (TypeError, ValueError):
        return 0.0


def is_quiet(bot, scope, now=None):
    return quiet_until(bot, scope) > (now or time.time())


def set_quiet(bot, scope, seconds):
    """seconds > 0: quiet that long (capped); 0 / None: talk normally again. -> the end time (0 when off)"""
    if not seconds or seconds <= 0:
        bot.store.set_pref(bot.row["id"], scope, "quiet_until", None)
        return 0.0
    end = time.time() + min(float(seconds), QUIET_MAX)
    bot.store.set_pref(bot.row["id"], scope, "quiet_until", end)
    return end


def channel_ok(cfg, channel_id):
    """the allow / deny lists ('' allow = every channel)"""
    cid = str(channel_id)
    return cid not in cfg["deny"] and (not cfg["allow"] or cid in cfg["allow"])


def prefilter(cfg, direct, named, followup, partner=False):
    """no model call: how likely is it worth asking the decision model about this message? -> (tier, chance 0..1).
    The chatty slider (0-100) scales every chance except a direct ping or reply, which always gets asked, and a follow-up from
    the person it just answered (`partner`), which is the conversation it's in: the model always gets to decide on those."""
    scale = cfg["chatty"] / 50.0
    if direct:
        return DIRECT, 1.0
    if named:
        return NAMED, min(1.0, 0.6 + 0.4 * scale / 2) if cfg["chatty"] else 0.0
    if followup:
        return FOLLOWUP, 1.0 if partner else min(1.0, 0.45 * scale)
    return SAMPLE, min(1.0, 0.04 * scale)


def parse_decision(text):
    """the decision model's JSON -> Decision. Anything that isn't a clear answer means ignore."""
    m = re.search(r"\{.*\}", str(text or ""), re.S)
    if not m:
        return Decision()
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return Decision()
    if not isinstance(d, dict):
        return Decision()
    action = str(d.get("action") or "").strip().lower()
    emoji = clean_emoji(d.get("emoji"))
    if action not in ACTIONS:
        return Decision()
    if action == "react" and not emoji:
        return Decision()
    if action == "both" and not emoji:
        action = "reply"
    return Decision(action, emoji if action in ("react", "both") else "")


def first_emoji(text):
    """the first emoji (with its skin tone / variation / joiner / keycap parts) of a string, or ''"""
    out, i, t = "", 0, str(text or "").strip()
    def mod(c):
        o = ord(c)
        return o in (0xFE0F, 0x20E3) or 0x1F3FB <= o <= 0x1F3FF or 0xE0020 <= o <= 0xE007F
    while i < len(t) and not out:
        c = t[i]
        if ord(c) < 0x80 and not c.isdigit() and c not in "#*":
            i += 1
            continue
        out, i = c, i + 1
        if 0x1F1E6 <= ord(c) <= 0x1F1FF and i < len(t) and 0x1F1E6 <= ord(t[i]) <= 0x1F1FF:  # a flag: two regional letters
            out, i = out + t[i], i + 1
        while i < len(t) and (mod(t[i]) or t[i] == "\u200d"):
            out += t[i]
            if t[i] == "\u200d" and i + 1 < len(t):
                out, i = out + t[i + 1], i + 1
            i += 1
    return out


def clean_emoji(value):
    """a unicode emoji, or a custom one as :name: / <:name:id> / name:id. Anything else -> ''"""
    v = str(value or "").strip()
    if v and len(v) <= 64 and any(c.isspace() for c in v) or (v and not re.fullmatch(r"[\w:<>]+", v) and len(first_emoji(v)) < len(v)):
        v = first_emoji(v)  # the model gave several ("🤣😂", "😂 lol"): a reaction is one emoji, so keep the first
    if not v or len(v) > 64 or any(c.isspace() for c in v):
        return ""
    if re.fullmatch(r":[A-Za-z0-9_]{2,32}:|<a?:[A-Za-z0-9_]{2,32}:\d{1,20}>|[A-Za-z0-9_]{2,32}:\d{1,20}", v):
        return v
    if len(v) <= 16 and not v.isascii():
        return v
    return ""


class Autonomy:
    """one per bot: remembers the recent channels and decides what to do with a message"""

    def __init__(self, bot):
        self.bot = bot
        self.chats = {}       # scope -> {"msgs": deque, "turn": last person's Turn, "human": ts, "spoke": ts, "next": ts, "dm": bool}
        self.daily = {}       # (scope, date) -> spontaneous messages today
        self.cooled = {}      # scope -> ts of his last unprompted word or reaction
        self.task = None

    # -- state --
    @property
    def cfg(self):
        return settings(self.bot.ai)

    def enabled(self):
        return bool(self.bot.ai["features"].get("autonomy"))

    def chat(self, scope):
        return self.chats.setdefault(scope, {"msgs": deque(maxlen=WINDOW), "turn": None, "human": 0.0, "spoke": 0.0, "next": 0.0, "dm": False})

    def seen(self, turn, now=None):
        """a person's message in a channel: remember it, and push the next spontaneous time away"""
        now = now or time.time()
        c = self.chat(turn.scope)
        c["msgs"].append((turn.author_name, turn.text, now))
        c["turn"], c["human"], c["dm"] = turn, now, turn.is_dm
        c["botrun"] = 0
        c["next"] = now + random.uniform(self.cfg["spont_min"], max(self.cfg["spont_min"], self.cfg["spont_max"])) * 60
        if len(self.chats) > 500:  # forget old quiet channels
            for k in [k for k, v in self.chats.items() if now - v["human"] > ACTIVE_FOR]:
                del self.chats[k]

    def spoke(self, scope, text="", now=None, partner=None):
        """he said something (an answer, a reaction, anything): for follow-up windows and cooldowns. `partner` is who he answered."""
        now = now or time.time()
        c = self.chat(scope)
        c["spoke"] = self.cooled[scope] = now
        c["partner"] = str(partner) if partner is not None else None
        if text:
            c["msgs"].append((self.bot.ai.get("name") or self.bot.row["name"], text, now))

    # -- the decision for one message --
    def followup(self, scope, now=None):
        c = self.chats.get(scope)
        window = self.cfg["followup_minutes"] * 60
        return bool(c and window and c["spoke"] and (now or time.time()) - c["spoke"] <= window)

    def cooled_down(self, scope, now=None):
        return (now or time.time()) - self.cooled.get(scope, 0) >= self.cfg["cooldown"]

    async def gate(self, turn, mentioned, replied, named, now=None, rng=random.random):
        """-> a Decision to act on, or None to stay quiet. Autonomy off: exactly the old rules."""
        bot = self.bot
        if turn.extra.get("from_bot"):
            return await self.gate_bot(turn, mentioned, replied, named, now, rng)
        if not turn.is_dm and not (mentioned or replied or named):
            # not talking to it: a message that pings someone else is theirs, and in quiet mode only being talked to counts
            if pings_someone_else(turn.text) or is_quiet(bot, turn.scope, now):
                if self.enabled():
                    self.seen(turn, now)
                return None
        if not self.enabled():
            return Decision("reply") if bot.should_answer(turn.is_dm, mentioned, replied, named) else None
        cfg = self.cfg
        self.ensure_idle()
        if (bot.config.get("reply_mode") or "mention") == "off":
            return None
        self.seen(turn, now)
        direct = mentioned or replied or named  # saying its name is talking to it: always answered, like a ping
        if turn.is_dm:
            return Decision("reply")
        if direct:
            return Decision("reply")  # a ping or a reply to it always gets words back, never just an emoji or silence
        if turn.is_owner and cfg["owner_always"] and named:
            return Decision("reply")  # her owner is never left on read
        followup = self.followup(turn.scope, now)
        partner = followup and (self.chats.get(turn.scope) or {}).get("partner") == str(turn.author_id)
        if not direct:  # everything that isn't a direct ping also respects the channel lists and quiet hours
            if not channel_ok(cfg, turn.channel_id) or in_quiet_hours(cfg, now):
                return None
            # the cooldown is for butting in: a follow-up or his name right after he spoke is the conversation going on
            if not (named or partner) and not self.cooled_down(turn.scope, now):
                return None
        tier, chance = prefilter(cfg, direct, named, followup, partner)
        if rng() >= chance:
            return None
        dec = await self.decide(turn, tier, partner)
        if dec.action == "ignore" and turn.is_owner and cfg["owner_always"] and tier != SAMPLE:
            return Decision("reply")
        return dec if dec.action != "ignore" else None

    async def gate_bot(self, turn, mentioned, replied, named, now=None, rng=random.random):
        """a message from another bot. It's something he can see and may answer, never something he must: no forced replies
        (two bots would answer each other forever), the decision model always has the last word, and after BOT_RUN answers in
        a row with no person writing in between he stays out of it."""
        bot = self.bot
        now = now or time.time()
        if turn.is_dm or not self.enabled() or (bot.config.get("reply_mode") or "mention") == "off":
            return None
        c = self.chat(turn.scope)
        c["msgs"].append((turn.author_name, turn.text, now))  # so he knows what was said, whether he joins in or not
        cfg = self.cfg
        if is_quiet(bot, turn.scope, now) or not channel_ok(cfg, turn.channel_id) or in_quiet_hours(cfg, now):
            return None
        if now - c.get("botrun_at", 0) > BOT_RUN_RESET:
            c["botrun"] = 0
        if c.get("botrun", 0) >= BOT_RUN or not self.cooled_down(turn.scope, now):
            return None
        addressed = mentioned or replied or named
        tier, chance = prefilter(cfg, False, addressed, self.followup(turn.scope, now))
        if not addressed:
            chance /= 2
        if rng() >= chance:
            return None
        dec = await self.decide(turn, tier)
        if dec.action == "ignore":
            return None
        c["botrun"], c["botrun_at"] = c.get("botrun", 0) + 1, now
        if addressed and dec.action == "react":
            dec = Decision("both", dec.emoji)  # a bot talking to or about him gets words back, not only an emoji
        return dec

    def transcript(self, scope, limit=10):
        return "\n".join(f"[{a}]: {t[:300]}" for a, t, _ in list(self.chat(scope)["msgs"])[-limit:])

    async def decide(self, turn, tier, partner=False):
        bot = self.bot
        name = bot.ai.get("name") or bot.row["name"]
        persona = str(bot.ai.get("persona") or "")[:700]
        why = {DIRECT: "someone pinged you or replied to you", NAMED: "someone used your name",
               FOLLOWUP: ("the person you just answered wrote again, most likely still talking to you: reply unless it's clearly "
                          "meant for someone else or needs no answer") if partner
               else "this came soon after you last spoke here, maybe a follow-up to you",
               SAMPLE: "nobody addressed you: a message you happened to see"}[tier]
        system = (f"You are {name}, deciding whether to join a chat conversation. Persona:\n{persona}\n\n"
                  f"Why you're asked: {why}. Join in only when you'd really add something, like a person in a group chat: answer questions "
                  "meant for you, react with an emoji to something funny or sweet, stay quiet when it's not your business or you'd interrupt. "
                  "if the newest message is between other people (aimed at someone else, or a question for another person) and doesn't use "
                  "your name, choose ignore, even if you were just talking. "
                  "something aimed at you by name (a threat, a jab, teasing, a dare) always gets a reply, not just an emoji. "
                  'Answer with JSON only: {"action": "reply" | "react" | "both" | "ignore", "emoji": "one emoji, for react or both"}. '
                  "react = just an emoji on the message, both = an emoji and a reply."
                  + (" the newest message is from another bot, not a person: join in only if it's aimed at you or you've got something "
                     "really good to add, and never keep a back-and-forth going." if turn.extra.get("from_bot") else ""))
        user = f"Recent chat:\n{self.transcript(turn.scope)}\n\nThe newest message is from {turn.author_name}. Decide."
        chain = bot.ai.get("autonomy_chain") or bot.brain.chain_for(turn.scope)
        try:
            text, _ = await bot.router.ask(chain, system, [{"role": "user", "content": user}], bot_id=bot.row["id"],
                                           json=True, temperature=0.3, timeout=30)
        except Exception as e:  # noqa: BLE001 - a failed decision is a quiet one, except when she was spoken to directly
            log.warning("the decision model failed: %s", e)
            return Decision("reply") if tier in (DIRECT, NAMED) else Decision()
        return parse_decision(text)

    # -- talking unprompted --
    def can_speak_unprompted(self, scope, now=None):
        """all the checks for a spontaneous message in this channel (not the dice)"""
        cfg = self.cfg
        c = self.chats.get(scope)
        now = now or time.time()
        if not c or not c["turn"] or not cfg["spont_per_day"]:
            return False
        if is_quiet(self.bot, scope, now):
            return False  # told to be quiet here
        if now - c["human"] > (DM_RECENT if c["dm"] else ACTIVE_FOR):
            return False  # nobody's around (and in a DM, only soon after they wrote)
        if c["spoke"] >= c["human"]:
            return False  # he spoke last: no talking to himself
        if not c["dm"] and (not channel_ok(cfg, c["turn"].channel_id) or not self.bot.allowed_channel(c["turn"].channel_id)
                            or not self.bot.server_allows(c["turn"])):
            return False
        if in_quiet_hours(cfg, datetime.datetime.fromtimestamp(now, datetime.timezone.utc)):
            return False
        if self.daily.get((scope, local_now(cfg["timezone"], datetime.datetime.fromtimestamp(now, datetime.timezone.utc)).date()), 0) >= cfg["spont_per_day"]:
            return False
        return self.cooled_down(scope, now)

    async def tick(self, now=None, rng=random.random):
        """called every half minute: any channel whose quiet time is up may get a message"""
        if not self.enabled() or (self.bot.config.get("reply_mode") or "mention") == "off":
            return
        now = now or time.time()
        for scope, c in list(self.chats.items()):
            if not c["turn"] or now < c["next"] or not c["human"]:
                continue
            cfg = self.cfg
            c["next"] = now + random.uniform(cfg["spont_min"], max(cfg["spont_min"], cfg["spont_max"])) * 60  # one roll per quiet time
            if not self.can_speak_unprompted(scope, now) or rng() >= min(1.0, 0.5 * cfg["chatty"] / 50.0):
                continue
            try:
                await self.speak(scope, now)
            except Exception:  # noqa: BLE001
                log.exception("a spontaneous message failed")

    async def speak(self, scope, now=None):
        bot, c = self.bot, self.chats[scope]
        name = bot.ai.get("name") or bot.row["name"]
        system = (f"{bot.ai.get('persona') or ''}\n\nYou are {name}, hanging out in a chat. It has been quiet for a while. You may say "
                  "something on your own, like a person would: a thought on what was being talked about, a follow-up, a joke. Keep it "
                  "short and natural, don't greet everyone or announce yourself. If you have nothing worth saying, answer exactly SKIP.\n"
                  + style.prompt(bot.ai["style"]))
        user = f"Recent chat:\n{self.transcript(scope)}\n\nSay something, or SKIP."
        text, _ = await bot.router.ask(bot.brain.chain_for(scope),  # (his own voice: the decision chain only decides)
                                       system, [{"role": "user", "content": user}], bot_id=bot.row["id"], timeout=60)
        text = re.sub(r"\[[^\]\n]*\]", "", str(text or "")).strip()
        if not text or text.upper().startswith("SKIP"):
            return False
        turn = dataclasses.replace(c["turn"], text="", extra=dict(c["turn"].extra))
        parts = style.messages(text, bot.ai["style"])
        async with bot.typing(turn):
            for i, m in enumerate(parts):
                if i:
                    await asyncio.sleep(style.typing_delay(bot.ai["style"], m))
                await bot.send_human(turn, m)
        day = local_now(self.cfg["timezone"], datetime.datetime.fromtimestamp(now or time.time(), datetime.timezone.utc)).date()
        self.daily[(scope, day)] = self.daily.get((scope, day), 0) + 1
        self.daily = {k: v for k, v in self.daily.items() if k[1] >= day - datetime.timedelta(days=1)}
        self.spoke(scope, " ".join(parts), now)
        bot.store.add_history(bot.row["id"], scope, "assistant", "\n".join(parts), name)
        log.info("said something on its own in %s", scope, extra={"bot": bot.row["id"]})
        return True

    # -- background loop --
    def ensure_idle(self):
        if self.task is None or self.task.done():
            try:
                self.task = asyncio.get_running_loop().create_task(self._idle())
            except RuntimeError:
                pass

    async def _idle(self):
        while True:
            await asyncio.sleep(30)
            try:
                await self.tick()
            except Exception:  # noqa: BLE001
                log.exception("autonomy tick failed")
            try:
                await self.bot.waker.tick()
            except Exception:  # noqa: BLE001
                log.exception("scheduled tasks / free will failed")

    def stop(self):
        if self.task:
            self.task.cancel()
            self.task = None


def custom_names(emojis, limit=30):
    """names of a server's own emojis, for the system prompt"""
    return [f":{e}:" for e in list(emojis)[:limit]]


def prompt(custom=()):
    extra = f" this server's own emojis: {' '.join(custom)}." if custom else ""
    return ("\n[REACT]: you can react to the message you're answering with an emoji: [react: 😂] on its own line, on top of your words or "
            "instead of them (write only the tag to just react). use it like a person would: sparingly, when it fits." + extra + "\n")
