"""Ember voice channels: who's in which channel (and since when), and the AI's own call.

Ported from the old Ember Jarvis (jarvis-bots, jarvis_voice.py). The WebRTC part is voice/helper.js (Node, werift + opus), one
child process per call, started on join and stopped on leave. It has no gateway connection of its own: Ember sends slash
commands to a bot's NEWEST connection, so its op 4 / op 40 frames go out through the bot's connection (send_op) and the
VOICE_SERVER_UPDATE / RTC dispatches come back the same way (on_dispatch).

It speaks with Amazon Polly through Read Aloud, like the PBX Jarvis: each AI picks its voice, pitch, speed and boost (AI page,
Voice; the defaults are the phone Jarvis). With voice.transcribe_url set it also listens: speech is cut per person in helper.js, sent to a faster-whisper server
in memory only. What's said to it (its name, or the person it's talking with going on) gets an answer. With chiming in on
(feature voice_chime), the rest of the conversation is kept as a short rolling transcript, in memory only (never stored or
logged, gone when it leaves), so it can follow along and now and then join in by itself (EmberBot.on_overheard decides)."""
import asyncio
import base64
import collections
import contextlib
import io
import json
import logging
import os
import re
import shutil
import time
import wave
from pathlib import Path

log = logging.getLogger("sibyl.voice")

HELPER = Path(__file__).resolve().parent.parent / "voice" / "helper.js"
MAX_SPOKEN = 500   # characters per message (about 35 s of speech)
MAX_QUEUE = 5      # messages waiting to be spoken
JOIN_TIMEOUT = 45
FOLLOW_UP = 12     # seconds after its answer in which the same person can go on without saying its name
READALOUD = "https://support.readaloud.app/ttstool"


def node_path(settings):
    configured = str(settings.get("voice.node") or "").strip()
    if configured:
        return configured
    return "/opt/node/bin/node" if os.path.exists("/opt/node/bin/node") else (shutil.which("node") or "node")


def available(settings):
    """voice can work here: the helper and its packages are installed"""
    return HELPER.exists() and (HELPER.parent / "node_modules" / "werift").exists()


# ── text ──
def speakable(text, limit=MAX_SPOKEN):
    """a chat message -> what to read out: no markdown, links, mentions or emoji, cut at a sentence"""
    t = str(text or "")
    t = re.sub(r"```.*?(```|$)", " code block. ", t, flags=re.S)
    t = re.sub(r"\[([^\]]+)\]\(https?://[^)\s]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", " link ", t)
    t = re.sub(r"<a?:\w+:\w+>|<[@#][!&]?[\w:]+>|(?<!\w):\w{2,32}:(?!\w)", " ", t)
    t = re.sub(r"^\s*(#{1,6}|-#|>+|[-*])\s+", "", t, flags=re.M)
    t = re.sub(r"[*`~|]+|(?<!\w)_+|_+(?!\w)", "", t)
    t = re.sub(r"J\.A\.R\.V\.I\.S\.?", "Jarvis", t, flags=re.I)
    t = re.sub("[\U0001F000-\U0001FAFF☀-➿️‍\x00-\x08\x0b-\x1f]", "", t)  # emoji, and control characters (not allowed in SSML)
    t = re.sub(r"([.!?,:;])?\s*\n+\s*", lambda m: (m.group(1) or ".") + " ", t.strip())
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        cut = t[:limit]
        end = max(cut.rfind(c) for c in (". ", "! ", "? "))
        t = cut[:end + 1] if end > limit // 2 else cut.rsplit(" ", 1)[0]
    return t if re.search(r"\w", t) else ""


_LEAD = r"(?:(?:hey|yo|ok|okay|hi|please|pls|plz|can you|could you|will you|come|go|now|just|and)\s+)*"
_LEAVE = re.compile(rf"{_LEAD}(?:leave|get out of|get off|hop off|exit|disconnect from)(?:\s+(?:the|my|our|this))?\s+(?:vc|voice|call|voice channel|voice chat)(?:\s+(?:please|pls|plz|now|bro|bruh|dude|man|mate|buddy|bud|rn|already))*")
_STOP = re.compile(rf"{_LEAD}(?:stop|stop talking|shut up|be quiet|quiet|hush|silence|never ?mind|enough)(?: (?:please|now))?")
_DEAF = re.compile(rf"{_LEAD}stop listening(?: (?:to (?:me|us)|please|now))*")
_NOISE = {"", "you", "thank you", "thanks for watching", "thank you for watching", "bye", "okay", "ok", "hmm", "mm", "uh", "um", "oh", "so"}  # what whisper makes of noise


def _plain(text):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", str(text).lower())).strip()


def name_pattern(name):
    """the AI's name as speech-to-text spells it: 'Jarvis' also matches jervis / jarvas / jar vis"""
    n = re.sub(r"[^a-z]", "", str(name or "").lower()) or "sibyl"
    if n == "jarvis":
        return re.compile(r"\bj[ae]r?v[aeiu]s+\b|\bjar vis\b", re.I)
    loose = "".join(f"{c}+" if c in "aeiouy" else c for c in n)
    return re.compile(rf"\b{loose}\b", re.I)


def called(text, name):
    return bool(name_pattern(name).search(str(text or "")))


def spoken_intent(text, name):
    """something said to the AI -> 'stop' / 'deaf' / 'leave' / 'name' (only its name) / None (a normal message)"""
    t = re.sub(r"\s+", " ", name_pattern(name).sub(" ", _plain(text))).strip()
    if t in ("", "hey", "hi", "yo", "hello", "ok", "okay"):
        return "name"
    if _STOP.fullmatch(t):
        return "stop"
    if _DEAF.fullmatch(t):
        return "deaf"
    return "leave" if _LEAVE.fullmatch(t) else None


def is_echo(text, said):
    """its own voice coming back through someone's speakers"""
    words, own = _plain(text).split(), set(_plain(said).split())
    return bool(words) and sum(w in own for w in words) >= 0.8 * len(words)


ERRORS = {
    "not_allowed": "not allowed to connect to that voice channel",
    "no_voice_permission": "not allowed to speak in that voice channel",
    "channel_full": "that voice channel is full",
    "timed_out": "timed out in this server",
    "voice_unavailable": "voice isn't set up on this homeserver",
}


def error_text(e):
    return ERRORS.get(str(e), f"couldn't connect to the voice channel ({e})")


# ── speech ──
LANGS = {"australian english": "en-AU", "british english": "en-GB", "us english": "en-US", "indian english": "en-IN",
         "new zealand english": "en-NZ", "south african english": "en-ZA", "welsh english": "en-GB-WLS", "irish english": "en-IE"}
VOICES = [f"Amazon {lang} ({name})" for lang, names in (
    ("Australian English", ("Russell", "Nicole", "Olivia")),
    ("British English", ("Brian", "Amy", "Emma", "Arthur")),
    ("US English", ("Matthew", "Joanna", "Joey", "Justin", "Kendra", "Kimberly", "Salli", "Ivy", "Kevin", "Ruth", "Stephen", "Gregory", "Danielle")),
    ("Indian English", ("Raveena", "Aditi", "Kajal")),
    ("New Zealand English", ("Aria",)),
    ("South African English", ("Ayanda",)),
    ("Irish English", ("Niamh",)),
    ("Welsh English", ("Geraint",)),
) for name in names]


def lang_of(voice_id):
    v = str(voice_id).lower()
    return next((code for name, code in LANGS.items() if name in v), "en-US")


def voice_cfg(cfg):
    """an AI's voice settings, with sane limits"""
    c = dict(cfg or {})

    def num(key, default, lo, hi):
        try:
            return min(max(float(c.get(key, default)), lo), hi)
        except (TypeError, ValueError):
            return default
    return {"name": str(c.get("name") or "Amazon Australian English (Russell)"), "pitch": num("pitch", 1.05, 0.5, 2.0),
            "speed": num("speed", 1.25, 0.5, 2.5), "boost": num("boost", 3.0, 1.0, 6.0)}


def ssml(text):
    safe = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f'<prosody volume="x-loud" rate="medium" pitch="medium">{safe}</prosody>'


async def _readaloud(text, voice_id):
    import aiohttp
    body = [{"voiceId": voice_id, "ssml": f'<speak version="1.0" xml:lang="{lang_of(voice_id)}">{ssml(text)}</speak>'}]
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
        async with s.post(READALOUD + "/createParts", json=body) as r:
            r.raise_for_status()
            code = (await r.json(content_type=None))[0]
        async with s.get(READALOUD + "/getParts", params={"q": code}) as r:
            r.raise_for_status()
            return await r.read()


def mp3_rate(audio):
    """sample rate from the first MPEG frame header (Polly's are 22050, 24000 or 16000)"""
    for i in range(len(audio) - 3):
        if audio[i] == 0xFF and audio[i + 1] & 0xE0 == 0xE0:
            version, rate = (audio[i + 1] >> 3) & 3, (audio[i + 2] >> 2) & 3
            if version != 1 and rate != 3 and audio[i + 1] & 6:
                return (44100, 48000, 32000)[rate] // {3: 1, 2: 2, 0: 4}[version]
    return 22050


def _atempo(x):
    """atempo takes 0.5-2 per step: chain them for anything outside that"""
    steps = []
    while x > 2.0:
        steps.append(2.0)
        x /= 2.0
    while x < 0.5:
        steps.append(0.5)
        x /= 0.5
    return ",".join(f"atempo={round(s, 4)}" for s in steps + [x])


def phone_filter(rate, pitch=1.05, speed=1.25, boost=3.0):
    """the phone Jarvis's sound (tts_to_ulaw in jarvis_agi.py) with its numbers as settings: pitch (asetrate, which also
    speeds it up, so atempo takes that back out), speed, and boost: driven that hard it clips (part of how he sounds),
    then turned back down so it isn't louder than everyone else in the call (x3 then x0.5, like the phones)"""
    return (f"asetrate={int(rate * pitch)},aresample={rate},{_atempo(speed / pitch)},volume={boost},"
            f"aformat=sample_fmts=s16,volume={round(min(1.0, 1.5 / boost), 4)}")


async def to_pcm(audio, cfg=None, fmt=("s16le", "pipe:1")):
    """mp3 -> s16le 48 kHz mono (fmt: what ffmpeg writes, like ("wav", "pipe:1") for a preview)"""
    c = voice_cfg(cfg)
    args = ["ffmpeg", "-v", "error", "-i", "pipe:0", "-filter:a", phone_filter(mp3_rate(audio), c["pitch"], c["speed"], c["boost"]),
            "-f", fmt[0], "-ar", "48000", "-ac", "1", fmt[1]]
    p = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    pcm, err = await p.communicate(audio)
    if p.returncode or not pcm:
        raise RuntimeError("ffmpeg: " + err.decode(errors="replace")[:200])
    return pcm


async def synthesize(text, cfg, fmt=("s16le", "pipe:1")):
    """text -> audio in the AI's voice (cfg: its `voice` settings)"""
    c = voice_cfg(cfg)
    return await to_pcm(await _readaloud(text, c["name"]), c, fmt)


async def transcribe(pcm16, url):
    """s16le 16 kHz mono -> text, by a faster-whisper server (POST <url>/transcribe, a wav file)"""
    import aiohttp
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(pcm16)
    form = aiohttp.FormData()
    form.add_field("file", b.getvalue(), filename="audio.wav", content_type="audio/wav")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
        async with s.post(url.rstrip("/") + "/transcribe", data=form) as r:
            r.raise_for_status()
            return str((await r.json()).get("text") or "").strip()


# ── who is in voice ──
class VoiceStates:
    """per guild, from GUILD_CREATE (voice_states, channels) + VOICE_STATE_UPDATE: who is in which channel, since when"""

    def __init__(self):
        self.guilds = {}    # guild id -> {person: (channel id, is a bot, username, since)}
        self.channels = {}  # guild id -> {channel id: name} (voice channels)
        self.names = {}     # guild id -> server name

    @staticmethod
    def _who(s):  # people bridged in from other platforms all have user id 0
        u = (s.get("member") or {}).get("user") or {}
        uid = str(s["user_id"])
        return (uid if uid != "0" else f"0:{u.get('username')}"), bool(u.get("bot")), u.get("global_name") or u.get("username") or "someone"

    def set_guild(self, d, now=None):
        gid = str(d.get("id"))
        self.names[gid] = d.get("name") or self.names.get(gid) or ""
        if "channels" in d:
            self.channels[gid] = {str(c["id"]): c.get("name") or "voice" for c in d.get("channels") or []
                                  if c.get("type") == 2 or c.get("bonfire_type") == "voice"}
        if "voice_states" in d:
            old = self.guilds.get(gid, {})
            self.guilds[gid] = {}
            for s in d.get("voice_states") or []:
                self.update(dict(s, guild_id=gid), now, old)

    def update(self, s, now=None, old=None):
        if not s.get("guild_id") or s.get("user_id") is None:
            return
        g = self.guilds.setdefault(str(s["guild_id"]), {})
        who, bot, name = self._who(s)
        prev = (old if old is not None else g).get(who)
        if s.get("channel_id"):
            cid = str(s["channel_id"])
            since = prev[3] if prev and prev[0] == cid else (now or time.time())
            g[who] = (cid, bot, name, since)
        else:
            g.pop(who, None)

    def drop_guild(self, gid):
        self.guilds.pop(str(gid), None)
        self.channels.pop(str(gid), None)

    def channel_of(self, gid, uid):
        return self.guilds.get(str(gid), {}).get(str(uid), (None,))[0]

    def people_in(self, gid, cid):
        return sum(1 for c, bot, _, _ in self.guilds.get(str(gid), {}).values() if c == str(cid) and not bot)

    def channel_name(self, gid, cid):
        return self.channels.get(str(gid), {}).get(str(cid)) or "voice"

    def busy(self, gid, now=None):
        """the voice channels with people in them: [(channel id, name, [people], minutes the longest has been there)]"""
        now = now or time.time()
        by = {}
        for c, bot, name, since in self.guilds.get(str(gid), {}).values():
            if not bot:
                by.setdefault(c, []).append((name, since))
        return sorted(((c, self.channel_name(gid, c), [n for n, _ in ppl], int((now - min(s for _, s in ppl)) // 60))
                       for c, ppl in by.items()), key=lambda x: -len(x[2]))

    def find(self, gid, what):
        """a voice channel by id or (part of its) name -> id, or None"""
        w = str(what or "").strip().lstrip("#").lower()
        chans = self.channels.get(str(gid), {})
        if w in chans:
            return w
        exact = [c for c, n in chans.items() if n.lower() == w]
        part = [c for c, n in chans.items() if w and w in n.lower()]
        return (exact or part or [None])[0]


# ── the call ──
class Call:
    """the AI's voice on one Ember connection. Ember gives a bot connection one call at a time."""

    def __init__(self, label, send_op, settings, name, on_spoken=None, voice=dict):
        self.label, self.send_op, self.settings, self.name = label, send_op, settings, name  # settings(): fresh dict
        self.voice = voice  # voice(): the AI's voice settings, read fresh each time it speaks
        self.on_spoken = on_spoken  # on_spoken(call, user, name, text): someone talked to it
        self.listening = False
        self.heard = None
        self.on_overheard = None   # on_overheard(call): someone said something not meant for it (it may chime in)
        self.overheard = collections.deque(maxlen=24)  # (monotonic time, name, text), in memory only
        self.chiming = False
        self.last_chime = 0.0      # monotonic: when it last joined in by itself
        self.since_chime = 0       # lines heard since then
        self.last_talk = 0.0       # monotonic: when anyone (it too) last said something in the call
        self.idle_asked = 0.0      # monotonic: when it was last asked whether to leave a quiet call
        self.said = ""
        self.quiet_at = 0.0
        self.partner, self.partner_until = None, 0.0
        self.states = VoiceStates()
        self.guild = self.channel = self.text_channel = None
        self.text_scope = ""        # the chat its spoken answers belong to (history, memories)
        self.user = None
        self.proc = None
        self.joined = None
        self.lock = asyncio.Lock()
        self.queue = None
        self.speaker = None
        self.tasks = []
        self.alone = None

    @property
    def active(self):
        return self.channel is not None

    def here(self, guild, channel):
        return self.active and str(guild) == self.guild and str(channel) == self.channel

    def stt_url(self):
        return str(self.settings().get("voice.transcribe_url") or "").strip()

    # gateway events
    def gateway_up(self, user):
        self.user = user
        self._put({"t": "gw", "up": True, "user": user})

    def gateway_down(self):
        self.user = None
        self._put({"t": "gw", "up": False})

    def on_dispatch(self, name, d):
        if name in ("VOICE_SERVER_UPDATE", "RTC"):
            self._put({"t": "dispatch", "name": name, "d": d})
        elif name in ("GUILD_CREATE", "GUILD_UPDATE"):
            self.states.set_guild(d)
        elif name == "VOICE_STATE_UPDATE":
            self.states.update(d)
        elif name == "GUILD_DELETE":
            self.states.drop_guild(d.get("id"))
        elif name == "CHANNEL_CREATE" or name == "CHANNEL_UPDATE":
            if d.get("guild_id") and (d.get("type") == 2 or d.get("bonfire_type") == "voice"):
                self.states.channels.setdefault(str(d["guild_id"]), {})[str(d["id"])] = d.get("name") or "voice"
            return
        else:
            return
        self._watch_alone()

    def _watch_alone(self):
        empty = self.active and self.user and not self.states.people_in(self.guild, self.channel)
        if empty and not self.alone:
            self.alone = asyncio.create_task(self._leave_alone())
        elif not empty and self.alone:
            self.alone.cancel()
            self.alone = None

    async def _leave_alone(self):
        await asyncio.sleep(float(self.settings().get("voice.alone_seconds") or 60))
        self.alone = None  # (leave() must not cancel the task it runs in)
        log.info("[%s] nobody left in voice, leaving", self.label)
        await self.leave()

    # the helper process
    def _put(self, o):
        if self.proc and self.proc.returncode is None and not self.proc.stdin.is_closing():
            self.proc.stdin.write(json.dumps(o).encode() + b"\n")

    async def _start(self):
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT")}  # (none of Sibyl's secrets)
        env["JARVIS_VOICE_NAME"] = self.label
        self.proc = await asyncio.create_subprocess_exec(node_path(self.settings()), str(HELPER), stdin=asyncio.subprocess.PIPE,
                                                         stdout=asyncio.subprocess.PIPE, limit=1 << 20, env=env, cwd=str(HELPER.parent))
        self.queue = asyncio.Queue(MAX_QUEUE)
        self.heard = asyncio.Queue(6)
        self.partner, self.said, self.quiet_at = None, "", 0.0
        self.overheard.clear()
        self.since_chime, self.last_chime = 0, time.monotonic()  # (not straight away after joining)
        self.last_talk = self.idle_asked = time.monotonic()
        self.speaker = asyncio.create_task(self._speak(self.queue))
        self.tasks = [asyncio.create_task(self._read(self.proc)), self.speaker, asyncio.create_task(self._understand(self.heard))]
        if self.user:
            self._put({"t": "gw", "up": True, "user": self.user})

    async def _read(self, proc):
        async for line in proc.stdout:
            try:
                m = json.loads(line)
            except ValueError:
                continue
            t = m.get("t")
            if t == "op":
                with contextlib.suppress(Exception):
                    await self.send_op(m["op"], m["d"])
            elif t in ("joined", "join_failed"):
                if self.joined and not self.joined.done():
                    self.joined.set_result(m.get("error") if t == "join_failed" else None)
            elif t == "heard" and self.listening and self.active:
                if self.heard.full():
                    self.heard.get_nowait()
                pcm = base64.b64decode(m["pcm"])
                self.heard.put_nowait((time.monotonic() - len(pcm) / 32000, m["user"], m["name"], pcm))
            elif t == "dropped":
                log.info("[%s] out of voice: %s", self.label, m.get("reason"))
                break
        if self.joined and not self.joined.done():
            self.joined.set_result("helper stopped")
        elif self.proc is proc and self.active:
            asyncio.create_task(self.leave())

    async def _speak(self, queue):
        while True:
            text = await queue.get()
            try:
                pcm = await synthesize(text, self.voice())
                self._put({"t": "say", "id": 0, "pcm": base64.b64encode(pcm).decode()})
                await self.proc.stdin.drain()
                self.said = text
                self.quiet_at = time.monotonic() + len(pcm) / 96000
                self.last_talk = self.quiet_at
                if self.partner:
                    self.partner_until = self.quiet_at + FOLLOW_UP
                await asyncio.sleep(len(pcm) / 96000)
            except Exception as e:  # noqa: BLE001
                log.error("[%s] couldn't speak: %s", self.label, e)

    async def _understand(self, queue):
        """speech-to-text, then: is it for the AI? Everything else is forgotten right here."""
        while True:
            began, user, name, pcm = await queue.get()
            try:
                url = self.stt_url()
                if not url:
                    continue
                text = await transcribe(pcm, url)
                if not self.listening or (began < self.quiet_at + 1 and is_echo(text, self.said)):
                    continue
                if _plain(text) in _NOISE:
                    continue
                self.overheard.append((time.monotonic(), name, text))
                self.last_talk = time.monotonic()
                self.since_chime += 1
                if not called(text, self.name()) and (user != self.partner or began > self.partner_until):
                    if self.on_overheard and not self.chiming:
                        asyncio.create_task(self._chime())  # (it keeps listening while it thinks)
                    continue
                self.partner, self.partner_until = user, time.monotonic() + 60
                await self.on_spoken(self, user, name, text)
            except Exception as e:  # noqa: BLE001
                log.error("[%s] couldn't understand someone: %s: %s", self.label, type(e).__name__, e)

    async def _chime(self):
        self.chiming = True
        try:
            await self.on_overheard(self)
        except Exception as e:  # noqa: BLE001
            log.error("[%s] chiming in failed: %s: %s", self.label, type(e).__name__, e)
        finally:
            self.chiming = False

    def transcript(self, limit=16, within=600):
        """the conversation it overheard lately, as lines (nothing older than `within` seconds)"""
        now = time.monotonic()
        return "\n".join(f"{n}: {t}" for at, n, t in list(self.overheard)[-limit:] if now - at <= within)

    def busy_speaking(self):
        return time.monotonic() < self.quiet_at or bool(self.queue and not self.queue.empty())

    # what the AI uses
    def listen(self, on):
        self.listening = bool(on) and bool(self.stt_url())
        self.partner = None
        self._put({"t": "listen", "on": self.listening})

    def hush(self):
        while self.queue and not self.queue.empty():
            self.queue.get_nowait()
        if self.speaker:
            self.speaker.cancel()
            with contextlib.suppress(ValueError):
                self.tasks.remove(self.speaker)
            self.speaker = asyncio.create_task(self._speak(self.queue))
            self.tasks.append(self.speaker)
        self.partner, self.quiet_at = None, time.monotonic()
        self._put({"t": "stop"})

    async def join(self, guild, channel, text_channel, text_scope=""):
        """raises RuntimeError(reason) when it doesn't work"""
        async with self.lock:
            if self.active:
                await self._stop()
            try:
                await self._start()
                self.joined = asyncio.get_running_loop().create_future()
                self.listening = bool(self.stt_url())
                self._put({"t": "join", "guild": str(guild), "channel": str(channel), "listen": self.listening})
                error = await asyncio.wait_for(self.joined, JOIN_TIMEOUT)
            except asyncio.TimeoutError:
                error = "timed out"
            except OSError as e:
                error = str(e)
            except asyncio.CancelledError:
                await self._stop()
                raise
            finally:
                self.joined = None
            if error:
                log.warning("[%s] joining voice channel %s failed: %s", self.label, channel, error)
                await self._stop()
                raise RuntimeError(error)
            self.guild, self.channel, self.text_channel, self.text_scope = str(guild), str(channel), str(text_channel), text_scope
            log.info("[%s] in voice channel %s", self.label, channel)
        self._watch_alone()

    def say(self, text):
        """queue something to say -> False when there's nothing to say or too much is waiting"""
        text = speakable(text)
        if not self.active or not text:
            return False
        try:
            self.queue.put_nowait(text)
        except asyncio.QueueFull:
            return False
        return True

    async def leave(self):
        async with self.lock:
            await self._stop()

    async def _stop(self):
        self.overheard.clear()
        self.since_chime = 0
        self.guild = self.channel = self.text_channel = None
        self.text_scope = ""
        self.listening = False
        if self.alone:
            self.alone.cancel()
            self.alone = None
        proc = self.proc
        if proc and proc.returncode is None:
            self._put({"t": "leave"})
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.stdin.drain(), 2)
                await asyncio.sleep(0.3)
        if proc and self.user:
            with contextlib.suppress(Exception):
                await self.send_op(4, {"channel_id": None})
        self.proc = None
        for t in self.tasks:
            if t is not asyncio.current_task():
                t.cancel()
        self.tasks = []
        if proc and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
