"""Everything Sibyl keeps lives in one SQLite file: settings, providers, model chains, bots, memories, chat history and logs.

Calls are synchronous and short. SQLite in WAL mode with one connection behind a lock is plenty for a chat bot, and it keeps
the install free of a database server and of extra packages."""
import copy
import json
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS providers (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, kind TEXT NOT NULL, base_url TEXT NOT NULL DEFAULT '',
    keys TEXT NOT NULL DEFAULT '[]', enabled INTEGER NOT NULL DEFAULT 1, extra TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS chains (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, steps TEXT NOT NULL DEFAULT '[]', note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS bots (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, platform TEXT NOT NULL, token TEXT NOT NULL DEFAULT '',
    owner_id TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1, config TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id INTEGER, scope TEXT NOT NULL, subject TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'chat', created REAL NOT NULL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS memories_scope ON memories (bot_id, scope);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id INTEGER NOT NULL, scope TEXT NOT NULL, role TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '', content TEXT NOT NULL, ts REAL NOT NULL);
CREATE INDEX IF NOT EXISTS history_scope ON history (bot_id, scope, id);
CREATE TABLE IF NOT EXISTS prefs (bot_id INTEGER NOT NULL, scope TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (bot_id, scope, key));
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, level TEXT NOT NULL, bot_id INTEGER, source TEXT NOT NULL,
    message TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS logs_ts ON logs (id);
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, bot_id INTEGER, provider_id INTEGER, model TEXT NOT NULL,
    ok INTEGER NOT NULL, ms INTEGER NOT NULL, error TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS usage_ts ON usage (ts);
CREATE TABLE IF NOT EXISTS emojis (bot_id INTEGER NOT NULL, place TEXT NOT NULL, name TEXT NOT NULL, eid TEXT NOT NULL,
    PRIMARY KEY (bot_id, place, name));
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, bot_id INTEGER, platform TEXT NOT NULL, user_id TEXT NOT NULL,
    user_name TEXT NOT NULL DEFAULT '', scope TEXT NOT NULL DEFAULT '', message TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'open');
CREATE INDEX IF NOT EXISTS reports_status ON reports (status, id);
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id INTEGER NOT NULL, scope TEXT NOT NULL, ts REAL NOT NULL, text TEXT NOT NULL,
    box TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS actions_scope ON actions (bot_id, scope, id);
CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id INTEGER NOT NULL, scope TEXT NOT NULL, due REAL NOT NULL, what TEXT NOT NULL,
    author_id TEXT NOT NULL DEFAULT '', author_name TEXT NOT NULL DEFAULT '', guild_id TEXT NOT NULL DEFAULT '',
    channel_id TEXT NOT NULL DEFAULT '', is_dm INTEGER NOT NULL DEFAULT 0, owner_space INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL, status TEXT NOT NULL DEFAULT 'waiting');
CREATE INDEX IF NOT EXISTS schedules_due ON schedules (status, due);
CREATE TABLE IF NOT EXISTS blocked (platform TEXT NOT NULL, user_id TEXT NOT NULL, user_name TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '', ts REAL NOT NULL, PRIMARY KEY (platform, user_id));
"""

DEFAULT_SETTINGS = {
    "web.password_hash": "",
    "web.secret": "",
    "web.remote_user": "",
    "web.remote_hash": "",
    "updates.check": True,
    "updates.interval_hours": 6,
    "updates.branch": "main",
    "gifs.klipy_key": "",
    "gifs.ember_token": "",
    "gifs.ember_api": "https://nookara.cc/chat/api/v1",
    "web.search_url": "",
    "email.host": "",
    "email.port": 587,
    "email.security": "starttls",
    "email.username": "",
    "email.password": "",
    "email.from": "",
    "email.allowed": "",
    "email.owner_only": True,
    "email.imap_host": "",          # reading mail ([inbox], [mail]): empty = off. Same username + password as sending
    "email.imap_port": 993,
    "email.imap_folder": "INBOX",
    "email.read_owner_only": True,  # anyone else asking the bot to read the owner's mail is the obvious risk
    "computer.github_token": "",    # opens the pull requests; only ever used inside Sibyl's own process, never in a container
    "computer.github_allowed": "",  # owner, owner/*, or owner/repo, comma separated ('' = any repo the token can reach)
    "privacy.redact": "",           # never reaches the AI or the chat (plus this machine's own public address, found by itself)
    "forge.url": "",                # its own account on a Forgejo / Gitea server: [push] makes its repos there, [pr] works there too
    "forge.user": "",
    "forge.token": "",              # an access token of that account; stays in Sibyl, never in a sandbox
    "forge.allowed": "",            # repos it may open PRs on there, like computer.github_allowed ('' = any)
    "computer.host_domain": "",     # hosted sites live at <name>.<this domain>
    "computer.host_scheme": "https",
    "computer.host_style": "subdomain",  # "path": <domain>/<name>/ (one hostname, no wildcard DNS or certificate needed)
    "computer.image": "sibyl-sandbox",
    "computer.command_seconds": 60,
    "computer.idle_minutes": 30,
    "computer.memory": "1g",
    "computer.cpus": "1.0",
    "computer.disk_mb": 512,
    "computer.site_days": 14,
    "logs.keep_days": 14,
    "history.keep_days": 30,
    "voice.node": "",               # Ember voice: the node binary for voice/helper.js ('' = /opt/node/bin/node or node on PATH)
    "voice.transcribe_url": "",     # speech-to-text: a faster-whisper server with POST /transcribe ('' = it only talks, never listens)
    "voice.alone_seconds": 60,      # leaves a voice channel after this long with nobody in it
}

# the AI itself: one personality, one set of models, features and memories, shared by every bot. Edited on the web UI's AI page.
# The main AI is the `ai` setting; more AIs (other personalities, like a persona that passes for a normal user) live in the
# `ais` setting under a short key, and a bot picks one with its `ai` config ('' = the main one).
AI_DEFAULTS = {
    "name": "Sibyl",
    "nicknames": "",          # other names people call it by, comma separated: saying one counts like saying its name
    "persona": "You are Sibyl, a sharp, friendly AI that hangs out in this chat. You are helpful, a little witty, and you keep it real.",
    "knowledge": "",          # things it should know (your projects, docs links...): added to every prompt
    "chain": "",              # chain name; '' = the first chain
    "ui_chain": "",           # the chain that writes Ember dynamic UI ('' = the main one)
    "web_chain": "",          # answers once search / browse results are in ('' = the main one)
    "email_chain": "",        # writes the emails it sends ('' = the chat model's own draft goes out)
    "computer_chain": "",     # the model that drives the computer, once it starts using it ('' = the main one)
    "autonomy_chain": "",     # decides whether to answer, react or stay quiet: a cheap, fast model ('' = the main one)
    "autonomy": {
        "chatty": 40,          # 0-100: scales how often it takes an interest in messages nobody addressed to it
        "followup_minutes": 5,  # after it speaks, the next messages in that channel count as follow-ups for this long
        "spont_min": 30,       # minutes of quiet before it may say something unprompted
        "spont_max": 180,
        "spont_per_day": 3,    # at most this many unprompted messages per channel per day
        "cooldown": 45,        # seconds between its unprompted words in one channel
        "quiet_start": "23:00",  # quiet hours: no unprompted words, only direct pings get answers
        "quiet_end": "08:00",
        "timezone": "America/Edmonton",
        "owner_always": True,  # its owner's pings and name always get an answer
        "allow": "",           # channel ids it may act on its own in ('' = all)
        "deny": "",            # channel ids it never acts on its own in
        "free_min": 45,        # free will: it wakes up on its own every free_min..free_max minutes and may do something
        "free_max": 120,
        "vc_minutes": 5,       # people in a voice channel this long count as "hanging out in voice" (free will may join them)
        "vc_chime_seconds": 45,  # in a call: at least this long between joining in by itself
        "vc_idle_minutes": 10,   # nothing said in its call this long: it thinks about leaving (3x this: it leaves)
    },
    "images_chain": "",       # answers messages with pictures in them, a model that can see ('' = the main one)
    "history": 24,
    "style": {
        "enabled": True,
        "max_messages": 3,
        "max_words": 0,         # 0 = no cap on one message
        "lowercase": False,
        "typing_min": 0.6,
        "typing_max": 2.2,
        # human habits, applied to what goes out (whatever the model wrote)
        "no_end_period": False,   # drop the full stop at the end of a message
        "drop_apostrophes": 0.0,  # 0-1: how often "don't" becomes "dont" in a message
        "typo_rate": 0.0,         # 0-1 per word, at most one typo per message
        "fix_typos": 0.0,         # 0-1: how often it notices a typo and edits the message to fix it
        "emojis": True,           # off: no emojis or kaomoji in its messages (taken out if the model writes them anyway)
        "slang": False,           # shown a few gen z slang words each reply (or the ones the person used) to work in
        "slang_chance": 0.6,
        "slang_words": "",        # this AI's own word list (`word = meaning | example` per line); '' = the built-in one
    },
    "features": {
        "memories": True,
        "memories_everywhere": False,  # off: memories are only read in the owner's servers and DMs
        "gifs": False,
        "gif_chance": 0.15,
        "gif_ember_saved_only": False,  # Ember: only GIFs from the owner's picker (Saved Media), never a search
        "gif_never": "",  # words: a GIF with one in its name or link is never sent
        "ui": False,
        "web": False,
        "email": False,
        "inbox": False,        # read the connected mailbox ([inbox], [mail]); owner only unless Settings says otherwise
        "computer": False,    # a sandboxed computer: runs code, clones repos, hosts sites, opens pull requests
        "browser": True,      # with the computer on: a real headless browser in it ([browser], screenshots)
        "images": True,
        "autonomy": False,    # chooses for itself whether to answer, react, or speak up
        "reactions": True,    # may react to messages with an emoji ([react: x])
        "verbose": False,      # show its work: each tool it runs gets a line in chat, edited when it finishes
        "reports": True,       # may flag people (block dodging, prompt injection...) for the owner: Reports page
        "skip": True,          # may choose to send nothing at all when a message doesn't need an answer
        "other_bots": False,     # sees other bots' messages and may choose to answer them (never forced; capped so two bots can't loop)
        "third_options": False,  # Jarvis's "secret third options": his replies swap hot/cold -> pord, accept/decline -> sicnorp, etc.
        "edits": False,          # may change its last message with [edit: new text], like a person fixing what they sent
        "schedule": True,        # may set itself tasks for later ([schedule: tomorrow 9am | what]) and is woken up for them
        "free_will": False,      # wakes up on its own now and then (nobody asked) and may talk, use a tool, schedule or join voice
        "voice": False,          # Ember: sees who's in voice channels, can join ([voice: join name]) and talks/listens there
        "voice_chime": True,     # in a call (with listening on): follows the conversation and now and then joins in by itself
    },
    "plugins": "",            # comma-separated plugin names from plugins/
    # how it sounds in Ember voice channels: Amazon Polly through Read Aloud, like the PBX Jarvis. The defaults ARE the phone
    # Jarvis (pitch 1.05, 1.25x speed, driven x3 so it clips a little)
    "voice": {
        "name": "Amazon Australian English (Russell)",
        "pitch": 1.05,   # 0.5-2: 1 = the voice as it is
        "speed": 1.25,   # 0.5-2.5: 1 = normal speed
        "boost": 3.0,    # 1-6: how hard it's driven (above 1 it clips, the phone sound); loudness stays about the same
    },
}

# a bot is only the integration: how the AI plugs into one chat service account
BOT_DEFAULTS = {
    "prefix": "s!",
    "reply_mode": "mention",  # mention | all | chance | off
    "reply_chance": 0.08,
    "channels": "",           # comma-separated ids it may talk in ('' = everywhere)
    "owner_username": "",     # Ember: user ids differ per instance, so the owner is also known by username
    "notify_updates": True,
    "ai": "",                 # which AI this account is: '' = the main one, else a key from the AIs list
    "ember": {"discovery_url": "https://chat.nookara.cc/bot/discovery", "multi_instance": True,
              "dms_discovery_url": "https://nookara.cc/chat/api/discovery"},
    "fluxer": {"discovery_url": "https://fluxer.app/.well-known/fluxer",
               "emoji_guild": ""},  # the one server holding its function icons, used everywhere (empty: per guild, owner's only)
    # a Nookara account that is a normal user (not a bot): its sign-in token, then the Ember servers that account has joined
    "nookara": {"url": "https://nookara.cc", "mobile": False, "instances": ""},
}
AI_KEYS = set(AI_DEFAULTS) - {"name"}


def merged(base, over):
    """deep-merge two config dicts (over wins); keys only in `over` are kept. Always a fresh copy: changing what comes back
    never touches the defaults (that leaked one test's settings into every store made after it)"""
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = merged(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def _moved(ai):
    """settings that moved since an AI was saved: slang was a feature, now it's part of the AI's chat style"""
    feats = (ai or {}).get("features") or {}
    if not any(k in feats for k in ("slang", "slang_chance", "slang_words")):
        return ai
    ai = copy.deepcopy(ai)
    style = ai.setdefault("style", {})
    for k in ("slang", "slang_chance", "slang_words"):
        if k in ai["features"]:
            style.setdefault(k, ai["features"].pop(k))
    return ai


class Store:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        self.migrate()

    def migrate(self):
        """Sibyl 2.0 kept persona, models, style and features per bot. They belong to the AI now: the first bot that has
        them hands them over (if the AI isn't set up yet), and every bot keeps only its integration settings."""
        rows = self.q("SELECT id, name, config FROM bots ORDER BY id")
        old = [(r, json.loads(r["config"])) for r in rows]
        if any(AI_KEYS & set(cfg) for _, cfg in old):
            if self.one("SELECT 1 FROM settings WHERE key = 'ai'") is None:
                first, cfg = next((r, c) for r, c in old if AI_KEYS & set(c))
                self.set("ai", merged(AI_DEFAULTS, dict({k: v for k, v in cfg.items() if k in AI_KEYS}, name=first["name"])))
            for r, cfg in old:
                self.run("UPDATE bots SET config = ? WHERE id = ?", (json.dumps({k: v for k, v in cfg.items() if k not in AI_KEYS}), r["id"]))
            self.run("UPDATE memories SET bot_id = NULL")  # memories are the AI's, not one bot's
        if not any(c["name"] == "ai" for c in self.q("PRAGMA table_info(memories)")):
            self.run("ALTER TABLE memories ADD COLUMN ai TEXT NOT NULL DEFAULT ''")  # whose memory: '' = the main AI

    # ---- the AIs ----
    def ai(self, key=""):
        """the AI `key` names ('' or one that's gone: the main one), with every default filled in"""
        extra = (self.get("ais", {}) or {}).get(key) if key else None
        return merged(AI_DEFAULTS, _moved(extra if extra is not None else (self.get("ai", {}) or {})))

    def save_ai(self, ai, key=""):
        clean = merged(AI_DEFAULTS, {k: v for k, v in (ai or {}).items() if k in AI_DEFAULTS})
        if not key:
            self.set("ai", clean)
            return
        ais = self.get("ais", {}) or {}
        ais[key] = clean
        self.set("ais", ais)

    def ai_keys(self):
        return list((self.get("ais", {}) or {}).keys())

    def ais(self):
        """[{key, name}], the main AI first"""
        return [{"key": "", "name": self.ai()["name"]}] + [{"key": k, "name": self.ai(k)["name"]} for k in self.ai_keys()]

    def delete_ai(self, key):
        ais = self.get("ais", {}) or {}
        if key and ais.pop(key, None) is not None:
            self.set("ais", ais)
            self.run("DELETE FROM memories WHERE ai = ?", (key,))

    def q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def run(self, sql, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            return cur.lastrowid

    # ---- settings ----
    def get(self, key, default=None):
        row = self.one("SELECT value FROM settings WHERE key = ?", (key,))
        if row is None:
            return DEFAULT_SETTINGS.get(key, default)
        return json.loads(row["value"])

    def set(self, key, value):
        self.run("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, json.dumps(value)))

    def settings(self):
        out = dict(DEFAULT_SETTINGS)
        for r in self.q("SELECT key, value FROM settings"):
            out[r["key"]] = json.loads(r["value"])
        return out

    # ---- providers ----
    @staticmethod
    def _provider(r):
        if r:
            r["keys"] = json.loads(r["keys"])
            r["extra"] = json.loads(r["extra"])
            r["enabled"] = bool(r["enabled"])
        return r

    def providers(self):
        return [self._provider(r) for r in self.q("SELECT * FROM providers ORDER BY id")]

    def provider(self, pid):
        return self._provider(self.one("SELECT * FROM providers WHERE id = ?", (pid,)))

    def save_provider(self, p):
        args = (p["name"], p["kind"], p.get("base_url", ""), json.dumps(p.get("keys", [])), int(p.get("enabled", True)),
                json.dumps(p.get("extra", {})))
        if p.get("id"):
            self.run("UPDATE providers SET name=?, kind=?, base_url=?, keys=?, enabled=?, extra=? WHERE id=?", args + (p["id"],))
            return p["id"]
        return self.run("INSERT INTO providers (name, kind, base_url, keys, enabled, extra) VALUES (?,?,?,?,?,?)", args)

    def delete_provider(self, pid):
        self.run("DELETE FROM providers WHERE id = ?", (pid,))

    # ---- chains ----
    def chains(self):
        rows = self.q("SELECT * FROM chains ORDER BY id")
        for r in rows:
            r["steps"] = json.loads(r["steps"])
        return rows

    def chain(self, name):
        rows = self.chains()
        if not rows:
            return None
        return next((c for c in rows if c["name"] == name), None) if name else rows[0]

    def save_chain(self, c):
        if c.get("id"):
            self.run("UPDATE chains SET name=?, steps=?, note=? WHERE id=?", (c["name"], json.dumps(c["steps"]), c.get("note", ""), c["id"]))
            return c["id"]
        return self.run("INSERT INTO chains (name, steps, note) VALUES (?,?,?)", (c["name"], json.dumps(c["steps"]), c.get("note", "")))

    def delete_chain(self, cid):
        self.run("DELETE FROM chains WHERE id = ?", (cid,))

    # ---- bots ----
    @staticmethod
    def _bot(r):
        if r:
            r["config"] = merged(BOT_DEFAULTS, {k: v for k, v in json.loads(r["config"]).items() if k not in AI_KEYS})
            r["enabled"] = bool(r["enabled"])
        return r

    def bots(self):
        return [self._bot(r) for r in self.q("SELECT * FROM bots ORDER BY id")]

    def bot(self, bid):
        return self._bot(self.one("SELECT * FROM bots WHERE id = ?", (bid,)))

    def save_bot(self, b):
        args = (b["name"], b["platform"], b.get("token", ""), str(b.get("owner_id", "")), int(b.get("enabled", True)),
                json.dumps({k: v for k, v in (b.get("config") or {}).items() if k not in AI_KEYS}))
        if b.get("id"):
            self.run("UPDATE bots SET name=?, platform=?, token=?, owner_id=?, enabled=?, config=? WHERE id=?", args + (b["id"],))
            return b["id"]
        return self.run("INSERT INTO bots (name, platform, token, owner_id, enabled, config) VALUES (?,?,?,?,?,?)", args)

    def delete_bot(self, bid):
        with self.lock:
            for t in ("bots WHERE id", "history WHERE bot_id", "prefs WHERE bot_id", "memories WHERE bot_id", "emojis WHERE bot_id"):
                self.db.execute(f"DELETE FROM {t} = ?", (bid,))

    # ---- memories ----
    def memories(self, bot_id=None, scope=None, search="", limit=500, ai=None):
        sql, args = "SELECT * FROM memories WHERE 1=1", []
        if bot_id is not None:
            sql += " AND (bot_id = ? OR bot_id IS NULL)"
            args.append(bot_id)
        if ai is not None:
            sql += " AND ai = ?"
            args.append(ai)
        if scope is not None:
            sql += " AND scope = ?"
            args.append(scope)
        if search:
            sql += " AND (text LIKE ? OR subject LIKE ?)"
            args += [f"%{search}%"] * 2
        return self.q(sql + " ORDER BY updated DESC LIMIT ?", args + [limit])

    def add_memory(self, bot_id, scope, text, subject="", source="chat", ai=""):
        now = time.time()
        dupe = self.one("SELECT id FROM memories WHERE bot_id IS ? AND ai = ? AND scope = ? AND lower(text) = lower(?)",
                        (bot_id, ai or "", scope, text))
        if dupe:
            self.run("UPDATE memories SET updated = ? WHERE id = ?", (now, dupe["id"]))
            return dupe["id"]
        return self.run("INSERT INTO memories (bot_id, scope, subject, text, source, created, updated, ai) VALUES (?,?,?,?,?,?,?,?)",
                        (bot_id, scope, subject, text, source, now, now, ai or ""))

    def update_memory(self, mid, text, subject=None, scope=None):
        row = self.one("SELECT * FROM memories WHERE id = ?", (mid,))
        if not row:
            return
        self.run("UPDATE memories SET text = ?, subject = ?, scope = ?, updated = ? WHERE id = ?",
                 (text, row["subject"] if subject is None else subject, row["scope"] if scope is None else scope, time.time(), mid))

    def delete_memory(self, mid):
        self.run("DELETE FROM memories WHERE id = ?", (mid,))

    # ---- history ----
    def history(self, bot_id, scope, limit):
        rows = self.q("SELECT role, author, content, ts FROM history WHERE bot_id = ? AND scope = ? ORDER BY id DESC LIMIT ?",
                      (bot_id, scope, limit))
        return rows[::-1]

    def add_history(self, bot_id, scope, role, content, author=""):
        self.run("INSERT INTO history (bot_id, scope, role, author, content, ts) VALUES (?,?,?,?,?,?)",
                 (bot_id, scope, role, author, content, time.time()))

    def clear_history(self, bot_id, scope=None):
        if scope is None:
            self.run("DELETE FROM history WHERE bot_id = ?", (bot_id,))
            self.run("DELETE FROM actions WHERE bot_id = ?", (bot_id,))
        else:
            self.run("DELETE FROM history WHERE bot_id = ? AND scope = ?", (bot_id, scope))
            self.run("DELETE FROM actions WHERE bot_id = ? AND scope = ?", (bot_id, scope))

    # ---- tasks the AI scheduled for itself: at `due` it wakes up in that chat with "Scheduled task: <what>"
    def add_schedule(self, bot_id, turn, due, what):
        return self.run("INSERT INTO schedules (bot_id, scope, due, what, author_id, author_name, guild_id, channel_id, is_dm, owner_space, "
                        "created) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (bot_id, turn.scope, float(due), str(what)[:1000], str(turn.author_id or ""), str(turn.author_name or ""),
                         str(turn.guild_id or ""), str(turn.channel_id or ""), int(bool(turn.is_dm)), int(bool(turn.owner_space)),
                         time.time()))

    def schedules(self, bot_id=None, scope=None, status="waiting", limit=50):
        sql, args = "SELECT * FROM schedules WHERE status = ?", [status]
        if bot_id is not None:
            sql, args = sql + " AND bot_id = ?", args + [bot_id]
        if scope is not None:
            sql, args = sql + " AND scope = ?", args + [scope]
        return self.q(sql + " ORDER BY due LIMIT ?", args + [limit])

    def due_schedules(self, bot_id, now):
        return self.q("SELECT * FROM schedules WHERE bot_id = ? AND status = 'waiting' AND due <= ? ORDER BY due", (bot_id, now))

    def set_schedule_status(self, sid, status, bot_id=None, scope=None):
        sql, args = "UPDATE schedules SET status = ? WHERE id = ?", [status, int(sid)]
        if bot_id is not None:
            sql, args = sql + " AND bot_id = ?", args + [bot_id]
        if scope is not None:
            sql, args = sql + " AND scope = ?", args + [scope]
        with self.lock:
            return self.db.execute(sql, args).rowcount

    # ---- what the AI did with its tools, so it remembers between messages (box: the sandbox it happened in, '' = outside it)
    def add_action(self, bot_id, scope, text, box="", keep=60):
        self.run("INSERT INTO actions (bot_id, scope, ts, text, box) VALUES (?,?,?,?,?)", (bot_id, scope, time.time(), str(text)[:300], box))
        self.run("DELETE FROM actions WHERE bot_id = ? AND scope = ? AND id NOT IN (SELECT id FROM actions WHERE bot_id = ? AND scope = ? "
                 "ORDER BY id DESC LIMIT ?)", (bot_id, scope, bot_id, scope, keep))

    def actions(self, bot_id, scope, limit=20, since=0):
        rows = self.q("SELECT ts, text, box FROM actions WHERE bot_id = ? AND scope = ? AND ts >= ? ORDER BY id DESC LIMIT ?",
                        (bot_id, scope, since, limit))
        return rows[::-1]

    def conversations(self, bot_id):
        return self.q("SELECT scope, COUNT(*) AS messages, MAX(ts) AS last FROM history WHERE bot_id = ? GROUP BY scope ORDER BY last DESC LIMIT 200",
                      (bot_id,))

    # ---- per-channel prefs (model chain picked with a command, etc.) ----
    def pref(self, bot_id, scope, key, default=None):
        row = self.one("SELECT value FROM prefs WHERE bot_id = ? AND scope = ? AND key = ?", (bot_id, scope, key))
        return json.loads(row["value"]) if row else default

    def set_pref(self, bot_id, scope, key, value):
        if value is None:
            self.run("DELETE FROM prefs WHERE bot_id = ? AND scope = ? AND key = ?", (bot_id, scope, key))
        else:
            self.run("INSERT INTO prefs (bot_id, scope, key, value) VALUES (?,?,?,?) ON CONFLICT(bot_id, scope, key) DO UPDATE SET value = excluded.value",
                     (bot_id, scope, key, json.dumps(value)))

    # ---- the status-line emojis a bot uploaded or learned. place: "app" (Discord), "ember:<host>", "fluxer:<guild>" ----
    def emojis(self, bot_id, place):
        return {r["name"]: r["eid"] for r in self.q("SELECT name, eid FROM emojis WHERE bot_id = ? AND place = ?", (bot_id, place))}

    def set_emojis(self, bot_id, place, ids):
        """replaces what the bot knows for one place with `ids` ({name: emoji id})"""
        with self.lock:
            self.db.execute("DELETE FROM emojis WHERE bot_id = ? AND place = ?", (bot_id, place))
            self.db.executemany("INSERT INTO emojis (bot_id, place, name, eid) VALUES (?,?,?,?)",
                                [(bot_id, place, n, str(e)) for n, e in ids.items()])

    # ---- reports the AI filed about people, and the people it won't answer ----
    def add_report(self, bot_id, platform, user_id, user_name, scope, message, reason):
        """one per person per channel while it's still open: a second flag adds its reason to the first"""
        old = self.one("SELECT * FROM reports WHERE status = 'open' AND platform = ? AND user_id = ? AND scope = ?",
                       (platform, str(user_id), scope))
        if old:
            msg = (old["message"] + "\n---\n" + message)[-4000:]
            why = old["reason"] if reason in old["reason"] else (old["reason"] + "; " + reason)[:1000]
            self.run("UPDATE reports SET message = ?, reason = ?, ts = ? WHERE id = ?", (msg, why, time.time(), old["id"]))
            return old["id"]
        return self.run("INSERT INTO reports (ts, bot_id, platform, user_id, user_name, scope, message, reason) VALUES (?,?,?,?,?,?,?,?)",
                        (time.time(), bot_id, platform, str(user_id), user_name[:100], scope, message[:4000], reason[:1000]))

    def reports(self, status="open", limit=200):
        sql, args = "SELECT * FROM reports", []
        if status:
            sql += " WHERE status = ?"
            args.append(status)
        return self.q(sql + " ORDER BY id DESC LIMIT ?", args + [limit])

    def set_report_status(self, rid, status):
        self.run("UPDATE reports SET status = ? WHERE id = ?", (status, rid))

    def block_user(self, platform, user_id, user_name="", reason=""):
        self.run("INSERT INTO blocked (platform, user_id, user_name, reason, ts) VALUES (?,?,?,?,?) ON CONFLICT(platform, user_id) "
                 "DO UPDATE SET user_name = excluded.user_name, reason = excluded.reason", (platform, str(user_id), user_name[:100], reason[:500], time.time()))

    def unblock_user(self, platform, user_id):
        self.run("DELETE FROM blocked WHERE platform = ? AND user_id = ?", (platform, str(user_id)))

    def is_blocked(self, platform, user_id):
        return self.one("SELECT 1 FROM blocked WHERE platform = ? AND user_id = ?", (platform, str(user_id))) is not None

    def blocked(self):
        return self.q("SELECT * FROM blocked ORDER BY ts DESC")

    # ---- logs + usage ----
    def log(self, level, source, message, bot_id=None):
        return self.run("INSERT INTO logs (ts, level, bot_id, source, message) VALUES (?,?,?,?,?)",
                        (time.time(), level, bot_id, source, message[:4000]))

    def logs(self, after=0, level=None, bot_id=None, search="", limit=300):
        sql, args = "SELECT * FROM logs WHERE id > ?", [after]
        if level:
            sql += " AND level = ?"
            args.append(level)
        if bot_id is not None:
            sql += " AND bot_id = ?"
            args.append(bot_id)
        if search:
            sql += " AND message LIKE ?"
            args.append(f"%{search}%")
        return self.q(sql + " ORDER BY id DESC LIMIT ?", args + [limit])[::-1]

    def add_usage(self, bot_id, provider_id, model, ok, ms, error=""):
        self.run("INSERT INTO usage (ts, bot_id, provider_id, model, ok, ms, error) VALUES (?,?,?,?,?,?,?)",
                 (time.time(), bot_id, provider_id, model, int(ok), int(ms), error[:300]))

    def usage_summary(self, since):
        return self.q("SELECT provider_id, model, SUM(ok) AS ok, SUM(1 - ok) AS failed, CAST(AVG(ms) AS INTEGER) AS avg_ms "
                      "FROM usage WHERE ts > ? GROUP BY provider_id, model ORDER BY ok DESC", (since,))

    def prune(self):
        now = time.time()
        self.run("DELETE FROM logs WHERE ts < ?", (now - float(self.get("logs.keep_days")) * 86400,))
        self.run("DELETE FROM usage WHERE ts < ?", (now - 30 * 86400,))
        self.run("DELETE FROM history WHERE ts < ?", (now - float(self.get("history.keep_days")) * 86400,))
