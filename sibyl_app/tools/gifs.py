"""Reaction GIFs for the [gif: ...] tag, the way the Ember GIF picker finds them.

Two places to look, in order:
  1. Ember: the bot owner's Saved Media GIFs (GET /users/@me/owner-gifs) and Ember's GIF search (GET /gifs/search). An Ember
     bot uses its own token; Discord and Fluxer bots use the Ember token set in the web UI (Settings, GIFs), if there is one.
  2. Klipy, straight, with the Klipy API key from the web UI.
The bot gets a list of saved GIF names in its prompt and picks one by name, or describes one to search for."""
import logging
import random
import re
import time
from collections import deque

import aiohttp

log = logging.getLogger("sibyl.gifs")
ANY = "surprise"
_WORD = re.compile(r"[^\W_]+")
_FILLER = {"a", "an", "the", "of", "and", "in", "with", "to", "is", "gif", "gifs", "meme", "reaction", "my", "me"}
_ASK = re.compile(r"\b(?:send|post|show|give|drop|find|want|need)\b(?:\s+\w+){0,4}?\s+(?:an?\s+|some\s+|the\s+)?gifs?\b", re.I)
_NO = re.compile(r"\b(?:don'?t|do not|stop|no more|never|without)\b", re.I)


def words(text):
    return {w for w in _WORD.findall(str(text or "").lower()) if w not in _FILLER}


def clean_name(name):
    name = re.sub(r"\.(gif|mp4|webp|webm)$", "", str(name or ""), flags=re.I)
    return re.sub(r"\s+", " ", re.sub(r"[_\-]+", " ", name)).strip()[:60]


LINK = re.compile(r"https?://(?:[\w-]+\.)*(?:tenor\.com|klipy\.com|giphy\.com)/\S*|https?://\S+\.gif(?:\?\S*)?", re.I)


def blocked(words_list, *texts):
    """one of the never-send words (comma or line separated) is in a GIF's name or link"""
    flat = lambda t: re.sub(r"[\W_]+|%20", "", str(t).lower())
    hay = flat(" ".join(map(str, texts)))
    return any(flat(w) and flat(w) in hay for w in re.split(r"[,\n]", words_list or ""))


def asked(text):
    """the message asks for a gif -> True"""
    m = _ASK.search(str(text or ""))
    return bool(m) and not _NO.search(str(text)[:m.start()][-25:])


def _urls(data):
    """every media link in a JSON reply (Klipy's shape changes between versions, so look everywhere)"""
    found = []
    def walk(v):
        if isinstance(v, dict):
            for k in ("gif", "url", "webp", "mp4"):
                x = v.get(k)
                if isinstance(x, str) and re.match(r"https://\S+\.(?:gif|webp|mp4)(?:\?|$)", x):
                    found.append(x)
                    return
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk(data)
    return found


class Library:
    REFRESH = 600

    def __init__(self, ember_api="", ember_token="", klipy_key=""):
        self.ember_api = ember_api.rstrip("/")
        self.ember_token = ember_token
        self.klipy_key = klipy_key
        self.user_api = ""    # a normal Nookara account: its own GIF search (Nookara's /chat/gifs, Klipy behind it)
        self.user_token = ""
        self.saved = []   # [(name, url)]
        self.at = 0.0
        self.recent = deque(maxlen=12)

    async def _ember(self, path, **params):
        headers = {"Authorization": f"Bot {self.ember_token}", "User-Agent": "Sibyl/2.0"}
        async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=8)) as s:
            async with s.get(self.ember_api + path, params=params) as r:
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status}")
                return (await r.json(content_type=None)).get("gifs") or []

    async def load(self):
        if self.ember_token and time.time() - self.at > self.REFRESH:
            try:
                self.saved = [(clean_name(g.get("name")), g["url"]) for g in await self._ember("/users/@me/owner-gifs") if g.get("url")]
                self.at = time.time()
            except Exception as e:  # noqa: BLE001 - it can talk without gifs
                log.warning("couldn't read the saved gifs: %s", e)
                self.at = time.time() - self.REFRESH + 60
        return self.saved

    async def names(self, never=""):
        return list(dict.fromkeys(n for n, u in await self.load() if n and u not in self.recent and not blocked(never, n, u)))

    def _best_saved(self, query, saved):
        want = words(query)
        if not want:
            return None
        best, top = [], 0.0
        for name, url in saved:
            have = words(name)
            hit = len(want & have)
            if not hit or hit / len(want) < 0.6:
                continue
            score = hit / len(want) + hit / max(1, len(have))
            if score > top + 1e-9:
                best, top = [], score
            if score >= top - 1e-9:
                best.append(url)
        fresh = [u for u in best if u not in self.recent]
        return random.choice(fresh or best) if best else None

    async def search(self, query):
        if self.user_token:
            try:
                headers = {"Authorization": f"Bearer {self.user_token}", "User-Agent": "Mozilla/5.0 Ember"}
                async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=8)) as s:
                    async with s.get(self.user_api.rstrip("/") + "/chat/gifs", params={"q": query}) as r:
                        if r.status == 200:
                            found = [g["url"] for g in ((await r.json(content_type=None)) or {}).get("gifs") or [] if g.get("url")]
                            if found:
                                return found[:10]
                        else:
                            log.warning("nookara gif search HTTP %s", r.status)
            except Exception as e:  # noqa: BLE001
                log.warning("nookara gif search failed: %s", e)
        if self.ember_token:
            try:
                found = [g["url"] for g in (await self._ember("/gifs/search", q=query))[:10] if g.get("url")]
                if found:
                    return found
            except Exception as e:  # noqa: BLE001
                log.warning("ember gif search failed: %s", e)
        if self.klipy_key:
            try:
                url = f"https://api.klipy.com/api/v1/{self.klipy_key}/gifs/search"
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as s:
                    async with s.get(url, params={"q": query, "per_page": 10, "customer_id": "sibyl"}) as r:
                        if r.status == 200:
                            return _urls(await r.json(content_type=None))[:10]
                        log.warning("klipy search HTTP %s", r.status)
            except Exception as e:  # noqa: BLE001
                log.warning("klipy search failed: %s", e)
        return []

    async def find(self, query, saved_only=False, never=""):
        """what the model wrote in the tag -> a link, or None"""
        query = re.sub(r"\s+", " ", str(query or "")).strip(" .,'\"")[:80]
        saved = [(n, u) for n, u in await self.load() if not blocked(never, n, u)]
        pick = None
        if blocked(never, query):  # (a search would find them under other names)
            query = ""
        if query.lower() not in (ANY, "random", "any", ""):
            pick = self._best_saved(query, saved)
            if not pick and not saved_only:
                found = [u for u in await self.search(query) if u not in self.recent and not blocked(never, u)]
                pick = random.choice(found[:6]) if found else None
        if not pick and saved:
            pick = random.choice([u for _, u in saved if u not in self.recent] or [u for _, u in saved])
        if pick:
            self.recent.append(pick)
        return pick

    def available(self):
        return bool(self.ember_token or self.klipy_key or self.user_token)


def prompt(names, planned, saved_only=False):
    """the [GIFS] part of the system prompt"""
    lines = ["\n[GIFS]: you can send a reaction gif: write [gif: name] on its own line. at most one per reply, never a link."]
    if names:
        sample = names[:]
        random.shuffle(sample)
        lines.append("pick a name from this list when one fits: " + "; ".join(sample[:60]) + ".")
    lines.append("[gif: surprise] sends a random one." if saved_only else
                 "or describe one to search for, like [gif: happy dance]. [gif: surprise] sends a random one.")
    lines.append("this reply: send a gif with it." if planned else "no gif in this reply unless they ask for one.")
    return " ".join(lines) + "\n"
