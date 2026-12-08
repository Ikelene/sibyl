"""The public side of computer mode: the sites the AI made, as plain static files, on their own port and their own app.
The admin web UI (web/server.py) stays LAN-only and shares nothing with this. Only GET/HEAD, only files inside one site's folder,
no directory listings, no dotfiles, no links followed, no cookies. Each site gets its own subdomain (slug.<base domain>), so
one site's scripts can't touch another's; the path form /slug/... works too (for tests and for tunnels that can't do wildcards)."""
import logging
import mimetypes
from pathlib import Path

from aiohttp import web

log = logging.getLogger("sibyl.sites")
HEADERS = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Frame-Options": "SAMEORIGIN",
           "Cross-Origin-Resource-Policy": "same-site", "Cache-Control": "public, max-age=60"}


def site_for(host, domain):
    """'blog-ab12cd34.sites.example.com' with domain 'sites.example.com' -> 'blog-ab12cd34'"""
    host = str(host or "").split(":")[0].lower().strip(".")
    domain = str(domain or "").lower().strip(".")
    if domain and host.endswith("." + domain):
        slug = host[:-len(domain) - 1]
        return slug if "." not in slug else ""
    return ""


def resolve(root, slug, rel):
    """-> the file to send, or None. Never outside the site, never a dotfile, never a link, never a directory listing."""
    if not slug or not all(c.isalnum() or c in "-_" for c in slug):
        return None
    base = (Path(root) / slug)
    if not base.is_dir() or base.is_symlink():
        return None
    parts = [p for p in str(rel or "").split("/") if p]
    if any(p.startswith(".") or p == ".." or "\\" in p or "\x00" in p for p in parts):
        return None
    target = base.joinpath(*parts)
    if target.is_dir():
        target = target / "index.html"
    try:
        if target.is_symlink() or not target.is_file():
            return None
        target.resolve().relative_to(base.resolve())
    except (ValueError, OSError):
        return None
    return target


def make_app(root, get_domain):
    async def serve(request):
        domain = get_domain()
        slug = site_for(request.host, domain)
        rel = request.match_info.get("tail", "")
        if not slug:  # path form: /<slug>/<path>
            first, slash, rest = rel.partition("/")
            if first and not slash and resolve(root, first, "") and request.method in ("GET", "HEAD"):
                raise web.HTTPFound(f"/{first}/")  # /blog -> /blog/, so the site's relative links work
            slug, rel = first, rest
        f = resolve(root, slug, rel)
        if not f:
            return web.Response(status=404, text="nothing here", headers=HEADERS)
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        resp = web.FileResponse(f, headers=dict(HEADERS))
        resp.content_type = ctype
        return resp
    app = web.Application(client_max_size=1024)
    app.router.add_route("GET", "/{tail:.*}", serve)  # aiohttp answers HEAD for GET routes; nothing else is routed
    return app


async def serve_sites(root, get_domain, host, port):
    runner = web.AppRunner(make_app(root, get_domain), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    log.info("hosted sites on http://%s:%s (static files only)", host, port)
    return runner
