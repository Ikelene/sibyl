"""The little pictures in front of "show its work" status lines: one custom emoji per tool kind, drawn in assets/emoji.

Each platform gets them its own way (see the platform files): Discord as application emojis the bot uploads itself, Ember
by learning the ids from a message of the owner's (Ember bots can't upload emojis), Fluxer as guild emojis. This module
only knows the names, the pictures and how to make sure a list of emojis exists."""
import base64
import logging
import re
from pathlib import Path

log = logging.getLogger("sibyl.emojis")
ASSETS = Path(__file__).resolve().parent.parent / "assets" / "emoji"
PREFIX = "sibyl_"
# custom emoji in message text, Discord's shape (Ember and Fluxer use it too): <:name:id> or <a:name:id>
TOKEN = re.compile(r"<a?:(" + PREFIX + r"\w{1,26}):([A-Za-z0-9_-]{1,40})>")


def name_for(kind):
    """'computer.run' -> 'sibyl_computer_run'; None for no kind"""
    if not kind:
        return None
    return PREFIX + re.sub(r"[^a-z0-9_]", "_", str(kind).lower())[:26]


def names():
    """every emoji there is a picture for"""
    return sorted(p.stem for p in ASSETS.glob(PREFIX + "*.png"))


def png(name):
    return (ASSETS / f"{name}.png").read_bytes()


def data_uri(name):
    return "data:image/png;base64," + base64.b64encode(png(name)).decode()


def fmt(name, eid):
    return f"<:{name}:{eid}>" if name and eid else ""


def learn(text):
    """{name: id} of Sibyl's emojis written in a message (the owner pasting them so the bot learns their ids)"""
    known = set(names())
    return {n: i for n, i in TOKEN.findall(str(text or "")) if n in known}


async def sync(request, path, create=True, wanted=None):
    """make sure every emoji in `wanted` exists at `path` (a Discord-style emoji list: GET lists, POST {name, image} adds).
    Lists first and skips names that are there already; stops adding at the first refusal (no permission, no room).
    `request(method, path, body)` does the call. Returns {name: id} of the ones that exist now."""
    wanted = list(wanted or names())
    have = await request("GET", path, None)
    items = have.get("items", []) if isinstance(have, dict) else have or []
    ids = {e["name"]: str(e["id"]) for e in items if e.get("name") in wanted and e.get("id")}
    if create:
        for n in wanted:
            if n in ids:
                continue
            try:
                made = await request("POST", path, {"name": n, "image": data_uri(n)})
            except Exception as e:  # noqa: BLE001 - keep what we have; the rest is plain text
                log.warning("adding emoji %s at %s failed, not trying the rest: %s", n, path, e)
                break
            if made and made.get("id"):
                ids[n] = str(made["id"])
    return ids
