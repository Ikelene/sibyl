"""The web UI's server: a JSON API behind a password, plus the static page in web/static.

Local network only, unless you say otherwise. A request counts as local when it comes straight from a loopback or private
(LAN) address, names a local host, and carries no proxy headers. Anything that came through a Cloudflare tunnel, a reverse
proxy or a forwarded port is remote, and remote requests get nothing at all (not even the page) until remote access is set
up from the local network: its own username and password, separate from the local admin password. First-run setup, the
admin password and the remote access login itself can only be changed locally.

Changing state also needs the session cookie (SameSite=Strict) and an X-Sibyl header, which a page on another site can't send."""
import base64
import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
import time
from pathlib import Path

from aiohttp import web

from .. import CREATOR, NAME, REPO_URL, activity, plugins, slang, voice
from ..brain import Turn
from ..manager import PLATFORMS
from ..providers import KINDS, Provider, mask
from ..platforms.base import BotBase, NullTyping
from ..store import AI_DEFAULTS, BOT_DEFAULTS, merged
from ..tools import email as mail
from ..version import credits_plain, info

log = logging.getLogger("sibyl.web")
STATIC = Path(__file__).parent / "static"
COOKIE = "sibyl_session"
SESSION_DAYS = 14
REMOTE_SESSION_DAYS = 2
SECRET_SETTINGS = {"email.password", "computer.github_token", "forge.token", "gifs.klipy_key", "gifs.ember_token"}
KEEP = "__keep__"
# any of these means the request went through something (Cloudflare, nginx, Caddy, a tunnel) on its way here
PROXY_HEADERS = ("CF-Connecting-IP", "CF-Ray", "CF-Visitor", "CF-IPCountry", "CDN-Loop", "True-Client-IP", "X-Forwarded-For",
                 "X-Forwarded-Host", "X-Forwarded-Proto", "X-Real-IP", "Forwarded", "Via")
LOCAL_HOST = re.compile(r"^(?:localhost|[a-z0-9-]+|[a-z0-9.-]+\.(?:local|lan|home|internal|localdomain|home\.arpa))$", re.I)
LOCAL_ONLY = ("/api/setup", "/api/password", "/api/remote")
OPEN = ("/api/state", "/api/login", "/api/setup")
# what counts as the local network (Python's own is_private also takes in documentation and other reserved ranges)
LAN = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
                                          "::1/128", "fc00::/7", "fe80::/10")]

DENIED = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Sibyl</title><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0B0A12;color:#F2ECE0;font:15px/1.6 system-ui,sans-serif}
div{max-width:440px;padding:32px;border:1px solid #2E2A3D;background:#12111C}b{color:#FFC53D}</style></head><body><div>
<b>Sibyl's web UI only answers on its local network.</b><p>Remote access (through a tunnel, proxy or forwarded port) is off.
Its owner can turn it on from the local network, under Settings, Remote access.</p></div></body></html>"""


def _hash(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def _check(password, stored):
    try:
        salt, _ = stored.split("$", 1)
        return hmac.compare_digest(_hash(password, base64.b64decode(salt)), stored)
    except (ValueError, TypeError):
        return False


def is_local(request):
    """straight from the LAN or this machine, to a local name, with no proxy in between"""
    if any(h in request.headers for h in PROXY_HEADERS):
        return False
    try:
        ip = ipaddress.ip_address(str(request.remote or "").split("%", 1)[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if not any(ip in net for net in LAN):
        return False
    host = (request.host or "").rsplit(":", 1)[0].strip("[]")
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return bool(LOCAL_HOST.match(host))


def client_ip(request):
    """for throttling sign-ins: the real visitor behind a proxy when there is one"""
    return (request.headers.get("CF-Connecting-IP") or request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            or request.remote or "?")


class App:
    def __init__(self, store, manager, router, updates):
        self.store, self.manager, self.router, self.updates = store, manager, router, updates
        self.fails = {}  # ip -> [times] for login throttling

    # ---- sessions: "local" ones only work locally, "remote" ones only through the remote login ----
    def _secret(self):
        s = self.store.get("web.secret")
        if not s:
            s = secrets.token_hex(32)
            self.store.set("web.secret", s)
        return s.encode()

    def _remote_ready(self):
        return bool(self.store.get("web.remote_user", "") and self.store.get("web.remote_hash", ""))

    def _sig(self, exp, scope):
        # the password hashes are part of the signature: changing a password signs those sessions out
        key = self.store.get("web.password_hash") if scope == "local" else \
            self.store.get("web.remote_user", "") + self.store.get("web.remote_hash", "")
        return hmac.new(self._secret(), f"{exp}.{scope}.{key}".encode(), "sha256").hexdigest()

    def _token(self, scope):
        exp = str(int(time.time()) + (SESSION_DAYS if scope == "local" else REMOTE_SESSION_DAYS) * 86400)
        return f"{exp}.{scope}.{self._sig(exp, scope)}"

    def _valid(self, request):
        local = is_local(request)
        try:
            exp, scope, sig = request.cookies.get(COOKIE, "").split(".", 2)
            if scope != ("local" if local else "remote") or (scope == "remote" and not self._remote_ready()):
                return False
            return int(exp) > time.time() and hmac.compare_digest(sig, self._sig(exp, scope))
        except (ValueError, AttributeError):
            return False

    @web.middleware
    async def guard(self, request, handler):
        path = request.path
        local = is_local(request)
        if not local and not self._remote_ready():
            log.warning("refused a remote request for %s from %s (remote access is off)", path, client_ip(request))
            if path.startswith("/api/"):
                return web.json_response({"error": "this web UI only answers on its local network"}, status=403)
            return web.Response(text=DENIED, content_type="text/html", status=403)
        if not local and path.startswith(LOCAL_ONLY):
            return web.json_response({"error": "that can only be changed from the local network"}, status=403)
        if request.method not in ("GET", "HEAD") and path.startswith("/api/") and request.headers.get("X-Sibyl") != "1":
            return web.json_response({"error": "missing header"}, status=403)
        if path.startswith("/api/") and path not in OPEN and not self._valid(request):
            return web.json_response({"error": "sign in first"}, status=401)
        try:
            return await handler(request)
        except web.HTTPException:
            raise
        except (ValueError, KeyError) as e:
            return web.json_response({"error": str(e)}, status=400)

    def _login_response(self, request):
        local = is_local(request)
        days = SESSION_DAYS if local else REMOTE_SESSION_DAYS
        resp = web.json_response({"ok": True})
        resp.set_cookie(COOKIE, self._token("local" if local else "remote"), max_age=days * 86400, httponly=True, samesite="Strict",
                        secure=not local or request.secure)
        return resp

    # ---- auth ----
    async def state(self, request):
        local = is_local(request)
        return web.json_response({"setup": not self.store.get("web.password_hash"), "signed_in": self._valid(request),
                                  "local": local, "name": NAME})

    async def setup(self, request):
        if self.store.get("web.password_hash"):
            return web.json_response({"error": "already set up"}, status=403)
        body = await request.json()
        pw = str(body.get("password") or "")
        if len(pw) < 8:
            return web.json_response({"error": "use at least 8 characters"}, status=400)
        self.store.set("web.password_hash", _hash(pw))
        log.info("admin password set")
        return self._login_response(request)

    async def login(self, request):
        ip = client_ip(request)
        local = is_local(request)
        now = time.time()
        limit, window = (8, 600) if local else (5, 1800)
        recent = [t for t in self.fails.get(ip, []) if now - t < window]
        if len(recent) >= limit:
            return web.json_response({"error": "too many tries, wait a while"}, status=429)
        body = await request.json()
        if local:
            ok = _check(str(body.get("password") or ""), self.store.get("web.password_hash"))
        else:
            user_ok = hmac.compare_digest(str(body.get("username") or "").strip().lower(), self.store.get("web.remote_user", "").lower())
            ok = _check(str(body.get("password") or ""), self.store.get("web.remote_hash", "")) and user_ok
        if not ok:
            self.fails[ip] = recent + [now]
            log.warning("failed %s web sign-in from %s", "local" if local else "REMOTE", ip)
            return web.json_response({"error": "wrong username or password" if not local else "wrong password"}, status=403)
        self.fails.pop(ip, None)
        if not local:
            log.info("remote web sign-in from %s", ip)
        return self._login_response(request)

    async def logout(self, request):
        resp = web.json_response({"ok": True})
        resp.del_cookie(COOKIE)
        return resp

    async def password(self, request):
        body = await request.json()
        if not _check(str(body.get("current") or ""), self.store.get("web.password_hash")):
            return web.json_response({"error": "the current password is wrong"}, status=403)
        new = str(body.get("new") or "")
        if len(new) < 8:
            return web.json_response({"error": "use at least 8 characters"}, status=400)
        self.store.set("web.password_hash", _hash(new))
        return self._login_response(request)

    # ---- remote access (only from the local network: the guard sees to that) ----
    async def remote(self, request):
        if request.method == "GET":
            return web.json_response({"enabled": self._remote_ready(), "username": self.store.get("web.remote_user", "")})
        if request.method == "DELETE":
            self.store.set("web.remote_user", "")
            self.store.set("web.remote_hash", "")
            log.warning("remote web access turned off")
            return web.json_response({"ok": True})
        body = await request.json()
        user = str(body.get("username") or "").strip()
        pw = str(body.get("password") or "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,40}", user):
            raise ValueError("pick a username: 3 to 40 letters, numbers, dots, dashes or underscores")
        if len(pw) < 12:
            raise ValueError("a remote password needs at least 12 characters")
        if _check(pw, self.store.get("web.password_hash")):
            raise ValueError("use a different password from the local admin one")
        self.store.set("web.remote_user", user)
        self.store.set("web.remote_hash", _hash(pw))
        log.warning("remote web access turned on for %s", user)
        return web.json_response({"ok": True})

    # ---- overview ----
    async def meta(self, request):
        return web.json_response({"name": NAME, "creator": CREATOR, "repo": REPO_URL, "version": info(), "credits": credits_plain(),
                                  "kinds": KINDS, "platforms": PLATFORMS, "plugins": plugins.available(), "bot_defaults": BOT_DEFAULTS,
                                  "ai_defaults": AI_DEFAULTS, "slang_default": slang.as_text(), "voices": voice.VOICES})

    async def overview(self, request):
        bots = [dict(self._bot_out(b), **self.manager.status(b["id"])) for b in self.store.bots()]
        since = time.time() - 86400
        usage = self.store.usage_summary(since)
        ps = {p["id"]: p for p in self.store.providers()}
        for u in usage:
            p = ps.get(u["provider_id"]) or {}
            u["provider"], u["kind"] = p.get("name", "deleted"), p.get("kind", "")
        errors = self.store.q("SELECT * FROM logs WHERE level IN ('error','warning') ORDER BY id DESC LIMIT 8")
        counts = {
            "memories": self.store.one("SELECT COUNT(*) AS n FROM memories")["n"],
            "conversations": self.store.one("SELECT COUNT(DISTINCT bot_id || scope) AS n FROM history")["n"],
            "providers": len(self.store.providers()), "chains": len(self.store.chains()),
        }
        return web.json_response({"version": info(), "updates": self.updates.state, "bots": bots, "usage": usage,
                                  "errors": errors, "counts": counts})

    async def check_updates(self, request):
        return web.json_response(await self.updates.check())

    # ---- bots ----
    @staticmethod
    def _bot_out(b):
        b = dict(b)
        b["token"] = mask(b["token"])
        return b

    async def bots(self, request):
        return web.json_response([dict(self._bot_out(b), **self.manager.status(b["id"])) for b in self.store.bots()])

    def _bot_in(self, body, old=None):
        platform = body.get("platform") or (old or {}).get("platform")
        if platform not in PLATFORMS:
            raise ValueError("pick a platform")
        name = str(body.get("name") or "").strip()
        if not name:
            raise ValueError("give the bot a name")
        owner = str(body.get("owner_id") or "").strip()
        if not owner:
            raise ValueError("the owner ID is required: the bot DMs that person about updates")
        token = str(body.get("token") or "")
        if old and token in ("", KEEP) or token == mask(old["token"] if old else ""):
            token = old["token"] if old else ""
        if not token:
            raise ValueError("the bot token is required")
        cfg = merged(BOT_DEFAULTS, body.get("config") or {})
        return {"id": (old or {}).get("id"), "name": name, "platform": platform, "token": token.strip(), "owner_id": owner,
                "enabled": bool(body.get("enabled", True)), "config": cfg}

    async def create_bot(self, request):
        bid = self.store.save_bot(self._bot_in(await request.json()))
        log.info("bot %s added", bid, extra={"bot": bid})
        self.manager.start(bid)
        return web.json_response({"id": bid})

    async def update_bot(self, request):
        bid = int(request.match_info["id"])
        old = self.store.bot(bid)
        if not old:
            raise web.HTTPNotFound()
        self.store.save_bot(self._bot_in(await request.json(), old))
        await self.manager.restart(bid)
        return web.json_response({"ok": True})

    async def delete_bot(self, request):
        bid = int(request.match_info["id"])
        await self.manager.stop(bid)
        self.store.delete_bot(bid)
        return web.json_response({"ok": True})

    async def restart_bot(self, request):
        bid = int(request.match_info["id"])
        await self.manager.restart(bid)
        return web.json_response({"ok": True})

    async def conversations(self, request):
        bid = int(request.match_info["id"])
        return web.json_response(self.store.conversations(bid))

    async def conversation(self, request):
        bid = int(request.match_info["id"])
        scope = request.query.get("scope", "")
        if request.method == "DELETE":
            self.store.clear_history(bid, scope)
            return web.json_response({"ok": True})
        return web.json_response(self.store.history(bid, scope, 200))

    # ---- the AI (persona, models, style, features: shared by every bot) ----
    def _ai_key(self, request):
        key = request.query.get("key", "")
        if key and key not in self.store.ai_keys():
            raise web.HTTPNotFound(text="no AI with that key")
        return key

    async def ai(self, request):
        key = self._ai_key(request)
        if request.method == "PUT":
            body = await request.json()
            if not str(body.get("name") or "").strip():
                raise ValueError("give the AI a name")
            # over what's saved now: a page opened before an update doesn't know the new settings and mustn't reset them
            self.store.save_ai(merged(self.store.ai(key), body), key)
            log.info("AI settings saved for %s (its bots use them from their next message)", key or "the main AI")
            return web.json_response({"ok": True})
        return web.json_response(self.store.ai(key))

    async def ais(self, request):
        """GET: every AI, the main one first. POST {name, copy?}: a new one (a copy of `copy`'s settings, or the defaults)"""
        if request.method == "POST":
            body = await request.json()
            name = str(body.get("name") or "").strip()
            if not name:
                raise ValueError("give the AI a name")
            base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24] or "ai"
            key, n = base, 2
            while key in self.store.ai_keys():
                key, n = f"{base}-{n}", n + 1
            start = self.store.ai(str(body.get("copy") or "")) if body.get("copy") is not None else merged(AI_DEFAULTS, {})
            self.store.save_ai(dict(start, name=name), key)
            return web.json_response({"key": key})
        return web.json_response(self.store.ais())

    async def delete_ai(self, request):
        key = request.match_info["key"]
        users = [b["name"] for b in self.store.bots() if (b["config"].get("ai") or "") == key]
        if users:
            raise ValueError(f"these bots are this AI: {', '.join(users)}. point them at another one first")
        self.store.delete_ai(key)
        return web.json_response({"ok": True})

    async def voice_preview(self, request):
        """the AI's voice with the settings on the page, as a wav to play there"""
        body = await request.json()
        text = voice.speakable(str(body.get("text") or "")[:300]) or "hello, this is how i sound in a voice channel"
        try:
            wav = await voice.synthesize(text, body.get("voice") or {}, fmt=("wav", "pipe:1"))
        except Exception as e:  # noqa: BLE001
            return web.json_response({"error": f"couldn't make the preview: {e}"}, status=502)
        return web.Response(body=wav, content_type="audio/wav")

    async def playground(self, request):
        """talk to the AI from the web UI: no bot has to be running (own conversation, owner rights)"""
        key = self._ai_key(request)
        scope = f"web:playground:{key}" if key else "web:playground"
        body = await request.json()
        if body.get("reset"):
            self.store.clear_history(0, scope)
            return web.json_response({"ok": True})
        bot = WebBot({"id": 0, "name": self.store.ai(key)["name"], "platform": "web", "token": "", "owner_id": "web-owner",
                      "enabled": True, "config": dict(BOT_DEFAULTS, ai=key)}, self.store, self.router)
        turn = Turn(bot=bot, scope=scope, text=str(body.get("text") or "")[:4000], author_id="web-owner",
                    author_name="owner (web UI)", is_dm=True, owner_space=True)
        try:
            reply = await bot.brain.respond(turn)
        except Exception as e:  # noqa: BLE001
            return web.json_response({"error": str(e)}, status=502)
        return web.json_response({"messages": reply.messages, "gif": reply.gif, "ui": reply.ui and reply.ui["ui"],
                                  "meta": reply.meta, "notes": reply.notes})

    # ---- providers + chains ----
    @staticmethod
    def _provider_out(p):
        p = dict(p)
        p["keys"] = [mask(k) for k in p["keys"]]
        return p

    async def providers(self, request):
        return web.json_response([self._provider_out(p) for p in self.store.providers()])

    def _provider_in(self, body, old=None):
        kind = body.get("kind")
        if kind not in KINDS:
            raise ValueError("pick a provider type")
        old_keys = (old or {}).get("keys") or []
        keys = []
        for k in body.get("keys") or []:
            k = str(k).strip()
            if not k:
                continue
            match = next((o for o in old_keys if mask(o) == k), None)  # a masked key sent back = keep that key
            keys.append(match or k)
        return {"id": (old or {}).get("id"), "name": str(body.get("name") or KINDS[kind]["label"]).strip(), "kind": kind,
                "base_url": str(body.get("base_url") or "").strip(), "keys": keys, "enabled": bool(body.get("enabled", True)),
                "extra": body.get("extra") or {}}

    async def create_provider(self, request):
        return web.json_response({"id": self.store.save_provider(self._provider_in(await request.json()))})

    async def update_provider(self, request):
        pid = int(request.match_info["id"])
        old = self.store.provider(pid)
        if not old:
            raise web.HTTPNotFound()
        self.store.save_provider(self._provider_in(await request.json(), old))
        return web.json_response({"ok": True})

    async def delete_provider(self, request):
        self.store.delete_provider(int(request.match_info["id"]))
        return web.json_response({"ok": True})

    async def provider_models(self, request):
        p = self.store.provider(int(request.match_info["id"]))
        if not p:
            raise web.HTTPNotFound()
        try:
            return web.json_response(await Provider(p).models())
        except Exception as e:  # noqa: BLE001
            return web.json_response({"error": str(e)}, status=502)

    async def provider_test(self, request):
        p = self.store.provider(int(request.match_info["id"]))
        body = await request.json()
        if not p or not body.get("model"):
            raise ValueError("pick a model to test")
        return web.json_response(await self.router.test(p, body["model"]))

    async def chains(self, request):
        return web.json_response(self.store.chains())

    def _chain_in(self, body, cid=None):
        name = str(body.get("name") or "").strip()
        if not name or " " in name:
            raise ValueError("a chain needs a one-word name (people type it in the model command)")
        steps = [{"provider": int(s["provider"]), "model": str(s["model"]).strip()} for s in body.get("steps") or [] if s.get("provider") and s.get("model")]
        return {"id": cid, "name": name, "steps": steps, "note": str(body.get("note") or "")}

    async def create_chain(self, request):
        try:
            return web.json_response({"id": self.store.save_chain(self._chain_in(await request.json()))})
        except Exception as e:  # noqa: BLE001 - (a name that's taken)
            return web.json_response({"error": str(e)}, status=400)

    async def update_chain(self, request):
        self.store.save_chain(self._chain_in(await request.json(), int(request.match_info["id"])))
        return web.json_response({"ok": True})

    async def delete_chain(self, request):
        self.store.delete_chain(int(request.match_info["id"]))
        return web.json_response({"ok": True})

    # ---- memories ----
    async def memories(self, request):
        q = request.query
        bot = int(q["bot"]) if q.get("bot") else None
        return web.json_response(self.store.memories(bot, q.get("scope") or None, q.get("q", ""), limit=int(q.get("limit", 500)),
                                                     ai=q.get("ai") if "ai" in q else None))

    async def create_memory(self, request):
        b = await request.json()
        text = str(b.get("text") or "").strip()
        if not text:
            raise ValueError("write the memory")
        mid = self.store.add_memory(int(b["bot_id"]) if b.get("bot_id") else None, str(b.get("scope") or "global"), text,
                                    str(b.get("subject") or ""), source="web", ai=str(b.get("ai") or ""))
        return web.json_response({"id": mid})

    async def update_memory(self, request):
        b = await request.json()
        self.store.update_memory(int(request.match_info["id"]), str(b.get("text") or "").strip(), b.get("subject"), b.get("scope"))
        return web.json_response({"ok": True})

    async def delete_memory(self, request):
        self.store.delete_memory(int(request.match_info["id"]))
        return web.json_response({"ok": True})

    # ---- reports the AI filed, and the people it won't answer ----
    async def reports(self, request):
        status = request.query.get("status", "open")
        return web.json_response({"reports": self.store.reports(None if status == "all" else status), "blocked": self.store.blocked()})

    async def update_report(self, request):
        """{"action": "dismiss" | "block" | "reopen"}. Block also closes every open report about that person."""
        rid = int(request.match_info["id"])
        b = await request.json()
        rep = self.store.one("SELECT * FROM reports WHERE id = ?", (rid,))
        if not rep:
            raise ValueError("no such report")
        action = b.get("action")
        if action == "block":
            self.store.block_user(rep["platform"], rep["user_id"], rep["user_name"], rep["reason"])
            for r in self.store.reports("open", limit=1000):
                if r["platform"] == rep["platform"] and r["user_id"] == rep["user_id"]:
                    self.store.set_report_status(r["id"], "blocked")
        elif action in ("dismiss", "reopen"):
            self.store.set_report_status(rid, "dismissed" if action == "dismiss" else "open")
        else:
            raise ValueError("dismiss, block or reopen")
        return web.json_response({"ok": True})

    async def unblock(self, request):
        b = await request.json()
        self.store.unblock_user(str(b.get("platform") or ""), str(b.get("user_id") or ""))
        return web.json_response({"ok": True})

    # ---- activity: what it's doing right now, and its sandboxes ----
    def _sandbox(self):
        from ..brain import sandbox_for
        return sandbox_for(self.store)

    async def activity(self, request):
        box, now = self._sandbox(), time.time()
        boxes = []
        for scope, s in sorted(box.live.items(), key=lambda kv: -kv[1]["used"]):
            lock = box.locks.get(scope)
            boxes.append({"scope": scope, "name": s["name"], "born": s["born"], "used": s["used"],
                          "busy": bool(lock and lock.locked()), "repos": sorted(s.get("repos") or {}),
                          "sites": sorted(s.get("sites") or {})})
        names = {b["id"]: b["name"] for b in self.store.bots()}
        snap = activity.snapshot()
        for j in snap["live"] + snap["recent"]:
            j["bot_name"] = names.get(j["bot_id"], "")
        return web.json_response(dict(snap, sandbox={
            "live": boxes, "max": int(box._n("computer.max_containers", 6)), "idle_minutes": box._n("computer.idle_minutes", 30),
            "max_hours": box._n("computer.max_hours", 4), "isolated_at": box.isolated_at, "now": now}))

    async def stop_job(self, request):
        body = await request.json()
        try:
            aid = int(body.get("id"))
        except (TypeError, ValueError):
            return web.json_response({"error": "which one?"}, status=400)
        if not activity.stop(aid):
            return web.json_response({"error": "it already finished"}, status=404)
        log.info("answer %s stopped from the web page", aid)
        return web.json_response({"ok": True})

    async def stop_sandbox(self, request):
        body = await request.json()
        scope = str(body.get("scope") or "")
        box = self._sandbox()
        if scope not in box.live:
            return web.json_response({"error": "that sandbox is already gone"}, status=404)
        await box.remove(scope)
        log.info("sandbox for %s stopped from the web page", scope)
        return web.json_response({"ok": True})

    # ---- logs ----
    async def logs(self, request):
        q = request.query
        return web.json_response(self.store.logs(int(q.get("after", 0)), q.get("level") or None,
                                                 int(q["bot"]) if q.get("bot") else None, q.get("q", ""), int(q.get("limit", 300))))

    # ---- settings ----
    async def settings(self, request):
        s = self.store.settings()
        out = {k: v for k, v in s.items() if k == "web.search_url" or not k.startswith(("web.", "updates.notified"))}
        for k in SECRET_SETTINGS:
            out[k] = KEEP if s.get(k) else ""
        return web.json_response(out)

    async def save_settings(self, request):
        body = flatten(await request.json())  # the page sends {"email": {"host": ...}}; settings are kept as "email.host"
        for k, v in body.items():
            if (k.startswith("web.") and k != "web.search_url") or k == "updates.notified" or k not in self.store.settings():
                continue
            if k in SECRET_SETTINGS and v == KEEP:
                continue
            self.store.set(k, v)
        return web.json_response({"ok": True, "note": "bots pick up GIF settings when they restart"})

    async def email_test(self, request):
        body = await request.json()
        try:
            await mail.send(self.store.settings(), str(body.get("to") or ""), "Sibyl test email", "Email from Sibyl works.")
        except Exception as e:  # noqa: BLE001
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"ok": True})

    async def index(self, request):
        return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


def flatten(d, prefix=""):
    """{"email": {"host": "x"}} -> {"email.host": "x"}"""
    out = {}
    for k, v in (d or {}).items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(flatten(v, key + "."))
        else:
            out[key] = v
    return out


class WebBot(BotBase):
    """the web UI's stand-in for a chat platform, for the playground"""
    platform = "web"

    def typing(self, turn):
        return NullTyping()


@web.middleware
async def security_headers(request, handler):
    resp = await handler(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    if request.path.startswith("/static/"):
        resp.headers.setdefault("Cache-Control", "no-cache")  # check for a newer file every time (a LAN, so it's cheap): updates show at once
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("Content-Security-Policy",
                            "default-src 'self'; img-src 'self' https: data:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'")
    return resp


async def serve(store, manager, router, updates, host, port):
    a = App(store, manager, router, updates)
    app = web.Application(middlewares=[security_headers, a.guard], client_max_size=2 * 1024 * 1024)
    r = app.router
    r.add_get("/", a.index)
    r.add_get("/api/state", a.state)
    r.add_post("/api/setup", a.setup)
    r.add_post("/api/login", a.login)
    r.add_post("/api/logout", a.logout)
    r.add_post("/api/password", a.password)
    r.add_route("*", "/api/remote", a.remote)
    r.add_get("/api/meta", a.meta)
    r.add_get("/api/overview", a.overview)
    r.add_get("/api/activity", a.activity)
    r.add_post("/api/activity/sandbox/stop", a.stop_sandbox)
    r.add_post("/api/activity/stop", a.stop_job)
    r.add_post("/api/updates/check", a.check_updates)
    r.add_get("/api/bots", a.bots)
    r.add_post("/api/bots", a.create_bot)
    r.add_put("/api/bots/{id}", a.update_bot)
    r.add_delete("/api/bots/{id}", a.delete_bot)
    r.add_post("/api/bots/{id}/restart", a.restart_bot)
    r.add_get("/api/bots/{id}/conversations", a.conversations)
    r.add_route("*", "/api/bots/{id}/conversation", a.conversation)
    r.add_route("*", "/api/ai", a.ai)
    r.add_post("/api/ai/playground", a.playground)
    r.add_post("/api/voice/preview", a.voice_preview)
    r.add_route("*", "/api/ais", a.ais)
    r.add_delete("/api/ais/{key}", a.delete_ai)
    r.add_get("/api/providers", a.providers)
    r.add_post("/api/providers", a.create_provider)
    r.add_put("/api/providers/{id}", a.update_provider)
    r.add_delete("/api/providers/{id}", a.delete_provider)
    r.add_get("/api/providers/{id}/models", a.provider_models)
    r.add_post("/api/providers/{id}/test", a.provider_test)
    r.add_get("/api/chains", a.chains)
    r.add_post("/api/chains", a.create_chain)
    r.add_put("/api/chains/{id}", a.update_chain)
    r.add_delete("/api/chains/{id}", a.delete_chain)
    r.add_get("/api/memories", a.memories)
    r.add_post("/api/memories", a.create_memory)
    r.add_put("/api/memories/{id}", a.update_memory)
    r.add_delete("/api/memories/{id}", a.delete_memory)
    r.add_get("/api/reports", a.reports)
    r.add_put("/api/reports/{id}", a.update_report)
    r.add_post("/api/blocked/remove", a.unblock)
    r.add_get("/api/logs", a.logs)
    r.add_get("/api/settings", a.settings)
    r.add_put("/api/settings", a.save_settings)
    r.add_post("/api/email/test", a.email_test)
    r.add_static("/static/", STATIC)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    log.info("web UI on http://%s:%s", host, port)
    return runner
