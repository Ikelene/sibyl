"""Things about the owner that must never reach the model or the chat, whatever a page or command shows.

The machine's own public address is looked up by itself (and again every 30 minutes, since home addresses change), plus anything
the owner lists in Settings (privacy.redact: a street address, a real name...). Every tool result the model reads and every word
it says goes through clean(): each of them becomes BLOCKED. The sandbox and browser already leave through the VPN, so this is the
second wall, for the cases that don't: a search result, a page that echoes something back, a model that read it somewhere."""
import asyncio
import ipaddress
import logging
import re
import time

import aiohttp

log = logging.getLogger("sibyl.privacy")

BLOCKED = "[content blocked by sandbox]"
REFRESH = 30 * 60
ECHO = ("https://api.ipify.org", "https://ifconfig.me/ip", "https://icanhazip.com")

_ips = set()
_checked = 0.0
_lock = asyncio.Lock()


async def _lookup():
    """this machine's public address, asked without the VPN (that's the one to hide)"""
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as s:
        for url in ECHO:
            try:
                async with s.get(url) as r:
                    ip = ipaddress.ip_address((await r.text()).strip())
                    if ip.is_global:
                        return str(ip)
            except Exception:  # noqa: BLE001 - try the next one
                continue
    return None


async def refresh(force=False):
    global _checked
    if not force and time.time() - _checked < REFRESH:
        return
    async with _lock:
        if not force and time.time() - _checked < REFRESH:
            return
        _checked = time.time()
        ip = await _lookup()
        if ip and ip not in _ips:
            _ips.add(ip)  # old ones stay too: an address that was ours shouldn't come back out either
            log.info("hiding this machine's public address from the AI")


def _variants(ip):
    """1.2.3.4 also as 1-2-3-4 / 1_2_3_4 (reverse DNS names) and reversed (4.3.2.1.in-addr)"""
    parts = ip.split(".")
    if len(parts) != 4:
        return [re.escape(ip)]
    out = []
    for p in (parts, parts[::-1]):
        out.append(r"(?<![\d])" + r"[.\-_ ]".join(p) + r"(?![\d])")
    return out


def _patterns(extra):
    pats = []
    for ip in _ips:
        pats += _variants(ip)
    for item in re.split(r"[\n,]+", str(extra or "")):
        item = item.strip()
        if len(item) >= 4:  # nothing short enough to eat ordinary words
            pats.append(re.escape(item))
    return pats


def clean(text, extra=""):
    """`text` with every secret swapped for BLOCKED. `extra` is the privacy.redact setting."""
    if not text:
        return text
    pats = _patterns(extra)
    if not pats:
        return text
    return re.sub("|".join(f"(?:{p})" for p in pats), BLOCKED, str(text), flags=re.I)


def known():
    return sorted(_ips)
