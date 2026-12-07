"""Which Sibyl this is (git commit, commit date, when it was pulled), the credits text, and the check for a newer version."""
import asyncio
import datetime
import logging
import subprocess
from pathlib import Path

import aiohttp

from . import CREATOR, NAME, REPO, REPO_URL

log = logging.getLogger("sibyl.updates")
ROOT = Path(__file__).resolve().parent.parent


def _git(*args):
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:  # noqa: BLE001 - not a git checkout (a zip download): no version info
        return ""


def _pulled_at():
    """the newest entry in HEAD's reflog = the last clone / pull / checkout here"""
    reflog = ROOT / ".git" / "logs" / "HEAD"
    try:
        last = reflog.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1]
        stamp = int(last.split("\t", 1)[0].split()[-2])
        return datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc)
    except Exception:  # noqa: BLE001
        return None


_cache = {}


def info(refresh=False):
    if _cache and not refresh:
        return dict(_cache)
    commit = _git("rev-parse", "HEAD")
    date = _git("log", "-1", "--format=%cI")
    pulled = _pulled_at()
    _cache.clear()
    _cache.update({
        "commit": commit, "short": commit[:7], "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
        "committed": date, "pulled": pulled.isoformat(timespec="seconds") if pulled else "",
        "dirty": bool(_git("status", "--porcelain", "--untracked-files=no")),
    })
    return dict(_cache)


def _day(iso):
    try:
        return datetime.datetime.fromisoformat(iso).astimezone(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError):
        return "unknown"


def credits_text(bot_name=NAME):
    v = info()
    commit = f"{v['short']}{' (modified)' if v['dirty'] else ''}" if v["short"] else "unknown (not a git checkout)"
    lines = [
        f"**{bot_name}** runs on {NAME}",
        f"made by **{CREATOR}**",
        f"source: <{REPO_URL}>",
        f"commit: `{commit}` from {_day(v['committed'])}",
        f"pulled: {_day(v['pulled'])}",
    ]
    return "\n".join(lines)


def credits_plain(bot_name=NAME):
    """the same without markdown, for platforms or places that show it raw"""
    return credits_text(bot_name).replace("**", "").replace("`", "").replace("<", "").replace(">", "")


async def latest(branch="main"):
    """-> {"sha", "date", "message", "url"} of the newest commit on GitHub, or None"""
    url = f"https://api.github.com/repos/{REPO}/commits/{branch}"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
        async with s.get(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "sibyl-update-check"}) as r:
            if r.status != 200:
                raise RuntimeError(f"GitHub HTTP {r.status}")
            data = await r.json()
    return {"sha": data["sha"], "date": data["commit"]["committer"]["date"],
            "message": data["commit"]["message"].split("\n", 1)[0], "url": data.get("html_url") or REPO_URL}


def is_newer(local, remote):
    """True when GitHub has a commit this checkout doesn't: compares commit dates (a local branch ahead of GitHub isn't 'behind')"""
    if not remote or not local.get("commit") or remote["sha"] == local["commit"]:
        return False
    try:
        a = datetime.datetime.fromisoformat(local["committed"])
        b = datetime.datetime.fromisoformat(remote["date"].replace("Z", "+00:00"))
        return b > a
    except (TypeError, ValueError):
        return True


class UpdateChecker:
    """every few hours: is GitHub ahead? Then every running bot DMs its owner, once per new commit."""

    def __init__(self, store, manager):
        self.store = store
        self.manager = manager
        self.state = {"checked": None, "latest": None, "newer": False, "error": ""}

    async def check(self):
        local = info(refresh=True)
        try:
            remote = await latest(self.store.get("updates.branch") or "main")
            self.state.update(checked=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                              latest=remote, newer=is_newer(local, remote), error="")
        except Exception as e:  # noqa: BLE001
            self.state.update(error=str(e))
            log.warning("update check failed: %s", e)
            return self.state
        if self.state["newer"]:
            await self.notify(remote)
        return self.state

    async def notify(self, remote):
        told = set(self.store.get("updates.notified", []) or [])
        text = (f"a newer {NAME} is out: `{remote['sha'][:7]}` ({remote['message'][:120]}), you run `{info()['short']}`.\n"
                f"update with `git pull` in the {NAME} folder, then restart it. {remote['url']}")
        for bot in self.manager.running():
            key = f"{bot.row['id']}:{remote['sha']}"
            if key in told or not bot.config.get("notify_updates", True) or not bot.row.get("owner_id"):
                continue
            try:
                await bot.dm_owner(text)
                told.add(key)
                log.info("told %s's owner about the update", bot.row["name"], extra={"bot": bot.row["id"]})
            except Exception as e:  # noqa: BLE001
                log.warning("couldn't DM %s's owner about the update: %s", bot.row["name"], e, extra={"bot": bot.row["id"]})
        self.store.set("updates.notified", sorted(told)[-200:])

    async def run(self):
        await asyncio.sleep(60)  # let the bots connect first
        while True:
            if self.store.get("updates.check"):
                await self.check()
            await asyncio.sleep(max(1.0, float(self.store.get("updates.interval_hours") or 6)) * 3600)
