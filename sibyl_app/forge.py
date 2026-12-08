"""The AI's own account on a Forgejo / Gitea server (Settings, Computer: forge.url, forge.user, forge.token).

Two things go through it, both from Sibyl's own process (the token never enters a sandbox):
  - [push: /work/folder | repo-name]: the folder becomes (or updates) a repository of the AI's own account
  - [pr: owner/repo | title | body] on a repo cloned from that server: a branch with the changes and a pull request. When the
    account can't push to the repo, it forks it first and opens the pull request from its fork.
The Forgejo API's "change files" call commits many files at once, so no git runs here either."""
import asyncio
import base64
import hashlib
import re
import secrets
from urllib.parse import quote, urlparse

import aiohttp

from .computer import ComputerError

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
MAX_FILES = 500
MAX_BYTES = 25_000_000


def configured(settings):
    return bool(settings.get("forge.url") and settings.get("forge.token") and settings.get("forge.user"))


def host_of(settings):
    return (urlparse(str(settings.get("forge.url") or "")).hostname or "").lower()


def blob_sha(data):
    """git's own id for a file's content, so unchanged files aren't sent again"""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class Forge:
    def __init__(self, settings, session=None):
        self.url = str(settings.get("forge.url") or "").rstrip("/")
        self.user = str(settings.get("forge.user") or "")
        self.token = str(settings.get("forge.token") or "")
        self.session = session
        self.headers = {"Authorization": f"token {self.token}", "Accept": "application/json", "User-Agent": "sibyl"}

    async def __aenter__(self):
        self._own = self.session is None
        self.session = self.session or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=180))
        return self

    async def __aexit__(self, *exc):
        if self._own:
            await self.session.close()

    async def call(self, method, path, payload=None, ok=(200, 201, 204), params=None):
        async with self.session.request(method, f"{self.url}/api/v1{path}", headers=self.headers, json=payload, params=params) as r:
            try:
                data = await r.json(content_type=None)
            except Exception:  # noqa: BLE001 - an HTML error page
                data = {"message": (await r.text())[:200]}
            if r.status not in ok:
                msg = data.get("message") if isinstance(data, dict) else str(data)
                raise ComputerError(f"{urlparse(self.url).hostname} said {r.status}: {msg}")
            return data

    async def repo(self, full):
        try:
            return await self.call("GET", f"/repos/{full}")
        except ComputerError as e:
            if " said 404" in str(e):
                return None
            raise

    async def tree(self, full, ref):
        """{path: blob sha} of a branch ({} for an empty repo)"""
        try:
            data = await self.call("GET", f"/repos/{full}/git/trees/{quote(ref)}", params={"recursive": "true", "per_page": "100000"})
        except ComputerError as e:
            if " said 404" in str(e) or " said 409" in str(e):
                return {}
            raise
        return {t["path"]: t["sha"] for t in data.get("tree") or [] if t.get("type") == "blob"}

    async def commit(self, full, branch, message, files, have, new_branch=None, delete_missing=False):
        """one commit of `files` ({path: bytes or None}). `have` is the branch's tree. -> how many files changed"""
        ops = []
        for path, data in files.items():
            sha = have.get(path)
            if data is None:
                if sha:
                    ops.append({"operation": "delete", "path": path, "sha": sha})
            elif sha != blob_sha(data):
                op = {"operation": "update" if sha else "create", "path": path, "content": base64.b64encode(data).decode()}
                if sha:
                    op["sha"] = sha
                ops.append(op)
        if delete_missing:
            ops += [{"operation": "delete", "path": p, "sha": s} for p, s in have.items() if p not in files]
        if not ops:
            return 0
        body = {"branch": branch, "message": message[:200], "files": ops}
        if new_branch:
            body["new_branch"] = new_branch
        await self.call("POST", f"/repos/{full}/contents", body)
        return len(ops)

    # -- what the AI does --
    async def push(self, name, files, message="update from sibyl", description=""):
        """`files` ({path: bytes}) becomes the whole content of the account's repo `name`. -> (address, files changed, new?)"""
        if not NAME.fullmatch(name or ""):
            raise ComputerError("a repo name is letters, numbers, dots, dashes and underscores")
        full = f"{self.user}/{name}"
        info = await self.repo(full)
        new = info is None
        if new:
            info = await self.call("POST", "/user/repos", {"name": name, "description": description[:250], "private": False,
                                                          "auto_init": True, "default_branch": "main"})
        branch = info.get("default_branch") or "main"
        have = await self.tree(full, branch)
        if new:  # the starter README auto_init made goes, unless the folder has its own
            have = {p: s for p, s in have.items() if p in files or p.lower() == "readme.md"}
        changed = await self.commit(full, branch, message, files, have, delete_missing=True)
        return info["html_url"], changed, new

    async def pull_request(self, upstream, title, body, files):
        """a branch with `files` and a pull request into `upstream` (owner/repo). -> the pull request's address"""
        info = await self.repo(upstream)
        if not info:
            raise ComputerError(f"there's no repo {upstream} there")
        base = info.get("default_branch") or "main"
        work, head_owner = upstream, ""
        if not (info.get("permissions") or {}).get("push"):
            # no write access: work in a fork of our own, and ask from there
            name = upstream.split("/", 1)[1]
            mine = f"{self.user}/{name}"
            fork = await self.repo(mine)
            if not fork:
                fork = await self.call("POST", f"/repos/{upstream}/forks", {}, ok=(200, 201, 202))
                mine = fork.get("full_name") or mine
                for _ in range(20):  # a fork can take a moment
                    if await self.tree(mine, base):
                        break
                    await asyncio.sleep(1)
            elif not (fork.get("fork") and (fork.get("parent") or {}).get("full_name", "").lower() == upstream.lower()):
                raise ComputerError(f"{mine} already exists and isn't a fork of {upstream}")
            else:
                try:  # bring the fork up to date first (Forgejo's sync_fork; older servers don't have it)
                    await self.call("POST", f"/repos/{mine}/sync_fork", {}, ok=(200, 201, 204))
                except ComputerError:
                    pass
            work, head_owner = mine, self.user + ":"
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "change"
        branch = f"sibyl/{slug}-{secrets.token_hex(2)}"
        changed = await self.commit(work, base, title, files, await self.tree(work, base), new_branch=branch)
        if not changed:
            raise ComputerError("those files are the same as what's already there")
        pr = await self.call("POST", f"/repos/{upstream}/pulls", {"title": title[:200], "body": body[:5000], "head": head_owner + branch,
                                                                 "base": base})
        return pr["html_url"]
