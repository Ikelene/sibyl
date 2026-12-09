"""Waking up without a message: tasks the AI scheduled for itself, and free will.

Scheduled tasks: the AI writes [schedule: tomorrow 9am | check if nat's build finished] and Sibyl saves it (it outlives
restarts). When it's due, the AI is woken in that same chat with "Scheduled task: ...", as the person who asked for it (so it
keeps their rights), and does whatever it said it would, or [skip]s it.

Free will: with the feature on, every free_min..free_max minutes the AI is woken on its own in the chat where people were
most recently around (or where people are hanging out in voice). It sees what's been going on and may say something, use a
tool, schedule something or join a voice channel, or [skip]. Quiet hours, the channel lists and the daily limit of unprompted
messages still count.

Both run from the bot's half-minute loop (autonomy.py)."""
import asyncio
import datetime
import logging
import random
import re
import time

from . import autonomy

log = logging.getLogger("sibyl.wake")

MAX_WAITING = 25           # waiting tasks per chat
MAX_AHEAD = 120 * 86400    # how far ahead a task may be
MIN_AHEAD = 30             # seconds
MISSED_AFTER = 86400       # a task that couldn't run (its chat unreachable) this long after it was due is dropped
DEFAULT_HOUR = 9           # "tomorrow" / a date with no time: 9 am
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
UNITS = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1, "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
         "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600, "d": 86400, "day": 86400, "days": 86400,
         "w": 604800, "wk": 604800, "week": 604800, "weeks": 604800}


def tz(name):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 - no tz database: Edmonton's winter offset
        return datetime.timezone(datetime.timedelta(hours=-7))


def _clock(text):
    """'9', '9am', '9:30 pm', '21:00', 'noon', 'midnight' -> (hour, minute) or None"""
    t = text.strip().lower().replace(".", "")
    if t in ("noon", "midday"):
        return 12, 0
    if t == "midnight":
        return 0, 0
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm|a|p)?", t)
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "")[:1]
    if ap == "p" and h < 12:
        h += 12
    elif ap == "a" and h == 12:
        h = 0
    return (h, mi) if h < 24 and mi < 60 else None


def parse_when(text, tz_name="America/Edmonton", now=None):
    """'in 2 hours', 'in 1h30m', 'tomorrow 9am', 'at 5pm', 'friday 18:00', 'next monday', '2026-12-10 14:00', 'tonight',
    'in the morning' -> a unix time. Raises ValueError with a short reason."""
    zone = tz(tz_name)
    now_ts = now if now is not None else time.time()
    local = datetime.datetime.fromtimestamp(now_ts, zone)
    t = re.sub(r"\s+", " ", str(text or "").strip().lower().replace(",", " "))
    if not t:
        raise ValueError("no time given")

    # relative: "in 2 hours", "1h30m", "in 90 minutes", "30 min from now", "in a bit", "in an hour"
    rel = re.sub(r"^(?:in|after)\s+|\s+(?:from now|later)$", "", t)
    rel = rel.replace("half an hour", "30 min").replace("a bit", "20 min").replace("a while", "1 hour")
    rel = re.sub(r"^(?:a|an|one)\s+(?=[a-z])", "1 ", rel)
    parts = re.findall(r"(\d+(?:\.\d+)?)\s*([a-z]+)", rel)
    if parts and re.fullmatch(r"(?:\s*\d+(?:\.\d+)?\s*[a-z]+\s*(?:and\s*)?)+", rel) and all(u in UNITS for _, u in parts):
        return now_ts + sum(float(n) * UNITS[u] for n, u in parts)

    # absolute: a day and/or a clock time
    day, rest = None, t
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[ t]+|$)", rest)
    if m:
        day = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        rest = rest[m.end():]
    else:
        for word, delta in (("today", 0), ("tonight", 0), ("tomorrow", 1), ("tmr", 1), ("tmrw", 1), ("day after tomorrow", 2)):
            if re.match(rf"{word}\b", rest):
                day = local.date() + datetime.timedelta(days=delta)
                if word == "tonight" and not re.search(r"\d", rest):
                    rest = "8pm"
                else:
                    rest = rest[len(word):]
                break
        else:
            m = re.match(r"(?:next |this |on )?(" + "|".join(DAYS) + r"|" + "|".join(d[:3] for d in DAYS) + r")\b", rest)
            if m:
                want = next(i for i, d in enumerate(DAYS) if d.startswith(m.group(1)))
                ahead = (want - local.weekday()) % 7 or 7
                day = local.date() + datetime.timedelta(days=ahead)
                rest = rest[m.end():]
    rest = re.sub(r"^\s*(?:at|@|by|around)\s*", "", rest).strip()
    rest = {"in the morning": "9am", "morning": "9am", "in the afternoon": "2pm", "afternoon": "2pm", "in the evening": "7pm",
            "evening": "7pm", "tonight": "8pm", "night": "9pm"}.get(rest, rest)
    clock = _clock(rest) if rest else (DEFAULT_HOUR, 0)
    if clock is None:
        raise ValueError(f"couldn't read the time '{text}' (try 'in 2 hours', 'tomorrow 9am', 'friday 18:00' or '2026-12-10 14:00')")
    if day is None:  # just a time: today, or tomorrow when it has passed
        day = local.date()
        if datetime.datetime.combine(day, datetime.time(*clock), zone).timestamp() <= now_ts:
            day += datetime.timedelta(days=1)
    return datetime.datetime.combine(day, datetime.time(*clock), zone).timestamp()


def say_when(ts, tz_name="America/Edmonton", now=None):
    """a unix time -> 'tue dec 9, 9:00 am' (local)"""
    d = datetime.datetime.fromtimestamp(ts, tz(tz_name))
    return f"{d:%a %b} {d.day}, {d.hour % 12 or 12}:{d.minute:02d} {'am' if d.hour < 12 else 'pm'}".lower()


def ago(seconds):
    m = int(seconds // 60)
    return "just now" if m < 1 else f"{m} min ago" if m < 60 else f"{m // 60} h ago" if m < 2880 else f"{m // 1440} days ago"


def split(value):
    """'tomorrow 9am | check the build' -> ('tomorrow 9am', 'check the build')"""
    when, _, what = str(value or "").partition("|")
    return when.strip(), what.strip()


def prompt(store, bot_id, turn, tz_name):
    """[SCHEDULE]: how to set tasks, and the ones waiting in this chat"""
    waiting = store.schedules(bot_id, turn.scope, limit=MAX_WAITING)
    now = time.time()
    rows = "\n".join(f"- #{r['id']} at {say_when(r['due'], tz_name)}: {r['what'][:160]}" for r in waiting) or "none"
    return ("\n[SCHEDULE]: you can set yourself a task for later: [schedule: when | what to do] on its own line, like "
            "[schedule: tomorrow 9am | ask nat how the exam went] or [schedule: in 2 hours | check if the build finished]. when "
            "means: in 20 min, in 3 hours, tomorrow 9am, friday 18:00, at 5pm, 2026-12-24 10:00 (time zone "
            f"{tz_name}; now it's {say_when(now, tz_name)}). at that time you're woken up in this chat with a message starting "
            "\"Scheduled task:\" and you do it then. use it when someone asks you to remind them or to get back to something, or when "
            "you said you'd do something later. the tag is invisible, so also write your normal reply (like \"got it, i'll remind "
            "you at 9\"). [unschedule: #id] cancels one. waiting in this chat:\n" + rows + "\n")


class Waker:
    """one per bot: fires due tasks and, with free will on, wakes the AI now and then"""

    def __init__(self, bot):
        self.bot = bot
        self.next_free = 0.0
        self.running = set()

    @property
    def cfg(self):
        return autonomy.settings(self.bot.ai)

    async def tick(self, now=None):
        now = now or time.time()
        if self.bot.ai["features"].get("schedule", True):
            await self.fire_due(now)
        if self.bot.ai["features"].get("free_will"):
            await self.maybe_free_will(now)
        voice_tick = getattr(self.bot, "voice_tick", None)
        if voice_tick:
            await voice_tick()

    # -- scheduled tasks --
    async def fire_due(self, now):
        bid = self.bot.row["id"]
        for row in self.bot.store.due_schedules(bid, now):
            if row["id"] in self.running:
                continue
            turn = self.bot.wake_turn(row["scope"], row["author_id"], row["author_name"], guild_id=row["guild_id"],
                                      channel_id=row["channel_id"], is_dm=bool(row["is_dm"]))
            if turn is None:  # that chat isn't reachable right now (its server's connection is down): try again later
                if now - row["due"] > MISSED_AFTER:
                    self.bot.store.set_schedule_status(row["id"], "missed")
                    log.info("scheduled task #%s in %s was never reachable, dropped", row["id"], row["scope"], extra={"bot": bid})
                continue
            turn.owner_space = bool(row["owner_space"])
            late = now - row["due"]
            tzn = self.cfg["timezone"]
            turn.text = (f"Scheduled task: {row['what']}\n(you set this {ago(now - row['created'])} for {row['author_name'] or 'yourself'}, "
                         f"due {say_when(row['due'], tzn)}{f', running {ago(late)[:-4]} late' if late > 300 else ''}; it's now "
                         f"{say_when(now, tzn)}. do it now, here: say or do what it needs. if it no longer makes sense, [skip].)")
            turn.extra["wake"] = "schedule"
            turn.extra["history_text"] = f"(scheduled task #{row['id']}: {row['what'][:300]})"
            self.bot.store.set_schedule_status(row["id"], "running")
            self.running.add(row["id"])
            log.info("running scheduled task #%s in %s: %s", row["id"], row["scope"], row["what"][:80], extra={"bot": bid})
            asyncio.get_running_loop().create_task(self._run(row["id"], turn))  # (a long one mustn't hold up the others)

    async def _run(self, sid, turn):
        try:
            await self.bot.answer_turn(turn, wake=True)
            self.bot.store.set_schedule_status(sid, "done")
        except Exception:  # noqa: BLE001
            log.exception("scheduled task #%s failed", sid)
            self.bot.store.set_schedule_status(sid, "failed")
        finally:
            self.running.discard(sid)

    def schedule(self, turn, value):
        """[schedule: when | what] -> (row id, due) or raises ValueError"""
        when, what = split(value)
        if not what:
            raise ValueError("write it as [schedule: when | what to do]")
        due = parse_when(when, self.cfg["timezone"])
        now = time.time()
        if due < now + MIN_AHEAD:
            raise ValueError(f"'{when}' is already past (it's {say_when(now, self.cfg['timezone'])} now)")
        if due > now + MAX_AHEAD:
            raise ValueError("that's too far ahead (four months at most)")
        if len(self.bot.store.schedules(self.bot.row["id"], turn.scope, limit=MAX_WAITING + 1)) >= MAX_WAITING:
            raise ValueError(f"there are {MAX_WAITING} tasks waiting in this chat already")
        return self.bot.store.add_schedule(self.bot.row["id"], turn, due, what), due

    def unschedule(self, turn, value):
        m = re.search(r"\d+", str(value or ""))
        if not m:
            return 0
        return self.bot.store.set_schedule_status(int(m.group(0)), "cancelled", bot_id=self.bot.row["id"], scope=turn.scope)

    # -- free will --
    def _pick(self, now):
        """the chat to wake up in: one in a server where people hang out in voice, else the one people were in last"""
        a, cfg, bot = self.bot.autonomy, self.cfg, self.bot
        places = []
        for scope, c in a.chats.items():
            t = c.get("turn")
            if not t or not c["human"] or now - c["human"] > (autonomy.DM_RECENT if c["dm"] else autonomy.ACTIVE_FOR):
                continue
            if not c["dm"] and (not autonomy.channel_ok(cfg, t.channel_id) or not bot.allowed_channel(t.channel_id)
                                or not bot.server_allows(t) or bot.chat_only(t)):
                continue
            if not a.cooled_down(scope, now) or autonomy.is_quiet(bot, scope, now):
                continue
            day = autonomy.local_now(cfg["timezone"], datetime.datetime.fromtimestamp(now, datetime.timezone.utc)).date()
            if a.daily.get((scope, day), 0) >= cfg["spont_per_day"]:
                continue
            hang = bot.voice_hangouts(t) if bot.ai["features"].get("voice") else []
            places.append((bool(hang), c["human"], scope, t))
        return max(places, key=lambda p: (p[0], p[1])) if places else None

    async def maybe_free_will(self, now):
        cfg = self.cfg
        lo = cfg.get("free_min", 45)
        hi = max(lo, cfg.get("free_max", 120))
        if not self.next_free:
            self.next_free = now + random.uniform(lo, hi) * 60
        if now < self.next_free:
            return
        self.next_free = now + random.uniform(lo, hi) * 60
        if (self.bot.config.get("reply_mode") or "mention") == "off" or autonomy.in_quiet_hours(cfg, datetime.datetime.fromtimestamp(now, datetime.timezone.utc)):
            return
        pick = self._pick(now)
        if not pick:
            return
        _, _, scope, last = pick
        import dataclasses
        turn = dataclasses.replace(last, text="", author_id="", author_name="(free will)", images=[], extra=dict(last.extra))
        turn.extra.pop("react", None)
        c = self.bot.autonomy.chats.get(scope) or {}
        quiet = ago(now - c.get("human", now))
        turn.text = ("[free will] nobody asked you anything: you woke up on your own, the way a person picks up their phone. "
                     f"it's {say_when(now, cfg['timezone'])}. people last wrote here {quiet}. recent chat:\n"
                     f"{self.bot.autonomy.transcript(scope)}\n"
                     "you may say something here if you actually want to (a thought, a follow-up, a joke, checking on someone), use a "
                     "tool, schedule something for later, or join a voice channel where people are hanging out ([voice: join name]). "
                     "don't say you woke up or were bored, don't greet everyone, keep it natural. most of the time there's nothing worth "
                     "doing: then write only [skip].")
        turn.extra["wake"] = "free_will"
        turn.extra["history_text"] = "(you woke up on your own)"
        log.info("free will in %s", scope, extra={"bot": self.bot.row["id"]})
        await self.bot.answer_turn(turn, wake=True)
        if turn.extra.get("woke_said"):  # it did say something: counts like any unprompted message
            a = self.bot.autonomy
            day = autonomy.local_now(cfg["timezone"], datetime.datetime.fromtimestamp(now, datetime.timezone.utc)).date()
            a.daily[(scope, day)] = a.daily.get((scope, day), 0) + 1
            a.spoke(scope, turn.extra["woke_said"], now)
