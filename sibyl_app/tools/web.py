"""Web search and page reading for the [search: ...] and [browse: ...] tags.

Search uses a SearXNG instance when one is set in the web UI (Settings, its JSON API), otherwise DuckDuckGo's HTML page.
Browsing refuses private, loopback and link-local addresses, so nobody in a chat can make the bot read your LAN.

With SIBYL_EGRESS_ADDR set (the address of a VPN tunnel, see deploy/sandbox-net.sh) every fetch here binds to it, so the
pages someone points the bot at see the tunnel's far end, never this machine's address. If the tunnel is down the bind
fails and the fetch fails: there is no fallback to the normal route."""
import asyncio
import base64
import html
import ipaddress
import os
import re
import socket
from urllib.parse import parse_qs, unquote, urlparse

import aiohttp
from yarl import URL

UA = "Mozilla/5.0 (compatible; SibylBot/2.0; +https://github.com/Ikelene/sibyl)"
MAX_BYTES = 2_000_000
EGRESS_ADDR = os.environ.get("SIBYL_EGRESS_ADDR", "").strip()
# search engines give bots junk or a captcha; a plain browser's headers get real results
SEARCH_HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
                  "Accept-Language": "en-US,en;q=0.9"}


def session(bind=True, **kw):
    """an aiohttp session for fetches someone in a chat chose: bound to the VPN address when there is one"""
    kw.setdefault("timeout", aiohttp.ClientTimeout(total=20))
    kw.setdefault("headers", {"User-Agent": UA})
    if bind and EGRESS_ADDR:
        kw["connector"] = aiohttp.TCPConnector(local_addr=(EGRESS_ADDR, 0))
    return aiohttp.ClientSession(**kw)


async def search(query, searx_url="", n=6):
    """-> [{"title", "url", "snippet"}]"""
    query = query.strip()[:300]
    if not query:
        return []
    # searches skip the VPN: the search engine isn't chosen by anyone in the chat (so it learns nothing worth hiding), and
    # DuckDuckGo answers datacenter addresses like the VPS's with a captcha. Pages someone points it at go through browse.
    async with session(bind=False, headers=SEARCH_HEADERS) as s:
        if searx_url:
            async with s.get(searx_url.rstrip("/") + "/search", params={"q": query, "format": "json"}) as r:
                data = await r.json(content_type=None)
            return [{"title": i.get("title", ""), "url": i.get("url", ""), "snippet": i.get("content", "")}
                    for i in (data.get("results") or [])[:n]]
        # DuckDuckGo first; it shows a captcha (HTTP 202) to busy addresses, and then Bing answers instead
        out = []
        try:
            async with s.post("https://html.duckduckgo.com/html/", data={"q": query}) as r:
                out = _ddg(await r.text(), n) if r.status == 200 else []
        except aiohttp.ClientError:
            pass
        if not out:
            async with s.get("https://www.bing.com/search", params={"q": query, "setlang": "en"}) as r:
                out = _bing(await r.text(), n)
    return out


def _ddg(page, n):
    out = []
    for m in re.finditer(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</a>', page, re.S):
        url = m.group(1)
        if "uddg=" in url:  # DuckDuckGo's redirect link
            url = unquote(parse_qs(urlparse(url).query).get("uddg", [url])[0])
        out.append({"title": _text(m.group(2)), "url": url, "snippet": _text(m.group(3))})
        if len(out) >= n:
            break
    return out


def _bing_url(url):
    """Bing's click-tracking link (bing.com/ck/a?...&u=a1<base64>) -> the real address"""
    url = html.unescape(url)
    if "bing.com/ck/a" in url:
        u = (parse_qs(urlparse(url).query).get("u") or [""])[0]
        if u.startswith("a1"):
            try:
                return base64.urlsafe_b64decode(u[2:] + "=" * (-len(u[2:]) % 4)).decode()
            except ValueError:
                pass
    return url


def _bing(page, n):
    out = []
    for block in page.split('class="b_algo"')[1:]:
        m = re.search(r'<h2[^>]*>.*?<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not m:
            continue
        snippet = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        out.append({"title": _text(m.group(2)), "url": _bing_url(m.group(1)), "snippet": _text(snippet.group(1)) if snippet else ""})
        if len(out) >= n:
            break
    return out


def _text(fragment):
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment))).strip()


def _public(host):
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return True


async def browse(url, max_chars=6000):
    """-> (title, readable text) of a public web page"""
    url = url.strip().strip("<>")
    if not re.match(r"https?://", url):
        url = "https://" + url
    for _ in range(5):  # follow redirects by hand, checking every hop
        host = urlparse(url).hostname or ""
        if not host or not await asyncio.to_thread(_public, host):
            raise ValueError("that address isn't a public website")
        async with session() as s:
            async with s.get(url, allow_redirects=False) as r:
                if r.status in (301, 302, 303, 307, 308) and r.headers.get("Location"):
                    url = str(r.url.join(URL(r.headers["Location"])))
                    continue
                if r.status >= 400:
                    raise ValueError(f"the page answered HTTP {r.status}")
                ctype = r.headers.get("Content-Type", "")
                raw = await r.content.read(MAX_BYTES)
                break
    else:
        raise ValueError("too many redirects")
    body = raw.decode("utf-8", errors="replace")
    if "html" not in ctype and "<html" not in body[:500].lower():
        return url, body[:max_chars]
    title = _text((re.search(r"<title[^>]*>(.*?)</title>", body, re.S | re.I) or [None, ""])[1])
    body = re.sub(r"<(script|style|noscript|svg|nav|footer|header|form)\b.*?</\1>", " ", body, flags=re.S | re.I)
    body = re.sub(r"<(br|p|div|li|h[1-6]|tr)\b[^>]*>", "\n", body, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", body))
    text = "\n".join(line.strip() for line in re.sub(r"[ \t]+", " ", text).split("\n") if len(line.strip()) > 2)
    return title or url, text[:max_chars]
