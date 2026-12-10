"""Computer mode: the AI gets a sandboxed computer. Throwaway Docker containers (one per conversation) where it can write and
run code and clone repos, a static host for what it makes, and GitHub pull requests opened by Sibyl itself.

Everyone who talks to the bot can use it, so the safety is in the sandbox, not in who asks:
- a container has no privileges, no host mounts, a non-root user, a read-only root, and cpu / memory / pids / disk limits
- it sits on its own docker network that cannot reach the LAN, other private ranges, or this machine (deploy/sandbox-net.sh)
  and Sibyl proves that with a real connection test before the first container starts
- the GitHub token only ever lives in this process: files leave the container and go to the GitHub API from here
All docker calls go through the small Docker class, so tests swap it for a fake."""
import asyncio
import base64
import hashlib
import ipaddress
import json
import logging
import mimetypes
import os
import posixpath
import re
import secrets
import shutil
import socket
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

log = logging.getLogger("sibyl.computer")

NETWORK = "sibyl-sandbox"
BRIDGE = "sibyl-sbx"
SUBNET = "172.30.77.0/24"
WORK = "/work"
LABEL = "sibyl.sandbox"
MAX_OUTPUT = 12000          # characters of a command's output the model sees
MAX_FILE = 1_000_000        # bytes the model can write or read in one go
MAX_SITE_BYTES = 20_000_000
MAX_SITE_FILES = 500
MAX_PR_FILES = 100
MAX_PR_BYTES = 5_000_000
MAX_ATTACH = 8_000_000      # bytes of a file the model can send into the chat

# everything a container must not reach: the LAN and every other private or special range (deploy/sandbox-net.sh uses the same list)
BLOCKED_RANGES = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.168.0.0/16",
    "198.18.0.0/15", "224.0.0.0/4", "240.0.0.0/4", "::1/128", "fc00::/7", "fe80::/10", "ff00::/8")]


def instance():
    """which Sibyl owns a sandbox, when several share one docker (SIBYL_INSTANCE / --instance; '' = the only one). Each only
    names, finds and cleans up its own containers."""
    return re.sub(r"[^a-z0-9-]+", "-", os.environ.get("SIBYL_INSTANCE", "").strip().lower()).strip("-")[:20]


def is_blocked_address(addr):
    """True when a sandbox must never reach this address: private, loopback, link-local, carrier-grade NAT, multicast, reserved.
    Anything that isn't a plain IP (a hostname) is False here: names are decided by the network rules, not by looks."""
    try:
        ip = ipaddress.ip_address(str(addr).strip().strip("[]"))
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in n for n in BLOCKED_RANGES) or not ip.is_global


class ComputerError(Exception):
    """something the model should hear about, in plain words"""


def untar_safe(data, dest, max_files=MAX_SITE_FILES, max_bytes=MAX_SITE_BYTES):
    """unpack a tar stream from a sandbox into `dest`. The sandbox is untrusted, so only plain files and folders come out: no links,
    devices or absolute or ../ paths, and the file count and size are capped."""
    import io
    import tarfile
    dest = Path(dest).resolve()
    files = total = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        for m in tar:
            parts = [p for p in m.name.replace("\\", "/").split("/") if p not in ("", ".")]
            if not parts or m.name.startswith("/") or ".." in parts or any("\x00" in p for p in parts):
                continue
            target = dest.joinpath(*parts)
            try:
                target.resolve().relative_to(dest)
            except ValueError:
                continue
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif m.isfile():
                files += 1
                total += m.size
                if files > max_files or total > max_bytes:
                    raise ComputerError(f"too big to host (at most {max_files} files and {max_bytes // 1_000_000} MB)")
                target.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(m) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
            # links, devices, fifos: skipped


# ---------------------------------------------------------------- docker
class Docker:
    """every call to the docker CLI goes through here (and nowhere else), so tests can replace it."""

    def __init__(self, binary="docker"):
        self.binary = binary

    async def run(self, *args, input=None, timeout=60, cap=MAX_FILE * 2):
        """-> (exit code, stdout bytes, stderr bytes). Output past `cap` bytes is dropped and the process stopped. Timeout -> code 124."""
        proc = await asyncio.create_subprocess_exec(self.binary, *[str(a) for a in args], stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

        async def feed():
            try:
                if input:
                    proc.stdin.write(input)
                    await proc.stdin.drain()
                proc.stdin.close()
            except (BrokenPipeError, ConnectionResetError):
                pass

        async def drain(stream):
            buf = bytearray()
            while True:
                chunk = await stream.read(65536)
                if not chunk:
                    return bytes(buf)
                if len(buf) < cap:
                    buf += chunk[:cap - len(buf)]

        async def go():
            _, out, err = await asyncio.gather(feed(), drain(proc.stdout), drain(proc.stderr))
            await proc.wait()
            return out, err
        try:
            out, err = await asyncio.wait_for(go(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return 124, b"", b"timed out"
        except asyncio.CancelledError:  # the run was stopped: don't leave the command going
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            raise
        return proc.returncode, out, err


def _browse_script(value):
    """a bare address becomes the script that opens it, prints the title and text and saves a screenshot; anything else is the script"""
    value = str(value or "").strip()
    if not value:
        raise ComputerError("give the browser an address or a script")
    if re.fullmatch(r"https?://\S+", value):
        return "page.goto(" + repr(value) + ")\nprint('title:', page.title())\nprint(text())\nshot('screenshot')\n"
    return value


def _text(b, limit=MAX_OUTPUT):
    s = (b or b"").decode("utf-8", "replace")
    return s if len(s) <= limit else s[:limit // 2] + f"\n... [{len(s) - limit} characters cut] ...\n" + s[-limit // 2:]


def clean_path(path):
    """a path the model gave -> an absolute path inside /work, or an error"""
    path = str(path or "").strip().strip("'\"")
    if not path or "\x00" in path:
        raise ComputerError("give a file path")
    full = posixpath.normpath(path if path.startswith("/") else posixpath.join(WORK, path))
    if full != WORK and not full.startswith(WORK + "/"):
        raise ComputerError(f"paths have to be inside {WORK}")
    return full


def repo_from_url(url):
    """https://github.com/owner/repo(.git) -> ('owner/repo', 'repo'); anything else is refused"""
    u = urlparse(str(url or "").strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ComputerError("clone takes an https:// repository address")
    if u.username or u.password:
        raise ComputerError("no logins inside clone addresses")
    if is_blocked_address(u.hostname) or u.hostname.lower() in ("localhost",) or u.hostname.lower().endswith((".local", ".lan", ".internal")):
        raise ComputerError("that address is on a private network")
    parts = [p for p in u.path.split("/") if p]
    if len(parts) < 2:
        raise ComputerError("that doesn't look like a repository address")
    name = re.sub(r"\.git$", "", parts[-1])
    return "/".join(parts[:2]).removesuffix(".git"), re.sub(r"[^A-Za-z0-9._-]", "_", name) or "repo"


def repo_allowed(repo, allowed):
    """`allowed` is the setting: comma separated 'owner', 'owner/*' or 'owner/repo'. Empty = any."""
    items = [a.strip().lower() for a in str(allowed or "").replace("\n", ",").split(",") if a.strip()]
    if not items:
        return True
    repo = repo.lower()
    owner = repo.split("/")[0]
    return any(a == repo or a == owner or a == owner + "/*" for a in items)


# ---------------------------------------------------------------- the sandbox
class Sandbox:
    """one container per conversation. `cfg` is the settings dict (computer.*)."""

    def __init__(self, cfg, docker=None):
        self.cfg = cfg
        self.docker = docker or Docker()
        self.live = {}          # scope -> {"name", "used", "born", "repos": {"owner/repo": dir}}
        self.locks = {}
        self.isolated_at = 0.0

    # -- settings --
    def _n(self, key, default):
        try:
            return float(self.cfg.get(key) or default)
        except (TypeError, ValueError):
            return default

    @property
    def command_seconds(self):
        return int(min(max(self._n("computer.command_seconds", 60), 5), 600))

    # -- container --
    def name_for(self, scope):
        tag = instance()
        return "sibyl-sbx-" + (tag + "-" if tag else "") + hashlib.sha1(scope.encode()).hexdigest()[:12]

    def create_args(self, name):
        """the exact `docker run` for a sandbox. Nothing here may loosen: no privileges, no host mounts, a dead-end network."""
        c = self.cfg
        return ["run", "-d", "--name", name, "--label", f"{LABEL}={instance() or 1}", "--network", NETWORK,
                "--user", "1000:1000", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--read-only", "--tmpfs", f"{WORK}:rw,exec,nosuid,size={int(self._n('computer.disk_mb', 512))}m,uid=1000,gid=1000,mode=755",
                "--tmpfs", "/tmp:rw,exec,nosuid,size=128m,uid=1000,gid=1000",
                "--memory", str(c.get("computer.memory") or "1g"), "--memory-swap", str(c.get("computer.memory") or "1g"),
                "--cpus", str(c.get("computer.cpus") or "1.0"), "--pids-limit", str(int(self._n("computer.pids", 256))),
                "--ulimit", "nofile=1024:1024", "--ulimit", "core=0", "--stop-timeout", "2",
                "-e", f"HOME={WORK}/.home", "-w", WORK, "--hostname", "sandbox",
                str(c.get("computer.image") or "sibyl-sandbox"), "sleep", "infinity"]

    async def probe_ports(self):
        """a listener on this machine's own addresses, for the isolation test"""
        server = await asyncio.start_server(lambda r, w: w.close(), "0.0.0.0", 0)
        return server, server.sockets[0].getsockname()[1]

    async def verify_isolation(self):
        """the real test: open a port on this machine, then try to reach it (on the docker gateway and on the LAN address) from a
        container on the sandbox network. If anything connects, the network rules are missing and nothing may run."""
        if time.time() - self.isolated_at < 600:
            return
        code, out, err = await self.docker.run("network", "inspect", NETWORK, "--format", "{{(index .IPAM.Config 0).Gateway}}", timeout=20)
        if code != 0:
            raise ComputerError(f"the docker network '{NETWORK}' doesn't exist yet: run deploy/sandbox-net.sh on the host")
        gateway = out.decode().strip()
        targets = {gateway, lan_address()} - {None, ""}
        server, port = await self.probe_ports()
        try:
            for host in sorted(targets):
                script = f"timeout 4 bash -c 'echo > /dev/tcp/{host}/{port}' 2>/dev/null && echo REACHED || echo BLOCKED"
                code, out, err = await self.docker.run("run", "--rm", "--network", NETWORK, "--user", "1000:1000", "--cap-drop", "ALL",
                                                       str(self.cfg.get("computer.image") or "sibyl-sandbox"), "bash", "-c", script, timeout=30)
                if b"BLOCKED" not in out or b"REACHED" in out:
                    raise ComputerError(f"the sandbox network is NOT isolated (it reached {host}): run deploy/sandbox-net.sh on the host. "
                                        "computer mode stays off until it passes")
        finally:
            server.close()
        self.isolated_at = time.time()

    async def ensure(self, scope):
        s = self.live.get(scope)
        name = self.name_for(scope)
        if s:
            s["used"] = time.time()
            return s
        await self.verify_isolation()
        if len(self.live) >= int(self._n("computer.max_containers", 6)):
            await self.reap(force_oldest=True)
        await self.docker.run("rm", "-f", name, timeout=30)
        code, out, err = await self.docker.run(*self.create_args(name), timeout=120)
        if code != 0:
            raise ComputerError("couldn't start the sandbox: " + _text(err, 300))
        await self.docker.run("exec", name, "mkdir", "-p", f"{WORK}/.home", timeout=20)
        s = self.live[scope] = {"name": name, "used": time.time(), "born": time.time(), "repos": {}, "sites": {}}
        log.info("sandbox %s started for %s", name, scope)
        return s

    async def reap(self, force_oldest=False):
        """remove idle containers (and ones past their lifetime). Called every minute, and on start for leftovers."""
        now = time.time()
        idle = self._n("computer.idle_minutes", 30) * 60
        life = self._n("computer.max_hours", 4) * 3600
        gone = [k for k, s in self.live.items() if now - s["used"] > idle or now - s["born"] > life]
        if force_oldest and not gone and self.live:
            gone = [min(self.live, key=lambda k: self.live[k]["used"])]
        for k in gone:
            await self.remove(k)
        return len(gone)

    async def remove(self, scope):
        s = self.live.pop(scope, None)
        if s:
            await self.docker.run("rm", "-f", s["name"], timeout=30)
            log.info("sandbox %s removed", s["name"])

    async def cleanup_leftovers(self):
        """containers a crashed Sibyl left behind"""
        code, out, _ = await self.docker.run("ps", "-aq", "--filter", f"label={LABEL}={instance() or 1}", timeout=20)
        ids = out.decode().split()
        if code == 0 and ids:
            await self.docker.run("rm", "-f", *ids, timeout=60)

    async def shutdown(self):
        for k in list(self.live):
            await self.remove(k)

    def lock(self, scope):
        return self.locks.setdefault(scope, asyncio.Lock())

    # -- what the model can do --
    async def _exec(self, s, *cmd, input=None, timeout=None, cap=MAX_FILE * 2):
        t = timeout or self.command_seconds
        return await self.docker.run("exec", "-i", s["name"], "timeout", "-k", "3", str(t), *cmd, input=input, timeout=t + 10, cap=cap)

    async def run(self, scope, command):
        command = str(command or "").strip()
        if not command:
            raise ComputerError("nothing to run")
        async with self.lock(scope):
            s = await self.ensure(scope)
            code, out, err = await self._exec(s, "bash", "-c", command)
        if code == 124 or code == 137:
            tail = f"\n[stopped: a command may run {self.command_seconds} seconds]"
        else:
            tail = ""
        body = _text(out + (b"\n" if out and err else b"") + err)
        return f"{body}{tail}\n[exit code {code}]".strip(), code

    async def write(self, scope, path, content):
        full = clean_path(path)
        data = str(content).encode()
        if len(data) > MAX_FILE:
            raise ComputerError("that file is too big to write in one go (1 MB)")
        async with self.lock(scope):
            s = await self.ensure(scope)
            code, _, err = await self._exec(s, "sh", "-c", 'mkdir -p "$(dirname "$1")" && cat > "$1"', "sh", full, input=data, timeout=30)
        if code != 0:
            raise ComputerError("couldn't write it: " + _text(err, 300))
        return full, len(data)

    async def read(self, scope, path):
        full = clean_path(path)
        async with self.lock(scope):
            s = await self.ensure(scope)
            code, out, err = await self._exec(s, "sh", "-c", 'if [ -d "$1" ]; then ls -la -- "$1"; else head -c 60000 -- "$1"; fi', "sh", full, timeout=30)
        if code != 0:
            raise ComputerError("couldn't read it: " + _text(err, 300))
        return _text(out), full

    async def browse(self, scope, script):
        """run a Playwright script (or just a URL) in the sandbox's headless Chromium. The browser sits inside the container, so
        it has the container's limits and no way onto the LAN. Returns (text for the model, exit code)."""
        script = _browse_script(script)
        async with self.lock(scope):
            s = await self.ensure(scope)
            code, out, err = await self._exec(s, "sibyl-browse", input=script.encode(), timeout=max(self.command_seconds, 90))
        tail = f"\n[stopped: a browser run may take {max(self.command_seconds, 90)} seconds]" if code in (124, 137) else ""
        body = _text(out + (b"\n" if out and err else b"") + err)
        return f"{body}{tail}\n[exit code {code}]".strip(), code

    async def fetch(self, scope, path):
        """a file out of the container to send to the chat: (name, bytes, mime). Any single file, up to 8 MB."""
        full = clean_path(path)
        name = posixpath.basename(full)
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        async with self.lock(scope):
            s = await self.ensure(scope)
            code, out, err = await self._exec(s, "sh", "-c", 'if [ -f "$1" ]; then head -c 8000001 -- "$1"; else exit 3; fi', "sh", full,
                                              timeout=30, cap=MAX_ATTACH + 10)
        if code != 0:
            raise ComputerError("there's no such file to attach")
        if not out:
            raise ComputerError("that file is empty")
        if len(out) > MAX_ATTACH:
            raise ComputerError("that file is over 8 MB")
        return name, out, mime

    async def clone(self, scope, url):
        repo, name = repo_from_url(url)
        async with self.lock(scope):
            s = await self.ensure(scope)
            dest = f"{WORK}/{name}"
            code, out, err = await self._exec(s, "git", "clone", "--depth", "50", "--", url.strip(), dest, timeout=180)
            if code != 0:
                raise ComputerError("clone failed: " + _text(err, 400))
            s["repos"][repo.lower()] = dest
            s.setdefault("hosts", {})[repo.lower()] = (urlparse(url.strip()).hostname or "").lower()
        return repo, dest

    async def collect(self, scope, path, max_files=500, max_bytes=25_000_000):
        """every file in a folder of the container (not .git): {relative path: bytes}, for pushing it somewhere"""
        full = clean_path(path)
        async with self.lock(scope):
            s = await self.ensure(scope)
            code, out, err = await self._exec(s, "sh", "-c", '[ -d "$1" ] || exit 3; cd "$1" && tar --exclude=./.git -cf - .', "sh", full,
                                              timeout=90, cap=max_bytes * 2)
        if code == 3:
            raise ComputerError("that isn't a folder")
        if code != 0:
            raise ComputerError("couldn't copy it out: " + _text(err, 300))
        tmp = Path(tempfile.mkdtemp(prefix="sibyl-push-"))
        try:
            await asyncio.to_thread(untar_safe, out, tmp, max_files, max_bytes)
            files = {}
            for f in sorted(tmp.rglob("*")):
                if f.is_file() and not f.is_symlink():
                    files[f.relative_to(tmp).as_posix()] = f.read_bytes()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        if not files:
            raise ComputerError("that folder is empty")
        return files

    async def host(self, scope, path, sites, name="", is_owner=False):
        """copy a file or folder out of the container into the static site folder (`sites` is a Sites). `name` is the address
        the AI picked (else a made-up one, kept for the same folder in this chat)."""
        full = clean_path(path)
        chosen = sites.claim(name, scope, is_owner) if name else ""
        async with self.lock(scope):
            s = await self.ensure(scope)
            code, out, err = await self._exec(s, "sh", "-c", 'if [ -d "$1" ]; then echo dir; elif [ -f "$1" ]; then echo file; else echo none; fi; '
                                              'find "$1" -type f 2>/dev/null | wc -l; du -sk "$1" 2>/dev/null | cut -f1', "sh", full, timeout=30)
            kind, *rest = out.decode().split()
            if kind == "none":
                raise ComputerError("nothing there to host")
            count, kb = (int(rest[0]), int(rest[1])) if len(rest) >= 2 else (0, 0)
            if count > MAX_SITE_FILES or kb * 1024 > MAX_SITE_BYTES:
                raise ComputerError(f"too big to host (at most {MAX_SITE_FILES} files and {MAX_SITE_BYTES // 1_000_000} MB)")
            slug = chosen or s["sites"].get(full) or sites.new_slug(posixpath.basename(full))
            s["sites"][full] = slug
            tmp = sites.root / f".incoming-{secrets.token_hex(4)}"
            tmp.mkdir(parents=True)
            try:
                # `docker cp` can't see into /work (a tmpfs mount), so the files come out as a tar stream instead
                code, out, err = await self._exec(s, "tar", "-C", posixpath.dirname(full) or "/", "-cf", "-", posixpath.basename(full),
                                                  timeout=60, cap=MAX_SITE_BYTES * 2)
                if code != 0:
                    raise ComputerError("couldn't copy it out: " + _text(err, 300))
                await asyncio.to_thread(untar_safe, out, tmp)
                got = tmp / posixpath.basename(full)
                if not got.exists():
                    raise ComputerError("couldn't copy it out: nothing came back")
                entry = await asyncio.to_thread(sites.install, slug, got, kind == "file", posixpath.basename(full),
                                                {"scope": scope, "source": full})
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        return slug, entry

    async def changes(self, scope, directory):
        """what changed in a cloned repo: (head sha, {relative path: bytes or None for deleted}). Paths come from the container,
        which is untrusted, so each one is checked before it is used."""
        async with self.lock(scope):
            s = await self.ensure(scope)
            code, head, err = await self._exec(s, "git", "-C", directory, "rev-parse", "HEAD", timeout=30)
            if code != 0:
                raise ComputerError("that folder isn't a git clone")
            code, out, err = await self._exec(s, "git", "-C", directory, "status", "--porcelain=v1", "-z", "--untracked-files=all", timeout=60)
            if code != 0:
                raise ComputerError("couldn't list the changes: " + _text(err, 300))
            entries, parts = [], out.decode("utf-8", "replace").split("\0")
            i = 0
            while i < len(parts):
                p = parts[i]
                i += 1
                if len(p) < 4:
                    continue
                xy, path = p[:2], p[3:]
                if "R" in xy or "C" in xy:
                    old = parts[i] if i < len(parts) else ""
                    i += 1
                    entries.append((old, None))
                entries.append((path, None if "D" in xy else True))
            if not entries:
                raise ComputerError("nothing has changed in that repo yet")
            if len(entries) > MAX_PR_FILES:
                raise ComputerError(f"too many changed files for one PR (at most {MAX_PR_FILES})")
            files, total = {}, 0
            for path, present in entries:
                norm = posixpath.normpath(path)
                if not path or norm.startswith(("/", "../")) or norm == ".." or norm == ".git" or norm.startswith(".git/") or "\\" in path:
                    raise ComputerError(f"won't send a path like '{path}'")
                if not present:
                    files[norm] = None
                    continue
                code, data, err = await self._exec(s, "sh", "-c", 'if [ -L "$1" ]; then exit 3; fi; head -c 1500000 -- "$1"', "sh", f"{directory}/{norm}", timeout=60, cap=1_600_000)
                if code == 3:
                    continue  # symlinks stay out of pull requests
                if code != 0:
                    raise ComputerError(f"couldn't read {norm}: " + _text(err, 200))
                if len(data) > 1_000_000:
                    raise ComputerError(f"{norm} is too big for a pull request (1 MB)")
                total += len(data)
                if total > MAX_PR_BYTES:
                    raise ComputerError("the changes are too big for one pull request (5 MB)")
                files[norm] = data
        return head.decode().strip(), files


def lan_address():
    """this machine's own LAN address (the one it would use to reach the internet)"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("203.0.113.1", 9))  # no packet is sent; it only picks the route
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


# ---------------------------------------------------------------- hosting
class Sites:
    """static sites on disk: <root>/<slug>/..., served by sibyl_app/sites.py. Files only: links and special files are removed."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def new_slug(self, label):
        base = re.sub(r"[^a-z0-9]+", "-", str(label).lower()).strip("-")[:20] or "site"
        return f"{base}-{secrets.token_hex(4)}"

    @staticmethod
    def clean_name(name):
        """the name the AI picked -> a safe address part: a-z 0-9 and dashes, 2 to 40 long"""
        slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")[:40].strip("-")
        if len(slug) < 2:
            raise ComputerError("pick a longer name (letters, numbers and dashes)")
        return slug

    def meta(self, slug):
        try:
            return json.loads((self.root / slug / ".meta.json").read_text())
        except (OSError, ValueError):
            return {}

    def may_change(self, slug, scope, is_owner=False):
        """a site belongs to the chat that made it; the bot's owner may change any"""
        if not (self.root / slug).is_dir():
            return True
        owner = self.meta(slug).get("scope")
        return is_owner or not owner or owner == scope

    def claim(self, name, scope, is_owner=False):
        slug = self.clean_name(name)
        if not self.may_change(slug, scope, is_owner):
            raise ComputerError(f"the name '{slug}' is taken by a site from another chat: pick another name")
        return slug

    def list(self):
        """-> [{slug, made, scope, source, files}] newest first"""
        out = []
        for d in self.root.iterdir():
            if d.is_dir() and not d.name.startswith("."):
                m = self.meta(d.name)
                files = sum(1 for p in d.rglob("*") if p.is_file() and p.name != ".meta.json")
                out.append({"slug": d.name, "made": m.get("made", d.stat().st_mtime), "scope": m.get("scope", ""),
                            "source": m.get("source", ""), "files": files})
        return sorted(out, key=lambda x: -x["made"])

    def remove(self, name, scope, is_owner=False):
        slug = re.sub(r"[^a-z0-9-]+", "", str(name or "").lower().rstrip("/").rsplit("/", 1)[-1])
        if not slug or not (self.root / slug).is_dir():
            raise ComputerError(f"no site called '{name}' ([sites] lists them)")
        if not self.may_change(slug, scope, is_owner):
            raise ComputerError(f"'{slug}' was made in another chat, so only that chat or the owner can take it down")
        shutil.rmtree(self.root / slug)
        return slug

    def _stamp(self, dest, info):
        (dest / ".meta.json").write_text(json.dumps(dict({"made": time.time()}, **(info or {}))))

    def install(self, slug, src, single_file, name="index.html", info=None):
        """-> the page to open ('' = the site's index). Replaces the site if it exists. `info` goes into its .meta.json
        (scope = the chat that owns it, source = the path it came from)."""
        dest = self.root / slug
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True)
        entry = ""
        if single_file:
            name = re.sub(r"[^A-Za-z0-9._-]", "_", name).lstrip(".") or "index.html"
            shutil.copy2(src, dest / name)
            self._stamp(dest, info)
            return "" if name == "index.html" else name
        n = 0
        for p in sorted(Path(src).rglob("*")):
            if p.is_symlink() or not p.is_file():
                continue
            rel = p.relative_to(src)
            n += 1
            if n > MAX_SITE_FILES:
                break
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest / rel)
        if n == 0:
            shutil.rmtree(dest, ignore_errors=True)
            raise ComputerError("that folder has no files in it, so there's nothing to put online (if you made them in an earlier "
                                "chat, the sandbox has been reset since: write them again)")
        if not (dest / "index.html").exists():
            htmls = sorted(p.name for p in dest.glob("*.html"))
            entry = htmls[0] if htmls else ""
        self._stamp(dest, info)
        return entry

    def touch(self, slug):
        (self.root / slug).mkdir(exist_ok=True)
        self._stamp(self.root / slug, {k: v for k, v in self.meta(slug).items() if k != "made"})

    def prune(self, days=14, keep=100):
        """sites expire; and only the newest `keep` stay"""
        dirs = [d for d in self.root.iterdir() if d.is_dir() and not d.name.startswith(".")]
        dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
        cutoff = time.time() - days * 86400
        for i, d in enumerate(dirs):
            if i >= keep or d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)

    def url(self, cfg, slug, entry=""):
        domain = str(cfg.get("computer.host_domain") or "").strip().strip(".").lower()
        if not domain:
            raise ComputerError("hosting isn't set up: its owner has to set a hosting domain in Settings")
        scheme = "http" if cfg.get("computer.host_scheme") == "http" else "https"
        if cfg.get("computer.host_style") == "path":
            return f"{scheme}://{domain}/{slug}/{entry}"
        return f"{scheme}://{slug}.{domain}/{entry}"


# ---------------------------------------------------------------- github
API = "https://api.github.com"


async def open_pull_request(token, repo, title, body, head_sha, files, session=None):
    """Make the branch and the pull request through the GitHub API. The token is used here, in this process, and nowhere else.
    `files` is {path: bytes, or None to delete}. -> the pull request's address."""
    import aiohttp
    own = session is None
    session = session or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120))
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": "sibyl"}

    async def call(method, path, payload=None, ok=(200, 201)):
        async with session.request(method, API + path, headers=headers, json=payload) as r:
            data = await r.json(content_type=None)
            if r.status not in ok:
                msg = data.get("message") if isinstance(data, dict) else str(data)
                raise ComputerError(f"github said {r.status}: {msg}")
            return data
    try:
        info = await call("GET", f"/repos/{repo}")
        if not (info.get("permissions") or {}).get("push"):
            raise ComputerError(f"the GitHub account can't push to {repo}")
        base = info["default_branch"]
        commit = await call("GET", f"/repos/{repo}/git/commits/{head_sha}")
        entries = []
        for path, data in files.items():
            if data is None:
                entries.append({"path": path, "mode": "100644", "type": "blob", "sha": None})
                continue
            blob = await call("POST", f"/repos/{repo}/git/blobs", {"content": base64.b64encode(data).decode(), "encoding": "base64"})
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        tree = await call("POST", f"/repos/{repo}/git/trees", {"base_tree": commit["tree"]["sha"], "tree": entries})
        new = await call("POST", f"/repos/{repo}/git/commits", {"message": title, "tree": tree["sha"], "parents": [head_sha]})
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "change"
        branch = f"sibyl/{slug}-{secrets.token_hex(2)}"
        await call("POST", f"/repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": new["sha"]})
        pr = await call("POST", f"/repos/{repo}/pulls", {"title": title, "body": body, "head": branch, "base": base})
        return pr["html_url"]
    finally:
        if own:
            await session.close()
