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
MOVING = "_go"  # sibyl_<kind>_go.gif: the animated one, shown while that task is still running
# custom emoji in message text, Discord's shape (Ember and Fluxer use it too): <:name:id> or <a:name:id>
TOKEN = re.compile(r"<a?:(" + PREFIX + r"\w{1,26}):([A-Za-z0-9_-]{1,40})>")


def name_for(kind):
    """'computer.run' -> 'sibyl_computer_run'; None for no kind"""
    if not kind:
        return None
    return PREFIX + re.sub(r"[^a-z0-9_]", "_", str(kind).lower())[:26]


def names():
    """every emoji there is a picture for: the still ones first, then the animated ones (so a server that refuses GIFs
    still gets every still one)"""
    still = sorted(p.stem for p in ASSETS.glob(PREFIX + "*.png"))
    return still + sorted(p.stem for p in ASSETS.glob(PREFIX + "*" + MOVING + ".gif"))


def animated(name):
    return str(name or "").endswith(MOVING)


def png(name):
    """the picture's bytes (a GIF for the animated ones)"""
    return (ASSETS / (f"{name}.gif" if animated(name) else f"{name}.png")).read_bytes()


def data_uri(name):
    return f"data:image/{'gif' if animated(name) else 'png'};base64," + base64.b64encode(png(name)).decode()


def fmt(name, eid):
    return f"<{'a' if animated(name) else ''}:{name}:{eid}>" if name and eid else ""


def learn(text):
    """{name: id} of Sibyl's emojis written in a message (the owner pasting them so the bot learns their ids)"""
    known = set(names())
    return {n: i for n, i in TOKEN.findall(str(text or "")) if n in known}


async def sync(request, path, create=True, wanted=None):
    """make sure every emoji in `wanted` exists at `path` (a Discord-style emoji list: GET lists, POST {name, image} adds).
    Lists first and skips names that are there already; after a refusal (no permission, no room) it stops adding that kind
    (still or animated) but still tries the other.
    `request(method, path, body)` does the call. Returns {name: id} of the ones that exist now."""
    wanted = list(wanted or names())
    have = await request("GET", path, None)
    items = have.get("items", []) if isinstance(have, dict) else have or []
    ids = {e["name"]: str(e["id"]) for e in items if e.get("name") in wanted and e.get("id")}
    if create:
        refused = set()  # "still" / "animated": after one refusal of a kind, don't try the rest of that kind
        for n in wanted:
            kind = "animated" if animated(n) else "still"
            if n in ids or kind in refused:
                continue
            try:
                made = await request("POST", path, {"name": n, "image": data_uri(n)})
            except Exception as e:  # noqa: BLE001 - keep what we have; the rest is plain text
                log.warning("adding emoji %s at %s failed, not trying the other %s ones: %s", n, path, kind, e)
                refused.add(kind)
                continue
            if made and made.get("id"):
                ids[n] = str(made["id"])
    return ids
