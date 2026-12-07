"""How a bot chats: a reply becomes several short messages, sent one after another with typing in between, the way a person
texts. Every bot sets it in the web UI (Style): how many messages at most, an optional word cap per message, lowercase.
Off: the reply goes out as it is, only split where the platform's length limit needs it."""
import random
import re

LIMIT = 2000  # Discord's; Ember and Fluxer take at least this much

_ACTION = re.compile(r"(?<![\w*])\*[^*\n]{1,300}\*(?![\w*])")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Za-z0-9\"'(])")
_PAUSE = re.compile(r"[,;:]\s|\s[-–—]\s|\s(?=(?:and|but|because|so|while|which|though|as|since)\s)", re.I)
_FENCE = re.compile(r"```.*?```", re.S)


def prompt(style):
    """the part of the system prompt that asks for this shape"""
    if not style.get("enabled"):
        return ""
    n = int(style.get("max_messages") or 3)
    words = int(style.get("max_words") or 0)
    lines = [f"[CHAT STYLE]: you are texting in a group chat. answer like a person texting: short messages, each on its own line. "
             f"use 1 line for small talk and up to {n} lines when there is more to say."]
    if words:
        lines.append(f"one line is at most {words} words.")
    if style.get("lowercase"):
        lines.append("write in lowercase, barely any punctuation.")
    lines.append("no *asterisk actions*, no headings. when someone needs real detail (code, steps, a list) you may send one longer message.")
    return "\n" + " ".join(lines) + "\n"


def chunk(text, limit=LIMIT):
    """split for the platform's length limit, at newlines or spaces where it can"""
    text = str(text or "").strip()
    out = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        out.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        out.append(text)
    return out


def _cut(t, max_words):
    if not max_words or len(t.split()) <= max_words:
        return [t]
    pauses = [m.start() for m in _PAUSE.finditer(t) if 2 <= len(t[:m.start()].split()) <= max_words]
    if pauses:
        head, tail = t[:pauses[-1]].rstrip(",;:- "), t[pauses[-1]:].lstrip(",;:-–— ")
        return [head] + _cut(tail, max_words)
    words = t.split()
    return [" ".join(words[:max_words])] + _cut(" ".join(words[max_words:]), max_words)


def _lower(text):
    return " ".join(w if "://" in w or w.startswith(("<", ":")) else w.lower() for w in text.split(" "))


def messages(text, style):
    """the model's words -> the messages to send"""
    text = str(text or "").strip()
    if not text:
        return []
    if not style.get("enabled") or _FENCE.search(text) or len(text) > 900:
        return chunk(text)  # code, or a real long answer: keep it together
    out = []
    for line in text.split("\n"):
        line = _ACTION.sub(" ", line).strip()
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line) if len(line.split()) < 4 else line
        line = re.sub(r"\s+", " ", line).strip()
        if not re.search(r"\w", line):
            continue
        pieces = [line]
        if int(style.get("max_words") or 0):
            pieces = [c for s in _SENTENCE.split(line) for c in _cut(s, int(style["max_words"]))]
        out += [_lower(p) if style.get("lowercase") else p for p in pieces if p.strip()]
    n = max(1, int(style.get("max_messages") or 3))
    if len(out) > n:  # too many: the extras join the last one instead of being dropped
        out = out[:n - 1] + [" ".join(out[n - 1:])]
    return [c for m in out for c in chunk(m)]


def typing_delay(style, text=""):
    lo, hi = float(style.get("typing_min", 0.6)), float(style.get("typing_max", 2.2))
    base = random.uniform(lo, max(lo, hi))
    return min(hi + 2, base + len(text) / 60)  # longer messages take a little longer to "type"
