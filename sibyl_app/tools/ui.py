"""Dynamic UI under a bot's Ember messages (ember-server PROTOCOL 14.3 + 18.4): polls, forms, cards, buttons.

The chat model only writes [ui: what it should show] on its own line. A second call (the bot's UI chain, which can be a bigger
model than the chat one) turns that into the parts, they get checked here against what Ember accepts, and the message goes out
with them. When someone presses a button, Ember waits 3 s at most, so the press is answered at once and the UI model redraws
the message afterwards, with the real counts filled in here (models can't count).
Ported from the Jarvis bot. Discord and Fluxer have no dynamic UI, so there the tag is dropped."""
import asyncio
import collections
import json
import logging
import re
import time

log = logging.getLogger("sibyl.ui")

_ASK = re.compile(
    r"\b(?:make|build|create|send|give|show|draw|put up|set up|do|post|need|want|can (?:i|we) (?:get|have))\b"
    r"[^.?!\n]{0,40}?\b(?:polls?|votes?|forms?|menus?|panels?|ui|cards?|checklists?|quiz(?:zes)?|dashboards?|tables?|buttons?|"
    r"widgets?|surveys?|sign-?up(?: sheets?)?|leaderboards?|scoreboards?|to-?do lists?|pickers?|trackers?|countdowns?|timers?)\b", re.I)


def asked(said):
    """the message asks for something on screen"""
    return bool(_ASK.search(str(said or "")))


def prompt():
    return ("\n[UI]: on this platform you can put buttons, polls, forms, cards, lists and panels under your message. write "
            "[ui: what it should show] on its own line, like [ui: poll with 4 pizza toppings and a vote button]. only when someone "
            "wants one or it really helps.\n")


# ---- the parts (ember-server PROTOCOL 18.4) ----

ICONS = set("""alert-triangle arrow-down arrow-left arrow-right arrow-up award bar-chart bell book-open bookmark bot box bug calendar camera
check chevron-right circle clock cloud code coffee coins copy cpu credit-card crown database download external-link eye file flag flame
folder gamepad-2 gift git-branch globe hammer hard-drive hash headphones heart help-circle home image info key layers lightbulb link list
lock log-in log-out mail map map-pin megaphone message-circle mic minus monitor moon music network package palette pause pencil phone
pickaxe pin play plug plus power puzzle radio refresh-cw rocket save scroll-text search send server settings shield shopping-cart shuffle
skull sparkles square star stop-circle sun sword swords tag terminal thermometer thumbs-down thumbs-up ticket timer trash-2 trophy tv
unlink upload user user-plus users video volume-2 wifi wrench x zap""".split())
TONES = {"neutral", "accent", "success", "warning", "danger"}
GAPS = {"none", "small", "medium", "large"}
FIELDS = {
    "column": {"children", "gap", "align"}, "row": {"children", "gap", "align", "justify"}, "grid": {"children", "columns", "gap"},
    "card": {"title", "subtitle", "icon", "image", "tone", "badges", "children", "gap"}, "form": {"id", "children", "gap"},
    "divider": set(), "spacer": set(), "heading": {"text", "level"}, "text": {"text", "tone", "size"},
    "badge": {"text", "tone", "color", "icon"}, "icon": {"icon", "tone", "size"}, "image": {"url", "alt", "width", "height"},
    "code": {"text", "copy"}, "notice": {"text", "title", "tone"}, "fields": {"items"}, "list": {"id", "items", "layout", "empty", "confirm"},
    "progress": {"value", "max", "label", "tone"}, "time": {"at", "style", "label", "icon"},
    "input": {"value", "placeholder", "multiline", "min_length", "max_length"}, "number": {"value", "placeholder", "min", "max", "step"},
    "slider": {"value", "min", "max", "step"}, "toggle": {"value"}, "select": {"options", "value", "placeholder"},
    "radio": {"options", "value", "placeholder"}, "checkboxes": {"options", "value", "min", "max"},
    "button": {"id", "label", "icon", "style", "disabled", "url", "copy", "value", "submit", "confirm"},
}
INPUTS = {"input", "number", "slider", "toggle", "select", "radio", "checkboxes"}
CONTAINERS = {"column", "row", "grid", "card", "form"}
MAX_TOP, MAX_ALL, MAX_DEPTH = 40, 120, 6
_ID = re.compile(r"[^A-Za-z0-9_.:-]+")
# everyone in the channel sees the redrawn message, so nothing personal is ever asked for
_PERSONAL = re.compile(r"e-?mail|phone|mobile|address|street|postal|zip|\bage\b|how old|birth|password|passcode|\bpin\b|real name|full name|"
                       r"last name|surname|credit|card number|\bssn\b|social security|school|location|where do you live", re.I)

SPEC = """You design dynamic UI for {name}, a chat bot. Answer with ONE JSON object:
{"text": "the message text above the ui, 1 short line in the bot's voice", "ui": [parts]}

Parts are data, never HTML. Every part is {"type": ..., fields}. Allowed:
- layout: column/row {children, gap: none|small|medium|large}, grid {children, columns 1-6}, card {title, subtitle, icon, tone, badges: [{text,tone}], children}, form {id, children}, divider, spacer
- content: heading {text, level 1-3}, text {text, tone: neutral|accent|success|warning|danger|muted, size: small|normal|large}, badge {text, tone, icon},
  notice {title, text, tone}, fields {items: [{label, value, icon}]}, list {items: [{value, title, text, icon, tone}]}, progress {value, max, label, tone},
  time {at: ms since 1970, style: relative|countdown|duration|date|time, label}, code {text}
- inputs (all need a unique "id" and a "label"): input {placeholder, multiline}, number {min, max, step}, slider {min, max, step, value}, toggle {value},
  select / radio {options: [{value, label}]}, checkboxes {options: [{value, label}]}
- button {id, label, icon, style: primary|secondary|danger}: pressing it sends every input next to it. or button {label, url} to open a link.
icons (lucide names only): """ + ", ".join(sorted(ICONS)) + """
Rules: ids are short lowercase words like "size" or "vote". Every input needs a button that sends it. Keep it small: at most about 12 parts.
Use cards and tones to make it look good. No markdown. Everyone in the chat sees it: never ask for personal details (email, phone,
address, age, birthday, real name, school, location, passwords), and when showing what people sent, show their chat name and their
choices only. A new ui starts empty: never make up votes, counts, scores or results.
A poll is a radio with the choices, a "vote" button, and one progress bar per choice with the same label as the choice:
{"type":"card","title":"best avenger","icon":"star","children":[{"type":"radio","id":"pick","label":"your pick","options":[{"value":"thor","label":"thor"},{"value":"hulk","label":"hulk"}]},
{"type":"progress","label":"thor","value":0},{"type":"progress","label":"hulk","value":0},{"type":"button","id":"vote","label":"vote","icon":"check","style":"primary"}]}
(that is only the shape: use the choices from what they asked for, as many as fit, usually 3 to 6.)"""


def _text(v, n=500):
    if isinstance(v, list):
        return [p for p in ({"text": _text(x.get("text"), n), **{k: x[k] for k in ("b", "i", "u", "s", "code") if isinstance(x.get(k), bool)}}
                            for x in v[:20] if isinstance(x, dict) and x.get("text")) if p["text"]] or None
    s = re.sub(r"\s+", " ", str(v if v is not None else "")).strip()
    return s[:n] if s else None


def _options(v):
    out = []
    for o in (v or [])[:25] if isinstance(v, list) else []:
        if isinstance(o, (str, int, float)):
            o = {"value": str(o), "label": str(o)}
        if isinstance(o, dict) and (o.get("value") is not None or o.get("label")):
            value = _ID.sub("-", str(o.get("value") if o.get("value") is not None else o.get("label")).lower()).strip("-")[:64] or f"o{len(out)}"
            if value not in (x["value"] for x in out):
                out.append({"value": value, "label": _text(o.get("label") or value, 80)})
    return out


class _Clean:
    def __init__(self):
        self.ids, self.count, self.inputs, self.buttons = set(), 0, 0, 0

    def id(self, v, kind):
        base = _ID.sub("-", str(v or kind).lower()).strip("-")[:48] or kind
        base = base if re.match(r"[a-z0-9_]", base) else "x" + base
        out, n = base, 2
        while out in self.ids:
            out, n = f"{base}-{n}", n + 1
        self.ids.add(out)
        return out

    def parts(self, items, depth=0):
        out = []
        for p in items if isinstance(items, list) else []:
            if self.count >= MAX_ALL:
                break
            p = self.part(p, depth)
            if p:
                out.append(p)
        return out

    def part(self, p, depth):
        if not isinstance(p, dict) or p.get("type") not in FIELDS or depth > MAX_DEPTH:
            return None
        t = p["type"]
        q = {"type": t}
        for k in FIELDS[t] | ({"id", "label", "hint", "required"} if t in INPUTS else set()):
            if k in p and p[k] is not None:
                q[k] = p[k]
        if t in CONTAINERS:
            q["children"] = self.parts(p.get("children"), depth + 1)
            if t not in ("card", "form") and not q["children"]:
                return None
        for k in ("text", "title", "subtitle", "label", "placeholder", "hint", "alt", "empty"):
            if k in q:
                q[k] = _text(q[k], 4000 if t == "code" else 300)
                if q[k] is None:
                    del q[k]
        if q.get("icon") not in ICONS:
            q.pop("icon", None)
        if "tone" in q and q["tone"] not in TONES | ({"muted"} if t == "text" else set()):
            del q["tone"]
        if "gap" in q and q["gap"] not in GAPS:
            del q["gap"]
        if t == "grid":
            q["columns"] = max(1, min(6, int(q.get("columns") or 2))) if str(q.get("columns", "2")).isdigit() else 2
        if t == "heading":
            q["level"] = max(1, min(3, int(q["level"]))) if str(q.get("level", "")).isdigit() else 2
        if t in ("text", "heading", "badge", "notice", "code") and not q.get("text"):
            return None
        if t == "card" and not (q.get("title") or q["children"]):
            return None
        if t == "badges" or "badges" in q:
            q["badges"] = [b for b in ({"text": _text(b.get("text") if isinstance(b, dict) else b, 40), **({"tone": b["tone"]} if isinstance(b, dict) and b.get("tone") in TONES else {})}
                                       for b in (q.get("badges") or [])[:6] if b) if b["text"]]
            if not q["badges"]:
                del q["badges"]
        if t == "fields":
            q["items"] = [{"label": _text(i.get("label"), 80) or "-", "value": _text(i.get("value"), 300) or "-", **({"icon": i["icon"]} if i.get("icon") in ICONS else {})}
                          for i in (p.get("items") or [])[:50] if isinstance(i, dict)]
            if not q["items"]:
                return None
        if t == "list":
            items = []
            for n, i in enumerate((p.get("items") or [])[:50]):
                i = {"title": i} if isinstance(i, str) else i
                if isinstance(i, dict) and (i.get("title") or i.get("text")):
                    items.append({k: v for k, v in {"value": _ID.sub("-", str(i.get("value") or n)).strip("-")[:64] or str(n), "title": _text(i.get("title"), 120),
                                  "text": _text(i.get("text"), 300), "icon": i.get("icon") if i.get("icon") in ICONS else None,
                                  "tone": i.get("tone") if i.get("tone") in TONES else None}.items() if v})
            if not items:
                return None
            q["items"] = items
            if "id" in q:
                q["id"] = self.id(q["id"], "pick")
            if q.get("layout") not in ("list", "grid"):
                q.pop("layout", None)
        if t == "progress":
            try:
                q["max"] = max(1, float(q.get("max") or 100))
                q["value"] = max(0, min(q["max"], float(q.get("value") or 0)))
            except (TypeError, ValueError):
                return None
        if t == "time":
            try:
                q["at"] = int(q["at"])
            except (KeyError, TypeError, ValueError):
                return None
            if q.get("style") not in ("relative", "duration", "countdown", "date", "time"):
                q.pop("style", None)
        if t == "image":
            if not re.match(r"https://", str(q.get("url") or "")):
                return None
        if t in ("select", "radio", "checkboxes"):
            q["options"] = _options(p.get("options"))
            if not q["options"]:
                return None
            vals = [o["value"] for o in q["options"]]
            if t == "checkboxes":
                q["value"] = [v for v in q.get("value") or [] if v in vals] if isinstance(q.get("value"), list) else []
            elif q.get("value") not in vals:
                q.pop("value", None)
        if t in ("number", "slider"):
            for k in ("value", "min", "max", "step"):
                if k in q and not isinstance(q[k], (int, float)):
                    del q[k]
        if t == "toggle" and not isinstance(q.get("value"), bool):
            q.pop("value", None)
        if t == "input":
            q.pop("min_length", None)
            q["max_length"] = 500
        if t in INPUTS and _PERSONAL.search(f"{p.get('id') or ''} {p.get('label') or ''} {p.get('placeholder') or ''} {p.get('hint') or ''}"):
            return None
        if t in INPUTS:
            q["id"] = self.id(q.get("id") or q.get("label"), t)
            q["label"] = q.get("label") or q["id"]
            if not isinstance(q.get("required"), bool):
                q.pop("required", None)
            self.inputs += 1
        if t == "form":
            q["id"] = self.id(q.get("id"), "form")
        if t == "button":
            q["label"] = _text(q.get("label"), 80) or "ok"
            if q.get("style") not in ("primary", "secondary", "danger", "link"):
                q.pop("style", None)
            for k in ("submit", "disabled"):
                if not isinstance(q.get(k), bool):
                    q.pop(k, None)
            if isinstance(q.get("url"), str) and re.match(r"https?://", q["url"]):
                q = {k: v for k, v in q.items() if k not in ("id", "copy", "value", "submit", "confirm")}
            elif isinstance(q.get("copy"), str) and q["copy"]:
                q = {k: v for k, v in q.items() if k not in ("id", "url", "value", "submit", "confirm")}
                q["copy"] = q["copy"][:2000]
            else:
                q = {k: v for k, v in q.items() if k not in ("url", "copy")}
                q["id"] = self.id(q.get("id") or q["label"], "button")
                if "value" in q:
                    q["value"] = str(q["value"])[:200]
                if not (isinstance(q.get("confirm"), dict) and q["confirm"].get("text")):
                    q.pop("confirm", None)
                self.buttons += 1
        self.count += 1
        return q


def clean(ui):
    """whatever the model gave -> parts Ember takes (or [] when nothing is left). Every input gets a button to send it."""
    c = _Clean()
    parts = c.parts(ui if isinstance(ui, list) else [ui] if isinstance(ui, dict) else [])[:MAX_TOP]
    if c.inputs and not c.buttons:
        parts.append({"type": "button", "id": c.id("send", "button"), "label": "send", "icon": "send", "style": "primary"})
    return parts


def kept(new, old):
    """a redraw keeps the inputs it had (the model likes to rename their options)"""
    before = {p["id"]: p for p in walk(old) if p.get("type") in INPUTS and p.get("id")}

    def swap(parts):
        return [before.get(p.get("id"), p) if p.get("type") in INPUTS else dict(p, children=swap(p["children"])) if "children" in p else p for p in parts]
    return swap(new)


def counted(ui, presses):
    """progress bars named like a choice show the real count (the model can't count, and makes numbers up)"""
    for p in walk(ui):
        if p.get("type") not in ("radio", "select", "checkboxes") or not p.get("id"):
            continue
        votes = collections.Counter()
        voters = 0
        for press in presses.values():
            v = (press.get("values") or {}).get(p["id"])
            picked = [str(x) for x in (v if isinstance(v, list) else [v]) if x not in (None, "", False)]
            voters += bool(picked)
            votes.update(picked)
        names = {o["label"].lower() if isinstance(o["label"], str) else "": o["value"] for o in p["options"]}
        names.update({o["value"].lower(): o["value"] for o in p["options"]})
        for bar in walk(ui):
            label = bar.get("label")
            if bar.get("type") == "progress" and isinstance(label, str):
                key = re.sub(r"\s*[:(-].*$", "", label).strip().lower()
                if key in names:
                    bar["value"], bar["max"] = votes[names[key]], max(1, voters)
                    bar["label"] = f"{key} ({votes[names[key]]})" if voters else key
    return ui


def walk(parts):
    for p in parts or []:
        if isinstance(p, dict):
            yield p
            yield from walk(p.get("children"))


def _spec(name):
    return SPEC.replace("{name}", name or "the bot")


def _parse(text):
    text = re.sub(r"<think>.*?</think>", "", str(text or ""), flags=re.S).strip()
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0) if m else text)


class Builder:
    """one per bot: ask(system, messages) -> text is the bot's UI model"""

    def __init__(self, ask, bot_name):
        self.ask = ask
        self.name = bot_name
        self.built = collections.OrderedDict()   # message id -> {"text", "ui", "about", "presses"}
        self.locks = {}

    def keep(self, key, entry):
        self.built[key] = entry
        self.built.move_to_end(key)
        while len(self.built) > 300:
            self.built.popitem(last=False)

    async def build(self, about, said=""):
        """-> {"text", "ui"} or None when the model gave nothing usable"""
        ask = f"what the bot wants to show: {about}" + (f"\nwhat they said to it: {said}" if said and said.strip() != about.strip() else "")
        for attempt in range(2):
            try:
                out = _parse(await self.ask(_spec(self.name), [{"role": "user", "content": ask}]))
                ui = counted(clean(out.get("ui") if isinstance(out, dict) else out), {})
                if ui:
                    return {"text": _text((out or {}).get("text"), 300) or "", "ui": ui, "about": about, "presses": {}, "at": time.time()}
            except Exception as e:  # noqa: BLE001 - it can talk without a ui
                log.warning("ui build failed (%s): %s", attempt, e)
        return None

    def sent(self, message_id, entry):
        if message_id:
            self.keep(str(message_id), entry)

    async def press(self, req, i):
        """INTERACTION_CREATE type 3 with data.ui -> True when it was one of ours. req(method, path, **kw) talks to Ember."""
        data = i.get("data") or {}
        ui_press = data.get("ui")
        if i.get("type") != 3 or not isinstance(ui_press, dict):
            return False
        msg = i.get("message") or {}
        mid = str(msg.get("id") or "")
        u = (i.get("member") or {}).get("user") or i.get("user") or {}
        who, name = str(u.get("id") or "?"), u.get("global_name") or u.get("display_name") or u.get("username") or "someone"
        entry = self.built.get(mid) or {"text": msg.get("content") or "", "ui": ((msg.get("app") or {}).get("ui")) or [],
                                        "about": msg.get("content") or "", "presses": {}}
        self.keep(mid, entry)
        entry["presses"][who] = {"id": ui_press.get("id"), "value": ui_press.get("value"), "values": ui_press.get("values") or {}, "name": name}
        try:
            await req("POST", f"/interactions/{i['id']}/{i['token']}/callback", json={"type": 6, "data": {"toast": "got it"}})
        except Exception as e:  # noqa: BLE001
            log.warning("ui press answer failed: %s", e)
        channel = msg.get("channel_id") or i.get("channel_id")
        if not (mid and channel):
            return True
        entry["dirty"] = (name, ui_press)
        lock = self.locks.setdefault(mid, asyncio.Lock())
        if lock.locked():
            return True  # the redraw that is running looks again when it is done
        async with lock:
            while entry.get("dirty"):
                await asyncio.sleep(1.5)  # presses that come in together get one redraw
                name, ui_press = entry.pop("dirty")
                await self._redraw(req, entry, channel, mid, name, ui_press)
        self.locks.pop(mid, None)
        return True

    async def _redraw(self, req, entry, channel, mid, name, ui_press):
        ask = (f"the ui you made ({entry['about']}):\n{json.dumps({'text': entry['text'], 'ui': entry['ui']})[:6000]}\n\n"
               f"{name} just pressed '{ui_press.get('id')}' with {json.dumps(ui_press.get('values') or {})[:500]}.\n"
               f"everyone's choices so far (counted for you, use these numbers):\n{_tally(entry, entry['ui'])}\n\n"
               "give back the whole ui again, updated for this: show results, counts, progress bars or what happened, and keep the inputs "
               "and buttons that still make sense so people can keep using it. same JSON shape.")
        try:
            out = _parse(await self.ask(_spec(self.name), [{"role": "user", "content": ask}]))
            ui = counted(kept(clean(out.get("ui") if isinstance(out, dict) else out), entry["ui"]), entry["presses"])
            if ui:
                entry["ui"] = ui
                entry["text"] = _text((out or {}).get("text"), 300) or entry["text"]
                await req("PATCH", f"/channels/{channel}/messages/{mid}", json={"content": entry["text"], "ui": ui, "allowed_mentions": {"parse": []}})
        except Exception as e:  # noqa: BLE001
            log.warning("ui redraw failed: %s", e)


def _tally(entry, ui):
    labels = {}
    for p in walk(ui):
        for o in p.get("options") or []:
            labels[(p.get("id"), o["value"])] = o["label"]
    counts = collections.defaultdict(collections.Counter)
    names = collections.defaultdict(list)
    for press in entry["presses"].values():
        for k, v in (press.get("values") or {}).items():
            for one in v if isinstance(v, list) else [v]:
                if one not in (None, "", False):
                    counts[k][str(one)] += 1
                    names[(k, str(one))].append(press["name"])
        if press.get("id"):
            counts["pressed " + press["id"]][press.get("value") or "pressed"] += 1
    lines = [f"{k}: " + ", ".join(f"{labels.get((k, v), v)} = {n} ({', '.join(names.get((k, v), [])[:8])})" for v, n in c.most_common())
             for k, c in counts.items()]
    return "\n".join(lines) or "nothing yet"
