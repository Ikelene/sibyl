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
    if style.get("emojis") is False:
        lines.append("never use emojis, emoticons or kaomoji.")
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


# ---- human habits: what a person's thumbs do to a message (style.no_end_period, drop_apostrophes, typo_rate, fix_typos) ----
_PROTECT = re.compile(r"(https?://\S+|<[^>\s]+>|@[\w.~-]+|:\w{1,32}:|`[^`]*`)")
_KEYS = {
    "q": "wa", "w": "qes", "e": "wrd", "r": "etf", "t": "ryg", "y": "tuh", "u": "yij", "i": "uok", "o": "ipl", "p": "ol",
    "a": "qsz", "s": "awdz", "d": "sefx", "f": "drgc", "g": "fthv", "h": "gyjb", "j": "hukn", "k": "jilm", "l": "kop",
    "z": "asx", "x": "zsdc", "c": "xdfv", "v": "cfgb", "b": "vghn", "n": "bhjm", "m": "njk",
}
_APOS = {"don't": "dont", "can't": "cant", "won't": "wont", "i'm": "im", "it's": "its", "that's": "thats", "didn't": "didnt",
         "isn't": "isnt", "doesn't": "doesnt", "i've": "ive", "you're": "youre", "what's": "whats", "there's": "theres",
         "wasn't": "wasnt", "i'll": "ill", "haven't": "havent", "aren't": "arent", "couldn't": "couldnt", "wouldn't": "wouldnt"}
_APOS_RE = re.compile(r"\b(" + "|".join(re.escape(k) for k in _APOS) + r")\b", re.I)


def _typo(word, rng):
    i = rng.randrange(1, len(word) - 1)
    kind = rng.random()
    if kind < 0.35:
        return word[:i] + word[i + 1] + word[i] + word[i + 2:]   # swapped letters
    if kind < 0.6:
        return word[:i] + word[i + 1:]                           # a dropped one
    if kind < 0.75:
        return word[:i] + word[i] + word[i:]                     # a doubled one
    near = _KEYS.get(word[i].lower())
    return word[:i] + rng.choice(near) + word[i + 1:] if near else word


_EMOJI = re.compile(r"<a?:\w{1,32}:\w+>|:[a-z0-9_+-]{2,32}:|"
                    r"[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF\u3030\u303D\u3297\u3299\uFE0F\u200D\U0001F3FB-\U0001F3FF]+")
_KAOMOJI = re.compile(r"(?<![\w:/])(?:>w<|>\.<|\^\^|\^_\^|owo|uwu|:3|:D|xD|:\)|:\(|:P|:p|;\)|<3|:-\)|:-\(|;-\)|\([^\s()]{1,12}[â€¢Â´`Ï‰â–½Â°ï¸¿á´—][^\s()]{0,12}\))(?!\w)", re.I)


def no_emojis(text):
    """emojis, :shortcodes:, custom emojis and kaomoji out (links are left alone)"""
    out = []
    for i, piece in enumerate(re.split(r"(https?://\S+)", str(text or ""))):
        out.append(piece if i % 2 else _KAOMOJI.sub("", _EMOJI.sub("", piece)))
    return re.sub(r"[ \t]{2,}", " ", re.sub(r"[ \t]+([,.!?])", r"\1", "".join(out))).strip()


def human(text, st, rng=random):
    """-> (what to send, the clean text to edit it to afterwards or None). Code blocks and long answers are left alone."""
    if not st or _FENCE.search(text) or len(text) > 400:
        return text, None
    pieces = _PROTECT.split(text)
    typo_rate = float(st.get("typo_rate") or 0)
    drop = float(st.get("drop_apostrophes") or 0) and rng.random() < float(st.get("drop_apostrophes") or 0)
    clean, typod, made = [], [], False
    for i, piece in enumerate(pieces):
        if i % 2 == 0:
            if drop:
                piece = _APOS_RE.sub(lambda m: _APOS[m.group(1).lower()], piece)
            clean.append(piece)
            if typo_rate and not made:
                def maybe(m):
                    nonlocal made
                    w = m.group(0)
                    if made or rng.random() >= typo_rate:
                        return w
                    t = _typo(w, rng)
                    made = t != w
                    return t
                piece = re.sub(r"[A-Za-z]{4,}", maybe, piece)
        else:
            clean.append(piece)
        typod.append(piece)
    good, sent = "".join(clean).strip(), "".join(typod).strip()
    if st.get("no_end_period"):
        good, sent = (re.sub(r"(?<![.])\.$", "", s) for s in (good, sent))
    fix = good if made and rng.random() < float(st.get("fix_typos") or 0) else None
    return sent, fix


LEAK_WORDS = 8  # this many words in a row straight out of its persona = it's reciting its prompt


def _words(text):
    return re.findall(r"[a-z0-9']+", str(text or "").lower().replace("\u2019", "'"))


def unleak(text, source, n=LEAK_WORDS):
    """drop the sentences a model copied out of its own prompt (small models paste persona lines into the chat). A sentence
    goes when n words in a row match the source; short catchphrases the persona gives it are fine."""
    src = _words(source)
    if len(src) < n or not text:
        return text
    grams = {tuple(src[i:i + n]) for i in range(len(src) - n + 1)}
    out = []
    for line in str(text).split("\n"):
        kept = []
        for sent in re.split(r"(?<=[.!?])\s+", line):
            w = _words(sent)
            if not any(tuple(w[i:i + n]) in grams for i in range(len(w) - n + 1)):
                kept.append(sent)
        if kept or not line.strip():
            out.append(" ".join(kept))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
